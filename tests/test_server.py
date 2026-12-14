"""Exercise the MCP server and launcher through their normal stdio interfaces."""

import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from datetime import datetime
from pathlib import Path
from unittest import mock

if __package__:
    from .git_fixture import make_repo
else:
    from git_fixture import lock_file, make_repo


THIS_FILE = Path(__file__).resolve()
SERVER = THIS_FILE.parents[1] / "scripts" / "server.py"

with mock.patch.object(sys, "path", [str(THIS_FILE.parents[1]), *sys.path]):
    from scripts.ledger import agy_host_pid, progress_summary


class SummaryTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform in ("darwin", "linux"), "Native process ancestry")
    def test_only_agy_can_own_a_window(self):
        with mock.patch("scripts.ledger.process_info", side_effect=[(42, b"python3"), (12, b"sh"), (1, b"agy")]):
            self.assertEqual(agy_host_pid(70), 12)
        for parent in ((1, b"zsh"), (22, b"tmux"), (22, b"Terminal"), (1, b"agy-helper")):
            with mock.patch("scripts.ledger.process_info", side_effect=[(42, b"python3"), parent]):
                self.assertIsNone(agy_host_pid(70))

    def test_note_suppresses_commands_and_steps_are_optional(self):
        row = dict(elapsed_seconds=12, idle_seconds=0, progress_seq=8, files_changed_count=1,
                   last_command="python3 -B -c ... (exit 0)", last_note="checking docs")
        self.assertEqual(progress_summary(row), "12s · 1 file · checking docs")
        self.assertEqual(progress_summary(dict(row, active_command="ls")), "12s · 1 file · checking docs")
        self.assertEqual(progress_summary(row, show_steps=True), "12s · 8 steps · 1 file · checking docs")
        row.update(files_changed_count=2, progress_seq=1, last_note=None)
        self.assertEqual(progress_summary(row, show_steps=True), "12s · 1 step · 2 files · last: python3 -B -c ... (exit 0)")

    def test_compact_summary_and_idle_threshold(self):
        row = dict(elapsed_seconds=105, progress_seq=22, files_changed_count=3,
                   active_command="go test ./internal/agent/...", last_command="ls (exit 0)")
        for idle in (0, 15, 29, 30, 42):
            with self.subTest(idle=idle):
                suffix = f" (quiet {idle}s)" if idle >= 30 else ""
                self.assertEqual(progress_summary(dict(row, idle_seconds=idle)),
                                 f"1m45s{suffix} · 3 files · go test ./internal/agent/...")
        del row["active_command"]
        self.assertEqual(progress_summary(dict(row, idle_seconds=3, last_note="checking tests")),
                         "1m45s · 3 files · checking tests")


def mock_codex(argv):
    state = Path(os.environ["MOCK_CODEX_STATE"])
    if argv == ["exec", "review", "--help"]:
        print("--uncommitted --base --commit --json --output-last-message --ephemeral")
        return
    prompt = sys.stdin.read().splitlines()
    task = prompt[-1] if prompt else None
    if task is None:
        if "--uncommitted" in argv:
            task = "review-uncommitted"
        elif any(arg.startswith("--base=") for arg in argv):
            task = "review-base"
        elif any(arg.startswith("--commit=") for arg in argv):
            task = "review-commit"
        else:
            raise AssertionError("Expected task or Git review scope")
    session = argv[-2] if "resume" in argv else str(uuid.uuid4())

    def emit(kind, **payload):
        print(json.dumps({"type": kind, **payload}), flush=True)

    with (state / (task + ".lock")).open("a+b") as handle:
        lock_file(handle)
        (state / (task + ".json")).write_text(json.dumps({
            "argv": argv, "cwd": os.getcwd(), "prompt": prompt,
        }), encoding="utf-8")
        if (state / (task + ".fail")).exists():
            emit("turn.failed", error={"message": "mock failure"})
            return
        emit("thread.started", thread_id=session)
        emit("turn.started")
        if task == "monitor":
            emit("item.completed", item={"type": "agent_message", "text": "checking tests"})
            emit("item.completed", item={"type": "command_execution", "command": "ls", "exit_code": 0})
            emit("item.started", item={"type": "command_execution", "command": "sh -lc 'rtk test pytest -q'"})
        if task in ("command-gap", "note-after-command"):
            command = {"type": "command_execution", "command": "sh -lc 'rtk test pytest -q'"}
            emit("item.started", item=command)
            emit("item.completed", item={**command, "exit_code": 1})
            if task == "note-after-command":
                emit("item.completed", item={"type": "agent_message", "text": "checking failure"})
        deadline = time.monotonic() + 30
        burst = state / (task + ".burst")
        while not (state / (task + ".finish")).exists() and not (state / "finish-all").exists():
            if time.monotonic() > deadline:
                raise RuntimeError("Mock Codex timed out")
            if burst.exists():
                burst.unlink()
                for index in range(230 if task == 'overflow' else 30):
                    emit("item.completed", item={
                        "type": "file_change", "status": "completed",
                        "changes": [{"path": "file-{}.txt".format(index)}],
                    })
            time.sleep(0.01)
        writes = state / (task + ".writes")
        if writes.exists():
            base = Path.cwd()
            if "--worktree" in argv:
                base = state / "managed tree"
                subprocess.run(["git", "worktree", "add", "--detach", str(base)], check=True)
            for name in json.loads(writes.read_text()):
                path = base / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(task)
        emit("item.completed", item={"type": "agent_message", "text": task})
        emit("turn.completed")


