#!/usr/bin/env python3
"""Run the locally configured Codex CLI and return its result as JSON."""

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from itertools import chain
from pathlib import Path


if __package__:
    from .config import EFFORTS, env_setting, env_value, git, git_root, invalid_timeout_message, resolve_settings
else:
    from config import EFFORTS, env_setting, env_value, git, git_root, invalid_timeout_message, resolve_settings


def supports_review(codex, *, workdir=None, ephemeral=False):
    if not codex:
        return False
    try:
        result = subprocess.run(
            [codex, "exec", "review", "--help"], cwd=workdir, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, encoding="utf-8",
            errors="replace", timeout=5, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    flags = ("--uncommitted", "--base", "--commit", "--json", "--output-last-message")
    if ephemeral:
        flags += ("--ephemeral",)
    return result.returncode == 0 and all(
        re.search(r"(?<![\w-])" + re.escape(flag) + r"(?![\w-])", result.stdout)
        for flag in flags
    )


def review_selection(task, *, review_base=None, review_commit=None, review_custom=False):
    if review_base is not None:
        selection = {"review_scope": "base", "review_base": review_base}
    elif review_commit is not None:
        selection = {"review_scope": "commit", "review_commit": review_commit}
    elif review_custom:
        return {"review_scope": "custom"}
    else:
        selection = {"review_scope": "uncommitted"}
    if task.strip():
        selection["review_note"] = "任务文本仅作为描述记录；如需把指示发送给 Codex，请用 review_custom。"
    return selection


WINDOWS_BATCH_METACHARACTERS = frozenset('&|<>^%"!`\n\r\t ')


def review_ref_supported(codex, ref, *, windows=os.name == "nt"):
    if not windows or ref is None:
        return True
    # Windows batch launchers can reinterpret an argv value as command syntax.
    # Keep Unicode branch names (for example 修复/登录) while rejecting characters
    # that cmd.exe would treat as syntax.
    extensions = {os.path.splitext(path)[1].lower() for path in (codex, os.path.realpath(codex))}
    if extensions.isdisjoint({".cmd", ".bat"}):
        return True
    return not any(character in WINDOWS_BATCH_METACHARACTERS for character in ref)


def parse_apply_sandbox(raw=None):
    if raw is None:
        raw, source = env_setting("APPLY_SANDBOX")
    else:
        raw, source = raw.strip(), "AGY_CODEX_APPLY_SANDBOX"
    if not raw.strip():
        return "workspace-write"
    if raw in ("workspace-write", "danger-full-access"):
        return raw
    print(f"Warning: invalid {source}. Using workspace-write.", file=sys.stderr)
    return "workspace-write"


APPLY_SANDBOX = parse_apply_sandbox()
SANDBOX = {"read": "read-only", "apply": APPLY_SANDBOX}
MACOS_SANDBOX_NOTE = (
    "当前运行在 macOS 受限沙箱中（无 WindowServer/LaunchServices 权限）。"
    "禁止直接或经由脚本启动 `/Applications/*.app` 等 macOS GUI 应用"
    "（尤其是 Chrome/Chromium/Safari/Edge/Firefox，即使带 `--headless` 也会触发 `SIGABRT` 系统崩溃弹窗）。"
    "浏览器、DOM 或 WebGL 渲染验证请留给宿主，在摘要中列出待验证项。"
)
MAX_SNAPSHOT_FILES = 20000
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".tox",
             ".mypy_cache", ".pytest_cache", "dist", "build", "target"}


def is_restricted_macos_sandbox(sandbox, platform=sys.platform):
    return platform == "darwin" and sandbox in ("read-only", "workspace-write")


def git_head(workdir):
    try:
        return git(workdir, "rev-parse", "--verify", "HEAD").strip().decode("ascii")
    except (OSError, subprocess.CalledProcessError):
        return None


def worktrees(workdir):
    try:
        fields = git(workdir, "worktree", "list", "--porcelain", "-z").split(b"\0")
    except subprocess.CalledProcessError:
        # Older Git versions only support the line-delimited porcelain format.
        fields = git(workdir, "worktree", "list", "--porcelain").split(b"\n")
    return {Path(os.fsdecode(field[9:])).resolve() for field in fields if field.startswith(b"worktree ")}


