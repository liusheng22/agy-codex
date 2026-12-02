import importlib.util
import json
import os
import stat
import subprocess
import sys
import unittest
from pathlib import Path


HOOK = Path(__file__).resolve().parents[1] / "examples/codex/block-sandbox-gui-apps.py"
spec = importlib.util.spec_from_file_location("gui_hook", HOOK)
hook = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hook)

BINARY = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
QUOTED = "/Applications/'Google Chrome.app'/Contents/MacOS/'Google Chrome'"
DIRECT = f"'{BINARY}' --headless=new"
NODE = f"node - <<'NODE'\nconst {{spawn}} = require('child_process');\nspawn('{BINARY}', []);\nNODE"
PYTHON = f"""python3 -c "import subprocess; subprocess.Popen(['{BINARY}'])" """


class GuiHookTests(unittest.TestCase):
    def invoke(self, raw, sandbox="workspace-write", platform="darwin", expected=0, legacy=None):
        env = os.environ.copy()
        env.pop("AGY_CODEX_SANDBOX", None)
        env.pop("CODEX_EXECUTOR_SANDBOX", None)
        if sandbox is not None:
            env["AGY_CODEX_SANDBOX"] = sandbox
        if legacy is not None:
            env["CODEX_EXECUTOR_SANDBOX"] = legacy
        command = [sys.executable, str(HOOK)]
        if platform != sys.platform:
            bootstrap = "import runpy, sys; sys.platform = sys.argv[1]; runpy.run_path(sys.argv[2], run_name='__main__')"
            command = [sys.executable, "-c", bootstrap, platform, str(HOOK)]
        result = subprocess.run(command, input=raw, capture_output=True, text=True, env=env, timeout=5)
        self.assertEqual(result.returncode, expected, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual(result.stderr, hook.MESSAGE + "\n" if expected == 2 else "")

    def test_direct_indirect_and_open(self):
        for command in (DIRECT, BINARY + " --headless", QUOTED, NODE, PYTHON, 'open -a "Google Chrome"'):
            with self.subTest(command=command):
                self.assertTrue(hook.should_block_command(command))
                self.invoke(json.dumps({"tool_name": "Bash", "tool_input": {"command": command}}),
                            expected=2)
        self.invoke(json.dumps({"tool_input": {"command": DIRECT}}), sandbox="read-only", expected=2)
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(HOOK.stat().st_mode), 0o755)

    def test_shell_boundaries_and_other_bundles(self):
        binary = "~/Applications/Editors/Example.app/Contents/MacOS/Editor"
        for operator in (";", "&&", "||", "|", "\n"):
            for launch in (binary, "open -a Safari"):
                with self.subTest(operator=operator, launch=launch):
                    self.assertTrue(hook.should_block_command(f"test -x {binary} {operator} {launch}"))
        for launcher in ("ruby", "perl", "sh", "zsh", "bash", "env", "timeout", "xargs", "osascript"):
            with self.subTest(launcher=launcher):
                self.assertTrue(hook.should_block_command(f"{launcher} {binary}"))

    def test_path_inspection_and_search_text(self):
        for prefix in ("ls -d", "stat", "file", "readlink", "rg", "grep", "which", "command -v", "test -x"):
            command = f"{prefix} {QUOTED}"
            with self.subTest(command=command):
                self.assertFalse(hook.should_block_command(command))
                self.invoke(json.dumps({"tool_input": {"command": command}}))
        self.assertFalse(hook.should_block_command("rg 'something; open -a Safari' ."))
        self.assertFalse(hook.should_block_command(f"""rg "spawn('{BINARY}')" ."""))
        self.assertFalse(hook.should_block_command(f"node --version && stat {QUOTED}"))

    def test_pipeline_input_and_literal_shell_text(self):
        self.assertTrue(hook.should_block_command(f"printf '%s\\n' {QUOTED} | xargs -I@ @ --headless"))
        self.assertTrue(hook.should_block_command("bash <<'SH'\nopen -a Safari\nSH"))
        self.assertTrue(hook.should_block_command("""sh -c 'open -a "Google Chrome"'"""))
        self.assertFalse(hook.should_block_command("cat <<'TEXT'\nopen -a Safari\nTEXT"))
        self.assertFalse(hook.should_block_command("# Example; open -a Safari"))

    def test_activation_gate(self):
        payload = json.dumps({"tool_input": {"command": NODE}})
        for platform, sandbox in (("darwin", None), ("darwin", ""), ("darwin", "danger-full-access"),
                                  ("linux", "read-only"), ("linux", "workspace-write")):
            with self.subTest(platform=platform, sandbox=sandbox):
                self.invoke(payload, platform=platform, sandbox=sandbox)

    def test_sandbox_marker_fallback_and_precedence(self):
        payload = json.dumps({"tool_input": {"command": DIRECT}})
        for primary, legacy, expected in ((None, "read-only", 2), ("  ", "read-only", 2),
                                          ("danger-full-access", "read-only", 0),
                                          ("read-only", "danger-full-access", 2)):
            with self.subTest(primary=primary, legacy=legacy):
                self.invoke(payload, sandbox=primary, legacy=legacy, expected=expected)

    def test_malformed_or_unrelated_input(self):
        for raw in ("{", "[]", "null", "{}", '{"tool_input":null}', '{"tool_input":[]}',
                    '{"tool_input":{"command":2}}', '{"tool_input":{"command":"  "}}',
                    json.dumps({"tool_name": "Read", "tool_input": {"command": DIRECT}})):
            with self.subTest(raw=raw):
                self.invoke(raw)


if __name__ == "__main__":
    unittest.main()
