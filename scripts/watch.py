#!/usr/bin/env python3
"""Watch live Codex jobs across local MCP servers."""

import json
import os
import sys
import time
from pathlib import Path

if __package__:
    from .ledger import agy_host_pid, read_active, state_directory
else:
    from ledger import agy_host_pid, read_active, state_directory


FRAMES = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")
INPUT_TIMEOUT = 0.25


def statusline():
    return main(["--statusline", *sys.argv[1:]])


def printable(text):
    return "".join(char for char in text if char.isprintable())


def read_payload(fd):
    """Read a single JSON object without requiring a newline or EOF."""
    raw = bytearray()
    deadline = time.monotonic() + INPUT_TIMEOUT
    if os.name == "posix":
        import select

    while len(raw) < 65536:
        if os.name == "posix":
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([fd], [], [], remaining)[0]:
                return None
        chunk = os.read(fd, 65536 - len(raw))
        if not chunk:
            return None
        raw.extend(chunk)
        try:
            return json.loads(raw)
        except ValueError:
            continue


def pipe_payload(fd):
    if os.name == "posix":
        return read_payload(fd)
    # Windows select() only supports sockets. Bound the lifetime of this CLI
    # even if the host leaves an empty pipe open.
    import threading

    result = []

    def read():
        try:
            result.append(read_payload(fd))
        except (OSError, RuntimeError):
            pass

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    reader.join(INPUT_TIMEOUT)
    return result[0] if result else None


def input_context():
    width = 140
    if sys.stdin is None or sys.stdin.isatty():
        return None, width
    try:
        payload = pipe_payload(sys.stdin.fileno())
        if not isinstance(payload, dict):
            return None, width
        columns = payload.get("terminal_width")
        if type(columns) is int and columns > 0:
            width = max(40, columns - 2)
        workspace = payload.get("workspace")
        paths = [payload.get("cwd")]
        if isinstance(workspace, dict):
            paths.extend((workspace.get("current_dir"), workspace.get("project_dir")))
        for path in paths:
            if isinstance(path, str) and Path(path).is_absolute():
                return Path(path).resolve(), width
    except (AttributeError, OSError, ValueError, RuntimeError):
        pass
    return None, width


def checkout(path):
    # Avoid starting a Git subprocess on each TUI refresh.
    for directory in (path, *path.parents):
        if (directory / ".git").exists():
            return directory
    return None


def workspace_jobs(jobs, cwd):
    """Group matches by priority, preserving oldest-first order within each group."""
    if cwd is None:
        return []
    root = checkout(cwd)
    exact, related, descendants = [], [], []
    for row in jobs:
        path = Path(row["workdir"])
        if path == cwd:
            exact.append(row)
        elif root and path.is_relative_to(root) and checkout(path) == root:
            related.append(row)
        elif root is None and path.is_relative_to(cwd) and checkout(path) is None:
            descendants.append(row)
    return exact + related + descendants


def truncate_columns(text, width):
    from unicodedata import east_asian_width

    used = 0
    for index, char in enumerate(text):
        size = 2 if east_asian_width(char) in ("W", "F") else 1
        # Reserve one column for an ellipsis unless this is the last character.
        limit = width if index + 1 == len(text) else width - 1
        if used + size > limit:
            return text[:index].rstrip() + "…"
        used += size
    return text


def host_jobs(jobs, host_pid):
    legacy = {}
    matched = []
    for row in jobs:
        owner = row.get("host_pid")
        if "host_pid" not in row:
            server = row["server_pid"]
            if server not in legacy:
                try:
                    legacy[server] = agy_host_pid(server)
                except (OSError, ValueError):
                    legacy[server] = None
            owner = legacy[server]
        if type(owner) is int and owner == host_pid:
            matched.append(row)
    return matched


def status_text(jobs, cwd, width, *, show_all=False, unfiltered=False):
    if unfiltered:
        matched = jobs
    elif cwd is None:
        matched = []
    else:
        try:
            host = agy_host_pid()
        except (OSError, ValueError):
            matched = []
        else:
            matched = host_jobs(jobs, host) if host else workspace_jobs(jobs, cwd)
    count = len(jobs) if show_all else len(matched)
    if not count:
        return ""
    row = (matched or jobs)[0]
    frame = FRAMES[int(time.time()) % len(FRAMES)]
    label = "Codex" if count == 1 else f"Codex ×{count}"
    if show_all:
        label += f" [{Path(row['workdir']).name}]"
    selection = "/".join(row[key] for key in ("model", "effort") if row.get(key))
    if selection:
        label += f" ({selection})"
    return truncate_columns(printable(f"{frame} {label} · {row['progress_summary']}"), width)


def render_statusline(jobs, *, show_all=False, workdir=None):
    if jobs:
        manual = sys.stdin is not None and sys.stdin.isatty()
        line = status_text(jobs, *input_context(), show_all=show_all,
                           unfiltered=manual or workdir is not None)
        if line:
            os.write(sys.stdout.fileno(), (line + "\n").encode("utf-8"))


def parse_args(argv):
    import argparse
    import math

    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("job_id", nargs="?")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--interval", type=float, default=1)
    parser.add_argument("--workdir", type=Path)
    parser.add_argument("--all", dest="show_all", action="store_true",
                        help="Include jobs from other windows on the status line.")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--json", action="store_true")
    output.add_argument("--statusline", action="store_true")
    args = parser.parse_args(argv)
    if not math.isfinite(args.interval) or args.interval <= 0:
        parser.error("--interval must be positive and finite.")
    return args


def active_jobs(directory, args):
    path = args.workdir.expanduser().resolve() if args and args.workdir else None
    jobs = [row for row in read_active(directory)
            if (not args or not args.job_id or row["job_id"] == args.job_id)
            and (not path or Path(row["workdir"]) == path)]
    return sorted(jobs, key=lambda row: (row["started_at"], row["job_id"]))


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if "--statusline" in argv:
        # A broken state file or optional argument must never disrupt the host TUI.
        try:
            args = None
            if argv != ["--statusline"]:
                from contextlib import redirect_stderr, redirect_stdout
                from io import StringIO

                with redirect_stderr(StringIO()), redirect_stdout(StringIO()):
                    args = parse_args(argv)
            directory = state_directory()
            if directory and (directory / "active.json").is_file():
                render_statusline(active_jobs(directory, args), show_all=bool(args and args.show_all),
                                  workdir=args.workdir if args else None)
        except (OSError, ValueError, TypeError, RuntimeError, OverflowError, KeyboardInterrupt, SystemExit):
            pass
        return 0

    args = parse_args(argv)
    directory = state_directory()
    try:
        while True:
            jobs = active_jobs(directory, args)
            if args.json:
                # Statusline output uses raw UTF-8 bytes; keep JSON consistent so a
                # Windows console cannot re-encode non-ASCII stage notes.
                os.write(sys.stdout.fileno(),
                         (json.dumps({"jobs": jobs}, ensure_ascii=False) + "\n").encode("utf-8"))
            else:
                if not args.once and sys.stdout.isatty():
                    print("\033[H\033[2J", end="")
                for row in jobs:
                    print(printable(f"{row['job_id']}  {row['workdir']}  {row['progress_summary']}"))
                if not jobs:
                    print("No active Codex jobs.")
                sys.stdout.flush()
            if args.once or (args.job_id and not jobs):
                return 0
            time.sleep(args.interval)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
