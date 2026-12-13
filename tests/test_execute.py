import importlib.util
import itertools
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

if __package__:
    from .git_fixture import make_repo
else:
    from git_fixture import make_repo

LAUNCHER = Path(__file__).resolve().parents[1] / "scripts" / "execute.py"
spec = importlib.util.spec_from_file_location("execute", LAUNCHER)
execute = importlib.util.module_from_spec(spec)
with mock.patch.object(sys, "path", [str(LAUNCHER.parent), *sys.path]):
    spec.loader.exec_module(execute)
FAKE_CODEX = r'''
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

spec = json.loads(Path("spec.json").read_text(encoding="utf-8"))
if sys.argv[1:] == ["exec", "review", "--help"]:
    print(spec.get("review_help", "--uncommitted --base --commit --json --output-last-message --ephemeral"))
    sys.exit(0)
Path("invocation.json").write_text(json.dumps({
    "args": sys.argv[1:], "stdin": sys.stdin.buffer.read().decode("utf-8"),
    "cwd": os.getcwd(), "sandbox": os.environ.get("AGY_CODEX_SANDBOX"),
    "legacy_sandbox": os.environ.get("CODEX_EXECUTOR_SANDBOX"),
}), encoding="utf-8")
if "last" in spec:
    Path(sys.argv[sys.argv.index("-o") + 1]).write_text(spec["last"], encoding="utf-8")
for args in spec.get("git", []):
    subprocess.run(["git", *args], check=True)
for name, contents in spec.get("write", {}).items():
    Path(name).write_text(contents, encoding="utf-8")
for name in spec.get("delete", []):
    Path(name).unlink()
for event in spec.get("events", []):
    print(json.dumps(event), flush=True)
if spec.get("stderr"):
    sys.stderr.write(spec["stderr"])
if spec.get("block"):
    def handle_term(signum, frame):
        Path("terminated").touch()
        sys.exit(0)
    signal.signal(signal.SIGTERM, handle_term)
    if spec.get("descendant"):
        subprocess.Popen([sys.executable, "-c", """
import fcntl, os, signal, time
from pathlib import Path
signal.signal(signal.SIGTERM, signal.SIG_IGN)
with open('lock', 'wb') as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    Path('ready').touch()
    time.sleep(12)
"""])
    else:
        Path("ready").touch()
    time.sleep(12)
sys.exit(spec.get("exit", 0))
'''


def item(stage, kind, **values):
    return {"type": "item." + stage, "item": {"type": kind, **values}}


COMPLETED = {"type": "turn.completed"}


class ExecuteTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.workdir = self.root / "项目 workdir"
        self.workdir.mkdir()
        binary = self.root / "fake-codex"
        script = self.root / "fake_codex.py" if os.name == "nt" else binary
        script.write_text("#!" + sys.executable + "\n" + FAKE_CODEX, encoding="utf-8")
        if os.name == "nt":
            binary = binary.with_suffix(".cmd")
            binary.write_text(f'@"{sys.executable}" "{script}" %*\n', encoding="utf-8")
        else:
            binary.chmod(0o755)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("AGY_CODEX_", "CODEX_EXECUTOR_"))}
        self.env.update(AGY_CODEX_BIN=str(binary), PYTHONUTF8="1", XDG_CONFIG_HOME=str(self.root))
        self.env["GIT_CEILING_DIRECTORIES"] = str(self.root.parent)
        self.command = [sys.executable, str(LAUNCHER), "--workdir", str(self.workdir)]

    def spec(self, **fields):
        (self.workdir / "spec.json").write_text(json.dumps(fields), encoding="utf-8")

    def invoke(self, *flags, task="检查实现", expected=0, platform=None):
        command = self.command + list(flags)
        if platform:
            bootstrap = ("import os, runpy, subprocess, sys, tempfile; sys.platform = sys.argv.pop(1); "
                         "sys.argv.pop(0); sys.path.insert(0, os.path.dirname(sys.argv[0])); "
                         "runpy.run_path(sys.argv[0], run_name='__main__')")
            command = [sys.executable, "-c", bootstrap, platform, *command[1:]]
        result = subprocess.run(command, cwd=self.root, input=task,
                                encoding="utf-8", env=self.env, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, expected, (result.stdout, result.stderr))
        return [json.loads(line) for line in result.stdout.splitlines()], result.stderr

    def invocation(self):
        return json.loads((self.workdir / "invocation.json").read_text(encoding="utf-8"))

    def test_new_session_defaults(self):
        self.env["AGY_CODEX_TIMEOUT"] = "  "
        self.env["PYTHONIOENCODING"] = "ascii"
        self.spec(events=[{"type": "thread.started", "session_id": "new"}, COMPLETED], last="摘要")
        events, _ = self.invoke()
        self.assertEqual(events, [{"status": "completed", "mode": "read", "session_id": "new",
                                   "summary": "摘要"}])
        seen = self.invocation()
        self.assertEqual(seen["args"][:9], ["-a", "never", "-s", "read-only", "-C",
                                            str(self.workdir), "exec", "--skip-git-repo-check", "--json"])
        self.assertEqual(seen["args"][9:], ["-o", seen["args"][10], "-"])
        self.assertFalse(Path(seen["args"][10]).exists())
        self.assertEqual(seen["cwd"], str(self.workdir))
        self.assertTrue(seen["stdin"].endswith("\n\n检查实现"))

    def test_operator_apply_sandbox_and_child_environment(self):
        self.spec(events=[COMPLETED])
        self.env["AGY_CODEX_SANDBOX"] = "stale-parent-value"
        self.env["CODEX_EXECUTOR_SANDBOX"] = "stale-legacy-value"
        for raw, mode, effective, warn in [
            (None, "apply", "workspace-write", False),
            ("  ", "apply", "workspace-write", False),
            ("workspace-write", "apply", "workspace-write", False),
            ("danger-full-access", "apply", "danger-full-access", False),
            ("danger-full-access", "read", "read-only", False),
            ("invalid", "apply", "workspace-write", True),
            (" danger-full-access ", "apply", "danger-full-access", False),
        ]:
            with self.subTest(raw=raw, mode=mode):
                if raw is not None:
                    self.env["AGY_CODEX_APPLY_SANDBOX"] = raw
                events, stderr = self.invoke("--mode", mode)
                seen = self.invocation()
                self.assertEqual(seen["args"][2:4], ["-s", effective])
                self.assertEqual(seen["sandbox"], effective)
                self.assertEqual(seen["legacy_sandbox"], effective)
                self.assertEqual("AGY_CODEX_APPLY_SANDBOX" in stderr, warn)
                if effective == "danger-full-access":
                    self.assertEqual(events[-1]["sandbox"], effective)
                else:
                    self.assertNotIn("sandbox", events[-1])

    def test_launcher_environment_fallback_and_precedence(self):
        self.spec(events=[COMPLETED])
        binary = self.env.pop("AGY_CODEX_BIN")
        legacy = {"BIN": binary, "MODEL": "old-model", "EFFORT": "low",
                  "PROFILE": "old-profile", "APPLY_SANDBOX": "danger-full-access"}
        primary = {"BIN": binary, "MODEL": "new-model", "EFFORT": "high",
                   "PROFILE": "new-profile", "APPLY_SANDBOX": "workspace-write"}
        self.env.update({"CODEX_EXECUTOR_" + key: value for key, value in legacy.items()})
        for settings, expected in (({}, legacy), (dict.fromkeys(primary, "  "), legacy), (primary, primary)):
            with self.subTest(settings=settings):
                self.env.update({"AGY_CODEX_" + key: value for key, value in settings.items()})
                if settings == primary:
                    self.env["CODEX_EXECUTOR_BIN"] = str(self.root / "unused-binary")
                self.invoke("--mode", "apply")
                argv = self.invocation()["args"]
                for option, value in (("--model", expected["MODEL"]), ("-p", expected["PROFILE"]),
                                      ("-s", expected["APPLY_SANDBOX"]),
                                      ("-c", 'model_reasoning_effort="' + expected["EFFORT"] + '"')):
                    self.assertEqual(argv[argv.index(option) + 1], value)

    def test_timeout_environment_fallback_and_precedence(self):
        self.env["CODEX_EXECUTOR_TIMEOUT"] = "invalid"
        for primary in (None, "  "):
            with self.subTest(primary=primary):
                if primary is not None:
                    self.env["AGY_CODEX_TIMEOUT"] = primary
                self.assertIn("CODEX_EXECUTOR_TIMEOUT", self.invoke(expected=2)[1])
        self.spec(events=[COMPLETED])
        self.env["AGY_CODEX_TIMEOUT"] = "0"
        self.assertEqual(self.invoke()[0][-1]["status"], "completed")

    def test_macos_prompt_and_crash_warning(self):
        for platform, mode, sandbox, resume, code, restricted in [
            ("darwin", "apply", "workspace-write", False, 134, True),
            ("darwin", "read", "danger-full-access", False, -6, True),
            ("darwin", "read", "workspace-write", True, 134, True),
            ("darwin", "apply", "workspace-write", False, 0, True),
            ("darwin", "apply", "danger-full-access", False, 134, False),
            ("linux", "apply", "workspace-write", False, -6, False),
        ]:
            with self.subTest(platform=platform, mode=mode, sandbox=sandbox, resume=resume, code=code):
                self.env["AGY_CODEX_APPLY_SANDBOX"] = sandbox
                binary = "/Applications/'Browser.APP'/Contents/MacOS/Browser"
                crash = item("completed", "command_execution", command=binary, exit_code=code)
                self.spec(events=[item("started", "command_execution", command=binary, exit_code=134),
                                  item("completed", "command_execution", command="unrelated", exit_code=-6),
                                  crash, crash, COMPLETED])
                flags = ["--session-id", "previous"] if resume else []
                task = "  check rendering  "
                events, _ = self.invoke("--mode", mode, *flags, task=task, platform=platform)
                prompt = self.invocation()["stdin"]
                self.assertEqual(execute.MACOS_SANDBOX_NOTE in prompt, restricted and not resume)
                if resume:
                    self.assertEqual(prompt, task)
                else:
                    self.assertTrue(prompt.endswith("\n\n" + task.strip()))
                if restricted and code in (134, -6):
                    self.assertEqual(events[-1]["warnings"], ["macos_sandbox_gui_app_crash"])
                else:
                    self.assertNotIn("warnings", events[-1])

    @unittest.skipUnless(os.name == "posix", "POSIX deleted working directory")
    def test_explicit_workdir_from_deleted_parent_cwd(self):
        stale = self.root / "removed"
        stale.mkdir()
        self.spec(events=[COMPLETED])
        bootstrap = "import os,sys; os.rmdir(sys.argv[1]); os.execv(sys.executable, sys.argv[2:])"
        result = subprocess.run([sys.executable, "-c", bootstrap, str(stale), *self.command],
                                cwd=stale, input="task", capture_output=True, text=True, env=self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["status"], "completed")

    def test_shell_changes_in_git_subdirectory(self):
        names = ("untouched", "dirty", "restore", "delete", "rename")
        make_repo(self.workdir, {"sub/" + name: name for name in names})
        sub = self.workdir / "sub"
        self.workdir = sub
        self.command[-1] = str(sub)
        for name in ("untouched", "dirty", "restore"):
            (sub / name).write_text("existing edits")
        (sub.parent / "other").touch()
        self.spec(events=[COMPLETED], git=[["mv", "rename", "renamed"]],
                  write={"dirty": "new edits", "restore": "restore", "untracked": "new",
                         "../other": "also changed"}, delete=["delete"])
        result = self.invoke("--mode", "apply")[0][-1]
        self.assertCountEqual(result["files_changed"], [str(sub / name) for name in
                              ("dirty", "restore", "delete", "rename", "renamed", "untracked", "invocation.json")])
        self.assertNotIn("files_changed_complete", result)

    def test_committed_changes_scoped_to_subdir(self):
        make_repo(self.workdir, {"sub/tracked": "old"}, {"sub/tracked": "new", "other": "outside"})
        self.workdir /= "sub"
        self.command[-1] = str(self.workdir)
        self.spec(events=[COMPLETED], git=[["merge", "--ff-only", "next"]])
        result = self.invoke("--mode", "apply")[0][-1]
        self.assertCountEqual(result["files_changed"], [str(self.workdir / name) for name in
                                                       ("invocation.json", "tracked")])

    def test_directory_snapshot_and_canonical_event_order(self):
        for name in ("existing", "delete", "untouched"):
            (self.workdir / name).write_text("old")
        (self.workdir / "node_modules").mkdir()
        events = [item("completed", "file_change", status="completed", changes=[
            {"path": "new"}, {"path": str(self.workdir / "new")}]), COMPLETED]
        self.spec(events=events, write={"new": "created", "existing": "NEW", "node_modules/skip": "x"},
                  delete=["delete"])
        result = self.invoke("--mode", "apply")[0][-1]
        self.assertEqual(result["files_changed"], [str(self.workdir / name) for name in
                         ("new", "delete", "existing", "invocation.json")])
        self.assertNotIn("files_changed_complete", result)

    def test_directory_budget_falls_back_to_events_if_either_scan_truncates(self):
        with mock.patch.object(execute, "MAX_SNAPSHOT_FILES", 1), mock.patch.object(execute, "git_root", return_value=None):
            (self.workdir / "first").touch()
            tracker = execute.ChangeTracker(self.workdir, False)
            (self.workdir / "second").touch()
            for sample in (tracker, execute.ChangeTracker(self.workdir, False)):
                metadata = {"files_changed": ["first"]}
                sample.finish(metadata, None)
                self.assertEqual(metadata, {"files_changed": [str(self.workdir / "first")],
                                            "files_changed_complete": False})

    def test_managed_worktree_collects_uncommitted_and_committed_shell_writes(self):
        tree = self.root / "managed tree"
        make_repo(self.workdir, {"base": "one"}, {"base": "two"})
        self.spec(events=[COMPLETED], git=[["worktree", "add", "--detach", str(tree), "HEAD"],
                  ["-C", str(tree), "merge", "--ff-only", "next"]], write={str(tree / "new"): "shell"})
        result = self.invoke("--mode", "apply", "--worktree")[0][-1]
        self.assertEqual(result["worktree_path"], str(tree))
        self.assertCountEqual(result["files_changed"], [str(tree / "base"), str(tree / "new")])
        self.assertNotIn("files_changed_complete", result)

    @unittest.skipUnless(os.name == "posix", "POSIX timeout")
    def test_timeout_keeps_managed_tree_and_partial_writes(self):
        tree = self.root / "partial"
        make_repo(self.workdir)
        self.spec(block=True, git=[["worktree", "add", "--detach", str(tree), "HEAD"]],
                  write={str(tree / "partial.txt"): "started"})
        result = self.invoke("--mode", "apply", "--worktree", "--timeout", "1", expected=1)[0][-1]
        self.assertEqual(result["status"], "timeout")
        self.assertEqual(result["worktree_path"], str(tree))
        self.assertEqual(result["files_changed"], [str(tree / "partial.txt")])
        self.assertEqual((result["timeout_seconds"], result["timeout_source"]), (1, "timeout"))
        self.assertIn("已写入", result["error"])

    def test_multiple_new_worktrees_require_unique_evidence(self):
        make_repo(self.workdir, {"tracked": "present"})
        a, ab = self.root / "tree-a", self.root / "tree-ab"
        trees = [["worktree", "add", "--detach", str(p), "HEAD"] for p in (a, ab)]
        self.spec(git=trees, events=[COMPLETED])
        ambiguous = self.invoke("--mode", "apply", "--worktree")[0][-1]
        self.assertNotIn("worktree_path", ambiguous)
        self.assertIs(ambiguous["files_changed_complete"], False)
        events = self.root / "events"
        events.write_text(json.dumps(item("started", "command_execution", command=f"cd '{ab}'")))
        self.assertEqual(execute.select_worktree({a, ab}, [], events), ab)
        events.write_text("")
        (a / "unique").touch()
        self.assertEqual(execute.select_worktree({a, ab}, ["unique"], events), a)
        (ab / "tracked").unlink()
        self.assertEqual(execute.select_worktree({a, ab}, ["tracked"], events), ab)

    def test_worktree_attribution_without_apply_snapshot(self):
        make_repo(self.workdir)
        tree = self.root / "read-tree"
        self.spec(git=[["worktree", "add", "--detach", str(tree)]],
                  events=[item("started", "command_execution", command=f"cd '{tree}'"), COMPLETED])
        result = self.invoke("--worktree")[0][-1]
        self.assertEqual(result["worktree_path"], str(tree))
        self.assertNotIn("files_changed", result)

    def test_single_clean_worktree_without_path_in_events(self):
        make_repo(self.workdir)
        for mode in ("read", "apply"):
            with self.subTest(mode=mode):
                tree = self.root / f"clean-{mode}"
                self.spec(git=[["worktree", "add", "--detach", str(tree)]], events=[COMPLETED])
                result = self.invoke("--mode", mode, "--worktree")[0][-1]
                self.assertEqual(result["worktree_path"], str(tree))
                self.assertNotIn("files_changed", result)

    def test_failed_job_does_not_claim_unrelated_worktree(self):
        make_repo(self.workdir)
        foreign = self.root / "foreign"
        self.spec(git=[["worktree", "add", "--detach", str(foreign)]], events=[], exit=1)
        result = self.invoke("--mode", "apply", "--worktree", expected=1)[0][-1]
        self.assertNotIn("worktree_path", result)
        self.assertIs(result["files_changed_complete"], False)

    def test_resume_with_options(self):
        for name in ("one.png", "two.png"):
            (self.workdir / name).touch()
        (self.workdir / "extra").mkdir()
        self.spec(events=[COMPLETED])
        task = "  第一行\n第二行  \n"
        events, _ = self.invoke("--mode", "apply", "--profile", "proj", "--model", "test-model",
                                "--effort", "high", "--image", "one.png", "--image",
                                str(self.workdir / "two.png"), "--add-dir", "extra", "--add-dir",
                                str(self.root), "--session-id", "previous", task=task)
        seen = self.invocation()
        args = seen["args"]
        self.assertEqual(args, [
            "-a", "never", "-s", "workspace-write", "-C", str(self.workdir), "-p", "proj",
            "--add-dir", str(self.workdir / "extra"), "--add-dir", str(self.root), "exec", "resume",
            "--skip-git-repo-check", "--json", "-o", args[17],
            "--model", "test-model", "-c", 'model_reasoning_effort="high"',
            "-i", str(self.workdir / "one.png"), "-i", str(self.workdir / "two.png"), "previous", "-",
        ])
        self.assertEqual(seen["stdin"], task)
        self.assertEqual(events[-1]["session_id"], "previous")
        self.assertEqual(events[-1]["warning"], "empty_summary")
        self.assertEqual(events[-1]["summary"], "Codex completed without returning a text summary.")

    def test_worktree_and_ephemeral_pass_through_individually(self):
        self.spec(events=[COMPLETED])
        for flag, other in (("--worktree", "--ephemeral"), ("--ephemeral", "--worktree")):
            with self.subTest(flag=flag):
                self.invoke(flag)
                args = self.invocation()["args"]
                self.assertIn(flag, args)
                self.assertNotIn(other, args)

    def test_worktree_with_ephemeral_is_rejected(self):
        self.spec(events=[COMPLETED])
        _, stderr = self.invoke("--worktree", "--ephemeral", expected=2)
        self.assertIn("--worktree cannot be combined with --ephemeral.", stderr)
        self.assertFalse((self.workdir / "invocation.json").exists())

    def test_review_defaults_to_uncommitted_and_accepts_no_task(self):
        self.spec(events=[COMPLETED], last="审查结果")
        events, _ = self.invoke("--review", task="")
        seen = self.invocation()
        args = seen["args"]
        self.assertEqual(args[args.index("exec") + 1], "review")
        self.assertIn("--uncommitted", args)
        self.assertNotIn("--skip-git-repo-check", args)
        self.assertEqual(args[args.index("-s") + 1], "read-only")
        self.assertEqual(seen["stdin"], "")
        self.assertEqual(events[-1], {
            "status": "completed", "mode": "review", "review_scope": "uncommitted", "summary": "审查结果",
        })

    def test_custom_review_passes_prompt(self):
        self.spec(events=[COMPLETED])
        events, _ = self.invoke("--review", "--review-custom", "--ephemeral", task="看看有没有问题")
        seen = self.invocation()
        args = seen["args"]
        self.assertEqual(args[args.index("exec") + 1], "review")
        self.assertNotIn("--uncommitted", args)
        self.assertNotIn("resume", args)
        self.assertIn("--ephemeral", args)
        self.assertEqual(args[-1], "-")
        self.assertEqual(seen["stdin"], "看看有没有问题")
        self.assertEqual(events[-1]["review_scope"], "custom")
        self.assertNotIn("review_note", events[-1])

    def test_git_review_uses_task_as_description(self):
        self.spec(events=[COMPLETED])
        for flags, native_flag, scope in (
            ((), "--uncommitted", "uncommitted"),
            (("--review-base", "release/next"), "--base=release/next", "base"),
            (("--review-commit", "abc123"), "--commit=abc123", "commit"),
        ):
            with self.subTest(scope=scope):
                events, _ = self.invoke("--review", *flags, task="作业描述")
                seen = self.invocation()
                self.assertIn(native_flag, seen["args"])
                self.assertNotIn("-", seen["args"])
                self.assertEqual(seen["stdin"], "")
                self.assertEqual(events[-1]["review_scope"], scope)
                self.assertIn("review_note", events[-1])

    def test_review_probe_failure_is_advisory(self):
        self.spec(events=[COMPLETED], review_help="Usage: codex exec [OPTIONS] [PROMPT]\n"
                                                  "--json --sandbox --output-last-message")
        events, _ = self.invoke("--review", task="")
        self.assertEqual(events[-1]["status"], "completed")
        self.assertEqual(events[-1]["review_support"], "unverified")
        self.assertTrue((self.workdir / "invocation.json").exists())

    def test_custom_review_requires_task(self):
        self.spec(events=[COMPLETED])
        events, _ = self.invoke("--review", "--review-custom", task="", expected=1)
        self.assertIn("标准输入中没有任务", events[-1]["error"])
        self.assertFalse((self.workdir / "invocation.json").exists())

    def test_review_ref_limits_windows_batch_launchers(self):
        for binary in ("codex.CMD", "codex.bat"):
            with self.subTest(binary=binary):
                self.assertTrue(execute.review_ref_supported(binary, "release/1.2", windows=True))
                self.assertTrue(execute.review_ref_supported(binary, "修复/登录", windows=True))
                self.assertTrue(execute.review_ref_supported(binary, "feature-中文", windows=True))
                self.assertFalse(execute.review_ref_supported(binary, "release%tag", windows=True))
                self.assertFalse(execute.review_ref_supported(binary, "a&b", windows=True))
                self.assertFalse(execute.review_ref_supported(binary, "a b", windows=True))
        self.assertTrue(execute.review_ref_supported("codex.exe", "release%tag", windows=True))
        self.assertTrue(execute.review_ref_supported("codex.cmd", "release%tag", windows=False))

    def test_review_ref_rejects_option_like_names(self):
        self.spec(events=[COMPLETED])
        events, _ = self.invoke("--review", "--review-base=-main", task="", expected=1)
        self.assertIn("审查引用不能以连字符开头", events[-1]["error"])
        self.assertFalse((self.workdir / "invocation.json").exists())

    def test_review_rejects_incompatible_flags(self):
        self.spec(events=[COMPLETED])
        for flags, message in (
            (("--review", "--mode", "apply"), "read-only"),
            (("--review", "--session-id", "previous"), "--session-id"),
            (("--review", "--worktree"), "--worktree"),
            (("--review", "--review-base", "main", "--review-commit", "abc"), "not allowed with argument"),
            (("--review", "--review-base", "main", "--review-custom"), "not allowed with argument"),
            (("--review-base", "main"), "require --review"),
            (("--review-custom",), "require --review"),
        ):
            with self.subTest(flags=flags):
                _, stderr = self.invoke(*flags, expected=2)
                self.assertIn(message, stderr)
        self.assertFalse((self.workdir / "invocation.json").exists())

    def test_progress_summary_and_file_limits(self):
        paths = ["中" * 415] + [f"file-{i}" for i in range(203)]
        command = "echo " + "a" * 210
        self.spec(events=[
            {"type": "thread.started", "thread_id": "actual"}, {"type": "turn.started"},
            item("started", "command_execution", command=command),
            item("completed", "command_execution", command=command, exit_code=3),
            item("started", "mcp_tool_call", server="one", tool="two"),
            item("completed", "mcp_tool_call", name="combined"),
            item("completed", "file_change", status="completed", changes=[{"path": paths[0]}]),
            item("completed", "file_change", status="completed", changes=[{"path": p} for p in paths]),
            item("completed", "file_change", status="completed", changes=3),
            item("completed", "agent_message", text="first"),
            item("completed", "agent_message", text="last"),
            item("completed", "agent_message", text=" \n"), COMPLETED,
        ], last="fallback")
        *events, result = self.invoke("--stream", "--session-id", "old")[0]
        progress = [event["progress"] for event in events]
        self.assertEqual(progress[:6], [
            {"kind": "session_started", "session_id": "actual"}, {"kind": "turn_started"},
            {"kind": "command_started", "command": command[:200], "command_preview": command[:80]},
            {"kind": "command_finished", "command": command[:200],
             "command_preview": command[:80], "exit_code": 3},
            {"kind": "mcp_tool_started", "server": "one", "tool": "two"},
            {"kind": "mcp_tool_finished", "tool": "combined"},
        ])
        self.assertEqual(progress[7], {"kind": "files_changed", "file_count": len(paths),
                                       "files": [p[:400] for p in paths[:10]]})
        self.assertEqual(result["files_changed"], [str(self.workdir / p) for p in paths[:200]])
        self.assertEqual(result["session_id"], "actual")
        self.assertEqual(result["summary"], "last")

        self.assertEqual(result["files_changed_count"], len(paths))
        self.assertTrue(result["files_changed_truncated"])
        self.assertFalse(result["files_changed_complete"])

    def test_command_preview_skips_setup_only(self):
        for command, expected in (
            ("export GOWORK=off; go test ./internal/agent/...", "go test ./internal/agent/..."),
            ("export GOWORK=off CC=/usr/bin/clang\ngo test ./...", "go test ./..."),
            ("set -euo pipefail\ncd '/repo dir'\nexport X=1\ngo test ./...; echo done",
             "go test ./...; echo done"),
            ("s=backend/platform/storage/sqlite; go test ./$s", "go test ./$s"),
            ("s='a;b' \t&& CI=1\nrtk test go test ./$s", "go test ./$s"),
            ("s=path ; go test ./$s", "go test ./$s"),
            ("s=path;", "s=path;"),
            ("export A=1\nB=2;", "export A=1 B=2;"),
            ("cd /repo && PYTHONDONTWRITEBYTECODE=1 rtk test python3 -m unittest", "python3 -m unittest"),
            ("set -e; FOO=bar CI=1 rtk proxy pytest -q", "pytest -q"),
            ("set -euo pipefail && cd '/repo a;b' && export FOO='a && b' BAR=2; go test", "go test"),
            ("""bash -lc 'cd "/repo dir"; GOWORK=off rtk test go test ./...'""", "go test ./..."),
            ("rtk proxy sh -lc 'set -e; CI=1 rtk test npm test'", "npm test"),
            ("export FOO=1", "export FOO=1"),
            ("export FOO=1;", "export FOO=1;"),
            ("FOO=bar", "FOO=bar"),
            ("echo 'cd /repo && ls'", "echo 'cd /repo && ls'"),
        ):
            with self.subTest(command=command):
                self.assertEqual(execute.command_preview(command), expected)

    def test_native_progress_previews_and_usage(self):
        for shell in ("/bin/bash", "/bin/zsh", "sh"):
            for wrapper in ("rtk proxy", "rtk test"):
                command = f"{shell} -lc '{wrapper} pytest -q'"
                self.assertEqual(execute.command_preview(command), "pytest -q")
        self.assertEqual(len(execute.command_preview("x" * 100)), 80)
        usage = {"input_tokens": 100, "output_tokens": 3}
        self.spec(events=[
            item("completed", "agent_message", text="阶段一\n  完成 " + "a" * 160),
            item("completed", "reasoning", summary=[{"text": "b" * 180}]),
            item("updated", "todo_list", items=[{"text": "done", "completed": True}, {"text": "test"}]),
            item("started", "plan", plan=[{"step": "check"}]),
            item("completed", "collab_tool_call", tool="wait"),
            dict(COMPLETED, usage=usage),
        ])
        *events, result = self.invoke("--stream")[0]
        message, reasoning, todo, plan, collab = [e["progress"] for e in events]
        self.assertEqual(message["text"], ("阶段一 完成 " + "a" * 160)[:140])
        self.assertEqual(reasoning["text"], "b" * 120)
        self.assertEqual((todo["text"], todo["total"], todo["completed"]), ("test", 2, 1))
        self.assertEqual(plan["text"], "check")
        self.assertEqual(collab, {"kind": "collab_tool_finished", "tool": "wait"})
        self.assertEqual(result["usage"], usage)
        self.assertIn("简短进展", self.invocation()["stdin"])
        self.invoke("--session-id", "prior")
        self.assertNotIn("简短进展", self.invocation()["stdin"])

    def test_legacy_sandbox_warning_and_session_option(self):
        self.env["CODEX_EXECUTOR_APPLY_SANDBOX"] = " invalid "
        self.spec(events=[COMPLETED])
        self.assertIn("CODEX_EXECUTOR_APPLY_SANDBOX", self.invoke("--mode", "apply")[1])
        self.assertIn("session-id", self.invoke("--session-id=--last", expected=2)[1])

    def test_invalid_paths_and_binary(self):
        for flag, bad in (("--image", "."), ("--image", "absent"), ("--add-dir", "missing"),
                          ("--add-dir", "spec.json"), ("--add-dir", "")):
            with self.subTest(flag=flag, bad=bad):
                self.spec()
                result = self.invoke(flag, bad, expected=1)[0][-1]
                self.assertIn(flag, result["error"])
                self.assertFalse((self.workdir / "invocation.json").exists())
        self.env["AGY_CODEX_BIN"] = str(self.root / "not-a-cli")
        self.assertIn("not-a-cli", self.invoke(expected=1)[0][-1]["error"])

    def test_invalid_config_and_cli_override(self):
        for value in ("-3", "nope"):
            with self.subTest(timeout=value):
                self.env["AGY_CODEX_TIMEOUT"] = value
                self.assertIn("AGY_CODEX_TIMEOUT must be a non-negative integer", self.invoke(expected=2)[1])
        self.spec(events=[COMPLETED])
        self.assertEqual(self.invoke("--timeout", "0")[0][-1]["status"], "completed")
        self.assertIn("不能为空", self.invoke("--timeout", "0", "--session-id", " ", expected=2)[1])

    def test_failure_prefers_event_then_stderr_tail(self):
        self.spec(stderr="prefix" + "z" * 210000, exit=7)
        result = self.invoke(expected=1)[0][-1]
        self.assertEqual((result["status"], result["exit_code"], result["error"]),
                         ("failed", 7, "z" * 2000))
        self.spec(events=[{"type": "turn.failed", "error": {"message": "detail"}}],
                  stderr="stderr", exit=2)
        self.assertEqual(self.invoke(expected=1)[0][-1]["error"], "detail")
        self.spec(events=[], last="partial")
        self.assertEqual(self.invoke(expected=1)[0][-1]["status"], "failed")

    def test_stdout_reader_without_pread(self):
        path = self.root / "events"
        with path.open("wb", buffering=0) as writer, mock.patch.object(os, "pread", None, create=True):
            writes = iter((b"one\ntw", b"o\nthree", b""))

            def poll():
                chunk = next(writes)
                writer.write(chunk)
                return not chunk

            self.assertEqual(list(execute.event_lines(path, poll)), [b"one", b"two", b"three"])

    @unittest.skipUnless(os.name == "posix", "POSIX process group")
    def test_timeout_delivers_term(self):
        self.env["AGY_CODEX_TIMEOUT"] = "1"
        self.spec(events=[{"type": "thread.started", "thread_id": "s"}], block=True)
        result = self.invoke(expected=1)[0][-1]
        self.assertEqual((result["status"], result["session_id"]), ("timeout", "s"))
        self.assertEqual((result["timeout_seconds"], result["timeout_source"]), (1, "AGY_CODEX_TIMEOUT"))
        self.assertIn("session_id", result["error"])
        self.assertTrue((self.workdir / "terminated").exists())

    @unittest.skipUnless(os.name == "posix", "POSIX process group")
    def test_macos_group_signal_retries_after_zombie_group(self):
        for signal_received in (False, True):
            with self.subTest(signal_received=signal_received):
                child = mock.Mock(pid=123)
                outcomes = [PermissionError(), ProcessLookupError()]
                signals = [signal.SIGTERM, signal.SIGTERM]
                if signal_received:
                    outcomes.insert(0, None)
                    signals = [signal.SIGTERM, 0, 0]
                # A real clock lets the deadline end the loop; a frozen one would hang
                # this test if the loop ever stopped raising.
                clock = itertools.count(1, 0.6)
                with mock.patch.object(sys, "platform", "darwin"), \
                        mock.patch.object(os, "killpg", side_effect=outcomes) as killpg, \
                        mock.patch.object(time, "sleep"), \
                        mock.patch.object(time, "monotonic", side_effect=lambda: next(clock)):
                    execute.stop_child(child)
                self.assertEqual(killpg.call_args_list, [mock.call(child.pid, sig) for sig in signals])
                child.wait.assert_called_once_with()

    @unittest.skipUnless(os.name == "posix", "POSIX process group")
    def test_cancel_kills_resistant_descendant(self):
        import fcntl

        self.spec(block=True, descendant=True)
        with tempfile.TemporaryFile() as stdin:
            stdin.write(b"task")
            stdin.seek(0)
            with subprocess.Popen(self.command + ["--mode", "apply"], cwd=self.root, env=self.env, stdin=stdin,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8") as proc:
                deadline = time.monotonic() + 4
                while not (self.workdir / "ready").exists() and time.monotonic() < deadline:
                    time.sleep(0.025)
                proc.send_signal(signal.SIGTERM)
                stdout, stderr = proc.communicate(timeout=5)
        self.assertTrue((self.workdir / "ready").exists(), stderr)
        result = json.loads(stdout)
        self.assertEqual(result["status"], "cancelled")
        self.assertIn(str(self.workdir / "terminated"), result["files_changed"])
        self.assertTrue((self.workdir / "terminated").exists())
        with (self.workdir / "lock").open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_non_posix_termination_uses_absolute_system_path_and_timeout(self):
        child = mock.Mock(pid=99)
        child.poll.return_value = None
        system_tool = r"C:\Windows\System32\taskkill.exe"
        with mock.patch.object(os, "name", "nt"), \
                mock.patch.object(execute, "windows_taskkill", return_value=system_tool), \
                mock.patch.object(execute.subprocess, "run", return_value=mock.Mock(returncode=0)) as run:
            execute.stop_child(child)
        self.assertEqual(run.call_args.args[0], [system_tool, "/PID", "99", "/T", "/F"])
        self.assertEqual(run.call_args.kwargs["timeout"], 2)
        self.assertEqual(child.mock_calls, [mock.call.poll(), mock.call.wait(timeout=0.5)])

    def test_non_posix_termination_reports_failed_tree_cleanup_after_killing_leader(self):
        for kwargs in ({"side_effect": FileNotFoundError("taskkill not found")},
                       {"side_effect": subprocess.TimeoutExpired("taskkill", 2)},
                       {"return_value": mock.Mock(returncode=1)}):
            with self.subTest(kwargs=kwargs):
                child = mock.Mock(pid=4321)
                child.poll.return_value = None
                child.wait.side_effect = [subprocess.TimeoutExpired("codex", 0.5), 1]
                with mock.patch.object(os, "name", "nt"), \
                        mock.patch.object(execute, "windows_taskkill", return_value=r"C:\Windows\System32\taskkill.exe"), \
                        mock.patch.object(execute.subprocess, "run", **kwargs):
                    with self.assertRaisesRegex(execute.WindowsProcessCleanupError, "process tree cleanup"):
                        execute.stop_child(child)
                self.assertEqual(child.mock_calls, [mock.call.poll(), mock.call.wait(timeout=0.5),
                                                    mock.call.kill(), mock.call.wait(timeout=0.5)])


if __name__ == "__main__":
    unittest.main()
