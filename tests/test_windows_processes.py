import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

if __package__:
    from .git_fixture import lock_file
else:
    from git_fixture import lock_file


THIS_FILE = Path(__file__).resolve()
REPO = THIS_FILE.parents[1]


def wait_for_file(path, seconds):
    deadline = time.monotonic() + seconds
    while not path.is_file() and time.monotonic() < deadline:
        time.sleep(0.02)
    if not path.is_file():
        raise RuntimeError(f"Test process did not write {path.name}.")


def run_descendant():
    with Path("descendant.lock").open("w+b") as handle:
        lock_file(handle)
        Path("descendant.ready").touch()
        deadline = time.monotonic() + 12
        while not Path("finish").exists() and time.monotonic() < deadline:
            time.sleep(0.02)


def run_mock_codex():
    sys.stdin.read()
    with subprocess.Popen([sys.executable, str(THIS_FILE), "--descendant"]) as descendant:
        wait_for_file(Path("descendant.ready"), 5)
        print('{"type":"thread.started","thread_id":"windows-job"}', flush=True)
        descendant.wait(timeout=13)


def run_detached_server(operation):
    import ctypes

    sys.path.insert(0, str(REPO))
    from scripts import server

    get_console_window = ctypes.windll.kernel32.GetConsoleWindow
    get_console_window.restype = ctypes.c_void_p
    if get_console_window():
        raise RuntimeError("The test server unexpectedly has a console.")
    job = server.start_codex(str(Path.cwd()), "check local files", timeout=6 if operation == "timeout" else None)
    job_id = job["job_id"]
    progress = server.get_codex_result(job_id, wait_seconds=5, after_progress=0)
    if progress.get("session_id") != "windows-job":
        raise RuntimeError(f"The test process did not report a session: {progress}")
    if operation == "cancel":
        result = server.cancel_codex(job_id)
    else:
        result = server.get_codex_result(job_id, wait_seconds=12)
    print(json.dumps(result), flush=True)


@unittest.skipUnless(os.name == "nt", "native Windows taskkill")
class WindowsProcessIntegrationTests(unittest.TestCase):
    def run_task(self, operation, status):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            launcher = root / "fake-codex.cmd"
            launcher.write_text(f'@"{sys.executable}" "{THIS_FILE}" --mock-codex %*\n', encoding="utf-8")
            env = {k: v for k, v in os.environ.items() if not k.startswith(("AGY_CODEX_", "CODEX_EXECUTOR_"))}
            env.update(AGY_CODEX_BIN=str(launcher), AGY_CODEX_STATE_DIR="off", PYTHONUTF8="1")
            try:
                result = subprocess.run(
                    [sys.executable, str(THIS_FILE), "--detached-server", operation], cwd=root,
                    env=env, capture_output=True, encoding="utf-8", timeout=30, creationflags=subprocess.CREATE_NO_WINDOW,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                row = json.loads(result.stdout)
                self.assertEqual(row["status"], status, row)
                with (root / "descendant.lock").open("r+b") as handle:
                    lock_file(handle)
            finally:
                (root / "finish").touch()

    def test_cancel_without_console_terminates_descendants(self):
        self.run_task("cancel", "cancelled")

    def test_timeout_terminates_descendants(self):
        self.run_task("timeout", "timeout")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--descendant"]:
        run_descendant()
    elif sys.argv[1:2] == ["--mock-codex"]:
        run_mock_codex()
    elif sys.argv[1:2] == ["--detached-server"]:
        run_detached_server(sys.argv[2])
    else:
        unittest.main()
