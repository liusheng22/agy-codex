"""Exercise the status line as a short-lived CLI with a real stdin pipe."""

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import unittest
from pathlib import Path
from unittest import mock


WATCH = Path(__file__).resolve().parents[1] / "scripts/watch.py"
with mock.patch.object(sys, "path", [str(WATCH.parents[1]), *sys.path]):
    from scripts import watch


def columns(text):
    return sum(2 if unicodedata.east_asian_width(c) in ("W", "F") else 1 for c in text)


class StatuslineTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.active = self.root / "active.json"
        self.config = self.root / "config.json"
        self.env = dict(os.environ, AGY_CODEX_STATE_DIR=str(self.root), AGY_CODEX_CONFIG=str(self.config))
        self.command = [sys.executable, str(WATCH), "--statusline"]

    def write_jobs(self, *jobs):
        rows = [{"job_id": note, "server_pid": os.getpid(), "workdir": str(path),
                 "started_at": f"2026-01-01T00:00:{index:02d}+00:00", "updated_at": time.time(),
                 "progress_seq": 3, "elapsed_seconds": 12, "idle_seconds": 1, "last_note": note}
                for index, (path, note) in enumerate(jobs)]
        self.active.write_text(json.dumps({"jobs": rows[::-1]}), encoding="utf-8")

    def invoke(self, payload=None):
        if payload is None:
            payload = {"cwd": str(self.root)}
        if isinstance(payload, dict):
            payload = json.dumps(payload).encode()
        result = subprocess.run(self.command, input=payload, env=self.env, capture_output=True, timeout=3)
        self.assertEqual((result.returncode, result.stderr), (0, b""))
        return result.stdout.decode()

    def test_idle_and_unreadable_state_are_silent(self):
        self.assertEqual(self.invoke(), "")
        self.write_jobs()
        self.assertEqual(self.invoke(), "")
        for content in (b"{", b"\xff", b'{"jobs":[null,{}]}', b'{"jobs":null}'):
            self.active.write_bytes(content)
            self.assertEqual(self.invoke(), "")
        self.env["AGY_CODEX_STATE_DIR"] = str(self.active / "not-a-directory")
        self.assertEqual(self.invoke(), "")
        self.env["AGY_CODEX_STATE_DIR"] = "off"
        self.assertEqual(self.invoke(), "")
        self.command.extend(["--interval", "-1"])
        self.assertEqual(self.invoke(), "")

    @unittest.skipUnless(os.name == "posix", "POSIX file permissions")
    def test_inaccessible_directory(self):
        self.write_jobs((self.root, "hidden"))
        self.root.chmod(0)
        try:
            if not os.access(self.root, os.X_OK):
                self.assertEqual(self.invoke(), "")
        finally:
            self.root.chmod(0o700)

    def test_one_job_and_printable_limit(self):
        self.write_jobs((self.root, "testing"))
        self.assertRegex(self.invoke(), r"^[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏] Codex · \d+s · testing\n\Z")
        self.write_jobs((self.root, "one\n\rtwo\x1b" + "字" * 180))
        result = self.invoke()
        self.assertIn(columns(result.rstrip("\n")), (139, 140))
        self.assertTrue(result.endswith("…\n"))
        self.assertEqual(len(result.splitlines()), 1)
        self.assertNotIn("\x1b", result)

    def test_stage_note_is_independent_of_chat_reporting(self):
        self.write_jobs((self.root, "checking tests"))
        for enabled in (False, True):
            self.config.write_text(json.dumps({"report_progress": enabled}))
            self.assertIn(" · checking tests", self.invoke())
            output = subprocess.check_output([sys.executable, str(WATCH), "--once", "--json"],
                                             env=self.env, timeout=3)
            row, = json.loads(output)["jobs"]
            self.assertEqual(row["last_note"], "checking tests")
            self.assertIn("checking tests", row["progress_summary"])

    def test_frame_and_selection_labels(self):
        for model, effort, suffix in (("fixture", "high", " (fixture/high)"), ("fixture", None, " (fixture)"),
                                      (None, "high", " (high)"), (None, None, "")):
            job = dict(model=model, effort=effort, progress_summary="8s")
            for now, frame in ((0, "⠋"), (1, "⠙"), (9, "⠏"), (10, "⠋")):
                with mock.patch.object(watch.time, "time", return_value=now):
                    self.assertEqual(watch.status_text([job], None, 100, unfiltered=True),
                                     f"{frame} Codex{suffix} · 8s")
                    self.assertEqual(watch.status_text([job, job], None, 100, unfiltered=True),
                                     f"{frame} Codex ×2{suffix} · 8s")

    def test_terminal_columns_and_show_steps_reload(self):
        self.assertEqual(watch.truncate_columns("中文a", 5), "中文a")
        self.assertEqual(watch.truncate_columns("中Ａbc", 5), "中Ａ…")
        self.assertEqual(watch.truncate_columns("中Ａbc", 4), "中…")
        self.write_jobs((self.root, "中文" * 70))
        for width, budget in ((1, 40), (80, 78), (242, 240), (0, 140), (True, 140), ("80", 140)):
            with self.subTest(width=width):
                line = self.invoke({"cwd": str(self.root), "terminal_width": width}).rstrip("\n")
                self.assertIn(columns(line), (budget - 1, budget))
                self.assertTrue(line.endswith("…"))
        self.assertNotIn("steps", self.invoke())
        self.config.write_text('{"show_steps":true}')
        self.assertIn(" · 3 steps · ", self.invoke())
        for content in ('{"show_steps":false}', '{"show_steps":1}', '{'):
            self.config.write_text(content)
            self.assertNotIn("steps", self.invoke())

    def test_foreign_jobs_hidden_unless_all_requested(self):
        cwd = self.root / "local"
        (cwd / ".git").mkdir(parents=True)
        payload = {"cwd": str(cwd)}
        other = self.root / "other-repo"
        self.write_jobs((other, "building"))
        self.assertEqual(self.invoke(payload), "")
        self.assertEqual(self.invoke(b""), "")
        self.write_jobs((other, "building"), (self.root / "another", "testing"))
        self.assertEqual(self.invoke(payload), "")
        self.assertEqual(self.invoke(b""), "")
        self.command.append("--all")
        self.assertIn("Codex ×2 [other-repo] ·", self.invoke(payload))
        self.assertIn("Codex ×2 [other-repo] ·", self.invoke(b""))
        self.write_jobs((other, "building"))
        self.assertIn("Codex [other-repo] ·", self.invoke(payload))

    def test_each_window_counts_only_its_own_tasks(self):
        a, b = self.root / "a", self.root / "b"
        for repo in (a, b):
            (repo / ".git").mkdir(parents=True)
        for count in (1, 2):
            with self.subTest(count=count):
                jobs = [(b, "foreign"), (a, "local")]
                if count == 2:
                    jobs.append((a / "sub", "another"))
                self.write_jobs(*jobs)
                local = self.invoke({"cwd": str(a)})
                self.assertIn("Codex ·" if count == 1 else "Codex ×2 ·", local)
                self.assertTrue(local.endswith("· local\n"))
                other = self.invoke({"cwd": str(b)})
                self.assertIn("Codex ·", other)
                self.assertTrue(other.endswith("· foreign\n"))
                with mock.patch.object(self, "command", self.command + ["--all"]):
                    global_line = self.invoke({"cwd": str(a)})
                    self.assertIn(f"Codex ×{count + 1} [a] ·", global_line)
                    self.assertTrue(global_line.endswith("· local\n"))

    def test_host_owns_jobs_regardless_of_workspace(self):
        a = self.root / "a"
        for b in (a, a / "sub", self.root / "b"):
            with self.subTest(b=b):
                self.write_jobs((b, "foreign"), (a, "local"), (self.root / "worktree", "second"))
                jobs = watch.active_jobs(self.root, None)
                for row, owner in zip(jobs, (202, 101, 101)):
                    row["host_pid"] = owner
                with mock.patch.object(watch, "agy_host_pid", return_value=101):
                    line = watch.status_text(jobs, a, 140)
                    self.assertIn("Codex ×2 ·", line)
                    self.assertTrue(line.endswith("· local"))
                    self.assertEqual(watch.status_text(jobs, None, 140), "")
                    self.assertEqual(watch.status_text(jobs[:1], a, 140), "")
                    self.assertIn("Codex ×3 [a] ·", watch.status_text(jobs, a, 140, show_all=True))
                with mock.patch.object(watch, "agy_host_pid", return_value=202):
                    line = watch.status_text(jobs, b, 140)
                    self.assertIn("Codex ·", line)
                    self.assertTrue(line.endswith("· foreign"))

    def test_failed_process_lookup_cannot_fall_back_to_same_directory(self):
        self.write_jobs((self.root, "foreign"))
        jobs = watch.active_jobs(self.root, None)
        for results in ([ProcessLookupError()], [101, PermissionError()]):
            with mock.patch.object(watch, "agy_host_pid", side_effect=results):
                self.assertEqual(watch.status_text(jobs, self.root, 140), "")

    def test_legacy_rows_require_a_matching_live_server_parent(self):
        self.write_jobs(*[(self.root, note) for note in ("unknown", "foreign", "local", "another")])
        jobs = watch.active_jobs(self.root, None)
        for row, server in zip(jobs, (1, 2, 3, 3)):
            row["server_pid"] = server
        owners = {None: 101, 1: None, 2: 202, 3: 101}
        with mock.patch.object(watch, "agy_host_pid", side_effect=lambda pid=None: owners[pid]) as lookup:
            line = watch.status_text(jobs, self.root, 140)
            self.assertIn("Codex ×2 ·", line)
            self.assertTrue(line.endswith("· local"))
            self.assertEqual(lookup.call_args_list, [mock.call(), mock.call(1), mock.call(2), mock.call(3)])

    def test_workdir_explicitly_selects_exact_jobs(self):
        self.write_jobs((self.root / "other", "foreign"), (self.root, "here"))
        self.command.extend(["--workdir", str(self.root)])
        for payload in (b"", {"cwd": str(self.root / "other")}):
            self.assertRegex(self.invoke(payload), r"^. Codex · \d+s · here\n\Z")

    @unittest.skipUnless(os.name == "posix", "POSIX pseudo-terminal")
    def test_manual_tty_lists_all(self):
        self.write_jobs((self.root / "other", "oldest"), (self.root, "here"))
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        result = subprocess.check_output(self.command, env=self.env, stdin=slave, timeout=3)
        self.assertRegex(result.decode(), r"^. Codex ×2 · \d+s · oldest\n\Z")

    def test_single_workspace_matches_without_label(self):
        repo = self.root / "repo"
        (repo / ".git").mkdir(parents=True)
        cwd = repo / "sub"
        nested = cwd / "nested"
        (nested / ".git").mkdir(parents=True)
        for path in (cwd, repo / "sibling"):
            with self.subTest(path=path):
                self.write_jobs((path, "matched"))
                self.assertRegex(self.invoke({"cwd": str(cwd)}), r"^. Codex · \d+s · matched\n\Z")
        self.write_jobs((nested, "foreign"))
        self.assertEqual(self.invoke({"cwd": str(cwd)}), "")
        self.assertEqual(self.invoke(), "")
        worktree = self.root / "worktree"
        worktree.mkdir()
        (worktree / ".git").write_text("gitdir: ../repo/.git/worktrees/example\n")
        self.write_jobs((worktree / "sub", "linked"))
        self.assertEqual(self.invoke(), "")
        self.write_jobs((self.root / "plain", "child"))
        self.assertIn("· child", self.invoke())

    def test_checkout_outranks_nested_project(self):
        repo = self.root / "repo"
        (repo / ".git").mkdir(parents=True)
        cwd = repo / "sub"
        nested = cwd / "nested"
        (nested / ".git").mkdir(parents=True)
        self.write_jobs((nested, "descendant"), (repo, "same checkout"))
        self.assertTrue(self.invoke({"cwd": str(cwd)}).endswith("· same checkout\n"))

    def test_invalid_pipe_context_is_silent_and_workspace_paths_are_supported(self):
        repo = self.root / "repo"
        (repo / ".git").mkdir(parents=True)
        sub = repo / "sub"
        sub.mkdir()
        self.write_jobs((self.root / "other", "oldest"), (repo, "related"), (sub, "exact"))
        for payload in (b"", b"{", b"\xff", b"[]", {"cwd": 5}, {"workspace": {}}, {"cwd": "relative"},
                        {"terminal_width": 90}, b" " * 65536):
            with self.subTest(payload=payload):
                self.assertEqual(self.invoke(payload), "")
        for payload in ({"cwd": str(sub)}, {"workspace": {"current_dir": str(sub)}},
                        {"workspace": {"project_dir": str(sub)}}):
            with self.subTest(payload=payload):
                self.assertTrue(self.invoke(payload).endswith("· exact\n"))
        self.assertTrue(self.invoke({"cwd": str(repo / "sibling")}).endswith("· related\n"))

    @unittest.skipUnless(os.name == "posix", "POSIX pipe readiness")
    def test_delayed_stdin_keeps_foreign_jobs_hidden(self):
        cwd = self.root / "local"
        (cwd / ".git").mkdir(parents=True)
        self.write_jobs((self.root / "other", "foreign"))
        payload = json.dumps({"cwd": str(cwd), "terminal_width": 80}).encode()
        for prefix in (b"", payload[:5]):
            with self.subTest(prefix=prefix):
                read_fd, write_fd = os.pipe()
                with os.fdopen(read_fd, "rb") as reader, os.fdopen(write_fd, "wb", buffering=0) as writer:
                    writer.write(prefix)
                    timer = threading.Timer(0.09, writer.write, args=(payload[len(prefix):],))
                    with mock.patch.object(sys, "stdin", reader):
                        timer.start()
                        try:
                            context = watch.input_context()
                        finally:
                            timer.join()
                    self.assertEqual(context, (cwd, 78))
                    jobs = watch.active_jobs(self.root, None)
                    self.assertEqual(watch.status_text(jobs, *context), "")
                    self.assertTrue(os.get_blocking(read_fd))

    def test_open_pipe_never_waits_for_eof(self):
        self.write_jobs((self.root / "other", "oldest"), (self.root, "here"))
        for data, expected in ((b"", ""), (b"{", ""),
                               (json.dumps({"cwd": str(self.root)}).encode(), "here")):
            with self.subTest(data=data), subprocess.Popen(
                    self.command, env=self.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE) as process:
                process.stdin.write(data)
                process.stdin.flush()
                try:
                    self.assertEqual(process.wait(timeout=3), 0)
                finally:
                    if process.poll() is None:
                        process.kill()
                self.assertEqual(process.stderr.read(), b"")
                output = process.stdout.read().decode()
                if expected:
                    self.assertTrue(output.endswith(f"· {expected}\n"))
                else:
                    self.assertEqual(output, "")


if __name__ == "__main__":
    unittest.main()