def status_paths(root, workdir):
    fields = iter(git(workdir, "status", "--porcelain=v1", "-z", "-uall", "--", ".").split(b"\0"))
    for field in fields:
        if field:
            yield root / os.fsdecode(field[3:])
            if b"R" in field[:2] or b"C" in field[:2]:
                yield root / os.fsdecode(next(fields))


def committed_paths(root, workdir, before_head, after_head):
    if before_head and after_head and before_head != after_head:
        names = git(workdir, "diff", "--no-relative", "--no-renames", "--name-only", "-z",
                    before_head, after_head, "--", ".")
        for name in names.split(b"\0"):
            if name:
                yield root / os.fsdecode(name)


def fingerprint(path, hash_limit, stat_kind, stats=None):
    try:
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode):
            return ("symlink", os.readlink(path))
        stamp = (stat_kind, info.st_size, info.st_mtime_ns)
        if stats is not None:
            stats[path] = stamp
        if stat.S_ISREG(info.st_mode) and info.st_size <= hash_limit:
            return ("file", info.st_size, hashlib.sha1(path.read_bytes()).hexdigest())
        return stamp
    except FileNotFoundError:
        return ("missing",)


def directory_snapshot(workdir):
    paths = []
    pending = [workdir]
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                if entry.is_dir(follow_symlinks=False):
                    if entry.name not in SKIP_DIRS:
                        pending.append(entry.path)
                else:
                    if len(paths) >= MAX_SNAPSHOT_FILES:
                        raise OSError("Directory snapshot file budget exceeded")
                    paths.append(Path(entry.path))
    limit = 1024 ** 2 if len(paths) <= 2000 else -1
    stats = {}
    return {p: fingerprint(p, limit, "stat", stats) for p in paths}, stats


def snapshot_delta(before, after, before_stats, after_stats):
    for path in before.keys() | after.keys():
        old, new = before.get(path), after.get(path)
        # Crossing the directory's 2,000-file boundary changes the fingerprint format.
        if old and new and {old[0], new[0]} == {"file", "stat"}:
            old, new = before_stats[path], after_stats[path]
        if old != new:
            yield path


def event_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, (list, dict)):
        for item in value.values() if isinstance(value, dict) else value:
            yield from event_strings(item)


def select_worktree(candidates, files, events_path, before_head=None, failed=False):
    if not candidates:
        return None
    if len(candidates) == 1 and not failed:
        return next(iter(candidates))
    absolute = {Path(os.path.realpath(name)) for name in files if Path(name).is_absolute()}
    owners = {tree for tree in candidates if any(name.is_relative_to(tree) for name in absolute)}
    if owners:
        return owners.pop() if len(owners) == 1 else None
    # Match path boundaries so mentioning /tree-ab never identifies /tree-a.
    patterns = {p: re.compile(r"(?<![\w./-])" + re.escape(str(p)) + r"(?=$|[/\\\s'\"),:])")
                for p in candidates}
    mentioned = set()
    with events_path.open("rb") as lines:
        for line in lines:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            for value in event_strings(event):
                mentioned.update(p for p, pattern in patterns.items() if pattern.search(value))
    if len(mentioned) == 1:
        return mentioned.pop()
    candidates = mentioned or candidates
    relative = {Path(name) for name in files if not Path(name).is_absolute() and ".." not in Path(name).parts}
    if not relative:
        return None
    if len(candidates) == 1:
        return next(iter(candidates))
    # A deleted tracked file can still exist in every other candidate's checkout.
    edited = set()
    for tree in candidates:
        observed = chain(status_paths(tree, tree), committed_paths(tree, tree, before_head, git_head(tree)))
        if any(path.relative_to(tree) in relative for path in observed):
            edited.add(tree)
    if edited:
        return edited.pop() if len(edited) == 1 else None
    matches = {tree for tree in candidates if any((tree / name).exists() for name in relative)}
    return matches.pop() if len(matches) == 1 else None


