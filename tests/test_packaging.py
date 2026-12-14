import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class PackagingTests(unittest.TestCase):
    def test_plugin_manifest(self):
        manifest = json.loads((ROOT / "plugin.json").read_text(encoding="utf-8"))
        for field, value in {"name": "agy-codex", "displayName": "AGY Codex",
                             "license": "MIT", "category": "Developer Tools"}.items():
            self.assertEqual(manifest[field], value)
        self.assertEqual(manifest["logo"], "assets/logo.svg")
        self.assertTrue((ROOT / manifest["logo"]).is_file())
        self.assertEqual(manifest["author"], {"name": "liusheng22", "url": "https://github.com/liusheng22"})
        for field in ("homepage", "repository"):
            self.assertEqual(manifest[field], "https://github.com/liusheng22/agy-codex")
        self.assertIn("Antigravity plugin", manifest["description"])
        self.assertIn("Codex CLI", manifest["description"])
        self.assertEqual(manifest["keywords"], ["antigravity", "agy", "gemini", "codex", "mcp",
                                                "orchestrator", "code-review", "git-worktree"])
        prompts = manifest["suggestedPrompts"]
        self.assertIsInstance(prompts, list)
        self.assertTrue(prompts)
        self.assertTrue(all(isinstance(item, str) and item.strip() for item in prompts))

    def test_mcp_stdio_entrypoint(self):
        config = json.loads((ROOT / "mcp_config.json").read_text(encoding="utf-8"))
        self.assertEqual(list(config["mcpServers"]), ["agy-codex"])
        server = config["mcpServers"]["agy-codex"]
        self.assertEqual(server["command"], "python3")
        self.assertEqual(server["args"], ["${PLUGIN_ROOT}/scripts/server.py"])
        script = Path(server["args"][0].replace("${PLUGIN_ROOT}", str(ROOT)))
        self.assertTrue(script.is_file())

    def test_standalone_server_version_matches_manifest(self):
        manifest = json.loads((ROOT / "plugin.json").read_text(encoding="utf-8"))
        request = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                   "params": {"protocolVersion": "2025-03-26"}}
        with tempfile.TemporaryDirectory() as directory:
            install_dir = Path(directory)
            shutil.copy2(ROOT / "SKILL.md", install_dir)
            shutil.copytree(ROOT / "scripts", install_dir / "scripts")
            result = subprocess.run(
                [sys.executable, str(install_dir / "scripts/server.py")],
                input=json.dumps(request) + "\n", cwd=install_dir,
                env={**os.environ, "AGY_CODEX_STATE_DIR": "off"},
                capture_output=True, text=True, timeout=10,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["result"]["serverInfo"],
                         {"name": manifest["name"], "version": manifest["version"]})

    def test_bundled_orchestrator_agent(self):
        agent = ROOT / "agents" / "codex-orchestrator.md"
        text = agent.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("---\n"))
        front = text.split("---", 2)[1]
        self.assertIn("name: codex-orchestrator", front)
        self.assertIn("skills:", front)
        self.assertIn("skills/agy-codex", front)
        for prompt in (text, (ROOT / "SKILL.md").read_text(encoding="utf-8")):
            for phrase in ("report_progress: true", "progress_summary", "statusLine", "same turn",
                           "include_progress", "after_progress"):
                self.assertIn(phrase, prompt)

    def test_plugin_skill_matches_standalone_copy(self):
        skill = ROOT / "SKILL.md"
        native = ROOT / "skills/agy-codex/SKILL.md"
        self.assertEqual(skill.read_bytes(), native.read_bytes())
        self.assertLessEqual(len(skill.read_bytes().splitlines()), 50)
        self.assertEqual(skill.read_bytes().splitlines()[:2], [b"---", b"name: agy-codex"])
        self.assertIn(b"Antigravity (agy)", skill.read_bytes().splitlines()[2])


class DoctorTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.private_value = "test-only-value-that-must-stay-private"
        config = self.root / ".codex"
        config.mkdir()
        (config / "auth.json").write_text(json.dumps({"token": self.private_value}), encoding="utf-8")
        (config / "config.toml").write_text(f'api_key = "{self.private_value}"', encoding="utf-8")
        self.env = {name: os.environ[name] for name in ("SystemRoot", "COMSPEC", "PATHEXT")
                    if name in os.environ}
        self.env.update(HOME=str(self.root), USERPROFILE=str(self.root), PATH=str(self.root),
                        MOCK_PYTHON=sys.executable, PYTHONUTF8="1", OPENAI_API_KEY=self.private_value)

    def executable(self, name, body):
        script = self.root / (name + ".py")
        script.write_text("import os, sys\n" + body, encoding="utf-8")
        if os.name == "nt":
            launcher = self.root / (name + ".cmd")
            launcher.write_text(f'@"%MOCK_PYTHON%" "%~dp0{script.name}" %*\n', encoding="utf-8")
        else:
            launcher = self.root / name
            launcher.write_text(f'#!/bin/sh\nexec "$MOCK_PYTHON" "{script}" "$@"\n', encoding="utf-8")
            launcher.chmod(0o755)
        return launcher

    def run_doctor(self, expected_status, *flags):
        result = subprocess.run([sys.executable, str(ROOT / "scripts/doctor.py"), "--json", *flags],
                                env=self.env, capture_output=True, text=True, timeout=10)
        self.assertNotIn(self.private_value, result.stdout + result.stderr)
        self.assertEqual(result.returncode, expected_status, result.stdout + result.stderr)
        report = json.loads(result.stdout)
        self.assertIs(report["ok"], expected_status == 0)
        self.assertIsInstance(report["checks"], dict)
        return report

    def test_successful_diagnosis_redacts_credentials(self):
        codex = self.executable("fake-codex", '''if sys.argv[1:] == ["--version"]:
    print("codex-cli 1.2.3")
elif sys.argv[1:] == ["exec", "--help"]:
    print("--json --sandbox --worktree resume --image")
else:
    sys.exit(1)
''')
        self.env["AGY_CODEX_BIN"] = str(codex)
        self.executable("agy", '''if sys.argv[1:] == ["--version"]:
    print("1.5.0")
elif sys.argv[1:] == ["plugin", "list", "--json"]:
    print('[{"name":"agy-codex"}]')
elif sys.argv[1:] == ["mcp", "list"]:
    print("agy-codex", os.environ["OPENAI_API_KEY"])
else:
    sys.exit(1)
''')
        checks = self.run_doctor(0)["checks"]
        self.assertEqual(checks["codex"]["version"], "1.2.3")
        self.assertEqual(checks["codex"]["apply_sandbox"], "workspace-write")
        for flag in ("--json", "--sandbox", "--worktree", "resume", "--image"):
            self.assertIs(checks["codex"]["features"][flag], True)
        for field in ("auth.json", "config.toml", "OPENAI_API_KEY"):
            self.assertIs(checks["credentials"][field], True)
        self.assertTrue(all(checks["agy"]["registration"].values()))

    def test_workspace_diagnostic_and_plugin_registration(self):
        self.env["AGY_CODEX_BIN"] = str(self.executable("cli", 'print("1.0.0 --json --sandbox")'))
        self.executable("agy", """if sys.argv[1:] == ["--version"]:
    print("1.0.0")
elif sys.argv[1:3] == ["plugin", "list"]:
    print('[{"name":"agy-codex"}]')
""")
        self.env["AGY_CODEX_APPLY_SANDBOX"] = "danger-full-access"
        self.env["TMPDIR"] = str(self.root)
        self.env["AGY_CODEX_STATE_DIR"] = str(self.root / "cli.py/jobs")
        path = self.root / "global.json"
        self.env["AGY_CODEX_CONFIG"] = str(path)
        path.write_text(json.dumps({"projects": {str(self.root): {"effort": "high"}}}))
        report = self.run_doctor(0, "--workdir", str(self.root))
        checks = report["checks"]
        self.assertEqual(checks["config"]["effort_source"], "project:" + str(self.root))
        self.assertTrue(checks["directories"]["temp"]["writable"])
        self.assertFalse(checks["directories"]["ledger"]["writable"])
        self.assertIn("danger-full-access", str(report["advice"]))
        self.assertIn("optional", str(report["advice"]))

    def test_doctor_binary_fallback_and_precedence(self):
        legacy = self.executable("legacy-codex", 'print("1.0.0 --json --sandbox")')
        primary = self.executable("primary-codex", 'print("2.0.0 --json --sandbox")')
        self.env["CODEX_EXECUTOR_BIN"] = str(legacy)
        for value, expected in ((None, legacy), ("  ", legacy), (str(primary), primary)):
            with self.subTest(value=value):
                if value is not None:
                    self.env["AGY_CODEX_BIN"] = value
                self.assertEqual(self.run_doctor(0)["checks"]["codex"]["path"], str(expected))

    def test_doctor_reports_effective_apply_sandbox_even_without_codex(self):
        for raw, expected in (("danger-full-access", "danger-full-access"), ("invalid", "workspace-write")):
            with self.subTest(raw=raw):
                self.env["AGY_CODEX_APPLY_SANDBOX"] = raw
                self.assertEqual(self.run_doctor(1)["checks"]["codex"]["apply_sandbox"], expected)

    def test_doctor_reports_wait_window_from_config_and_env(self):
        config = self.root / ".config" / "agy-codex" / "config.json"
        config.parent.mkdir(parents=True)
        config.write_text('{"max_wait_seconds": 120}', encoding="utf-8")
        self.env["AGY_CODEX_MAX_WAIT"] = "80"
        self.env["CODEX_EXECUTOR_TIMEOUT"] = "1800"
        limits = self.run_doctor(1)["checks"]["limits"]
        self.assertEqual(limits["max_wait_seconds"], 120)
        self.assertIn("config.json", limits["source"])
        self.assertEqual((limits["timeout_seconds"], limits["timeout_source"]), (1800, "CODEX_EXECUTOR_TIMEOUT"))
        config.unlink()
        self.env["AGY_CODEX_TIMEOUT"] = "0"
        limits = self.run_doctor(1)["checks"]["limits"]
        self.assertEqual(limits["max_wait_seconds"], 80)
        self.assertEqual(limits["source"], "AGY_CODEX_MAX_WAIT")
        self.assertEqual((limits["timeout_seconds"], limits["timeout_source"]), (0, "AGY_CODEX_TIMEOUT"))

    def test_doctor_rejects_invalid_execution_timeout_with_working_codex(self):
        codex = self.executable("fake-codex", 'print("1.0.0 --json --sandbox")')
        self.env["AGY_CODEX_BIN"] = str(codex)
        self.env["AGY_CODEX_TIMEOUT"] = self.private_value
        report = self.run_doctor(1)
        limits = report["checks"]["limits"]
        self.assertIsNone(limits["timeout_seconds"])
        self.assertEqual(limits["timeout_source"], "AGY_CODEX_TIMEOUT")
        self.assertTrue(any("AGY_CODEX_TIMEOUT must be" in advice for advice in report["advice"]))

    def test_pypi_and_registry_metadata(self):
        manifest = json.loads((ROOT / "plugin.json").read_text(encoding="utf-8"))
        version = manifest["version"]
        changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertEqual(changelog.splitlines()[2], f"## v{version}")
        server = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
        self.assertEqual(server["name"], "io.github.liusheng22/agy-codex")
        self.assertEqual(server["version"], version)
        self.assertEqual(server["packages"][0]["identifier"], "agy-codex")
        self.assertEqual(server["packages"][0]["version"], version)
        self.assertIn(f"<!-- mcp-name: {server['name']} -->",
                      (ROOT / "README.md").read_text(encoding="utf-8"))
        pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('name = "agy-codex"', pyproject)
        self.assertIn('agy-codex-mcp = "agy_codex.server:main"', pyproject)
        self.assertIn('agy-codex-doctor = "agy_codex.doctor:main"', pyproject)
        self.assertIn('agy-codex-config = "agy_codex.config:main"', pyproject)
        self.assertIn('agy-codex-watch = "agy_codex.watch:main"', pyproject)
        self.assertIn('agy-codex-statusline = "agy_codex.watch:statusline"', pyproject)

    def test_missing_codex_exits_one_with_json(self):
        report = self.run_doctor(1)
        self.assertFalse(report["checks"]["codex"]["path"])
        self.assertTrue(report["advice"])


if __name__ == "__main__":
    unittest.main()
