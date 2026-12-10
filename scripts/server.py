#!/usr/bin/env python3
"""Expose the local Codex launcher over MCP stdio."""

import json
import math
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path

try:  # Installed as the agy_codex package
    from .execute import (APPLY_SANDBOX, DEFAULT_EFFORT, DEFAULT_MODEL, DEFAULT_PROFILE, EFFORTS,
                          SANDBOX, WINDOWS_CANCEL_FILE, WindowsProcessCleanupError, config_path,
                          env_value, git_head, git_root, invalid_timeout_message, resolve_execution_timeout,
                          resolve_max_wait, review_selection, stop_child)
    from .ledger import Ledger, StoredJob, utc_now
    from .version import VERSION
except ImportError:  # Executed directly as scripts/server.py
    from execute import (APPLY_SANDBOX, DEFAULT_EFFORT, DEFAULT_MODEL, DEFAULT_PROFILE, EFFORTS,
                         SANDBOX, WINDOWS_CANCEL_FILE, WindowsProcessCleanupError, config_path,
                         env_value, git_head, git_root, invalid_timeout_message, resolve_execution_timeout,
                         resolve_max_wait, review_selection, stop_child)
    from ledger import Ledger, StoredJob, utc_now
    from version import VERSION


MAX_WAIT_SECONDS, MAX_WAIT_SOURCE = resolve_max_wait()
DEFAULT_WAIT_SECONDS = MAX_WAIT_SECONDS
WAIT_SECONDS = {"type": "integer", "minimum": 0, "maximum": MAX_WAIT_SECONDS,
                "default": DEFAULT_WAIT_SECONDS}


def tool(name, description, properties, required=(), annotations=None):
    entry = {
        "name": name,
        "description": description,
        "inputSchema": {"type": "object", "properties": properties,
                        "required": list(required), "additionalProperties": False},
    }
    if annotations is not None:
        entry["annotations"] = annotations
    return entry


STRING = {"type": "string", "minLength": 1, "pattern": r"\S"}
STRINGS = {"type": "array", "items": STRING}
FLAG = {"type": "boolean", "default": False}
TOOLS = [
    tool("start_codex", "Start a local Codex task and return its job ID. Use mode=review to run codex exec review against uncommitted changes, a base branch, a single commit, or with a custom prompt.", {
        "workdir": {**STRING, "description": "Absolute path to the project directory."},
        "task": {**STRING, "description": "Required for read, apply, and custom review. Optional job description for review of a Git scope."},
        "mode": {"type": "string", "enum": list(SANDBOX) + ["review"], "default": "read",
                 "description": "read runs Codex without edits, apply lets it write, review runs codex exec review (read-only)."},
        "review_base": {**STRING, "description": "With mode=review: review changes against this base branch, e.g. main."},
        "review_commit": {**STRING, "description": "With mode=review: review the changes introduced by this commit SHA."},
        "review_custom": {**FLAG, "description": "With mode=review: use task as custom review instructions. Mutually exclusive with review_base and review_commit."},
        "model": STRING,
        "effort": {"type": "string", "enum": list(EFFORTS)},
        "profile": STRING,
        "timeout": {"type": "integer", "minimum": 0,
                    "description": "Codex execution limit in seconds. Omit to use the server setting. "
                                   "Set zero for no execution limit."},
        "session_id": {**STRING, "description": "Resume this existing Codex session."},
        "ephemeral": {**FLAG, "description": "Run without persisting a new session."},
        "images": {**STRINGS, "description": "Image paths to attach to the prompt."},
        "worktree": {**FLAG, "description": "Run in a separate Git worktree."},
        "add_dirs": {**STRINGS, "description": "Additional directories for the sandbox."},
        "write_scope": {**STRINGS, "minItems": 1, "description": "Allowed file or directory paths for apply mode; checked for overlap on concurrent writes and audited on completion."},
        "allow_concurrent": {**FLAG, "description": "Opt in to in-place writes while other jobs in the same working tree are active. Give each job a disjoint write_scope when starting it."},
    }, ("workdir",), {
        "title": "Start Codex task",
        "readOnlyHint": False,
        "destructiveHint": True,
        "idempotentHint": False,
        "openWorldHint": True,
    }),
    tool("get_codex_result", "Get a job result or wait for completion or progress after a cursor.", {
        "job_id": STRING,
        "wait_seconds": WAIT_SECONDS,
        "after_progress": {"type": "integer", "minimum": 0,
                           "description": "Last observed progress sequence number."},
        "include_progress": {**FLAG, "description": "Include detailed progress events and file lists while running."},
    }, ("job_id",), {
        "title": "Get Codex result",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }),
    tool("cancel_codex", "Stop a running job or return its existing final result.", {
        "job_id": STRING,
    }, ("job_id",), {
        "title": "Cancel Codex job",
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }),
    tool("list_codex_jobs", "List known jobs, optionally filtered by status or project directory.", {
        "status": {"type": "string", "enum": ["all", "running", "finished"], "default": "all"},
        "workdir": {**STRING, "description": "Absolute path to the project directory."},
    }, (), {
        "title": "List Codex jobs",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }),
    tool("wait_codex_jobs", "Wait for any or all listed jobs to finish.", {
        "job_ids": {**STRINGS, "minItems": 1, "description": "Job IDs to wait for."},
        "wait_seconds": WAIT_SECONDS,
        "wait_all": {**FLAG, "description": "Wait until all listed jobs finish instead of waking on the first completion."},
        "include_progress": {**FLAG, "description": "Include detailed progress events and file lists for running jobs."},
    }, ("job_ids",), {
        "title": "Wait for Codex jobs",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }),
]
SCHEMAS = {entry["name"]: entry["inputSchema"] for entry in TOOLS}