def normalized_files(base, paths):
    normalized = {}
    for name in paths:
        # realpath resolves existing ancestors and preserves a missing final component.
        normalized[os.path.realpath(base / name)] = None
    return list(normalized)


def limit_files(metadata):
    files = metadata.get("files_changed", [])
    if len(files) > 200:
        metadata.update(files_changed=files[:200], files_changed_count=len(files),
                        files_changed_truncated=True, files_changed_complete=False)


class ChangeTracker:
    def __init__(self, workdir, managed):
        self.workdir = workdir
        self.managed = managed
        self.complete = True
        try:
            self.root = git_root(workdir)
            self.head = git_head(workdir) if self.root else None
            if managed:
                self.trees = worktrees(workdir)
            else:
                self.before, self.before_stats = self.snapshot()
        except (OSError, subprocess.CalledProcessError):
            self.complete = False

    def snapshot(self):
        if self.root is None:
            return directory_snapshot(self.workdir)
        return {p: fingerprint(p, 10 * 1024 ** 2, "large")
                for p in status_paths(self.root, self.workdir)}, {}

    def finish(self, metadata, events_path, failed=False, read_only=False):
        base = self.workdir
        files = metadata.pop("files_changed", [])
        changed = set()
        if self.complete:
            try:
                if self.managed:
                    tree = select_worktree(worktrees(base) - self.trees, files, events_path, self.head, failed)
                    if tree is None:
                        raise OSError("No attributable worktree")
                    base = tree
                    metadata["worktree_path"] = str(tree)
                    if not read_only:
                        changed.update(status_paths(tree, tree))
                else:
                    after, stats = self.snapshot()
                    changed.update(snapshot_delta(self.before, after, self.before_stats, stats))
                head = git_head(base) if self.root else None
                if self.head and not head:
                    self.complete = False
                root = base if self.managed else self.root
                if not read_only:
                    changed.update(committed_paths(root, base, self.head, head))
            except (OSError, subprocess.CalledProcessError):
                self.complete = False
        normalized = normalized_files(base, chain(files, sorted(changed)))
        if normalized:
            metadata["files_changed"] = normalized
        if not self.complete:
            metadata["files_changed_complete"] = False


def emit(status, **fields):
    print(json.dumps({"status": status, **fields}, ensure_ascii=False))
    return 0 if status == "completed" else 1


def event_lines(path, finished):
    """Follow stdout through an independent reader without moving the writer's cursor."""
    offset = 0
    pending = b""
    pread = getattr(os, "pread", None)
    with path.open("rb") as reader:
        while True:
            # Check before reading so the final read includes the child's last write.
            done = finished()
            chunk = pread(reader.fileno(), 65536, offset) if pread else reader.read(65536)
            if chunk:
                offset += len(chunk)
                lines = (pending + chunk).split(b"\n")
                pending = lines.pop()
                yield from lines
            elif done:
                if pending:
                    yield pending
                return
            else:
                time.sleep(0.05)


def preview(text, limit):
    return " ".join(text.split())[:limit] if isinstance(text, str) else ""


# Keep quoted separators and escaped spaces inside the shell word they belong to.
SHELL_ATOM = r"""(?:[^\s;&|'"\\]|\\.|'[^']*'|"(?:[^"\\]|\\.)*")"""
COMMAND_PREFIX = re.compile(
    rf"(?:set[ \t]+-[a-zA-Z]+(?:[ \t]+pipefail)?|cd[ \t]+{SHELL_ATOM}+|export(?:[ \t]+{SHELL_ATOM}+)+)"
    r"[ \t]*(?:;|&&|\n)"
    rf"|[a-zA-Z_]\w*={SHELL_ATOM}*(?:[ \t]*(?:;|&&|\n)|[ \t]+|$)"
    r"|rtk\s+(?:proxy|test)(?:\s+|$)"
)


