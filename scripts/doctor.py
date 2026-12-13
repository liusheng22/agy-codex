#!/usr/bin/env python3
"""Diagnose the local executables and Antigravity (agy) registration used by AGY Codex."""

import argparse
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

try:
    import tomllib
except ImportError:  # Python 3.9 and 3.10
    tomllib = None

if __package__:
    from .config import config_path, env_value, invalid_timeout_message, resolve_settings
    from .execute import APPLY_SANDBOX, supports_review
    from .ledger import state_directory
else:
    from config import config_path, env_value, invalid_timeout_message, resolve_settings
    from execute import APPLY_SANDBOX, supports_review
    from ledger import state_directory


def run_probe(*command, stderr=subprocess.DEVNULL):
    try:
        return subprocess.run(
            command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=stderr,
            encoding="utf-8", errors="replace", timeout=5, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def probe(*command):
    """Keep subprocess output private, including MCP command lines and environment."""
    result = run_probe(*command)
    return result.stdout if result is not None and result.returncode == 0 else None


def version(executable):
    if executable:
        output = probe(executable, "--version") or ""
        match = re.search(r"\b\d+\.\d+\.\d+(?:[-+][\w.-]+)?\b", output)
        if match:
            return match.group()
    return None


def registration(agy):
    plugin = None
    mcp = None
    if agy:
        try:
            entries = json.loads(probe(agy, "plugin", "list", "--json") or "")
        except ValueError:
            entries = None
        if isinstance(entries, list):
            plugin = any(isinstance(entry, dict) and entry.get("name") == "agy-codex"
                         for entry in entries)
        table = probe(agy, "mcp", "list")
        if table is not None:
            mcp = any(line.split(maxsplit=1)[:1] in (["agy-codex"], ["agy-codex_agy-codex"])
                      for line in table.splitlines())
    return {"plugin": plugin, "mcp": mcp}


def provider_from_config(path):
    """Identify the default provider configured at the top level."""
    unavailable = {"provider": None, "env_key": None}
    if not path.is_file():
        return {**unavailable, "config_status": "absent"}
    if tomllib is None:
        return {**unavailable, "config_status": "parser-unavailable"}
    try:
        with path.open("rb") as config_file:
            config = tomllib.load(config_file)
    except OSError:
        return {**unavailable, "config_status": "unreadable"}
    except ValueError:
        return {**unavailable, "config_status": "invalid"}
    provider = config.get("model_provider")
    if not isinstance(provider, str) or not provider.strip():
        return {**unavailable, "config_status": "parsed"}
    providers = config.get("model_providers")
    section = providers.get(provider) if isinstance(providers, dict) else None
    env_key = section.get("env_key") if isinstance(section, dict) else None
    return {"provider": provider, "env_key": env_key if isinstance(env_key, str) else None,
            "config_status": "parsed"}


LOGIN_METHODS = {
    "logged in using chatgpt": "chatgpt",
    "logged in using an api key": "api-key",
    "logged in using workload identity": "workload-identity",
    "logged in using access token": "access-token",
    "logged in using personal access token": "personal-access-token",
    "logged in using amazon bedrock api key": "bedrock-api-key",
    "logged in using amazon bedrock aws access keys": "bedrock-access-keys",
}


def login_state(codex):
    """Return fixed status labels without exposing CLI output or credential fragments."""
    result = run_probe(codex, "login", "status", stderr=subprocess.STDOUT) if codex else None
    if result is None:
        return "unknown", "unknown"
    lines = [line.strip().casefold() for line in result.stdout.splitlines()]
    if result.returncode == 0:
        for line in lines:
            if line in LOGIN_METHODS:
                return LOGIN_METHODS[line], "detected"
            if line.startswith(("api key configured -", "logged in using an api key -")):
                return "api-key", "detected"
    if result.returncode == 1 and "not logged in" in lines:
        return "unknown", "not-logged-in"
    return "unknown", "unknown"


def credential_state(codex):
    directory = Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex"))
    config = directory / "config.toml"
    method, status = login_state(codex)
    provider = provider_from_config(config)
    env_key = provider["env_key"]
    return {
        "method": method,
        "login_status": status,
        "auth.json": (directory / "auth.json").is_file(),
        "config.toml": config.is_file(),
        **provider,
        "env_key_set": bool(env_key and os.environ.get(env_key, "").strip()),
        "CODEX_API_KEY": bool(os.environ.get("CODEX_API_KEY", "").strip()),
        "OPENAI_API_KEY": bool(os.environ.get("OPENAI_API_KEY", "").strip()),
    }


def directory_check(path, *, allow_missing=False):
    if path is None:
        return {"path": None, "writable": None}
    parent = path
    while allow_missing and not parent.exists() and parent != parent.parent:
        parent = parent.parent
    return {"path": str(path), "writable": parent.is_dir() and os.access(parent, os.W_OK | os.X_OK)}


def diagnose(workdir=None):
    python_ok = sys.version_info >= (3, 9)
    codex = shutil.which(env_value("BIN", "codex"))
    codex_version = version(codex)
    help_text = (probe(codex, "exec", "--help") if codex else None) or ""
    features = {
        flag: bool(re.search(r"(?<![\w-])" + re.escape(flag) + r"(?![\w-])", help_text))
        for flag in ("--json", "--sandbox", "--worktree", "resume", "--image")
    }
    auth = credential_state(codex)
    features["review"] = bool(codex and supports_review(codex))
    agy = shutil.which("agy")
    agy_version = version(agy)
    registered = registration(agy)
    path = Path(workdir or Path.cwd()).expanduser().resolve()
    settings = resolve_settings(path)
    wait_seconds, wait_source = settings["max_wait_seconds"], settings["max_wait_source"]
    timeout_seconds, timeout_source = settings["timeout_seconds"], settings["timeout_source"]
    advice = []
    temp = next((os.getenv(name) for name in ("TMPDIR", "TEMP", "TMP") if os.getenv(name)), None)
    directories = {"temp": directory_check(Path(temp or (r"C:\TEMP" if os.name == "nt" else "/tmp"))),
                   "ledger": directory_check(state_directory(), allow_missing=True)}
    for name, check in directories.items():
        if check["writable"] is False:
            advice.append(f"Check permissions for the {name} directory: {check['path']}")
    if APPLY_SANDBOX == "danger-full-access":
        advice.append("danger-full-access disables sandbox restrictions for apply jobs. "
                      "Use workspace-write unless unrestricted access is intentional.")
    if registered["plugin"] and not registered["mcp"]:
        advice.append("The plugin bundles its MCP server. A separate MCP registration is optional.")
    if timeout_seconds is None:
        advice.append(invalid_timeout_message(timeout_source))
    if not python_ok:
        advice.append("Select a Python 3.9+ interpreter for scripts/server.py.")
    if not codex_version:
        advice.append("Install Codex CLI or set AGY_CODEX_BIN to a working executable.")
    else:
        missing = [name for name in ("--json", "--sandbox") if not features[name]]
        if missing:
            advice.append(f"Update Codex CLI for exec support for {', '.join(missing)}.")
        if not features["review"]:
            advice.append("Review mode requires a newer Codex CLI with the supported `exec review` options. "
                          "Update Codex CLI, or use `mode: read` with a read-only review instruction.")
    if auth["method"] == "unknown" and not any(
        auth[name] for name in ("env_key_set", "CODEX_API_KEY", "OPENAI_API_KEY")
    ):
        advice.append("No authentication method was detected. "
                      "Check `codex login status` or your model provider's credentials.")
    if auth["config_status"] == "parser-unavailable":
        advice.append("Provider configuration detection requires Python 3.11 or newer.")
    if not agy_version and not registered["plugin"]:
        advice.append("For Antigravity, install agy and confirm agy --version works.")
    elif not any(registered.values()):
        advice.append("For Antigravity, check agy plugin list and agy mcp list. "
                      "Use one of the installation methods in the README.")
    return {
        "ok": bool(python_ok and codex_version and features["--json"] and features["--sandbox"]
                   and timeout_seconds is not None),
        "checks": {
            "python": {"version": platform.python_version(), "ok": python_ok},
            "codex": {"path": codex, "version": codex_version, "features": features,
                      "apply_sandbox": APPLY_SANDBOX},
            "credentials": auth,
            "agy": {"path": agy, "version": agy_version, "registration": registered},
            "config": {"workdir": str(path), **settings},
            "directories": directories,
            "limits": {"max_wait_seconds": wait_seconds, "source": wait_source,
                       "timeout_seconds": timeout_seconds, "timeout_source": timeout_source,
                       "config": str(config_path())},
        },
        "advice": advice,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="Print machine-readable diagnostics.")
    parser.add_argument("--workdir", type=Path, help="Show settings for this project.")
    args = parser.parse_args()
    report = diagnose(args.workdir)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        checks = report["checks"]
        print("Core checks", "passed" if report["ok"] else "failed")
        print("Python", checks["python"]["version"])
        print("Apply sandbox", checks["codex"]["apply_sandbox"])
        settings = checks["config"]
        print("Project", settings["workdir"])
        for key in ("model", "effort", "profile"):
            print(key, settings[key] or "-", settings[key + "_source"])
        for name, check in checks["directories"].items():
            print(name, check["path"], "writable", check["writable"])
        limits = checks["limits"]
        print(f"Wait window {limits['max_wait_seconds']}s  ({limits['source']})")
        timeout = limits["timeout_seconds"]
        timeout_label = "invalid" if timeout is None else f"{timeout}s" if timeout else "unlimited"
        print(f"Execution limit {timeout_label}  ({limits['timeout_source']})")
        for name in ("codex", "agy"):
            tool = checks[name]
            print(f"{name} {tool['version'] or '(version unavailable)'}  {tool['path'] or '(not found)'}")
        sections = (
            ("codex exec", checks["codex"]["features"]),
            ("Local configuration", checks["credentials"]),
            ("Antigravity registration", checks["agy"]["registration"]),
        )
        state_labels = {True: "present", False: "absent", None: "unknown"}
        for title, items in sections:
            print(title)
            for label, state in items.items():
                if isinstance(state, bool):
                    print(f"  {label:<16} {state_labels[state]}")
                elif state in (None, ""):
                    print(f"  {label:<16} unknown")
                else:
                    print(f"  {label:<16} {state}")
        for suggestion in report["advice"]:
            print(suggestion)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
