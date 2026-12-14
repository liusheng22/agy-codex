#!/usr/bin/env python3
"""User-wide settings shared by the launcher, MCP server and diagnostic tools."""

import fnmatch
import json
import os
import sys
from functools import lru_cache
from pathlib import Path


EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")
FIELDS = ("model", "effort", "profile", "timeout")
GLOBAL_FIELDS = (*FIELDS, "max_wait_seconds", "show_steps", "report_progress")
MAX_WAIT_DEFAULT = 55
MAX_WAIT_LIMIT = 1800


def env_setting(suffix, default=""):
    for prefix in ("AGY_CODEX_", "CODEX_EXECUTOR_"):
        name = prefix + suffix
        value = os.getenv(name, "").strip()
        if value:
            return value, name
    return default, "default"


def env_value(suffix, default=""):
    return env_setting(suffix, default)[0]


def config_path():
    explicit = env_value("CONFIG")
    if explicit:
        return Path(explicit).expanduser()
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base).expanduser() / "agy-codex" / "config.json"


def git(workdir, *args):
    import subprocess

    return subprocess.check_output(["git", "--no-optional-locks", *args], cwd=workdir,
                                   stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def git_root(workdir, flag="--show-toplevel"):
    import subprocess

    try:
        name = os.fsdecode(git(workdir, "rev-parse", flag).removesuffix(b"\n"))
        return (Path(workdir) / name).resolve()
    except (OSError, subprocess.CalledProcessError):
        return None


def project_paths(workdir):
    path = Path(workdir).expanduser().resolve()
    yield path
    root = git_root(path)
    if root:
        yield root
        common = git_root(path, "--git-common-dir")
        if common and common.name == ".git":
            yield common.parent


def pattern_path(pattern):
    path = Path(pattern).expanduser()
    if not path.is_absolute() or "\0" in pattern:
        raise ValueError("Project patterns must be absolute paths or start with ~.")
    return path.resolve()


def glob_match(path, pattern):
    # Match whole path components. Only ** can span separators.
    parts, tokens = path.parts, pattern.parts

    @lru_cache(None)
    def match(i, j):
        if j == len(tokens):
            return i == len(parts)
        if tokens[j] == "**":
            return match(i, j + 1) or (i < len(parts) and match(i + 1, j))
        return i < len(parts) and fnmatch.fnmatch(parts[i], tokens[j]) and match(i + 1, j + 1)

    return match(0, 0)


def project_layers(projects, workdir):
    paths = list(dict.fromkeys(project_paths(workdir)))
    matches = []
    for pattern, values in projects.items():
        rule = pattern_path(pattern)
        wildcard = any(char in str(rule) for char in "*?[")
        scores = []
        for index, path in enumerate(paths):
            if wildcard and glob_match(path, rule):
                rank = (1, len(str(rule)))
            elif not wildcard and path.is_relative_to(rule):
                rank = (3 if path == rule else 2, len(rule.parts))
            else:
                continue
            scores.append((*rank, -index))
        if scores:
            matches.append((*max(scores), pattern, values))
    for _, _, _, pattern, values in sorted(matches, reverse=True):
        yield values, "project:" + pattern


def validate(key, value):
    if key == "timeout":
        if type(value) is int and value >= 0:
            return value
    elif key == "max_wait_seconds":
        if type(value) is int and 1 <= value <= MAX_WAIT_LIMIT:
            return value
    elif key in ("show_steps", "report_progress"):
        if type(value) is bool:
            return value
    elif key in FIELDS and isinstance(value, str) and value.strip() and "\0" not in value:
        if key != "effort" or value.strip() in EFFORTS:
            return value.strip()
    raise ValueError(f"Invalid or unsupported setting: {key}")


def read_config(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object.")
    return data


def load_config():
    path = config_path()
    try:
        raw = read_config(path)
    except (OSError, ValueError, RecursionError) as exc:
        print(f"Warning: cannot read {path}: {exc}", file=sys.stderr)
        return {}

    def layer(values, label, allowed):
        result = {}
        for key, value in values.items():
            try:
                if key not in allowed:
                    raise ValueError(f"Unsupported setting: {key}")
                result[key] = validate(key, value)
            except ValueError as exc:
                print(f"Warning: {label}: {exc}. Ignored.", file=sys.stderr)
        return result

    projects = raw.pop("projects", {})
    result = layer(raw, path, GLOBAL_FIELDS)
    if not isinstance(projects, dict):
        print(f"Warning: {path}: projects must be an object.", file=sys.stderr)
        return result
    for pattern, values in projects.items():
        try:
            pattern_path(pattern)
            if not isinstance(values, dict):
                raise ValueError("Expected a JSON object.")
        except (ValueError, RuntimeError, OSError) as exc:
            print(f"Warning: {path}: projects[{pattern!r}]: {exc}. Ignored.", file=sys.stderr)
            continue
        result.setdefault("projects", {})[pattern] = layer(values, f"{path} project:{pattern}", FIELDS)
    return result


def display_flag(key):
    """Read a global display flag without resolving projects or emitting TUI diagnostics."""
    try:
        path = config_path()
        return path.is_file() and read_config(path).get(key) is True
    except (OSError, ValueError, RuntimeError):
        return False


def show_steps_enabled():
    return display_flag("show_steps")


def report_progress_enabled(data=None):
    return display_flag("report_progress") if data is None else data.get("report_progress") is True


def resolve_max_wait(data=None):
    data = load_config() if data is None else data
    if "max_wait_seconds" in data:
        return data["max_wait_seconds"], str(config_path())
    value, source = env_setting("MAX_WAIT", MAX_WAIT_DEFAULT)
    try:
        seconds = int(value)
    except ValueError:
        print(f"Warning: {source} must be an integer. Using {MAX_WAIT_DEFAULT}.", file=sys.stderr)
        return MAX_WAIT_DEFAULT, "default"
    limit = max(1, min(MAX_WAIT_LIMIT, seconds))
    if limit != seconds:
        print(f"Warning: {source} clamped to {limit} seconds.", file=sys.stderr)
    return limit, source


def invalid_timeout_message(source):
    return (f"{source} must be a non-negative integer number of seconds. "
            "Set timeout explicitly to override it for this job.")


def resolve_settings(workdir, **explicit):
    data = load_config()
    layers = list(project_layers(data["projects"], workdir)) if data.get("projects") else []
    layers.append((data, str(config_path())))
    wait, source = resolve_max_wait(data)
    result = {"max_wait_seconds": wait, "max_wait_source": source,
              "show_steps": data.get("show_steps", False),
              "show_steps_source": str(config_path()) if "show_steps" in data else "default",
              "report_progress": report_progress_enabled(data),
              "report_progress_source": str(config_path()) if "report_progress" in data else "default"}
    for key in FIELDS:
        if explicit.get(key) is not None:
            value = validate(key, explicit[key])
            source = "timeout" if key == "timeout" else "explicit"
        else:
            for values, source in layers:
                if key in values:
                    value = values[key]
                    break
            else:
                value, source = env_setting(key.upper(), 0 if key == "timeout" else None)
                if key == "timeout":
                    try:
                        value = validate(key, int(value))
                    except ValueError:
                        value = None
        result["timeout_seconds" if key == "timeout" else key] = value
        result[key + "_source"] = source
    return result


def atomic_json(path, data):
    import tempfile

    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    stream = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
    temp = Path(stream.name)
    try:
        with stream:
            json.dump(data, stream, indent=2, allow_nan=False)
            stream.write("\n")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    show = commands.add_parser("show")
    show.add_argument("--workdir", type=Path, default=Path.cwd())
    show.add_argument("--json", action="store_true")
    change = commands.add_parser("set")
    remove = commands.add_parser("unset")
    for command in (change, remove):
        command.add_argument("--workdir", metavar="PATTERN")
    for key in FIELDS:
        change.add_argument("--" + key, type=int if key == "timeout" else str)
    change.add_argument("--max-wait", dest="max_wait_seconds", type=int)
    for flag in ("show-steps", "report-progress"):
        group = change.add_mutually_exclusive_group()
        group.add_argument("--" + flag, action="store_true", default=None)
        group.add_argument("--no-" + flag, dest=flag.replace("-", "_"), action="store_false", default=None)
    remove.add_argument("keys", nargs="*")
    args = parser.parse_args()
    path = config_path()
    try:
        if args.action == "show":
            workdir = args.workdir.expanduser().resolve()
            settings = resolve_settings(workdir)
            report = {"config": str(path), "workdir": str(workdir), **settings}
            if args.json:
                print(json.dumps(report, ensure_ascii=False, indent=2))
            else:
                for key, value in report.items():
                    print(key, value if value is not None else "-")
            return 0
        data = read_config(path)
        allowed = FIELDS
        if args.workdir is None:
            target = data
            allowed = GLOBAL_FIELDS
        else:
            pattern_path(args.workdir)
            projects = data.setdefault("projects", {})
            if not isinstance(projects, dict) or not isinstance(projects.get(args.workdir, {}), dict):
                raise ValueError("Expected project settings to be an object.")
            target = projects.setdefault(args.workdir, {})
        if args.action == "set":
            updates = {k: validate(k, v) for k, v in vars(args).items()
                       if k not in ("action", "workdir") and v is not None}
            if not updates or not updates.keys() <= set(allowed):
                raise ValueError("Supply a valid setting. --max-wait, --[no-]show-steps and "
                                 "--[no-]report-progress are global only.")
            target.update(updates)
        else:
            for key in args.keys or allowed:
                if key in ("max-wait", "max_wait"):
                    key = "max_wait_seconds"
                elif key in ("show-steps", "report-progress"):
                    key = key.replace("-", "_")
                if key not in allowed:
                    raise ValueError(f"Unsupported setting: {key}")
                target.pop(key, None)
        if args.workdir is not None and not target:
            del projects[args.workdir]
            if not projects:
                del data["projects"]
        atomic_json(path, data)
    except (OSError, ValueError, RuntimeError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    sys.exit(main())