class ServerTest(unittest.TestCase):
    running_keys = {"job_id", "status", "elapsed_seconds", "progress_seq", "idle_seconds"}

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.repo = self.root / "project"
        self.repo.mkdir()
        if os.name == "nt":
            launcher = self.root / "codex.cmd"
            launcher.write_text('@echo off\n"%MOCK_CODEX_PYTHON%" "%MOCK_CODEX_SCRIPT%" --mock-codex %*\n')
        else:
            launcher = self.root / "codex"
            launcher.write_text('#!/bin/sh\nexec "$MOCK_CODEX_PYTHON" "$MOCK_CODEX_SCRIPT" --mock-codex "$@"\n')
            launcher.chmod(0o755)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("AGY_CODEX_", "CODEX_EXECUTOR_"))}
        self.env.update(
            MOCK_CODEX_STATE=str(self.root), MOCK_CODEX_SCRIPT=str(THIS_FILE),
            MOCK_CODEX_PYTHON=sys.executable, AGY_CODEX_BIN=str(launcher),
            AGY_CODEX_STATE_DIR=str(self.root / "state"),
            XDG_CONFIG_HOME=str(self.root / "config"),
            GIT_CEILING_DIRECTORIES=str(self.root),
            TMPDIR=str(self.root), TMP=str(self.root), TEMP=str(self.root),
            PYTHONUTF8="1",
        )
        self.stderr = tempfile.TemporaryFile()
        self.addCleanup(self.stderr.close)
        self.start_server()
        self.addCleanup(self.stop_server)

    def start_server(self, command=None):
        self.server = subprocess.Popen(
            command or [sys.executable, str(SERVER)], cwd=self.repo, env=self.env, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=self.stderr, encoding="utf-8", bufsize=1,
        )
        self.inbox = queue.Queue()
        self.sequence = 0

        def read_responses():
            with self.server.stdout as stream:
                for line in stream:
                    self.inbox.put(line)
            self.inbox.put(None)

        self.reader = threading.Thread(target=read_responses, daemon=True)
        self.reader.start()

    def restart_server(self, command=None):
        self.stop_server()
        (self.root / "finish-all").unlink()
        self.start_server(command)

    def stop_server(self):
        (self.root / "finish-all").touch()
        self.server.stdin.close()
        try:
            self.server.wait(timeout=6)
        except subprocess.TimeoutExpired:
            self.server.kill()
            self.server.wait(timeout=3)
            self.fail("MCP server did not exit after EOF")
        finally:
            self.reader.join(2)

    def write_line(self, line):
        self.server.stdin.write(line + "\n")
        self.server.stdin.flush()

    def send(self, method, params=None):
        self.sequence += 1
        request = {"jsonrpc": "2.0", "id": self.sequence, "method": method}
        if params is not None:
            request["params"] = params
        self.write_line(json.dumps(request))
        return self.sequence

    def receive(self, timeout=5):
        try:
            line = self.inbox.get(timeout=timeout)
        except queue.Empty:
            self.fail("Timed out waiting for an MCP response")
        if line is None:
            self.stderr.seek(0)
            self.fail("Unexpected MCP EOF: " + self.stderr.read().decode(errors="replace"))
        response = json.loads(line)
        self.assertEqual(response["jsonrpc"], "2.0")
        return response

    def request(self, method, params=None):
        request_id = self.send(method, params)
        response = self.receive()
        self.assertEqual(response["id"], request_id)
        return response

    def tool(self, name, expect_error=False, **arguments):
        response = self.request("tools/call", {"name": name, "arguments": arguments})
        return self.tool_data(response, expect_error)

    def tool_data(self, response, expect_error=False):
        result = response["result"]
        self.assertEqual(result["content"][0]["type"], "text")
        data = json.loads(result["content"][0]["text"])
        self.assertEqual(result.get("isError", False), expect_error, data)
        return data

    def start(self, task, **options):
        options.setdefault("workdir", str(self.repo))
        result = self.tool("start_codex", task=task, **options)
        self.assertEqual(result["status"], "running", result)
        return result["job_id"]

    def snapshot(self, job, wait=0, **options):
        return self.tool("get_codex_result", job_id=job, wait_seconds=wait, **options)

    def finish(self, job, task):
        (self.root / (task + ".finish")).touch()
        result = self.snapshot(job, wait=5)
        self.assertEqual(result["status"], "completed", result)
        return result

    def mock_invocation(self, task):
        path = self.root / (task + ".json")
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except (FileNotFoundError, json.JSONDecodeError):
                time.sleep(0.02)
        self.fail("Mock Codex did not start task " + task)

    def test_handshake_and_tool_catalog(self):
        result = self.request("initialize", {"protocolVersion": "2025-03-26"})["result"]
        manifest = json.loads((SERVER.parents[1] / "plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(result["serverInfo"], {"name": "agy-codex", "version": manifest["version"]})
        self.assertEqual(result["max_wait_seconds"], 55)
        self.assertEqual(result["protocolVersion"], "2025-03-26")
        self.assertIn("tools", result["capabilities"])
        self.assertEqual(self.request("ping")["result"], {})
        tools = self.request("tools/list")["result"]["tools"]
        self.assertCountEqual([t["name"] for t in tools], [
            "start_codex", "get_codex_result", "list_codex_jobs", "cancel_codex", "wait_codex_jobs",
        ])
        for tool in tools:
            self.assertIs(tool["inputSchema"]["additionalProperties"], False)
            annotations = tool["annotations"]
            for key in ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"):
                self.assertIsInstance(annotations[key], bool)
            if tool["name"] == "start_codex":
                self.assertNotIn("sandbox", tool["inputSchema"]["properties"])
                self.assertIs(annotations["readOnlyHint"], False)
                self.assertIs(annotations["destructiveHint"], True)
            if tool["name"] in ("get_codex_result", "wait_codex_jobs", "list_codex_jobs"):
                self.assertIs(annotations["readOnlyHint"], True)
            if tool["name"] in ("get_codex_result", "wait_codex_jobs"):
                props = tool["inputSchema"]["properties"]
                self.assertEqual(props["wait_seconds"], {
                    "type": "integer", "minimum": 0, "maximum": 55, "default": 55,
                })
                self.assertIs(props["include_progress"]["default"], False)
                self.assertIn("progress_summary", tool["description"])
                self.assertIn("report_progress: true", tool["description"])
                self.assertIn("Stay silent", tool["description"])
                self.assertIn("include_progress", tool["description"])
                details = props["include_progress"]["description"]
                for hint in ("Omit during normal polling", "progress_summary", "suspected stall"):
                    self.assertIn(hint, details)
            if tool["name"] == "get_codex_result":
                self.assertIn("only job_id", tool["description"])
                self.assertIn("after_progress", tool["description"])
                cursor = props["after_progress"]["description"]
                for hint in ("Omit during normal polling", "any new event", "before completion", "incremental"):
                    self.assertIn(hint, cursor)
            if tool["name"] == "wait_codex_jobs":
                self.assertIn("only job_ids", tool["description"])
                self.assertEqual(tool["inputSchema"]["required"], ["job_ids"])
                self.assertEqual(props["job_ids"]["minItems"], 1)
                self.assertIs(props["wait_all"]["default"], False)

    def test_wait_window_from_user_config_and_env(self):
        config = self.root / "config" / "agy-codex" / "config.json"
        config.parent.mkdir(parents=True)
        config.write_text('{"max_wait_seconds": 100}', encoding="utf-8")
        self.restart_server()
        result = self.request("initialize", {"protocolVersion": "2025-03-26"})["result"]
        self.assertEqual(result["max_wait_seconds"], 100)
        tools = {tool["name"]: tool for tool in self.request("tools/list")["result"]["tools"]}
        wait = tools["get_codex_result"]["inputSchema"]["properties"]["wait_seconds"]
        self.assertEqual(wait["maximum"], 100)
        data = self.tool("get_codex_result", expect_error=True, job_id="missing", wait_seconds=101)
        self.assertIn("max_wait_seconds", data["error"])
        self.assertIn("restart", data["error"])
        config.write_text('{"max_wait_seconds": 1800}', encoding="utf-8")
        for name, args in (("get_codex_result", {"job_id": "missing"}),
                           ("wait_codex_jobs", {"job_ids": ["missing"]})):
            accepted = self.tool(name, expect_error=True, wait_seconds=1800, **args)
            self.assertEqual(accepted["error"], "Unknown job: missing")
            rejected = self.tool(name, expect_error=True, wait_seconds=1801, **args)
            self.assertIn("at most 1800", rejected["error"])
        config.write_text('{"max_wait_seconds": 100}', encoding="utf-8")
        self.env["AGY_CODEX_MAX_WAIT"] = "70"
        self.restart_server()
        result = self.request("initialize", {"protocolVersion": "2025-03-26"})["result"]
        self.assertEqual(result["max_wait_seconds"], 100)
        config.unlink()
        self.restart_server()
        result = self.request("initialize", {"protocolVersion": "2025-03-26"})["result"]
        self.assertEqual(result["max_wait_seconds"], 70)

    def test_execution_timeout_is_independent_of_poll_and_persists(self):
        self.env["AGY_CODEX_TIMEOUT"] = "3"
        self.restart_server()
        launch = self.tool("start_codex", workdir=str(self.repo), task="limited")
        job = launch["job_id"]
        self.assertEqual((launch["timeout_seconds"], launch["timeout_source"]), (3, "AGY_CODEX_TIMEOUT"))
        poll = self.snapshot(job, wait=1)
        self.assertEqual(poll["status"], "running")
        self.assertNotIn("timeout_seconds", poll)

        pending = self.send("tools/call", {"name": "get_codex_result",
                                          "arguments": {"job_id": job, "wait_seconds": 8}})
        reply = self.receive(timeout=10)
        self.assertEqual(reply["id"], pending)
        final = self.tool_data(reply, expect_error=True)
        self.assertEqual(final["status"], "timeout", final)
        self.assertEqual((final["timeout_seconds"], final["timeout_source"]), (3, "AGY_CODEX_TIMEOUT"))
        self.assertTrue(final["session_id"])
        group = self.tool("wait_codex_jobs", job_ids=[job])
        self.assertEqual(group["timeout_job_ids"], [job])
        self.assertFalse(group["all_succeeded"])
        self.assertIn("session_id", final["error"])

        self.restart_server()
        self.assertEqual(self.snapshot(job, expect_error=True), final)

    def test_explicit_timeout_overrides_invalid_environment_default(self):
        self.env["CODEX_EXECUTOR_TIMEOUT"] = "invalid"
        self.restart_server()
        failed = self.tool("start_codex", workdir=str(self.repo), task="invalid", expect_error=True)
        self.assertIn("CODEX_EXECUTOR_TIMEOUT must be", failed["error"])
        self.assertEqual(self.tool("list_codex_jobs")["jobs"], [])

        launch = self.tool("start_codex", workdir=str(self.repo), task="override", timeout=0)
        self.assertEqual((launch["timeout_seconds"], launch["timeout_source"]), (0, "timeout"))
        self.finish(launch["job_id"], "override")

    def test_operator_sandbox_in_responses_and_ledger(self):
        self.env["AGY_CODEX_APPLY_SANDBOX"] = "danger-full-access"
        self.restart_server()
        for mode, effective in (("apply", "danger-full-access"), ("read", "read-only")):
            with self.subTest(mode=mode):
                launch = self.tool("start_codex", workdir=str(self.repo), task=mode, mode=mode)
                job = launch["job_id"]
                argv = self.mock_invocation(mode)["argv"]
                self.assertEqual(argv[argv.index("-s") + 1], effective)
                final = self.finish(job, mode)
                ledger = self.root / "state" / (job + ".jsonl")
                records = list(map(json.loads, ledger.read_text().splitlines()))
                for data in (launch, final, records[0]["selection"], records[-1]["result"]):
                    if mode == "apply":
                        self.assertEqual(data["sandbox"], effective)
                    else:
                        self.assertNotIn("sandbox", data)

    def test_review_git_scopes_and_custom_prompt(self):
        for scope, options, native_flag in (
            ("uncommitted", {}, "--uncommitted"),
            ("base", {"review_base": "main", "task": "job description"}, "--base=main"),
            ("commit", {"review_commit": "abc123"}, "--commit=abc123"),
            ("custom", {"review_custom": True, "task": "review-custom", "ephemeral": True}, "-"),
        ):
            with self.subTest(scope=scope):
                launch = self.tool("start_codex", workdir=str(self.repo), mode="review", **options)
                job = launch["job_id"]
                mock_task = "review-" + scope
                invocation = self.mock_invocation(mock_task)
                argv = invocation["argv"]
                self.assertIn(native_flag, argv)
                self.assertEqual(argv[argv.index("-s") + 1], "read-only")
                self.assertEqual(invocation["prompt"], [mock_task] if scope == "custom" else [])
                if scope == "custom":
                    self.assertIn("--ephemeral", argv)
                final = self.finish(job, mock_task)
                for data in (launch, final):
                    self.assertEqual(data["review_scope"], scope)
                    self.assertEqual("review_note" in data, scope == "base")
                record_path = self.root / "state" / (job + ".jsonl")
                first_record = json.loads(record_path.read_text(encoding="utf-8").splitlines()[0])
                self.assertEqual(first_record["task_preview"], options.get("task", ""))

    def test_missing_task_and_incompatible_review_options_do_not_create_jobs(self):
        for options, error in (
            ({}, "Missing required argument: task"),
            ({"mode": "apply"}, "Missing required argument: task"),
            ({"mode": "review", "review_custom": True}, "Missing required argument: task"),
            ({"mode": "review", "review_base": "main", "review_commit": "abc123"}, "mutually exclusive"),
            ({"mode": "review", "review_custom": True, "review_base": "main", "task": "focus"},
             "mutually exclusive"),
            ({"mode": "read", "review_custom": True, "task": "focus"}, "require mode=review"),
        ):
            with self.subTest(options=options):
                result = self.tool("start_codex", expect_error=True, workdir=str(self.repo), **options)
                self.assertIn(error, result["error"])
        self.assertEqual(self.tool("list_codex_jobs")["jobs"], [])

    def test_invalid_apply_sandbox_warns_and_keeps_workspace_write(self):
        self.env["AGY_CODEX_APPLY_SANDBOX"] = "invalid"
        self.restart_server()
        job = self.start("fallback", mode="apply")
        argv = self.mock_invocation("fallback")["argv"]
        self.assertEqual(argv[argv.index("-s") + 1], "workspace-write")
        self.assertNotIn("sandbox", self.finish(job, "fallback"))
        self.stderr.seek(0)
        warning = self.stderr.read().decode()
        self.assertIn("AGY_CODEX_APPLY_SANDBOX", warning)
        self.assertIn("workspace-write", warning)

    def test_configured_max_wait_in_server_subprocess(self):
        request = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}) + "\n"
        for value, limit, warning in [
            ("  ", 55, False), (" 120 ", 120, False), ("abc", 55, True),
            ("0", 1, True), ("301", 301, False), ("1800", 1800, False), ("1801", 1800, True),
        ]:
            with self.subTest(value=value):
                process = subprocess.run(
                    [sys.executable, str(SERVER)], input=request, cwd=self.repo,
                    env=dict(self.env, AGY_CODEX_MAX_WAIT=value),
                    capture_output=True, text=True, check=True, timeout=5,
                )
                catalog = json.loads(process.stdout)["result"]["tools"]
                specs = {tool["name"]: tool["inputSchema"]["properties"] for tool in catalog}
                for name in ("get_codex_result", "wait_codex_jobs"):
                    self.assertEqual(specs[name]["wait_seconds"], {
                        "type": "integer", "minimum": 0, "maximum": limit, "default": limit,
                    })
                if warning:
                    self.assertIn("AGY_CODEX_MAX_WAIT", process.stderr)
                    self.assertIn(str(limit), process.stderr)
                else:
                    self.assertEqual(process.stderr, "")

    def test_max_wait_environment_fallback_and_precedence(self):
        self.env["CODEX_EXECUTOR_MAX_WAIT"] = "75"
        for primary, expected in ((None, 75), ("  ", 75), ("90", 90)):
            with self.subTest(primary=primary):
                if primary is not None:
                    self.env["AGY_CODEX_MAX_WAIT"] = primary
                self.restart_server()
                tools = self.request("tools/list")["result"]["tools"]
                for tool in tools:
                    if tool["name"] in ("get_codex_result", "wait_codex_jobs"):
                        wait = tool["inputSchema"]["properties"]["wait_seconds"]
                        self.assertEqual((wait["default"], wait["maximum"]), (expected, expected))

    def test_protocol_errors_and_notifications(self):
        for raw, expected_id, code in [
            ("{", None, -32700), ("NaN", None, -32700), ("[]", None, -32600), ("null", None, -32600),
            ('{"jsonrpc":"2.0","id":10,"method":42}', 10, -32600),
            ('{"jsonrpc":"2.0","id":11}', 11, -32600),
            ('{"jsonrpc":"2.0","id":12,"method":"ping","params":[]}', 12, -32602),
            ('{"jsonrpc":"2.0","id":"foo","method":"unknown"}', "foo", -32601),
        ]:
            with self.subTest(raw=raw):
                self.write_line(raw)
                reply = self.receive()
                self.assertEqual(reply["id"], expected_id)
                self.assertEqual(reply["error"]["code"], code)
        self.write_line(json.dumps({"jsonrpc": "2.0", "method": "tools/call", "params": {
            "name": "start_codex", "arguments": {"workdir": str(self.repo), "task": "ignored"},
        }}))
        self.write_line('{"jsonrpc":"2.0","method":"notifications/initialized"}')
        self.assertEqual(self.tool("list_codex_jobs")["jobs"], [])

    def test_tool_argument_validation(self):
        job = self.start("validation")
        valid_start = {"workdir": str(self.repo), "task": "new"}
        for name, valid, invalid in [
            ("start_codex", valid_start, {
                "workdir": ["relative", 3], "task": [" ", None], "mode": ["invalid"],
                "effort": ["unknown"], "timeout": [True, -1], "model": [4],
                "profile": [""], "session_id": [4, "", "--last"], "worktree": [1], "allow_concurrent": [0],
                "images": ["image.png", [False]], "add_dirs": [42, [None]], "ephemeral": ["true"],
                "sandbox": ["danger-full-access"],
            }),
            ("get_codex_result", {"job_id": job}, {
                "job_id": [[], ""], "wait_seconds": [True, -1, 56, 1.5],
                "after_progress": [False, -1], "include_progress": [1],
            }),
            ("list_codex_jobs", {}, {"status": ["unknown"], "workdir": [1]}),
            ("cancel_codex", {"job_id": job}, {"job_id": [False, ""]}),
        ]:
            for key, values in dict(invalid, unexpected_field=[1]).items():
                for value in values:
                    with self.subTest(tool=name, key=key, value=value):
                        response = self.request("tools/call", {
                            "name": name, "arguments": dict(valid, **{key: value}),
                        })
                        if "error" in response:
                            self.assertEqual(response["error"]["code"], -32602)
                        else:
                            self.assertIs(response["result"]["isError"], True)
        self.finish(job, "validation")
        self.assertEqual(self.snapshot(job, wait=25)["status"], "completed")
        already_done = self.tool("cancel_codex", job_id=job)
        self.assertEqual(already_done["status"], "completed")
        self.assertEqual(already_done["summary"], "validation")
        self.assertIs(already_done["already_finished"], True)

    def test_invalid_paths_do_not_create_jobs(self):
        (self.repo / "file").touch()
        for key, value in [("images", "missing.png"), ("add_dirs", "missing-dir"),
                           ("images", "."), ("add_dirs", "file")]:
            with self.subTest(key=key, value=value):
                result = self.tool("start_codex", expect_error=True, workdir=str(self.repo),
                                   task="invalid-path", **{key: [value]})
                self.assertIn(key, result["error"])
                self.assertEqual(self.tool("list_codex_jobs")["jobs"], [])

    def test_worktree_with_ephemeral_does_not_create_job(self):
        result = self.tool("start_codex", expect_error=True, workdir=str(self.repo),
                           task="invalid-combination", worktree=True, ephemeral=True)
        self.assertEqual(result["error"], "worktree cannot be combined with ephemeral.")
        self.assertEqual(self.tool("list_codex_jobs")["jobs"], [])

    def test_attachment_paths_are_relative_to_job_workdir(self):
        project = self.root / "another-project"
        project.mkdir()
        (project / "shot.png").touch()
        (project / "extra").mkdir()
        job = self.start("attachments", workdir=str(project), images=["shot.png"], add_dirs=["extra"])
        argv = self.mock_invocation("attachments")["argv"]
        self.assertEqual(argv[argv.index("-i") + 1], str(project / "shot.png"))
        self.assertEqual(argv[argv.index("--add-dir") + 1], str(project / "extra"))
        self.finish(job, "attachments")

    def test_list_jobs_rejects_relative_workdir(self):
        result = self.tool("list_codex_jobs", expect_error=True, workdir=".")
        self.assertIn("absolute", result["error"])

    def test_wait_jobs_validates_all_targets_upfront(self):
        job = self.start("valid-target")
        for arguments in [
            {}, {"job_ids": []}, {"job_ids": job}, {"job_ids": [job, False]},
            {"job_ids": [" "]}, {"job_ids": [job], "wait_seconds": False},
            {"job_ids": [job], "wait_seconds": -1}, {"job_ids": [job], "wait_seconds": 56},
            {"job_ids": [job], "include_progress": 1}, {"job_ids": [job], "wait_all": "true"},
        ]:
            with self.subTest(arguments=arguments):
                self.tool("wait_codex_jobs", expect_error=True, **arguments)
        self.finish(job, "valid-target")
        result = self.tool("wait_codex_jobs", expect_error=True, job_ids=[job, "missing"])
        self.assertEqual(result["error"], "Unknown job: missing")

    def test_quiet_poll_stays_pending_through_burst_and_wakes_on_completion(self):
        selection = {"mode": "apply", "model": "mock-model", "effort": "low", "profile": "testing"}
        session = str(uuid.uuid4())
        launch = self.tool("start_codex", workdir=str(self.repo), task="quiet",
                           session_id=session, **selection)
        job = launch["job_id"]
        selection.update(model_source="explicit", effort_source="explicit", profile_source="explicit",
                         workdir=str(self.repo), effective_workdir=str(self.repo), write_scope=[],
                         ephemeral=False, resumable=True)
        self.assertEqual(launch, {"job_id": job, "status": "running", **selection,
                                  "timeout_seconds": 0, "timeout_source": "default",
                                  "progress_seq": 0, "last_progress_kind": None, "idle_seconds": 0,
                                  "session_id": session, "elapsed_seconds": launch["elapsed_seconds"]})
        pending = self.send("tools/call", {"name": "get_codex_result", "arguments": {"job_id": job}})
        (self.root / "quiet.burst").touch()
        cursor = 0
        files = [f"file-{i}.txt" for i in range(30)]
        deadline = time.monotonic() + 5
        while True:
            self.assertLess(time.monotonic(), deadline)
            detail = self.snapshot(job, wait=2, after_progress=cursor)
            cursor = detail["last_progress"]["seq"]
            if detail.get("files_changed") == files:
                break

        lean = self.snapshot(job)
        self.assertEqual(lean, {"idle_seconds": lean["idle_seconds"], "job_id": job, "status": "running",
                                "elapsed_seconds": lean["elapsed_seconds"], "progress_seq": cursor,
                                "files_changed_count": len(files)})
        detail = self.snapshot(job, include_progress=True)
        self.assertIn("30 files", detail["progress_summary"])
        self.assertEqual(detail["session_id"], session)
        self.assertEqual(detail["last_progress_kind"], "files_changed")
        self.assertEqual(detail["files_changed"], files)
        self.assertEqual(detail["progress_events"], self.snapshot(job, after_progress=cursor - 20)["progress_events"])
        self.assertEqual(len(detail["progress_events"]), 20)
        self.assertEqual(detail["last_progress"], detail["progress_events"][-1])
        self.assertEqual({key: detail[key] for key in selection}, selection)

        (self.root / "quiet.finish").touch()
        reply = self.receive()
        self.assertEqual(reply["id"], pending)
        terminal = self.tool_data(reply)
        self.assertEqual(terminal, {"job_id": job, **selection, "status": "completed", "summary": "quiet",
                                    "timeout_seconds": 0, "timeout_source": "default",
                                    "session_id": session, "elapsed_seconds": terminal["elapsed_seconds"],
                                    "files_changed": [str(self.repo / name) for name in files]})
        detail = self.snapshot(job, include_progress=True)
        self.assertEqual(detail["last_progress"]["kind"], "agent_message")
        self.assertEqual(detail["progress_events"][-1], detail["last_progress"])

    def test_wait_deadlines_return_running_snapshots(self):
        job = self.start("deadline")
        start = time.monotonic()
        single = self.send("tools/call", {"name": "get_codex_result",
                                          "arguments": {"job_id": job, "wait_seconds": 1}})
        batch = self.send("tools/call", {"name": "wait_codex_jobs",
                                         "arguments": {"job_ids": [job], "wait_seconds": 1}})
        replies = {}
        for _ in range(2):
            reply = self.receive()
            self.assertGreaterEqual(time.monotonic() - start, 1)
            replies[reply["id"]] = self.tool_data(reply)
        self.assertEqual(replies[single]["status"], "running")
        self.assertIs(replies[batch]["all_done"], False)
        self.assertEqual(replies[batch]["finished_job_ids"], [])
        self.assertEqual(replies[batch]["running_job_ids"], [job])

    def test_wait_first_completion_and_ordered_snapshots(self):
        slow = self.start("slow")
        fast = self.start("fast")
        ids = [slow, fast, slow]
        self.snapshot(slow, wait=2, after_progress=0)
        detail = self.tool("wait_codex_jobs", job_ids=ids, wait_seconds=0, include_progress=True)
        self.assertEqual(detail["running_job_ids"], [slow, fast])
        self.assertEqual(detail["jobs"][0]["last_progress"], detail["jobs"][0]["progress_events"][-1])
        pending = self.send("tools/call", {"name": "wait_codex_jobs", "arguments": {"job_ids": ids}})
        self.assertEqual(self.request("ping")["result"], {})
        (self.root / "fast.finish").touch()
        reply = self.receive()
        self.assertEqual(reply["id"], pending)
        group = self.tool_data(reply)
        running, finished = group["jobs"]
        self.assertEqual((group["status"], group["all_done"]), ("running", False))
        self.assertEqual(group["finished_job_ids"], [fast])
        self.assertEqual(group["running_job_ids"], [slow])
        self.assertEqual((running["job_id"], finished["job_id"]), (slow, fast))
        self.assertEqual(set(running), self.running_keys)
        self.assertEqual(running["status"], "running")
        self.assertEqual(finished, self.snapshot(fast))

    def test_wait_all_includes_failed_and_cancelled_jobs(self):
        (self.root / "failure.fail").touch()
        failed = self.start("failure")
        cancelled = self.start("cancel")
        success = self.start("success")
        failure = self.tool("get_codex_result", expect_error=True, job_id=failed, include_progress=True)
        self.assertEqual(failure["error"], "mock failure")
        self.assertEqual(failure["progress_events"], [])
        self.assertNotIn("last_progress", failure)
        self.mock_invocation("cancel")
        ids = [cancelled, success, failed]
        pending = self.send("tools/call", {"name": "wait_codex_jobs",
                                          "arguments": {"job_ids": ids, "wait_all": True}})
        self.assertEqual(self.tool("cancel_codex", job_id=cancelled)["status"], "cancelled")
        self.assertEqual(self.request("ping")["result"], {})
        (self.root / "success.finish").touch()
        reply = self.receive()
        self.assertEqual(reply["id"], pending)
        group = self.tool_data(reply)
        self.assertEqual((group["status"], group["all_done"]), ("completed", True))
        self.assertEqual(group["finished_job_ids"], ids)
        self.assertFalse(group["all_succeeded"])
        self.assertEqual(group["failed_job_ids"], [failed])
        self.assertEqual(group["cancelled_job_ids"], [cancelled])
        self.assertTrue(self.tool("wait_codex_jobs", job_ids=[success])["all_succeeded"])
        self.assertEqual(group["running_job_ids"], [])
        self.assertEqual([j["status"] for j in group["jobs"]], ["cancelled", "completed", "failed"])

    def test_launcher_ignores_bad_lines_and_requires_a_valid_result(self):
        scripts = self.root / "scripts"
        shutil.copytree(SERVER.parent, scripts)
        launcher = scripts / "execute.py"
        imports, _ = launcher.read_text(encoding="utf-8").rsplit('if __name__ == "__main__":', 1)
        launcher.write_text(imports + '''if __name__ == "__main__":
    task = sys.stdin.read()
    print("launcher diagnostic")
    print('{"progress":{"message":"step"}}')
    print('{"status":["completed"]}')
    print('{"status":"running"}')
    print('{"status":"completed","summary":null}')
    if task == "valid":
        print('{"status":"completed","summary":"finished"}')
    print('{"status":')
''', encoding="utf-8")
        self.restart_server([sys.executable, str(scripts / "server.py")])
        good = self.start("valid")
        result = self.snapshot(good, wait=5, include_progress=True)
        self.assertEqual((result["status"], result["summary"]), ("completed", "finished"))
        self.assertEqual([row["message"] for row in result["progress_events"]], ["step"])
        bad = self.start("missing-final")
        result = self.tool("get_codex_result", job_id=bad, wait_seconds=5, expect_error=True)
        self.assertEqual((result["status"], result["error"]), ("failed", "Launcher returned no result."))

    def test_incremental_progress_history_and_files(self):
        job = self.start("progress")
        snapshot = self.snapshot(job, wait=3, after_progress=0)
        previous = snapshot["last_progress"]["seq"]
        (self.root / "progress.burst").touch()
        deadline = time.monotonic() + 5
        files = ["file-{}.txt".format(i) for i in range(30)]
        while files[-1] not in snapshot["last_progress"].get("files", []):
            self.assertLess(time.monotonic(), deadline)
            snapshot = self.snapshot(job, wait=2, after_progress=previous)
            self.assertGreater(snapshot["last_progress"]["seq"], previous)
            self.assertTrue(all(event["seq"] > previous for event in snapshot["progress_events"]))
            previous = snapshot["last_progress"]["seq"]
        history = self.snapshot(job, after_progress=0)
        events = history["progress_events"]
        self.assertEqual(len(events), 20)
        self.assertEqual(history["last_progress"]["seq"], previous)
        self.assertTrue(history["progress_truncated"])
        self.assertTrue(history["has_more"])
        self.assertEqual(history["oldest_available_seq"], 1)
        self.assertEqual(history["next_cursor"], 20)
        self.assertEqual([e["seq"] for e in events], list(range(1, 21)))
        events += self.snapshot(job, after_progress=history["next_cursor"])["progress_events"]
        self.assertEqual(events[-1], history["last_progress"])
        for event in events:
            self.assertIsNotNone(datetime.fromisoformat(event["at"].replace("Z", "+00:00")).tzinfo)
        self.assertEqual(self.snapshot(job, after_progress=previous - 3)["progress_events"], events[-3:])
        self.assertEqual(self.snapshot(job, after_progress=previous)["progress_events"], [])
        self.assertCountEqual(self.finish(job, "progress")["files_changed"], [str(self.repo / p) for p in files])

    def test_cancel_is_idempotent_unlocks_and_filters_jobs(self):
        job = self.start("writer", mode="apply")
        self.mock_invocation("writer")
        elsewhere = self.root / "second-project"
        elsewhere.mkdir()
        other = self.start("reader", workdir=str(elsewhere))
        for attempt in range(2):
            result = self.tool("cancel_codex", job_id=job)
            self.assertEqual(result["job_id"], job)
            self.assertEqual(result["status"], "cancelled")
            if attempt == 1:
                self.assertIs(result["already_finished"], True)
        with (self.root / "writer.lock").open("r+b") as handle:
            lock_file(handle)
        replacement = self.start("replacement", mode="apply")
        for filters, expected in [
            ({}, [job, other, replacement]), ({"status": "all"}, [job, other, replacement]),
            ({"status": "running"}, [other, replacement]), ({"status": "finished"}, [job]),
            ({"workdir": str(elsewhere)}, [other]),
            ({"workdir": str(self.repo), "status": "running"}, [replacement]),
        ]:
            with self.subTest(filters=filters):
                jobs = self.tool("list_codex_jobs", **filters)["jobs"]
                self.assertCountEqual([item["job_id"] for item in jobs], expected)

    def test_session_is_persistent_and_serializes_resumes(self):
        first = self.start("launch")
        first_argv = self.mock_invocation("launch")["argv"]
        self.assertNotIn("--ephemeral", first_argv)
        session = self.snapshot(first, wait=3, after_progress=0)["session_id"]
        in_use = self.tool("start_codex", expect_error=True, workdir=str(self.repo),
                           task="reuse-live", session_id=session)
        self.assertIn(first, str(in_use))
        self.assertEqual(self.finish(first, "launch")["session_id"], session)
        resume = self.start("resume-first", session_id=session)
        resume_argv = self.mock_invocation("resume-first")["argv"]
        self.assertEqual(resume_argv[resume_argv.index("exec") + 1], "resume")
        self.assertIn(session, resume_argv)
        elsewhere = self.root / "another-project"
        elsewhere.mkdir()
        conflict = self.tool("start_codex", expect_error=True, workdir=str(elsewhere),
                             task="resume-in-use", session_id=session, allow_concurrent=True)
        self.assertIn(resume, str(conflict))
        self.assertEqual(self.finish(resume, "resume-first")["session_id"], session)
        last = self.start("resume-again", session_id=session)
        self.assertEqual(self.finish(last, "resume-again")["session_id"], session)

    def test_parallel_reads_and_server_responsiveness(self):
        job = self.start("read-first")
        other = self.start("read-second")
        self.assertNotEqual(job, other)
        self.mock_invocation("read-first")
        self.mock_invocation("read-second")
        polls = {self.send("tools/call", {
            "name": "get_codex_result", "arguments": {"job_id": job, "wait_seconds": 25},
        }) for _ in range(20)}
        batches = {self.send("tools/call", {
            "name": "wait_codex_jobs", "arguments": {"job_ids": [other, job]},
        }) for _ in range(20)}
        started = time.monotonic()
        ping = self.send("ping")
        listing = self.send("tools/list")
        jobs = self.send("tools/call", {"name": "list_codex_jobs", "arguments": {}})
        responses = {}
        for _ in range(3):
            reply = self.receive(timeout=max(0, started + 1 - time.monotonic()))
            responses[reply["id"]] = reply["result"]
        self.assertLess(time.monotonic() - started, 1)
        self.assertEqual(responses[ping], {})
        self.assertEqual(len(responses[listing]["tools"]), 5)
        self.assertEqual(len(json.loads(responses[jobs]["content"][0]["text"])["jobs"]), 2)
        (self.root / "read-first.finish").touch()
        for _ in range(len(polls) + len(batches)):
            reply = self.receive()
            result = self.tool_data(reply)
            if reply["id"] in batches:
                batches.remove(reply["id"])
                self.assertEqual(result["finished_job_ids"], [job])
            else:
                polls.remove(reply["id"])
                self.assertEqual(result["status"], "completed")

    def test_direct_apply_conflict_and_parallel_options(self):
        first = self.start("direct", mode="apply")
        failed = self.tool("start_codex", expect_error=True, workdir=str(self.repo) + os.sep + ".",
                           task="blocked", mode="apply")
        self.assertEqual(failed["blocking_job_id"], first)
        self.assertEqual(failed["reason"], "blocking_job_unscoped")
        self.assertIn("worktree", failed["error"])
        self.assertIn("when starting each job", failed["error"])
        self.assertNotIn("allow_concurrent:true", failed["error"])
        isolated = self.start("isolated", mode="apply", worktree=True)
        forced = self.start("concurrent", mode="apply", allow_concurrent=True)
        self.assertIn("--worktree", self.mock_invocation("isolated")["argv"])
        self.assertEqual(Path(self.mock_invocation("concurrent")["cwd"]), self.repo)
        for job, task in [(first, "direct"), (isolated, "isolated"), (forced, "concurrent")]:
            self.finish(job, task)

    def test_eof_stops_live_codex(self):
        self.start("shutdown")
        self.mock_invocation("shutdown")
        self.server.stdin.close()
        self.assertEqual(self.server.wait(timeout=6), 0)
        with (self.root / "shutdown.lock").open("r+b") as handle:
            lock_file(handle)

    @unittest.skipUnless(os.name == "posix", "POSIX deleted working directory")
    def test_server_launch_from_replaced_plugin_directory(self):
        self.request("ping")
        self.repo.rmdir()
        self.repo.mkdir()
        job = self.start("new-cwd")
        self.assertEqual(self.mock_invocation("new-cwd")["cwd"], str(self.repo))
        self.finish(job, "new-cwd")

    def test_write_scope_validation_and_normalization(self):
        extra = self.root / "extra"
        extra.mkdir()
        args = {"task": "scope", "workdir": str(self.repo), "mode": "apply"}
        for changes in ({"mode": "read", "write_scope": ["."]}, {"write_scope": []},
                        {"write_scope": ["../project-sibling/new"]}, {"write_scope": ["../extra/file"]}):
            failure = self.tool("start_codex", expect_error=True, **{**args, **changes})
            self.assertIn("write_scope", failure["error"])
        job = self.start("valid", mode="apply", add_dirs=[str(extra)],
                         write_scope=["new/file", "./new/file", "../extra/future"])
        result = self.finish(job, "valid")
        self.assertNotIn("scope_violations", result)
        first = json.loads((self.root / "state" / (job + ".jsonl")).read_text().splitlines()[0])
        self.assertEqual(first["write_scope"], [str(self.repo / "new/file"), str(extra / "future")])

    def test_concurrent_scopes_and_prefix_boundaries(self):
        args = {"mode": "apply", "allow_concurrent": True}
        peer = self.start("peer", write_scope=["src/a", "one.txt"], **args)
        for scope in (["one.txt"], ["src"], ["src/a/deeper"], None):
            kwargs = {"write_scope": scope} if scope else {}
            failure = self.tool("start_codex", expect_error=True, workdir=str(self.repo),
                                task="conflict", **kwargs, **args)
            self.assertIn(peer, failure["error"])
            self.assertEqual(failure["blocking_job_id"], peer)
            self.assertEqual(failure["reason"], "write_scope_overlap" if scope else "write_scope_required")
            self.assertIn("write_scope", failure["error"])
            if scope:
                self.assertIn(str(self.repo / scope[0]), failure["error"])
        other = self.start("different", write_scope=["src/ab"], **args)
        failure = self.tool("start_codex", expect_error=True, workdir=str(self.repo), mode="apply",
                            task="overlaps-second-peer", write_scope=["src/ab/deeper"])
        self.assertEqual(failure["blocking_job_id"], other)
        self.assertEqual(failure["reason"], "write_scope_overlap")
        for job, task in ((other, "different"), (peer, "peer")):
            self.assertIs(self.finish(job, task)["files_changed_shared_workdir"], True)
        unscoped = self.start("unscoped", mode="apply")
        failure = self.tool("start_codex", expect_error=True, workdir=str(self.repo),
                            task="partial", write_scope=["new"], **args)
        self.assertEqual(failure["blocking_job_id"], unscoped)
        self.assertEqual(failure["reason"], "blocking_job_unscoped")
        self.assertNotIn("files_changed_shared_workdir", self.finish(unscoped, "unscoped"))

    def test_git_subdirectories_share_concurrency_checks(self):
        make_repo(self.repo)
        left = self.repo / "left"
        right = self.repo / "right"
        left.mkdir()
        right.mkdir()
        peer = self.start("first-subdirectory", workdir=str(left), mode="apply", write_scope=["src"])
        failure = self.tool("start_codex", expect_error=True, workdir=str(self.repo), mode="apply",
                            task="root-overlap", write_scope=["left/src/file"], allow_concurrent=True)
        self.assertEqual(failure["blocking_job_id"], peer)
        self.assertEqual(failure["reason"], "write_scope_overlap")

        request = {"workdir": str(right), "mode": "apply", "write_scope": ["src"]}
        failure = self.tool("start_codex", expect_error=True, task="second-subdirectory", **request)
        self.assertEqual(failure["blocking_job_id"], peer)
        self.assertEqual(failure["reason"], "concurrent_write_requires_opt_in")
        other = self.start("second-subdirectory", allow_concurrent=True, **request)
        for job, task in ((peer, "first-subdirectory"), (other, "second-subdirectory")):
            self.assertIs(self.finish(job, task)["files_changed_shared_workdir"], True)

    def test_separate_git_worktree_has_independent_concurrency_checks(self):
        make_repo(self.repo)
        tree = self.repo / "separate"
        subprocess.run(["git", "worktree", "add", "--detach", str(tree)], cwd=self.repo,
                       capture_output=True, check=True)
        peer = self.start("primary-tree", mode="apply")
        other = self.start("separate-tree", workdir=str(tree), mode="apply")
        self.assertNotIn("files_changed_shared_workdir", self.finish(other, "separate-tree"))
        self.assertNotIn("files_changed_shared_workdir", self.finish(peer, "primary-tree"))

    def test_shared_add_dirs_guard_even_for_isolated_jobs(self):
        common = self.root / "shared"
        common.mkdir()
        other = self.root / "other"
        other.mkdir()
        args = {"mode": "apply", "add_dirs": [str(common)]}
        peer = self.start("left", write_scope=[str(common / "left")], **args)
        for isolated in (False, True):
            failed = self.tool("start_codex", expect_error=True, workdir=str(other), task="blocked",
                               worktree=isolated, write_scope=[str(common / "left/file")],
                               allow_concurrent=True, **args)
            self.assertEqual((failed["blocking_job_id"], failed["reason"]), (peer, "write_scope_overlap"))
        second = self.start("right", workdir=str(other), write_scope=[str(common / "right")],
                            allow_concurrent=True, **args)
        self.assertTrue(self.finish(second, "right")["files_changed_shared_workdir"])
        self.finish(peer, "left")

    def test_unscoped_shared_directory_cannot_bypass_guard(self):
        shared = self.root / "common"
        shared.mkdir()
        peer = self.start("shared", mode="apply", add_dirs=[str(shared)])
        failed = self.tool("start_codex", expect_error=True, workdir=str(shared), task="bad",
                           mode="apply", allow_concurrent=True)
        self.assertEqual((failed["reason"], failed["blocking_job_id"]), ("blocking_job_unscoped", peer))
        self.finish(peer, "shared")

    def test_scope_audit_before_file_limit(self):
        edits = [f"allowed/{n:03}" for n in range(201)] + ["zz-outside"]
        (self.root / "many.writes").write_text(json.dumps(edits))
        job = self.start("many", mode="apply", write_scope=["allowed"])
        final = self.finish(job, "many")
        self.assertEqual(len(final["files_changed"]), 200)
        self.assertEqual(final["files_changed_count"], len(edits))
        self.assertTrue(final["files_changed_truncated"])
        self.assertFalse(final["files_changed_complete"])
        self.assertEqual(final["scope_violations"], [str(self.repo / "zz-outside")])
        self.restart_server()
        self.assertEqual(self.snapshot(job), final)

    def test_hot_reload_job_sources_and_wait_defaults(self):
        config = self.root / "config/agy-codex/config.json"
        config.parent.mkdir(parents=True)
        self.assertEqual(self.request("initialize")["result"]["max_wait_seconds"], 55)
        config.write_text(json.dumps({"max_wait_seconds": 1, "effort": "low", "profile": "work",
                                      "projects": {str(self.repo): {"model": "fixture", "timeout": 12}}}))
        self.assertEqual(self.request("initialize")["result"]["max_wait_seconds"], 1)
        for tool in self.request("tools/list")["result"]["tools"]:
            wait = tool["inputSchema"]["properties"].get("wait_seconds")
            if wait:
                self.assertEqual((wait["maximum"], wait["default"]), (1, 1))
        launch = self.tool("start_codex", task="hot", workdir=str(self.repo), effort="high")
        job = launch["job_id"]
        self.assertEqual(launch["model_source"], "project:" + str(self.repo))
        self.assertEqual(launch["timeout_source"], launch["model_source"])
        self.assertEqual(launch["profile_source"], str(config))
        self.assertEqual(launch["effort_source"], "explicit")
        self.assertIn("fixture", self.mock_invocation("hot")["argv"])
        self.tool("get_codex_result", job_id=job, wait_seconds=2, expect_error=True)
        for name, args in (("get_codex_result", {"job_id": job}), ("wait_codex_jobs", {"job_ids": [job]})):
            started = time.monotonic()
            self.assertEqual(self.tool(name, **args)["status"], "running")
            self.assertGreaterEqual(time.monotonic() - started, 1)
        config.write_text('{"timeout": 0}')
        final = self.finish(job, "hot")
        self.assertEqual(final["timeout_seconds"], 12)
        self.assertEqual(final["model_source"], launch["model_source"])
        next_job = self.start("new-config")
        self.assertNotIn("--model", self.mock_invocation("new-config")["argv"])
        self.assertEqual(self.finish(next_job, "new-config")["timeout_source"], str(config))

    def test_last_command_between_commands(self):
        job = self.start("command-gap")
        deadline = time.monotonic() + 5
        while True:
            self.assertLess(time.monotonic(), deadline)
            row = self.snapshot(job, include_progress=True)
            if row["last_progress_kind"] == "command_finished":
                break
            time.sleep(0.05)
        self.assertNotIn("active_command", row)
        self.assertEqual(row["last_command"], "pytest -q (exit 1)")
        self.assertIn("· last: pytest -q (exit 1)", row["progress_summary"])
        while True:
            self.assertLess(time.monotonic(), deadline)
            output = subprocess.check_output([sys.executable, str(SERVER.with_name("watch.py")), "--statusline"],
                                             env=self.env, input=json.dumps({"cwd": str(self.repo)}),
                                             text=True, timeout=3)
            if "last: pytest -q (exit 1)" in output:
                break
            time.sleep(0.05)
        self.finish(job, "command-gap")

    def test_new_note_precedes_command_in_live_and_stored_views(self):
        job = self.start("note-after-command")
        deadline = time.monotonic() + 5
        while True:
            self.assertLess(time.monotonic(), deadline)
            active, = json.loads((self.root / "state/active.json").read_bytes())["jobs"]
            if active.get("last_note") == "checking failure":
                break
            time.sleep(0.05)
        self.assertNotIn("last_note_seq", active)
        self.assertNotIn("last_command_seq", active)
        self.assertNotIn("steps", self.snapshot(job, include_progress=True)["progress_summary"])
        config = self.root / "config/agy-codex/config.json"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text('{"show_steps": true, "report_progress": false}')
        external = self.server_command_with_job_ids(
            [], f'print(json.dumps(server.get_codex_result("{job}", 0, include_progress=True)))')
        stored = json.loads(subprocess.check_output(external, env=self.env, timeout=5))
        for view in (self.snapshot(job, include_progress=True), stored):
            self.assertEqual(view["last_command"], "pytest -q (exit 1)")
            self.assertTrue(view["progress_summary"].endswith(f"· {view['progress_seq']} steps · checking failure"))
            self.assertNotIn("pytest", view["progress_summary"])
            self.assertNotIn("last_command_seq", view)
            self.assertNotIn("last_note_seq", view)
        config.write_text('{"show_steps": false, "report_progress": true}')
        self.assertNotIn("steps", self.snapshot(job)["progress_summary"])
        self.finish(job, "note-after-command")

    def test_report_progress_reloads_for_live_stored_and_batch_polls(self):
        config = self.root / "config/agy-codex/config.json"
        config.parent.mkdir(parents=True)
        config.write_text('{"report_progress": true}')
        launch = self.tool("start_codex", workdir=str(self.repo), task="monitor")
        self.assertNotIn("progress_summary", launch)
        self.assertNotIn("report_progress", launch)
        job = launch["job_id"]
        deadline = time.monotonic() + 5
        while True:
            self.assertLess(time.monotonic(), deadline)
            active, = json.loads((self.root / "state/active.json").read_bytes())["jobs"]
            if active.get("active_command"):
                break
            time.sleep(0.05)
        external = self.server_command_with_job_ids([], f'''
job = server.lookup("{job}")
print(json.dumps([job.snapshot(), server.wait_codex_jobs(["{job}"], 0)["jobs"][0],
                  job.snapshot(include_progress=True)]))
''')
        for enabled in (False, True, False):
            config.write_text(json.dumps({"report_progress": enabled, "show_steps": True}))
            stored, batch, detail = json.loads(subprocess.check_output(external, env=self.env, timeout=5))
            self.assertEqual(detail["last_note"], "checking tests")
            self.assertEqual(detail["active_command"], "pytest -q")
            self.assertEqual(detail["last_command"], "ls (exit 0)")
            self.assertEqual(detail["progress_events"], active["progress_events"])
            live_batch, = self.tool("wait_codex_jobs", job_ids=[job], wait_seconds=0)["jobs"]
            for view in (self.snapshot(job), live_batch, stored, batch):
                self.assertEqual(view["job_id"], job)
                self.assertEqual(view["status"], "running")
                if enabled:
                    self.assertEqual(set(view), self.running_keys | {"progress_summary", "report_progress"})
                    self.assertEqual(list(view)[:2], ["progress_summary", "report_progress"])
                    self.assertIs(view["report_progress"], True)
                    self.assertTrue(view["progress_summary"].endswith(" steps · checking tests"))
                    self.assertEqual(json.dumps(view).count("checking tests"), 1)
                else:
                    self.assertEqual(set(view), self.running_keys)
        self.finish(job, "monitor")

    def test_notifications_and_live_views(self):
        def watch(*args):
            # watch.py writes UTF-8 bytes directly; decode as UTF-8 on every platform.
            return subprocess.check_output([sys.executable, str(SERVER.with_name("watch.py")), *args],
                                           env=self.env, input=json.dumps({"cwd": str(self.repo)}),
                                           text=True, encoding="utf-8", timeout=3)

        job = self.start("monitor", model="fixture", effort="low")
        deadline = time.monotonic() + 5
        while True:
            self.assertLess(time.monotonic(), deadline)
            row = json.loads(watch("--json", "--once", job, "--workdir", str(self.repo)))["jobs"][0]
            if row.get("active_command"):
                break
            time.sleep(0.05)
        self.assertEqual(row["server_pid"], self.server.pid)
        self.assertEqual(row["last_note"], "checking tests")
        self.assertEqual(row["active_command"], "pytest -q")
        self.assertEqual(row["last_command"], "ls (exit 0)")
        self.assertNotIn("last:", row["progress_summary"])
        self.assertIn("active_command_seconds", row)
        self.assertEqual(set(self.snapshot(job)), self.running_keys)
        listed, = self.tool("list_codex_jobs")["jobs"]
        for detail in (listed, self.snapshot(job, include_progress=True), self.snapshot(job, after_progress=0)):
            for key in ("last_note", "active_command", "last_command", "model", "effort", "progress_events"):
                self.assertEqual(detail[key], row[key])
            self.assertIn("active_command_seconds", detail)
            self.assertIn("checking tests", detail["progress_summary"])
        line = watch("--statusline")
        self.assertIn("Codex (fixture/low) ·", line)
        self.assertIn("· checking tests", line)
        self.assertNotIn("pytest", line)
        self.assertIn("checking tests", watch("--once"))
        self.assertEqual(json.loads(watch("--once", "--json", "missing"))["jobs"], [])
        for name, args, token in (("get_codex_result", {"job_id": job}, 0),
                                  ("wait_codex_jobs", {"job_ids": [job]}, "batch")):
            request = self.send("tools/call", {"name": name, "arguments": {**args, "wait_seconds": 1},
                                               "_meta": {"progressToken": token}})
            reply = self.receive()
            self.assertEqual(reply["method"], "notifications/progress")
            self.assertEqual(reply["params"]["progressToken"], token)
            self.assertIn("checking tests", reply["params"]["message"])
            self.assertNotIn("pytest", reply["params"]["message"])
            self.assertEqual(self.receive()["id"], request)
        self.finish(job, "monitor")
        self.assertEqual(watch("--statusline"), "")
        self.assertFalse((self.root / "state/active.json").exists())

    def test_heartbeat_and_event_sequence(self):
        command = self.server_command_with_job_ids([], """
target = SimpleNamespace(events=[], result=None, job_id="job",
                         running_fields=lambda: {"elapsed_seconds": 1, "idle_seconds": 1, "progress_seq": 0})
progress = server.Progress([target], "poll")
start = progress.last
assert progress.update(start + 14) is None
assert progress.update(start + 16)["progress"] == 1
target.events.append({"seq": 5})
assert progress.update(start + 17)["progress"] == 2
assert progress.update(start + 31) is None
assert progress.update(start + 33)["progress"] == 3
""")
        result = subprocess.run(command, env=self.env, timeout=5, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_active_rows_publish_the_server_host(self):
        self.restart_server(self.server_command_with_job_ids(["a" * 12], """
server.ledger.host_pid = 31415
server.main()
"""))
        job = self.start("host")
        row, = json.loads((self.root / "state/active.json").read_bytes())["jobs"]
        self.assertEqual((row["server_pid"], row["host_pid"]), (self.server.pid, 31415))
        self.finish(job, "host")

    def test_multiple_servers_publish_and_remove_only_their_own_jobs(self):
        active = self.root / "state/active.json"
        first = self.start("owner")
        with subprocess.Popen([sys.executable, str(SERVER)], cwd=self.repo, env=self.env,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as other:
            request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": "start_codex", "arguments": {
                           "workdir": str(self.repo), "task": "foreign"}}}
            other.stdin.write(json.dumps(request) + "\n")
            other.stdin.flush()
            second = self.tool_data(json.loads(other.stdout.readline()))["job_id"]
            self.mock_invocation("foreign")
            rows = json.loads(active.read_bytes())["jobs"]
            self.assertCountEqual([row["server_pid"] for row in rows], [self.server.pid, other.pid])
            self.assertEqual(set(self.snapshot(second)), self.running_keys)
            other.communicate(timeout=6)
        self.assertEqual([row["job_id"] for row in json.loads(active.read_bytes())["jobs"]], [first])
        self.finish(first, "owner")
        self.assertFalse(active.exists())
        stale, = [row for row in rows if row["server_pid"] == other.pid]
        active.write_text(json.dumps({"jobs": [stale]}))
        view = subprocess.check_output([sys.executable, str(SERVER.with_name("watch.py")), "--statusline"],
                                       env=self.env, input=json.dumps({"cwd": str(self.repo)}).encode())
        self.assertEqual(view, b"")

    def test_ring_overflow_exposes_gap(self):
        job = self.start("overflow")
        (self.root / "overflow.burst").touch()
        deadline = time.monotonic() + 5
        while self.snapshot(job)["progress_seq"] < 232:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.05)
        deadline = time.monotonic() + 3
        while True:
            row, = json.loads((self.root / "state/active.json").read_bytes())["jobs"]
            if row["progress_seq"] >= 232:
                self.assertEqual(len(row["progress_events"]), 8)
                break
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.05)
        page = self.snapshot(job, after_progress=0)
        self.assertTrue(page["progress_truncated"])
        self.assertEqual((page["oldest_available_seq"], page["next_cursor"]), (33, 52))
        self.assertEqual(page["progress_events"][0]["seq"], 33)
        self.assertTrue(page["has_more"])
        self.finish(job, "overflow")

    def test_subdir_listing_and_recovery(self):
        make_repo(self.repo)
        sub = self.repo / "nested"
        sub.mkdir()
        job = self.start("nested", workdir=str(sub), ephemeral=True, model="fixture", effort="high")
        row, = self.tool("list_codex_jobs", workdir=str(self.repo))["jobs"]
        self.assertEqual((row["model"], row["effort"]), ("fixture", "high"))
        self.assertRegex(row["progress_summary"], r"^\d+s$")
        self.assertEqual(row["effective_workdir"], str(sub))
        final = self.finish(job, "nested")
        self.assertFalse(final["resumable"])
        self.assertTrue(final["ephemeral"])
        self.restart_server()
        self.assertEqual(self.snapshot(job), final)
        self.assertEqual(self.tool("list_codex_jobs", workdir=str(self.repo))["jobs"][0]["job_id"], job)

    def test_scope_audit_for_shell_writes(self):
        for task, edits in (("inside", ["src/a/file"]), ("outside", ["src/a/file", "src/ab/file"])):
            (self.root / (task + ".writes")).write_text(json.dumps(edits))
            job = self.start(task, mode="apply", write_scope=["src/a"])
            result = self.finish(job, task)
            self.assertCountEqual(result["files_changed"], [str(self.repo / p) for p in edits])
            if task == "inside":
                self.assertNotIn("scope_violations", result)
            else:
                self.assertEqual(result["scope_violations"], [str(self.repo / "src/ab/file")])

    def test_git_concurrency_advisory(self):
        make_repo(self.repo)
        launch = self.tool("start_codex", workdir=str(self.repo), task="heads-up", mode="apply",
                           allow_concurrent=True, write_scope=["new"])
        self.assertEqual(launch["warning"], "Git repository detected; prefer worktree:true for isolated parallel writes.")
        self.finish(launch["job_id"], "heads-up")

    def test_finished_ledger_survives_restart(self):
        make_repo(self.repo)
        preview = "x" * 120
        task = preview + " private prompt text\npersisted"
        (self.root / "persisted.writes").write_text('["src/allowed", "outside"]')
        job = self.start(task, mode="apply", write_scope=["src"], worktree=True)
        final = self.finish(job, "persisted")
        tree = self.root / "managed tree"
        self.assertEqual(final["worktree_path"], str(tree))
        self.assertEqual(final["scope_violations"], [str(tree / "outside")])
        self.assertCountEqual(final["files_changed"], [str(tree / p) for p in ("src/allowed", "outside")])
        record = self.root / "state" / (job + ".jsonl")
        if os.name == "posix":
            self.assertEqual(record.stat().st_mode & 0o777, 0o600)
            self.assertEqual(record.parent.stat().st_mode & 0o777, 0o700)
        contents = record.read_text()
        self.assertNotIn("private prompt text", contents)
        started, session, finished = map(json.loads, contents.splitlines())
        self.assertEqual([r["event"] for r in (started, session, finished)], ["started", "session", "finished"])
        self.assertEqual(started["task_preview"], preview)
        self.assertEqual(session["session_id"], final["session_id"])
        self.restart_server()
        self.assertEqual(self.snapshot(job, wait=55), final)
        self.assertEqual(self.tool("wait_codex_jobs", job_ids=[job])["jobs"], [final])
        rows = self.tool("list_codex_jobs", status="finished", workdir=str(self.repo))["jobs"]
        self.assertEqual([(r["job_id"], r["session_id"], r["task_preview"]) for r in rows],
                         [(job, final["session_id"], preview)])
        self.assertEqual(self.tool("list_codex_jobs", status="running")["jobs"], [])
        self.assertEqual(self.tool("cancel_codex", job_id=job), {**final, "already_finished": True})

    def server_command_with_job_ids(self, ids, program="server.main()"):
        bootstrap = '''import json
import sys
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, sys.argv[1])
import server
ids = iter(sys.argv[2:])
server.uuid = SimpleNamespace(uuid4=lambda: SimpleNamespace(hex=next(ids)))
'''
        return [sys.executable, "-c", bootstrap + program, str(SERVER.parent), *ids]

    def test_job_id_collision_in_memory(self):
        self.env["AGY_CODEX_STATE_DIR"] = "off"
        first, second = "111111111111", "222222222222"
        self.restart_server(self.server_command_with_job_ids([first, first, second]))
        self.assertEqual(self.start("first"), first)
        self.assertEqual(self.start("second"), second)
        self.assertEqual(self.finish(first, "first")["summary"], "first")
        self.assertEqual(self.finish(second, "second")["summary"], "second")

    def test_job_id_collision_across_servers_sharing_a_ledger(self):
        first, second = "111111111111", "222222222222"
        self.restart_server(self.server_command_with_job_ids([first]))
        self.assertEqual(self.start("first"), first)
        primary = self.root / "state" / (first + ".jsonl")
        (self.root / "second.finish").touch()
        command = self.server_command_with_job_ids([first, second], '''
launch = server.start_codex(str(Path.cwd()), "second")
print(json.dumps(server.get_codex_result(launch["job_id"], wait_seconds=5)))
''')
        process = subprocess.run(command, cwd=self.repo, env=self.env, timeout=10,
                                 capture_output=True, text=True, encoding="utf-8", check=True)
        result = json.loads(process.stdout)
        self.assertEqual((result["job_id"], result["summary"]), (second, "second"))
        self.assertEqual(self.snapshot(second), result)
        self.assertEqual(self.finish(first, "first")["summary"], "first")
        for job_id, task in ((first, "first"), (second, "second")):
            record = primary.with_name(job_id + ".jsonl")
            rows = [json.loads(line) for line in record.read_text().splitlines()]
            self.assertEqual([row["task_preview"] for row in rows if row["event"] == "started"], [task])
            self.assertEqual([row["result"]["summary"] for row in rows if row["event"] == "finished"], [task])

    @unittest.skipUnless(os.name == "posix", "Rename an open record")
    def test_job_keeps_writing_to_its_original_record(self):
        job_id = self.start("original")
        path = self.root / "state" / (job_id + ".jsonl")
        original = path.with_suffix(".old")
        path.rename(original)
        replacement = b'{"event":"started","task_preview":"different job"}\n'
        path.write_bytes(replacement)

        self.assertEqual(self.finish(job_id, "original")["summary"], "original")
        self.assertEqual(path.read_bytes(), replacement)
        final = json.loads(original.read_text().splitlines()[-1])
        self.assertEqual(final["result"]["summary"], "original")

    def write_stored(self, job, pid):
        record = self.root / "state" / (job + ".jsonl")
        started = {"event": "started", "job_id": job, "pid": pid, "workdir": str(self.repo),
                   "worktree": False, "selection": {"mode": "read"}, "task_preview": "preview"}
        record.write_text(json.dumps(started) + '\n{"event":"session","session_id":"saved"}\n')
        return record

    def test_interrupted_record_and_unsafe_ids(self):
        self.request("ping")
        child = subprocess.Popen([sys.executable, "-c", "pass"])
        child.wait()
        record = self.write_stored("crashed-job", child.pid)
        with record.open("ab") as stream:
            stream.write(b'{"event":"finished","res')
        self.restart_server()
        result = self.tool("get_codex_result", job_id="crashed-job", expect_error=True)
        self.assertEqual(result["status"], "interrupted")
        self.assertEqual(result["error"], "Previous MCP server exited before this job finished.")
        self.assertEqual((result["session_id"], result["task_preview"], result["workdir"]),
                         ("saved", "preview", str(self.repo)))
        self.assertIs(self.tool("cancel_codex", job_id="crashed-job")["already_finished"], True)
        self.write_stored("escape", child.pid).rename(self.root / "escape.jsonl")
        for name in ("../escape", "..", "a/../crashed-job", r"..\escape"):
            self.assertEqual(self.tool("get_codex_result", job_id=name, expect_error=True)["error"],
                             f"Unknown job: {name}")

    def test_external_job_can_be_polled_but_only_owner_can_cancel(self):
        self.request("ping")
        record = self.write_stored("external", os.getpid())
        self.assertEqual(self.snapshot("external", wait=1)["status"], "running")
        error = self.tool("cancel_codex", expect_error=True, job_id="external")
        self.assertIn("another active MCP server", error["error"])
        pending = self.send("tools/call", {"name": "wait_codex_jobs", "arguments": {
            "job_ids": ["external"], "wait_seconds": 55}})
        self.request("ping")
        with record.open("a") as stream:
            stream.write('{"event":"finished","result":{"status":"completed"},"elapsed_seconds":7}\n')
        reply = self.receive(timeout=3)
        self.assertEqual(reply["id"], pending)
        job = self.tool_data(reply)["jobs"][0]
        self.assertEqual((job["status"], job["elapsed_seconds"], job["session_id"]), ("completed", 7, "saved"))

    def test_ledger_directory_default_fallback_and_precedence(self):
        cache, legacy, primary = (self.root / name for name in ("cache", "legacy", "primary"))
        self.env["XDG_CACHE_HOME"] = str(cache)
        self.env.pop("AGY_CODEX_STATE_DIR")
        for current, old, expected in ((None, None, cache / "agy-codex/jobs"),
                                       (None, str(legacy), legacy), ("  ", str(legacy), legacy),
                                       (str(primary), str(legacy), primary)):
            with self.subTest(current=current, old=old):
                if current is not None:
                    self.env["AGY_CODEX_STATE_DIR"] = current
                if old is not None:
                    self.env["CODEX_EXECUTOR_STATE_DIR"] = old
                self.restart_server()
                job = self.start("location")
                self.finish(job, "location")
                self.assertTrue((expected / (job + ".jsonl")).is_file())

    def test_disabled_and_unwritable_ledger(self):
        self.env["AGY_CODEX_STATE_DIR"] = "OfF"
        self.restart_server()
        self.finish(self.start("disabled"), "disabled")
        self.assertEqual(list((self.root / "state").iterdir()), [])
        blocker = self.root / "regular-file"
        blocker.touch()
        self.env["AGY_CODEX_STATE_DIR"] = str(blocker / "jobs")
        self.restart_server()
        self.finish(self.start("memory"), "memory")
        self.stderr.seek(0)
        self.assertEqual(self.stderr.read().count(b"job ledger unavailable"), 1)

    def test_prune_keeps_latest_hundred_finished_and_running_records(self):
        self.request("ping")
        self.write_stored("active", os.getpid())
        for index in range(102):
            record = self.write_stored(f"history-{index}", os.getpid())
            with record.open("a") as stream:
                stream.write('{"event":"finished","result":{"status":"completed"}}\n')
            os.utime(record, (index + 1, index + 1))
        self.restart_server()
        rows = self.tool("list_codex_jobs")["jobs"]
        self.assertCountEqual([r["job_id"] for r in rows], ["active"] + [f"history-{i}" for i in range(2, 102)])

    @unittest.skipUnless(os.name == "posix", "POSIX signal handling")
    def test_sigterm_stops_live_codex(self):
        self.start("terminated")
        self.mock_invocation("terminated")
        self.server.terminate()
        self.server.wait(timeout=6)
        with (self.root / "terminated.lock").open("r+b") as handle:
            lock_file(handle)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--mock-codex"]:
        mock_codex(sys.argv[2:])
    else:
        unittest.main()