def command_preview(command):
    original = command
    command = command.strip()
    while command:
        prefix = COMMAND_PREFIX.match(command)
        if prefix:
            command = command[prefix.end():].lstrip()
            continue
        if re.match(r"(?:\S*/)?(?:bash|zsh|sh)\s+-lc\s+", command):
            try:
                parts = shlex.split(command)
            except ValueError:
                break
            command = " ".join(parts[2:]).strip()
            continue
        break
    return preview(command or original, 80)


def progress_for(kind, item, paths):
    if kind == "turn.started":
        return {"kind": "turn_started"}
    if kind not in ("item.started", "item.updated", "item.completed"):
        return None
    stage = "finished" if kind == "item.completed" else kind.split(".")[1]
    item_type = item.get("type")
    if item_type == "command_execution":
        command = item.get("command")
        progress = {"kind": "command_" + stage}
        if isinstance(command, str):
            progress["command"] = command[:200]
            progress["command_preview"] = command_preview(command)
        if isinstance(item.get("id"), str):
            progress["command_id"] = item["id"]
        if stage == "finished":
            progress["exit_code"] = item.get("exit_code")
        return progress
    if paths is not None:
        return {"kind": "files_changed", "files": [p[:400] for p in paths[:10]],
                "file_count": len(paths)}
    if item_type in ("mcp_tool_call", "collab_tool_call"):
        progress = {"kind": item_type.removesuffix("_call") + "_" + stage}
        if isinstance(item.get("server"), str):
            progress["server"] = item["server"]
        tool = item.get("tool") or item.get("name")
        if isinstance(tool, str):
            progress["tool"] = tool
        return progress
    if kind == "item.completed" and item_type == "agent_message":
        return {"kind": "agent_message", "text": preview(item.get("text"), 140)}
    if item_type in ("reasoning", "todo_list", "plan"):
        text = item.get("summary") or item.get("text")
        if isinstance(text, list):
            text = " ".join(str(t.get("text", "")) if isinstance(t, dict) else t
                            for t in text if isinstance(t, (str, dict)))
        progress = {"kind": item_type}
        items = item.get("items") or item.get("plan")
        if isinstance(items, list):
            steps = [s for s in items if isinstance(s, dict)]
            remaining = [s for s in steps if not s.get("completed") and s.get("status") != "completed"]
            progress.update(total=len(steps), completed=len(steps) - len(remaining))
            if remaining:
                text = remaining[0].get("text") or remaining[0].get("step") or text
        if preview(text, 120):
            progress["text"] = preview(text, 120)
        return progress


def read_events(lines, stream, session_id, restricted_macos=False):
    summary = ""
    failure = ""
    completed = False
    usage = None
    files = {}
    warnings = set()
    for line in lines:
        try:
            event = json.loads(line)
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        item = event.get("item")
        if not isinstance(item, dict):
            item = {}
        progress = None
        paths = None
        if kind == "thread.started":
            for key in ("thread_id", "session_id"):
                value = event.get(key)
                if isinstance(value, str) and value.strip():
                    session_id = value
                    progress = {"kind": "session_started", "session_id": value}
                    break
        elif kind == "item.completed" and item.get("type") == "agent_message":
            message = item.get("text")
            if isinstance(message, str) and message.strip():
                summary = message
        elif (kind == "item.completed" and item.get("type") == "file_change"
              and item.get("status") == "completed"):
            changes = item.get("changes")
            if not isinstance(changes, list):
                continue
            paths = [c["path"] for c in changes if isinstance(c, dict) and isinstance(c.get("path"), str)
                     and c["path"] and "\0" not in c["path"]]
            for path in paths:
                files[path] = None
        elif restricted_macos and kind == "item.completed" and item.get("type") == "command_execution":
            command = item.get("command")
            if (item.get("exit_code") in (134, -6) and isinstance(command, str)
                    and ".app/contents/macos/" in command.replace("'", "").replace('"', "").lower()):
                warnings.add("macos_sandbox_gui_app_crash")
        elif kind == "turn.completed":
            completed = True
            if isinstance(event.get("usage"), dict):
                usage = event["usage"]
        elif kind in ("turn.failed", "error"):
            error = event.get("error")
            message = (error.get("message") if isinstance(error, dict) else error) or event.get("message")
            if isinstance(message, str) and message.strip():
                failure = message
        if stream:
            progress = progress or progress_for(kind, item, paths)
            if progress is not None:
                payload = {"progress": progress}
                if paths is not None:
                    payload["files_changed_count"] = len(files)
                print(json.dumps(payload, ensure_ascii=False), flush=True)
    metadata = {"files_changed": list(files)} if files else {}
    if usage is not None:
        metadata["usage"] = usage
    if warnings:
        metadata["warnings"] = sorted(warnings)
    if session_id:
        metadata["session_id"] = session_id
    return completed, summary, failure, metadata


