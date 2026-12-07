"""Append-only job records and read-only views of jobs owned by other servers."""

import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

try:  # Installed as the agy_codex package
    from .execute import env_value
except ImportError:  # Executed directly as scripts/ledger.py
    from execute import env_value


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def pid_alive(pid):
    if type(pid) is not int or pid <= 0:
        return False
    if os.name == "nt":
        # os.kill(pid, 0) on Windows can terminate the process.
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = wintypes.HANDLE
        handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            return ctypes.get_last_error() == 5  # ERROR_ACCESS_DENIED
        try:
            return kernel.WaitForSingleObject(wintypes.HANDLE(handle), 0) == 258  # WAIT_TIMEOUT
        finally:
            kernel.CloseHandle(wintypes.HANDLE(handle))
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except (ProcessLookupError, OverflowError):
        return False


class StoredJob:
    def __init__(self, path, started, session_id, finished):
        self.job_id = path.stem
        self.workdir = Path(started["workdir"])
        self.selection = started["selection"]
        self.task_preview = started.get("task_preview", "")
        self.worktree = started.get("worktree", False)
        self.session_id = session_id
        self.events = ()
        self.result = None
        self.seconds = 0
        if finished:
            self.result = finished["result"]
            self.seconds = finished.get("elapsed_seconds", 0)
        else:
            try:
                since = datetime.fromisoformat(started["started_at"].replace("Z", "+00:00"))
                self.seconds = max(0, int((datetime.now(timezone.utc) - since).total_seconds()))
            except (KeyError, ValueError, TypeError, AttributeError):
                pass
            if not pid_alive(started.get("pid")):
                self.result = {"status": "interrupted",
                               "error": "Previous MCP server exited before this job finished."}

    def elapsed(self):
        return self.seconds

    def ready(self, cursor):
        return self.result is not None

    def snapshot(self, cursor=None, include_progress=False):
        view = {**self.selection, **(self.result or {"status": "running"}),
                "job_id": self.job_id, "elapsed_seconds": self.seconds}
        if self.session_id is not None:
            view["session_id"] = self.session_id
        if view["status"] == "interrupted":
            view.update(workdir=str(self.workdir), task_preview=self.task_preview)
        if include_progress or cursor is not None:
            view["progress_events"] = []
        return view


class Ledger:
    def __init__(self):
        self.directory = None
        value = env_value("STATE_DIR").strip()
        if value.lower() in ("off", "none"):
            return
        try:
            cache = os.environ.get("XDG_CACHE_HOME")
            if value:
                self.directory = Path(value).expanduser().absolute()
            else:
                root = Path(cache) if cache else Path.home() / ".cache"
                self.directory = (root / "agy-codex" / "jobs").absolute()
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        except (OSError, RuntimeError) as exc:
            self.disable(exc)

    def disable(self, exc):
        self.directory = None
        print(f"Warning: job ledger unavailable, using memory only: {exc}", file=sys.stderr)

    def create(self, record_id, **fields):
        if self.directory is None:
            return None
        path = self.directory / (record_id + ".jsonl")
        try:
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
            stream = os.fdopen(os.open(path, flags, 0o600), "wb", buffering=0)
        except FileExistsError:
            raise
        except OSError as exc:
            self.disable(exc)
            return None
        self.append(stream, "started", job_id=record_id, **fields)
        return stream

    def append(self, stream, event, **fields):
        if stream is None or self.directory is None:
            return
        try:
            line = (json.dumps({"event": event, **fields}) + "\n").encode("utf-8")
            if stream.write(line) != len(line):
                raise OSError("Incomplete job ledger write.")
        except OSError as exc:
            self.disable(exc)

    def load(self, job_id):
        if (self.directory is None or not re.fullmatch(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*", job_id)):
            return None
        path = self.directory / (job_id + ".jsonl")
        started = finished = session = None
        try:
            if path.is_symlink():
                return None
            with path.open("rb") as stream:
                for line in stream:
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(row, dict):
                        continue
                    kind = row.get("event")
                    if kind == "started" and row.get("job_id") == job_id:
                        started = row
                    elif kind == "finished" and isinstance(row.get("result"), dict):
                        if isinstance(row["result"].get("status"), str):
                            finished = row
                    if kind in ("started", "session", "finished") and row.get("session_id"):
                        session = row["session_id"]
        except OSError:
            return None
        if (started and isinstance(started.get("workdir"), str)
                and isinstance(started.get("selection"), dict) and "mode" in started["selection"]):
            return StoredJob(path, started, session, finished)

    def paths(self):
        if self.directory is not None:
            try:
                yield from self.directory.glob("*.jsonl")
            except OSError:
                pass

    def prune(self, limit):
        paths = list(self.paths())
        if len(paths) <= limit:
            return
        finished = []
        for path in paths:
            try:
                job = self.load(path.stem)
                if job and job.result is not None:
                    finished.append((path.stat().st_mtime_ns, path))
            except OSError:
                continue
        for _, path in sorted(finished)[:-limit]:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