def validate_value(key, value, spec):
    kind = spec["type"]
    expected = {"string": str, "integer": int, "boolean": bool, "array": list}[kind]
    if type(value) is not expected:
        raise ValueError(f"{key} must be a JSON {kind}.")
    if kind == "string" and spec.get("minLength") and not value.strip():
        raise ValueError(f"{key} must be a non-empty string.")
    if "enum" in spec and value not in spec["enum"]:
        raise ValueError(f"{key} must be one of {', '.join(spec['enum'])}.")
    if "minimum" in spec and value < spec["minimum"]:
        raise ValueError(f"{key} must be at least {spec['minimum']}.")
    if "maximum" in spec and value > spec["maximum"]:
        raise ValueError(f"{key} must be at most {spec['maximum']}.")
    if kind == "array":
        if "minItems" in spec and len(value) < spec["minItems"]:
            raise ValueError(f"{key} must contain at least {spec['minItems']} item(s).")
        for item in value:
            validate_value(f"{key} item", item, spec["items"])


def validate_arguments(name, arguments):
    if not isinstance(name, str) or name not in SCHEMAS:
        raise ValueError("Unknown tool.")
    if not isinstance(arguments, dict):
        raise ValueError("arguments must be an object.")
    schema = SCHEMAS[name]
    for key in schema["required"]:
        if key not in arguments:
            raise ValueError(f"Missing required argument: {key}")
    for key, value in arguments.items():
        if key not in schema["properties"]:
            raise ValueError(f"Unknown argument: {key}")
        try:
            validate_value(key, value, schema["properties"][key])
        except ValueError as exc:
            if key == "wait_seconds" and "at most" in str(exc):
                raise ValueError(
                    f"{exc} Configure max_wait_seconds in {config_path()} "
                    "or set AGY_CODEX_MAX_WAIT, then restart the agy session."
                ) from None
            raise


MAX_FINISHED_JOBS = 100
jobs = {}
jobs_lock = threading.RLock()
changed = threading.Condition(jobs_lock)
stdout_lock = threading.Lock()
ledger = Ledger()


def paths_overlap(a, b):
    return a == b or a in b.parents or b in a.parents


