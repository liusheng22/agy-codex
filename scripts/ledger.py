"""Append-only job records and read-only views of jobs owned by other servers."""

import json
import os
import re
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

try:  # Installed as the agy_codex package
    from .config import atomic_json, env_value, report_progress_enabled, show_steps_enabled
except ImportError:  # Executed directly as scripts/ledger.py
    from config import atomic_json, env_value, report_progress_enabled, show_steps_enabled


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def process_info(pid):
    """Read (parent PID, command name) without spawning ps on each refresh."""
    if sys.platform == "darwin":
        import ctypes
        import struct

        # Darwin PROC_PIDT_SHORTBSDINFO (13), struct proc_bsdshortinfo.
        info = ctypes.create_string_buffer(64)
        libproc = ctypes.CDLL("/usr/lib/libproc.dylib")
        if libproc.proc_pidinfo(pid, 13, 0, info, len(info)) != len(info):
            raise ProcessLookupError(pid)
        current, parent, name = struct.unpack_from("=II8x16s", info)
        if current != pid:
            raise ProcessLookupError(pid)
        return parent, name.partition(b"\0")[0]
    stat = Path(f"/proc/{pid}/stat").read_bytes()
    command, _, fields = stat.rpartition(b") ")
    _, parent, _ = fields.split(None, 2)
    return int(parent), command.partition(b"(")[2]


def agy_host_pid(server_pid=None):
    """Return None for other clients. Failed lookups must not widen the scope."""
    if sys.platform not in ("darwin", "linux"):
        return None
    pid = process_info(server_pid)[0] if server_pid is not None else os.getppid()
    # Native agy starts both programs directly. Allow short command wrappers.
    for _ in range(5):
        if pid <= 1:
            break
        parent, name = process_info(pid)
        if name == b"agy":
            return pid
        if name in (b"tmux", b"Terminal", b"codex"):
            break
        pid = parent
    return None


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


def state_directory():
    value = env_value("STATE_DIR")
    if value.lower() in ("off", "none"):
        return None
    if value:
        return Path(value).expanduser().absolute()
    cache = os.environ.get("XDG_CACHE_HOME")
    root = Path(cache) if cache else Path.home() / ".cache"
    return (root / "agy-codex" / "jobs").absolute()


def progress_summary(row, *, show_steps=False):
    minutes, seconds = divmod(row["elapsed_seconds"], 60)
    elapsed = f"{minutes}m{seconds}s" if minutes else f"{seconds}s"
    if row["idle_seconds"] >= 30:
        elapsed += f" (quiet {row['idle_seconds']}s)"
    parts = [elapsed]
    if show_steps:
        seq = row["progress_seq"]
        parts.append("1 step" if seq == 1 else f"{seq} steps")
    count = row.get("files_changed_count")
    if count:
        parts.append("1 file" if count == 1 else f"{count} files")
    detail = row.get("last_note") or row.get("active_command")
    if not detail and row.get("last_command"):
        detail = "last: " + row["last_command"]
    if detail:
        parts.append(detail)
    return " · ".join(parts)


def poll_snapshot(row):
    """Allow only counters and the job handle through normal running polls."""
    view = {key: row[key] for key in ("status", "elapsed_seconds", "idle_seconds", "progress_seq", "job_id")}
    if row.get("files_changed_count"):
        view["files_changed_count"] = row["files_changed_count"]
    if report_progress_enabled():
        summary = progress_summary(row, show_steps=show_steps_enabled())
        return {"progress_summary": summary, "report_progress": True, **view}
    return view


def progress_detail(events, cursor):
    if cursor is None:
        return {"progress_events": list(events)[-20:]}
    available = [e for e in events if e["seq"] > cursor]
    page = available[:20]
    result = {"progress_events": page}
    if events and (cursor + 1 < events[0]["seq"] or len(available) > len(page)):
        result.update(progress_truncated=True, oldest_available_seq=events[0]["seq"],
                      has_more=len(available) > len(page), next_cursor=page[-1]["seq"])
    return result


