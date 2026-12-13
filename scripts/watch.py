#!/usr/bin/env python3
"""Watch live Codex jobs across local MCP servers."""

import json
import os
import sys
import time
from pathlib import Path

if __package__:
    from .ledger import read_active, state_directory
else:
    from ledger import read_active, state_directory


FRAMES = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")


def statusline():
    return main(["--statusline", *sys.argv[1:]])


def printable(text):
    return "".join(char for char in text if char.isprintable())


def input_context():
    """Give the host up to 50 ms to write its JSON without waiting for EOF."""
    width = 140
    if sys.stdin is None or sys.stdin.isatty():
        return None, width
    try:
        fd = sys.stdin.fileno()
        if os.name == "posix":
            import select

            deadline = time.monotonic() + 0.05
            if not select.select([fd], [], [], 0.05)[0]:
                return None, width
        blocking = os.get_blocking(fd)
        os.set_blocking(fd, False)
        try:
            raw = bytearray()
            while len(raw) < 65536:
                try:
                    chunk = os.read(fd, 65536 - len(raw))
                except BlockingIOError:
                    # A split write can leave a partial object in the pipe.
                    if os.name != "posix" or not raw:
                        break
                    try:
                        json.loads(raw)
                    except ValueError:
                        remaining = deadline - time.monotonic()
                        if remaining > 0 and select.select([fd], [], [], remaining)[0]:
                            continue
                    break
                if not chunk:
                    break
                raw.extend(chunk)
        finally:
            os.set_blocking(fd, blocking)
        payload = json.loads(raw)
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
        return jobs
    root = checkout(cwd)
    exact, related, descendants = [], [], []
    for row in jobs:
        path = Path(row["workdir"])
        if path == cwd:
            exact.append(row)
        elif root and path.is_relative_to(root) and checkout(path) == root:
            related.append(row)
        elif path.is_relative_to(cwd):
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


def status_text(jobs, cwd, width, *, show_all=False):
    matched = workspace_jobs(jobs, cwd)
    count = len(jobs) if show_all else len(matched)
    if not count:
        return ""
    row = (matched or jobs)[0]
    frame = FRAMES[int(time.time()) % len(FRAMES)]
    label = "Codex" if count == 1 else f"Codex ×{count}"
    if not matched:
        label += f" [{Path(row['workdir']).name}]"
    selection = "/".join(row[key] for key in ("model", "effort") if row.get(key))
    if selection:
        label += f" ({selection})"
    return truncate_columns(printable(f"{frame} {label} · {row['progress_summary']}"), width)


def render_statusline(jobs, *, show_all=False):
    if jobs:
        line = status_text(jobs, *input_context(), show_all=show_all)
        if line:
            os.write(sys.stdout.fileno(), (line + "\n").encode("utf-8"))


def parse_args(argv):
    import argparse
    import math

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job_id", nargs="?")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--interval", type=float, default=1)
    parser.add_argument("--workdir", type=Path)
    parser.add_argument("--all", dest="show_all", action="store_true",
                        help="Include jobs from other workspaces on the status line.")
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
                render_statusline(active_jobs(directory, args), show_all=bool(args and args.show_all))
        except (OSError, ValueError, TypeError, RuntimeError, OverflowError, KeyboardInterrupt, SystemExit):
            pass
        return 0

    args = parse_args(argv)
    directory = state_directory()
    try:
        while True:
            jobs = active_jobs(directory, args)
            if args.json:
                print(json.dumps({"jobs": jobs}, ensure_ascii=False), flush=True)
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