class ConcurrentWriteError(ValueError):
    def __init__(self, job_id, reason, message):
        super().__init__(message)
        self.job_id = job_id
        self.reason = reason


class Job:
    def __init__(self, workdir, task, selection, session_id, worktree, write_scope, argv, write_root):
        self.workdir = workdir
        self.write_root = write_root
        self.task_preview = task.strip()[:120]
        self.selection = selection
        self.requested_session = self.session_id = session_id
        self.worktree = worktree
        self.worktree_path = None
        self.write_scope = write_scope
        self.shared_workdir_write = False
        self.started = time.monotonic()
        self.finished = None
        self.result = None
        self.stopping = False
        self.cancel_directory = None
        self.cancel_path = None
        self.cleanup_error = None
        self.windows_tree_stopped = False
        self.events = deque(maxlen=200)
        self.files = {}
        self.record = None
        stderr = tempfile.TemporaryFile()
        try:
            env = None
            if os.name == "nt":
                self.cancel_directory = tempfile.TemporaryDirectory()
                self.cancel_path = Path(self.cancel_directory.name) / "cancel"
                env = {**os.environ, WINDOWS_CANCEL_FILE: str(self.cancel_path)}
            with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as request:
                request.write(task)
                request.seek(0)
                self.process = subprocess.Popen(
                    argv, cwd=str(workdir), stdin=request, stdout=subprocess.PIPE, stderr=stderr,
                    encoding="utf-8", errors="replace", env=env,
                    creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
                )
            # The caller holds jobs_lock. Exclusive creation also claims the ID across processes.
            while True:
                self.job_id = uuid.uuid4().hex[:12]
                if self.job_id in jobs:
                    continue
                try:
                    self.record = ledger.create(
                        self.job_id, workdir=str(workdir), selection=selection, worktree=worktree,
                        write_scope=list(map(str, write_scope)), task_preview=self.task_preview,
                        pid=self.process.pid, started_at=utc_now(), session_id=session_id,
                    )
                except FileExistsError:
                    continue
                break
            self.reader = threading.Thread(target=self.collect, args=(stderr,), daemon=True)
            self.reader.start()
        except BaseException:
            stderr.close()
            if self.record is not None:
                self.record.close()
            try:
                if hasattr(self, "process"):
                    with self.process.stdout:
                        if os.name == "nt":
                            stop_child(self.process)
                        else:
                            self.process.terminate()
                            self.process.wait()
            finally:
                if self.cancel_directory is not None:
                    self.cancel_directory.cleanup()
            raise

    def record_files(self, paths):
        if isinstance(paths, list):
            for path in paths:
                if len(self.files) >= 200:
                    break
                if isinstance(path, str):
                    self.files[path] = None

    def record_session(self, session_id):
        if session_id and session_id != self.session_id:
            self.session_id = session_id
            ledger.append(self.record, "session", session_id=session_id, at=utc_now())

    def audit_scope(self):
        base = self.worktree_path or self.workdir
        allowed = list(self.write_scope)
        if self.worktree_path:
            root = git_root(self.workdir) or self.workdir
            allowed.extend(self.worktree_path / p.relative_to(root)
                           for p in self.write_scope if p.is_relative_to(root))
        violations = {}
        for name in self.files:
            path = Path(os.path.realpath(base / name))
            if not any(path.is_relative_to(scope) for scope in allowed):
                violations[str(path)] = None
        return list(violations)

    def collect(self, stderr):
        result = None
        launcher_reported_result = False
        with stderr, self.process.stdout as output:
            try:
                for line in output:
                    try:
                        event = json.loads(line, parse_float=finite_number, parse_constant=finite_number)
                    except (ValueError, RecursionError):
                        continue
                    if not isinstance(event, dict):
                        continue
                    progress = event.get("progress")
                    if isinstance(progress, dict):
                        with changed:
                            seq = self.events[-1]["seq"] + 1 if self.events else 1
                            at = utc_now()
                            self.events.append({**progress, "seq": seq, "at": at})
                            self.record_session(progress.get("session_id"))
                            self.record_files(progress.get("files"))
                            changed.notify_all()
                    elif event.get("status") in ("completed", "failed", "cancelled", "timeout"):
                        if event["status"] == "completed" and not isinstance(event.get("summary"), str):
                            continue
                        if any(event.get(key) is not None and not isinstance(event[key], str)
                               for key in ("session_id", "worktree_path")):
                            continue
                        result = event
                        launcher_reported_result = True
                self.process.wait()
                if result is None:
                    stderr.seek(max(0, stderr.tell() - 1600))
                    error = stderr.read().decode("utf-8", "replace").strip()
                    result = {"status": "failed", "error": error or "Launcher returned no result."}
            except (OSError, ValueError) as exc:
                result = {"status": "failed", "error": str(exc)}
                if os.name == "nt":
                    try:
                        stop_child(self.process)
                    except WindowsProcessCleanupError as cleanup:
                        result.update(cleanup_failed=True, error=str(cleanup))
                else:
                    self.process.terminate()
                    self.process.wait()
        with changed:
            if self.cancel_directory is not None:
                try:
                    self.cancel_directory.cleanup()
                except OSError as exc:
                    print(f"Warning: could not remove Windows cancellation directory: {exc}", file=sys.stderr)
            if self.cleanup_error:
                result.update(status="failed", cleanup_failed=True, error=self.cleanup_error)
            elif self.stopping and result["status"] == "failed" and not result.get("cleanup_failed"):
                if self.cancel_path is None or self.windows_tree_stopped:
                    result["status"] = "cancelled"
                elif not launcher_reported_result:
                    result["cleanup_failed"] = True
                    result["error"] = "Windows process tree cleanup could not be confirmed. " + result["error"]
            self.record_session(result.get("session_id"))
            if isinstance(result.get("files_changed"), list):
                self.files.clear()
                self.record_files(result["files_changed"])
            if result.get("worktree_path"):
                self.worktree_path = Path(result["worktree_path"])
            if self.files:
                result["files_changed"] = list(self.files)
                if self.write_scope:
                    violations = self.audit_scope()
                    if violations:
                        result["scope_violations"] = violations
            if self.shared_workdir_write:
                result["files_changed_shared_workdir"] = True
            self.result = result
            self.finished = time.monotonic()
            ledger.append(self.record, "finished", result=result, session_id=self.session_id,
                          elapsed_seconds=self.elapsed(), finished_at=utc_now())
            if self.record is not None:
                self.record.close()
            prune_finished()
            ledger.prune(MAX_FINISHED_JOBS)
            changed.notify_all()

    def request_stop(self):
        if self.stopping or self.process.poll() is not None:
            return
        self.stopping = True
        if self.cancel_path is not None:
            # MCP clients may launch Windows stdio servers without a console.
            try:
                self.cancel_path.touch()
            except OSError:
                self.force_stop_windows()
            return
        try:
            self.process.terminate()
        except ProcessLookupError:
            pass

    def force_stop_windows(self):
        # The caller holds jobs_lock so collect() records any cleanup error.
        try:
            if stop_child(self.process):
                self.windows_tree_stopped = True
        except WindowsProcessCleanupError as exc:
            self.cleanup_error = str(exc)
            raise

    def elapsed(self):
        return int((self.finished if self.finished is not None else time.monotonic()) - self.started)

    def ready(self, cursor):
        return self.result is not None or (
            cursor is not None and self.events and self.events[-1]["seq"] > cursor
        )

    def snapshot(self, cursor=None, include_progress=False):
        snapshot = {"job_id": self.job_id, "elapsed_seconds": self.elapsed()}
        if self.session_id is not None:
            snapshot["session_id"] = self.session_id
        detailed = include_progress or cursor is not None
        if self.result is None and not detailed:
            if self.events:
                snapshot["progress_seq"] = self.events[-1]["seq"]
                snapshot["last_progress_kind"] = self.events[-1]["kind"]
            if self.files:
                snapshot["files_changed_count"] = len(self.files)
            return {**snapshot, "status": "running"}

        if detailed and self.events:
            snapshot["last_progress"] = self.events[-1]
        if cursor is not None:
            snapshot["progress_events"] = [e for e in self.events if e["seq"] > cursor][-20:]
        elif include_progress:
            snapshot["progress_events"] = list(self.events)[-20:]
        if self.files:
            snapshot["files_changed"] = list(self.files)
        return {**self.selection, **(self.result or {"status": "running"}), **snapshot}


