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

try:  # Installed as the agy_codex package
    from .execute import APPLY_SANDBOX, config_path, env_value, resolve_max_wait
except ImportError:  # Executed directly as scripts/doctor.py
    from execute import APPLY_SANDBOX, config_path, env_value, resolve_max_wait


def probe(*command):
    """Keep subprocess output private, including MCP command lines and environment."""
    try:
        result = subprocess.run(
            command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            encoding="utf-8", errors="replace", timeout=5, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout if result.returncode == 0 else None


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


def diagnose():
    python_ok = sys.version_info >= (3, 9)
    codex = shutil.which(env_value("BIN", "codex"))
    codex_version = version(codex)
    help_text = (probe(codex, "exec", "--help") if codex else None) or ""
    features = {
        flag: bool(re.search(r"(?<![\w-])" + re.escape(flag) + r"(?![\w-])", help_text))
        for flag in ("--json", "--sandbox", "--worktree", "resume", "--image")
    }
    directory = Path.home() / ".codex"
    auth = {
        "auth.json": (directory / "auth.json").is_file(),
        "config.toml": (directory / "config.toml").is_file(),
        "OPENAI_API_KEY": "OPENAI_API_KEY" in os.environ,
    }
    agy = shutil.which("agy")
    agy_version = version(agy)
    registered = registration(agy)
    wait_seconds, wait_source = resolve_max_wait()
    advice = []
    if not python_ok:
        advice.append("Select a Python 3.9+ interpreter for scripts/server.py.")
    if not codex_version:
        advice.append("Install Codex CLI or set AGY_CODEX_BIN to a working executable.")
    elif not all(features.values()):
        missing = ", ".join(name for name, available in features.items() if not available)
        advice.append(f"Update Codex CLI for exec support for {missing}.")
    if not auth["auth.json"] and not auth["OPENAI_API_KEY"]:
        advice.append("If authentication fails, run codex login or configure your provider.")
    if not agy_version:
        advice.append("For Antigravity, install agy and confirm agy --version works.")
    elif not any(registered.values()):
        advice.append("For Antigravity, check agy plugin list and agy mcp list. "
                      "Use one of the installation methods in the README.")
    return {
        "ok": bool(python_ok and codex_version and features["--json"] and features["--sandbox"]),
        "checks": {
            "python": {"version": platform.python_version(), "ok": python_ok},
            "codex": {"path": codex, "version": codex_version, "features": features,
                      "apply_sandbox": APPLY_SANDBOX},
            "credentials": auth,
            "agy": {"path": agy, "version": agy_version, "registration": registered},
            "limits": {"max_wait_seconds": wait_seconds, "source": wait_source,
                       "config": str(config_path())},
        },
        "advice": advice,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="Print machine-readable diagnostics.")
    args = parser.parse_args()
    report = diagnose()
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        checks = report["checks"]
        print("Core checks", "passed" if report["ok"] else "failed")
        print("Python", checks["python"]["version"])
        print("Apply sandbox", checks["codex"]["apply_sandbox"])
        limits = checks["limits"]
        print(f"Wait window {limits['max_wait_seconds']}s  ({limits['source']})")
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
                print(f"  {label:<16} {state_labels[state]}")
        for suggestion in report["advice"]:
            print(suggestion)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