WINDOWS_CANCEL_FILE = "AGY_CODEX_INTERNAL_CANCEL_FILE"


def windows_taskkill():
    import ctypes
    from ctypes import wintypes

    system_directory = ctypes.WinDLL("kernel32", use_last_error=True).GetSystemDirectoryW
    system_directory.argtypes = (wintypes.LPWSTR, wintypes.UINT)
    system_directory.restype = wintypes.UINT
    buffer = ctypes.create_unicode_buffer(260)
    length = system_directory(buffer, len(buffer))
    if not length:
        raise ctypes.WinError(ctypes.get_last_error())
    if length >= len(buffer):
        raise OSError("Windows system directory exceeds MAX_PATH.")
    # CreateProcess searches the project directory for an unqualified executable.
    return str(Path(buffer.value) / "taskkill.exe")


class WindowsProcessCleanupError(OSError):
    pass


def stop_windows_tree(child):
    if child.poll() is not None:
        return False
    failure = None
    try:
        killed = subprocess.run(
            [windows_taskkill(), "/PID", str(child.pid), "/T", "/F"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=2, check=False,
        )
        if killed.returncode:
            failure = f"taskkill exited with code {killed.returncode}"
    except (OSError, subprocess.TimeoutExpired) as exc:
        failure = str(exc)
    try:
        child.wait(timeout=0.5)
    except (OSError, subprocess.TimeoutExpired):
        try:
            child.kill()
            child.wait(timeout=0.5)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise WindowsProcessCleanupError(f"Could not terminate Windows process {child.pid}: {exc}") from exc
        failure = failure or "taskkill did not terminate the process"
    if failure:
        raise WindowsProcessCleanupError(f"Could not verify Windows process tree cleanup: {failure}.")
    return True


def stop_child(child):
    if os.name == "nt":
        return stop_windows_tree(child)
    try:
        deadline = time.monotonic() + 1.5
        group_signal = signal.SIGTERM
        while True:
            child.poll()  # Reap the leader even if a grandchild remains.
            try:
                os.killpg(child.pid, group_signal)
            except PermissionError:
                if sys.platform != "darwin":
                    raise
                # On macOS a group can contain only zombies between poll() and killpg().
                # Retry after reaping. A real permission error still fails at SIGKILL.
            else:
                group_signal = 0
            if time.monotonic() >= deadline:
                break
            time.sleep(0.05)
        os.killpg(child.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    child.wait()
    return True


def run_child(command, request, args, workdir, directory, stderr):
    path = directory / "events.jsonl"
    env = os.environ.copy()
    cancel_file = env.pop(WINDOWS_CANCEL_FILE, None)
    cancel_path = Path(cancel_file) if os.name == "nt" and cancel_file else None
    cancelled = False
    status = None
    cleanup_error = None

    def cancel(signum, frame):
        nonlocal cancelled
        cancelled = True

    def cancellation_requested():
        return cancelled or (cancel_path is not None and cancel_path.is_file())

    def finished():
        nonlocal status, cleanup_error
        if status or child.poll() is not None:
            return True
        if cancellation_requested():
            status = "cancelled"
        elif args.timeout and time.monotonic() - started >= args.timeout:
            status = "timeout"
        if status:
            try:
                stop_child(child)
            except WindowsProcessCleanupError as exc:
                if child.poll() is None:
                    raise
                cleanup_error = str(exc)
            return True
        return False

    signals = [signal.SIGTERM, signal.SIGINT]
    if hasattr(signal, "SIGBREAK"):
        signals.append(signal.SIGBREAK)
    with path.open("wb") as output, tempfile.TemporaryFile() as stdin:
        stdin.write(request.encode("utf-8"))
        stdin.seek(0)
        previous = {sig: signal.signal(sig, cancel) for sig in signals}
        try:
            if cancellation_requested():
                return "cancelled", None, (False, "", None, {}), None
            child = subprocess.Popen(
                command, cwd=workdir, stdin=stdin, stdout=output, stderr=stderr,
                env={**env, "AGY_CODEX_SANDBOX": SANDBOX[args.mode],
                     "CODEX_EXECUTOR_SANDBOX": SANDBOX[args.mode]},
                start_new_session=os.name == "posix",
                creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            )
            started = time.monotonic()
            try:
                result = read_events(event_lines(path, finished), args.stream, args.session_id,
                                     restricted_macos=is_restricted_macos_sandbox(SANDBOX[args.mode]))
            finally:
                if not status and child.poll() is None:
                    stop_child(child)
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)
    return status, child.returncode, result, cleanup_error


def timeout_seconds(value):
    try:
        timeout = int(value)
        if timeout >= 0:
            return timeout
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("--timeout 必须是非负整数。")


def main():
    parser = argparse.ArgumentParser(description="将标准输入中的任务交给本机 Codex。")
    parser.add_argument("--mode", choices=SANDBOX, default="read")
    parser.add_argument("--workdir", type=Path, default=None)
    parser.add_argument("--model")
    parser.add_argument("--effort", choices=EFFORTS)
    parser.add_argument("--profile")
    parser.add_argument("--resolved-timeout-source", help=argparse.SUPPRESS)
    parser.add_argument("--timeout", type=timeout_seconds,
                        help="任务时限，单位秒，0 表示不限时。")
    parser.add_argument("--stream", action="store_true", help="执行期间逐行输出进展 JSON。")
    parser.add_argument("--session-id", help="续接已有 Codex 会话。")
    parser.add_argument("--ephemeral", action="store_true", help="本次会话不持久化。")
    parser.add_argument("--image", action="append", type=Path, default=[],
                        help="附加图片文件，可重复指定。相对路径基于工作目录。")
    parser.add_argument("--worktree", action="store_true", help="使用独立的 Git 工作树。")
    parser.add_argument("--add-dir", action="append", default=[],
                        help="添加工作目录以外的目录，可重复指定。")
    parser.add_argument("--review", action="store_true",
                        help="调用 codex exec review 审查改动，只读。")
    review_scope = parser.add_mutually_exclusive_group()
    review_scope.add_argument("--review-base", help="审查相对该分支的改动，例如 main。")
    review_scope.add_argument("--review-commit", help="审查该提交引入的改动。")
    review_scope.add_argument("--review-custom", action="store_true",
                              help="使用标准输入中的任务作为自定义审查提示。")
    args = parser.parse_args()
    workdir = args.workdir.resolve() if args.workdir is not None else Path.cwd()
    timeout_source = args.resolved_timeout_source
    if timeout_source is None:
        try:
            settings = resolve_settings(workdir, model=args.model, effort=args.effort,
                                        profile=args.profile, timeout=args.timeout)
        except ValueError as exc:
            parser.error(str(exc))
        args.model, args.effort, args.profile = (settings[key] for key in ("model", "effort", "profile"))
        args.timeout, timeout_source = settings["timeout_seconds"], settings["timeout_source"]
    if args.session_id and args.session_id.lstrip().startswith("-"):
        parser.error("--session-id cannot start with '-'.")
    if args.timeout is None:
        parser.error(invalid_timeout_message(timeout_source))
    if args.worktree and args.ephemeral:
        parser.error("--worktree cannot be combined with --ephemeral.")
    if not args.review and (args.review_base is not None or args.review_commit is not None or args.review_custom):
        parser.error("--review-base / --review-commit / --review-custom require --review.")
    if args.review and args.session_id:
        parser.error("--review cannot be combined with --session-id.")
    if args.review and args.worktree:
        parser.error("--review cannot be combined with --worktree.")
    if args.review and args.image:
        parser.error("--review cannot be combined with --image.")
    if args.review and args.mode != "read":
        parser.error("--review is read-only; use the default --mode read.")
    for name in ("model", "profile", "session_id", "review_base", "review_commit"):
        value = getattr(args, name)
        if value is not None and not value.strip():
            parser.error(f"--{name.replace('_', '-')} 不能为空。")
    if args.effort is not None and args.effort not in EFFORTS:
        parser.error("推理档位无效。")
    mode = "review" if args.review else args.mode
    sandbox = "read-only" if args.review else SANDBOX[args.mode]
    selection = {"mode": mode}
    if args.mode == "apply" and SANDBOX[args.mode] == "danger-full-access":
        selection["sandbox"] = SANDBOX[args.mode]
    for name in ("model", "effort", "profile", "session_id"):
        value = getattr(args, name)
        if value is not None:
            selection[name] = value

    if args.resolved_timeout_source is None:
        for key in ("model", "effort", "profile"):
            if key in selection:
                selection[key + "_source"] = settings[key + "_source"]
        if timeout_source != "default":
            selection.update(timeout_seconds=args.timeout, timeout_source=timeout_source)
    if not workdir.is_dir():
        return emit("failed", **selection, error="项目目录不存在。")
    images = [(workdir / path).resolve() for path in args.image]
    for path in images:
        if not path.is_file():
            return emit("failed", **selection, error=f"--image 需要存在的文件：{path}")
    add_dirs = []
    for directory in args.add_dir:
        path = (workdir / directory).resolve()
        if not directory.strip() or not path.is_dir():
            return emit("failed", **selection, error=f"--add-dir 需要存在的目录：{path}")
        add_dirs.append(path)
    codex = env_value("BIN") or shutil.which("codex")
    if not codex:
        return emit("failed", **selection, error="当前 PATH 找不到 Codex CLI。")
    # Windows reports a bare WinError here, which drops the path the operator needs.
    if not os.path.exists(codex) and shutil.which(codex) is None:
        return emit("failed", **selection, error=f"Codex CLI 不可执行：{codex}")
    if os.path.dirname(codex):
        codex = os.path.abspath(codex)
    elif args.review and os.name == "nt":
        codex = shutil.which(codex) or codex
    task = sys.stdin.read()
    if args.review:
        selection.update(review_selection(task, review_base=args.review_base, review_commit=args.review_commit,
                                          review_custom=args.review_custom))
    if (not args.review or args.review_custom) and not task.strip():
        return emit("failed", **selection, error="标准输入中没有任务。")
    if args.review:
        review_ref = args.review_base or args.review_commit
        if review_ref is not None and review_ref.startswith("-"):
            return emit("failed", **selection, error="审查引用不能以连字符开头。")
        if not review_ref_supported(codex, review_ref):
            return emit("failed", **selection,
                        error="此审查引用不能通过 Windows 批处理入口传递。请将 AGY_CODEX_BIN 指向 Codex .exe。")
        if not supports_review(codex, workdir=workdir, ephemeral=args.ephemeral):
            print("Codex CLI 的帮助文本中没有识别到全部 exec review 选项；继续执行，由 Codex 报告具体错误。",
                  file=sys.stderr, flush=True)
            selection["review_support"] = "unverified"

    command = [codex, "-a", "never", "-s", sandbox, "-C", str(workdir)]
    if args.profile is not None:
        command.extend(["-p", args.profile])
    for path in add_dirs:
        command.extend(["--add-dir", str(path)])
    command.append("exec")
    request = task
    if args.review:
        command.append("review")
        if args.review_custom:
            request = task.strip()
        else:
            if args.review_commit is not None:
                command.append(f"--commit={args.review_commit}")
            elif args.review_base is not None:
                command.append(f"--base={args.review_base}")
            else:
                command.append("--uncommitted")
            request = ""
    elif args.session_id:
        command.append("resume")
    else:
        preamble = ("完成下列实施或审查任务，仅使用任务范围内的项目材料。"
                    "用任务所用语言简要报告实际操作、验证和未解决的问题。长任务切换主要阶段时，顺手输出一行简短进展说明。")
        if is_restricted_macos_sandbox(sandbox):
            preamble += "\n" + MACOS_SANDBOX_NOTE
        request = preamble + "\n\n" + task.strip()

    with tempfile.TemporaryDirectory() as temp, tempfile.TemporaryFile() as stderr:
        directory = Path(temp)
        last_message = directory / "last-message.txt"
        if not args.review:
            command.append("--skip-git-repo-check")
        command.extend(["--json", "-o", str(last_message)])
        if args.ephemeral:
            command.append("--ephemeral")
        if args.worktree:
            command.append("--worktree")
        if args.model is not None:
            command.extend(["--model", args.model])
        if args.effort is not None:
            command.extend(["-c", f"model_reasoning_effort={json.dumps(args.effort)}"])
        for path in images:
            command.extend(["-i", str(path)])
        if args.session_id:
            command.append(args.session_id)
        if request.strip():
            command.append("-")
        label = sandbox + "，review" if args.review else sandbox
        print(f"正在调用 Codex（{label}）", file=sys.stderr, flush=True)
        tracker = ChangeTracker(workdir, args.worktree) if args.mode == "apply" or args.worktree else None
        try:
            status, code, parsed, cleanup_error = run_child(command, request, args, workdir, directory, stderr)
        except WindowsProcessCleanupError as exc:
            return emit("failed", **selection, cleanup_failed=True, error=str(exc))
        except OSError as exc:
            return emit("failed", **selection, error=str(exc))
        completed, summary, failure, metadata = parsed
        if tracker:
            tracker.finish(metadata, directory / "events.jsonl",
                           failed=not status and (code != 0 or not completed), read_only=args.mode == "read")
        elif "files_changed" in metadata:
            metadata["files_changed"] = normalized_files(workdir, metadata["files_changed"])
        # MCP must audit the complete set before truncating its public response.
        if args.resolved_timeout_source is None:
            limit_files(metadata)
        selection.update(metadata)
        if cleanup_error:
            return emit("failed", **selection, cleanup_failed=True, error=cleanup_error)
        if status == "timeout":
            error = f"Codex 达到 {args.timeout} 秒执行时限（{timeout_source}），任务已停止。"
            if args.mode == "apply":
                error += "请先检查已写入的改动。"
            if selection.get("session_id") and not args.ephemeral and not args.review:
                error += "可使用 session_id 续接任务，并设置更长的 timeout。"
            else:
                error += "可设置更长的 timeout 后重新发起任务。"
            selection.update(timeout_seconds=args.timeout, timeout_source=timeout_source)
            return emit(status, **selection, error=error)
        if status:
            return emit(status, **selection, error="Codex 已停止，请先检查项目中可能存在的部分修改。")
        if code == 0 and completed:
            if not summary and last_message.is_file():
                summary = last_message.read_text(encoding="utf-8", errors="replace").strip()
            if not summary:
                return emit("completed", **selection, warning="empty_summary",
                            summary="Codex completed without returning a text summary.")
            return emit("completed", **selection, summary=summary)
        if not failure:
            size = stderr.seek(0, os.SEEK_END)
            stderr.seek(max(0, size - 2000))
            failure = stderr.read(2000).decode("utf-8", "replace").strip()
        if failure and "Not inside a trusted directory" in failure:
            failure = ("mode=review 需要 git 仓库：当前工作目录不是仓库，或 Codex 未信任该目录。"
                       "请改用 read 模式，或先在仓库内运行一次 Codex 以建立信任。")
        return emit("failed", **selection, exit_code=code, error=failure or "Codex 未返回完整结果。")


if __name__ == "__main__":
    # The MCP server exchanges UTF-8 tasks and JSONL regardless of the host locale.
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    sys.exit(main())