def start_codex(workdir, task=None, mode="read", model=DEFAULT_MODEL, effort=DEFAULT_EFFORT,
                profile=DEFAULT_PROFILE, timeout=None, session_id=None, ephemeral=False,
                images=(), worktree=False, add_dirs=(), allow_concurrent=False, write_scope=None,
                review_base=None, review_commit=None, review_custom=False):
    if worktree and ephemeral:
        raise ValueError("worktree cannot be combined with ephemeral.")
    if write_scope is not None and mode != "apply":
        raise ValueError("write_scope is only supported when mode is apply.")
    task = task or ""
    if (mode != "review" or review_custom) and not task.strip():
        raise ValueError("Missing required argument: task")
    if mode == "review":
        if sum((review_base is not None, review_commit is not None, review_custom)) > 1:
            raise ValueError("review_base, review_commit, and review_custom are mutually exclusive.")
        for label, value in (("session_id", session_id), ("worktree", worktree)):
            if value:
                raise ValueError(f"{label} is not supported when mode is review.")
        if images:
            raise ValueError("images is not supported when mode is review.")
    elif review_base is not None or review_commit is not None or review_custom:
        raise ValueError("review_base / review_commit / review_custom require mode=review.")
    path = Path(workdir)
    if not path.is_absolute() or not path.is_dir():
        raise ValueError("workdir must be an absolute path to an existing directory.")
    path = path.resolve()
    selection = {"mode": mode}
    if mode == "apply" and APPLY_SANDBOX == "danger-full-access":
        selection["sandbox"] = APPLY_SANDBOX
    argv = [sys.executable, str(Path(__file__).with_name("execute.py")), "--stream",
            "--workdir", str(path), "--mode", "read" if mode == "review" else mode]
    if mode == "review":
        argv.append("--review")
        if review_commit is not None:
            argv.append(f"--review-commit={review_commit}")
        elif review_base is not None:
            argv.append(f"--review-base={review_base}")
        elif review_custom:
            argv.append("--review-custom")
        selection.update(review_selection(task, review_base=review_base, review_commit=review_commit,
                                          review_custom=review_custom))
    for key, value in (("model", model), ("effort", effort), ("profile", profile)):
        if value is not None:
            validate_value(key, value, SCHEMAS["start_codex"]["properties"][key])
            selection[key] = value
            argv.append(f"--{key}={value}")
    if session_id is not None:
        argv.append(f"--session-id={session_id}")
    effective_timeout, timeout_source = resolve_execution_timeout(timeout)
    if effective_timeout is None:
        raise ValueError(invalid_timeout_message(timeout_source))
    selection.update(timeout_seconds=effective_timeout, timeout_source=timeout_source)
    if timeout is not None:
        argv.extend(["--timeout", str(timeout)])
    if ephemeral:
        argv.append("--ephemeral")
    if worktree:
        argv.append("--worktree")
    for image in images:
        image_path = path / image
        if not image_path.is_file():
            raise ValueError(f"images must contain existing files: {image_path}")
        argv.append(f"--image={image_path}")
    roots = [path]
    for directory in add_dirs:
        directory_path = (path / directory).resolve()
        if not directory_path.is_dir():
            raise ValueError(f"add_dirs must contain existing directories: {directory_path}")
        argv.append(f"--add-dir={directory_path}")
        roots.append(directory_path)
    scope = []
    if write_scope is not None:
        validate_value("write_scope", write_scope, SCHEMAS["start_codex"]["properties"]["write_scope"])
        scope = list(dict.fromkeys((path / entry).resolve(strict=False) for entry in write_scope))
        for entry in scope:
            if not any(entry.is_relative_to(root) for root in roots):
                raise ValueError(f"write_scope path is outside workdir and add_dirs: {entry}")

    write_root = None
    if mode == "apply" and not worktree:
        try:
            write_root = (git_root(path) or path).resolve()
        except OSError:
            write_root = path
    warn_git = write_root is not None and allow_concurrent and git_head(path)
    with jobs_lock:
        peers = []
        for job in jobs.values():
            if job.result is not None:
                continue
            if session_id is not None and session_id in (job.requested_session, job.session_id):
                raise ValueError(f"Session {session_id} is in use by job {job.job_id}. "
                                 "Wait for it to finish or use cancel_codex.")
            if write_root is None or write_root != job.write_root:
                continue
            if not job.write_scope and (scope or not allow_concurrent):
                raise ConcurrentWriteError(
                    job.job_id, "blocking_job_unscoped",
                    f"Job {job.job_id} started an in-place write without write_scope. "
                    "Wait for it to finish, use cancel_codex, or use worktree:true. "
                    "For scoped in-place concurrency, declare disjoint write_scope when starting each job.",
                )
            if job.write_scope and not scope:
                raise ConcurrentWriteError(
                    job.job_id, "write_scope_required",
                    f"Job {job.job_id} is writing to this project with write_scope. "
                    "Pass allow_concurrent:true with a disjoint write_scope, use worktree:true, "
                    "or wait for the active job to finish.",
                )
            for entry in scope:
                for other in job.write_scope:
                    if paths_overlap(entry, other):
                        raise ConcurrentWriteError(
                            job.job_id, "write_scope_overlap",
                            f"write_scope {entry} overlaps {other} of job {job.job_id}. "
                            "Use a disjoint write_scope, use worktree:true, or wait for the active job to finish.",
                        )
            peers.append(job)
        if peers and not allow_concurrent:
            job_id = peers[0].job_id
            raise ConcurrentWriteError(
                job_id, "concurrent_write_requires_opt_in",
                f"Job {job_id} is writing to this project. Pass allow_concurrent:true to use the "
                "disjoint write_scope, use worktree:true, or wait for the active job to finish.",
            )
        job = Job(path, task, selection, session_id, worktree, scope, argv, write_root)
        for peer in peers:
            peer.shared_workdir_write = job.shared_workdir_write = True
        jobs[job.job_id] = job
        prune_finished()
        response = {**job.selection, **job.snapshot()}
        if warn_git:
            response["warning"] = "Git repository detected; prefer worktree:true for isolated parallel writes."
        return response