def read_active(directory):
    if directory is None:
        return []
    try:
        data = json.loads((directory / "active.json").read_bytes())
    except (OSError, ValueError, RecursionError):
        return []
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
        return []
    show_steps = show_steps_enabled()
    rows = []
    for row in data["jobs"]:
        if (not isinstance(row, dict) or not pid_alive(row.get("server_pid"))
                or not all(isinstance(row.get(k), str) for k in ("workdir", "job_id", "started_at"))):
            continue
        try:
            delta = max(0, int(time.time() - row["updated_at"]))
            for key in ("elapsed_seconds", "idle_seconds", "active_command_seconds"):
                if key in row:
                    row[key] += delta
            row["updated_at"] += delta
            row["progress_summary"] = progress_summary(row, show_steps=show_steps)
            rows.append(row)
        except (KeyError, ValueError, TypeError, OverflowError):
            continue
    return rows


@contextmanager
def active_lock(directory):
    # Lock a stable inode across atomic replacements of active.json.
    with (directory / ".active.lock").open("a+b") as stream:
        if os.name == "nt":
            import msvcrt
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX)
        yield


class StoredJob:
    def __init__(self, path, started, session_id, finished):
        self.job_id = path.stem
        self.workdir = Path(started["workdir"])
        self.selection = started["selection"]
        self.selection.setdefault("workdir", str(self.workdir))
        for key in ("ephemeral", "resumable", "write_scope", "effective_workdir"):
            if key in started:
                self.selection[key] = started[key]
        self.active = {}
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
            if not pid_alive(started.get("server_pid", started.get("pid"))):
                self.result = {"status": "interrupted",
                               "error": "Previous MCP server exited before this job finished."}
            else:
                for row in read_active(path.parent):
                    if row.get("job_id") == self.job_id:
                        self.active = row
                        self.events = row.get("progress_events", [])
                        break

    def elapsed(self):
        return self.seconds

    def ready(self, cursor):
        return self.result is not None or (cursor is not None and self.active.get("progress_seq", 0) > cursor)

    def running_fields(self):
        fields = {"elapsed_seconds": self.seconds, "idle_seconds": self.seconds,
                  "progress_seq": 0, "last_progress_kind": None}
        for key in (*fields, "active_command", "active_command_seconds", "last_command",
                    "last_note", "files_changed_count"):
            if self.active.get(key) is not None:
                fields[key] = self.active[key]
        return {"job_id": self.job_id, "status": "running", **fields}

    def snapshot(self, cursor=None, include_progress=False):
        detailed = include_progress or cursor is not None
        if self.result is None and not detailed:
            return poll_snapshot(self.running_fields())
        view = {**self.selection, **(self.result or {"status": "running"}),
                "job_id": self.job_id, "elapsed_seconds": self.seconds}
        if self.session_id is not None:
            view["session_id"] = self.session_id
        if view["status"] == "interrupted":
            view.update(workdir=str(self.workdir), task_preview=self.task_preview)
        if self.result is None:
            fields = self.running_fields()
            summary = progress_summary(fields, show_steps=show_steps_enabled())
            view = {"progress_summary": summary, **view, **fields}
        if detailed:
            view.update(progress_detail(self.events, cursor))
            if self.events:
                view["last_progress"] = self.events[-1]
        return view


class Ledger:
    def __init__(self):
        self.directory = None
        try:
            self.host_pid = agy_host_pid()
        except (OSError, ValueError):
            self.host_pid = None  # Readers can retry via server_pid.
        self.last_write = 0
        try:
            self.directory = state_directory()
            if self.directory is None:
                return
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        except (OSError, RuntimeError) as exc:
            self.disable(exc)

    def publish(self, jobs, force=False):
        if self.directory is None or (not force and time.monotonic() - self.last_write < 0.25):
            return
        try:
            with active_lock(self.directory):
                rows = [row for row in read_active(self.directory) if row["server_pid"] != os.getpid()]
                rows.extend(job.active_row() for job in jobs if job.result is None)
                path = self.directory / "active.json"
                if rows:
                    atomic_json(path, {"jobs": rows})
                else:
                    path.unlink(missing_ok=True)
                self.last_write = time.monotonic()
        except OSError as exc:
            print(f"Warning: cannot update active jobs: {exc}", file=sys.stderr)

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