def prune_finished():
    finished = sorted((job for job in jobs.values() if job.finished is not None),
                      key=lambda job: job.finished)
    for job in finished[:max(0, len(finished) - MAX_FINISHED_JOBS)]:
        del jobs[job.job_id]


def lookup(job_id):
    job = jobs.get(job_id) or ledger.load(job_id)
    if job is None:
        raise ValueError(f"Unknown job: {job_id}")
    return job


def blocking_poll(predicate, build_response, wait_seconds, refresh=False):
    deadline = time.monotonic() + wait_seconds
    while not predicate():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        changed.wait(min(0.5, remaining) if refresh else remaining)
    return build_response()


def poll_targets(targets, ready, response, wait_seconds, poll):
    external = [i for i, job in enumerate(targets) if isinstance(job, StoredJob) and job.result is None]
    if not external:
        return poll(ready, response, wait_seconds)

    def refresh():
        for i in external:
            targets[i] = ledger.load(targets[i].job_id) or targets[i]
        return ready()

    return poll(refresh, response, wait_seconds, refresh=True)


def get_codex_result(job_id, wait_seconds=DEFAULT_WAIT_SECONDS, after_progress=None,
                     include_progress=False, *, poll=blocking_poll):
    with changed:
        targets = [lookup(job_id)]
        return poll_targets(targets, lambda: targets[0].ready(after_progress),
                            lambda: targets[0].snapshot(after_progress, include_progress), wait_seconds, poll)


def wait_codex_jobs(job_ids, wait_seconds=DEFAULT_WAIT_SECONDS, wait_all=False,
                    include_progress=False, *, poll=blocking_poll):
    with changed:
        targets = [lookup(job_id) for job_id in dict.fromkeys(job_ids)]
        done = all if wait_all else any

        def build_response():
            finished = [job.job_id for job in targets if job.result is not None]
            running = [job.job_id for job in targets if job.result is None]
            return {"status": "running" if running else "completed", "all_done": not running,
                    "finished_job_ids": finished, "running_job_ids": running,
                    "jobs": [job.snapshot(include_progress=include_progress) for job in targets]}

        return poll_targets(targets, lambda: done(job.result is not None for job in targets),
                            build_response, wait_seconds, poll)


def finish_stopping(job, deadline):
    try:
        job.process.wait(timeout=max(0, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        if os.name == "nt":
            with jobs_lock:
                job.force_stop_windows()
        else:
            job.process.kill()
            job.process.wait()
    if os.name == "nt":
        job.reader.join(timeout=1.5)
        if job.reader.is_alive():
            raise OSError("Timed out collecting the Windows launcher result.")
    else:
        job.reader.join()


def cancel_codex(job_id):
    with jobs_lock:
        job = lookup(job_id)
        if job.result is not None:
            return {**job.snapshot(), "already_finished": True}
        if isinstance(job, StoredJob):
            raise ValueError(f"Job {job_id} is owned by another active MCP server process "
                             "and cannot be cancelled from this server.")
        job.request_stop()
    finish_stopping(job, time.monotonic() + 3.5)
    with jobs_lock:
        return job.snapshot()


def list_codex_jobs(status="all", workdir=None):
    path = None
    if workdir is not None:
        path = Path(workdir)
        if not path.is_absolute():
            raise ValueError("workdir must be an absolute path.")
        path = path.resolve()
    rows = []
    with jobs_lock:
        known = dict(jobs)
        for record in ledger.paths():
            if record.stem not in known:
                stored = ledger.load(record.stem)
                if stored:
                    known[record.stem] = stored
        for job in known.values():
            running = job.result is None
            if ((path is not None and path != job.workdir) or (status == "running" and not running)
                    or (status == "finished" and running)):
                continue
            rows.append({"job_id": job.job_id, "status": "running" if running else job.result["status"],
                         "mode": job.selection["mode"], "workdir": str(job.workdir),
                         "worktree": job.worktree, "session_id": job.session_id,
                         "elapsed_seconds": job.elapsed(), "task_preview": job.task_preview,
                         "last_progress": job.events[-1] if job.events else None})
    return {"status": "completed", "jobs": rows}


def tool_result(data, failed=None):
    if failed is None:
        failed = data["status"] not in ("completed", "running")
    return {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}],
            "isError": failed}


def dispatch(method, params, poll=blocking_poll):
    if method == "initialize":
        return {"protocolVersion": params.get("protocolVersion", "2025-03-26"),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "agy-codex", "version": VERSION},
                "max_wait_seconds": MAX_WAIT_SECONDS}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": TOOLS}
    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments", {})
        try:
            validate_arguments(name, arguments)
            handlers = {"start_codex": start_codex, "get_codex_result": get_codex_result,
                        "cancel_codex": cancel_codex, "list_codex_jobs": list_codex_jobs,
                        "wait_codex_jobs": wait_codex_jobs}
            if name in ("get_codex_result", "wait_codex_jobs"):
                arguments = {**arguments, "poll": poll}
            data = handlers[name](**arguments)
            if data is None:
                return None  # The long-poll scheduler owns this response.
            return tool_result(data, False if name == "cancel_codex" and not data.get("cleanup_failed") else None)
        except ConcurrentWriteError as exc:
            return tool_result({"status": "failed", "error": str(exc), "blocking_job_id": exc.job_id,
                                "reason": exc.reason})
        except (OSError, TypeError, ValueError) as exc:
            return tool_result({"status": "failed", "error": str(exc)})
    raise KeyError(method)


def send(request_id, **fields):
    message = json.dumps({"jsonrpc": "2.0", "id": request_id, **fields})
    with stdout_lock:
        print(message, flush=True)


class LongPolls:
    """Multiplex waits on progress and deadlines without occupying request workers."""

    def __init__(self):
        self.pending = []
        self.closed = False
        self.thread = threading.Thread(target=self.run)
        self.thread.start()

    def add(self, request_id, predicate, build_response, wait_seconds, refresh=False):
        # The caller holds changed from target lookup through registration.
        self.pending.append((request_id, predicate, build_response, time.monotonic() + wait_seconds, refresh))
        changed.notify_all()

    def run(self):
        while True:
            with changed:
                if self.closed and not self.pending:
                    return
                ready, waiting = [], []
                now = time.monotonic()
                for entry in self.pending:
                    request_id, predicate, build_response, deadline, refresh = entry
                    if self.closed or predicate() or deadline <= now:
                        ready.append((request_id, build_response()))
                    else:
                        waiting.append(entry)
                self.pending = waiting
                if not ready:
                    deadline = min((entry[3] for entry in waiting), default=None)
                    if any(entry[4] for entry in waiting):
                        deadline = min(deadline, now + 0.5)
                    changed.wait(None if deadline is None else max(0, deadline - time.monotonic()))
                    continue
            for request_id, data in ready:
                send(request_id, result=tool_result(data))

    def close(self):
        with changed:
            self.closed = True
            changed.notify_all()
        self.thread.join()


def handle(request, polls):
    if not isinstance(request, dict):
        send(None, error={"code": -32600, "message": "Invalid Request"})
        return
    method = request.get("method")
    if not isinstance(method, str) or not method.strip():
        send(request.get("id"), error={"code": -32600, "message": "Invalid Request"})
        return
    if "id" not in request:
        return
    request_id = request["id"]
    params = request.get("params", {})
    if not isinstance(params, dict):
        send(request_id, error={"code": -32602, "message": "Invalid params"})
        return
    try:
        result = dispatch(method, params, partial(polls.add, request_id))
    except KeyError:
        send(request_id, error={"code": -32601, "message": "Method not found"})
    except Exception as exc:
        send(request_id, error={"code": -32603, "message": str(exc)})
    else:
        if result is not None:
            send(request_id, result=result)


def main():
    ledger.prune(MAX_FINISHED_JOBS)
    polls = LongPolls()
    workers = ThreadPoolExecutor(max_workers=16)
    if os.name == "posix":
        signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        for line in sys.stdin.buffer:
            try:
                request = json.loads(line.decode("utf-8"), parse_float=finite_number,
                                     parse_constant=finite_number)
            except (ValueError, RecursionError):
                send(None, error={"code": -32700, "message": "Parse error"})
                continue
            workers.submit(handle, request, polls)
    except KeyboardInterrupt:
        pass
    finally:
        workers.shutdown(wait=True)
        try:
            with jobs_lock:
                running = [job for job in jobs.values() if job.result is None]
                for job in running:
                    try:
                        job.request_stop()
                    except WindowsProcessCleanupError as exc:
                        print(f"Warning: {exc}", file=sys.stderr)
            deadline = time.monotonic() + 3.0
            for job in running:
                try:
                    finish_stopping(job, deadline)
                except OSError as exc:
                    print(f"Warning: {exc}", file=sys.stderr)
        finally:
            polls.close()


def finite_number(text):
    number = float(text)
    if not math.isfinite(number):
        raise ValueError("Non-finite JSON number")
    return number


if __name__ == "__main__":
    main()
