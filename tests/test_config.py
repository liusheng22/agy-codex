import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

if __package__:
    from .git_fixture import make_repo
else:
    from git_fixture import make_repo

ROOT = Path(__file__).resolve().parents[1]
with mock.patch.object(sys, "path", [str(ROOT), *sys.path]):
    from scripts import config


class ConfigTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.repo = self.root / "group" / "repo"
        self.repo.mkdir(parents=True)
        self.path = self.root / "settings.json"
        env = mock.patch.dict(os.environ, {"AGY_CODEX_CONFIG": str(self.path),
                                          "HOME": str(self.root), "USERPROFILE": str(self.root),
                                          "GIT_CEILING_DIRECTORIES": str(self.root)})
        env.start()
        self.addCleanup(env.stop)
        for key in list(os.environ):
            if key.startswith(("AGY_CODEX_", "CODEX_EXECUTOR_")) and key != "AGY_CODEX_CONFIG":
                del os.environ[key]

    def write(self, **settings):
        self.path.write_text(json.dumps(settings), encoding="utf-8")

    def test_sources_and_invalid_fields(self):
        forbidden = dict.fromkeys(("apply_sandbox", "bin", "state_dir", "config", "add_dirs",
                                   "allow_concurrent", "mode", "unknown"), "ignored")
        os.environ.update(AGY_CODEX_MAX_WAIT=" ", CODEX_EXECUTOR_MAX_WAIT=" 74 ",
                          AGY_CODEX_MODEL=" primary ", CODEX_EXECUTOR_MODEL="legacy",
                          CODEX_EXECUTOR_PROFILE=" local ")
        self.write(max_wait_seconds=1801, **forbidden, projects={
            str(self.repo): {**forbidden, "max_wait_seconds": 10, "effort": "invalid", "timeout": True}})
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            settings = config.resolve_settings(self.repo)
        for key in (*forbidden, "max_wait_seconds", "timeout", "effort"):
            self.assertIn(key, errors.getvalue())
            self.assertNotIn(key, settings.keys() & forbidden.keys())
        self.assertEqual((settings["max_wait_seconds"], settings["max_wait_source"]),
                         (74, "CODEX_EXECUTOR_MAX_WAIT"))
        self.assertEqual((settings["model"], settings["model_source"]), ("primary", "AGY_CODEX_MODEL"))
        self.assertEqual(settings["profile"], "local")
        self.assertEqual(settings["timeout_seconds"], 0)
        self.assertIsNone(settings["effort"])
        os.environ.update(AGY_CODEX_CONFIG=" ", CODEX_EXECUTOR_CONFIG=f" {self.path} ")
        self.assertEqual(config.config_path(), self.path)

    def test_max_wait_bounds(self):
        self.assertEqual(config.resolve_max_wait(), (55, "default"))
        self.assertEqual(config.MAX_WAIT_LIMIT, 1800)
        for value in (1, 301, 1800):
            self.write(max_wait_seconds=value)
            self.assertEqual(config.resolve_max_wait(), (value, str(self.path)))
        for value in (True, 0, 1801, 1800.0, "1800"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                config.validate("max_wait_seconds", value)

    def test_report_progress_is_a_global_json_boolean(self):
        self.assertFalse(config.report_progress_enabled())
        self.assertTrue(config.report_progress_enabled({"report_progress": True}))
        for value in (0, 1, "true", "false", [], None):
            with self.subTest(value=value), contextlib.redirect_stderr(io.StringIO()) as errors:
                self.write(report_progress=value, projects={str(self.repo): {"report_progress": True}})
                row = config.resolve_settings(self.repo)
                self.assertIs(row["report_progress"], False)
                self.assertEqual(row["report_progress_source"], "default")
                self.assertFalse(config.report_progress_enabled())
                self.assertIn("Invalid or unsupported setting: report_progress", errors.getvalue())
                self.assertIn("Unsupported setting: report_progress", errors.getvalue())
        self.write(report_progress=True)
        self.assertTrue(config.report_progress_enabled())
        self.assertFalse(config.report_progress_enabled({}))
        self.path.write_text("{")
        self.assertFalse(config.report_progress_enabled())

    def test_show_steps_is_a_global_json_boolean(self):
        self.assertFalse(config.show_steps_enabled())
        for value in (0, 1, "true", "false", [], None):
            with self.subTest(value=value), contextlib.redirect_stderr(io.StringIO()) as errors:
                self.write(show_steps=value, projects={str(self.repo): {"show_steps": True}})
                row = config.resolve_settings(self.repo)
                self.assertIs(row["show_steps"], False)
                self.assertEqual(row["show_steps_source"], "default")
                self.assertFalse(config.show_steps_enabled())
                self.assertIn("show_steps", errors.getvalue())
        self.write(show_steps=True, projects={str(self.repo): {"show_steps": False}})
        with contextlib.redirect_stderr(io.StringIO()) as errors:
            row = config.resolve_settings(self.repo)
        self.assertIs(row["show_steps"], True)
        self.assertIn("show_steps", errors.getvalue())
        self.assertEqual(row["show_steps_source"], str(self.path))
        self.assertTrue(config.show_steps_enabled())

    def test_specificity_and_linked_worktree(self):
        make_repo(self.repo, {"sub/file": "test"})
        linked = self.root / "linked"
        subprocess.run(["git", "worktree", "add", "--detach", str(linked)], cwd=self.repo,
                       check=True, capture_output=True)
        rules = {"~/group/*": {"effort": "low", "timeout": 2},
                 "~/group/re*": {"effort": "medium"}, "~": {"timeout": 3},
                 "~/group": {"timeout": 4}, str(self.repo): {"model": "fixture", "timeout": 5}}
        self.write(profile="global", projects=rules)
        for path in (self.repo, self.repo / "sub", linked / "sub"):
            row = config.resolve_settings(path)
            self.assertEqual((row["model"], row["effort"], row["profile"], row["timeout_seconds"]),
                             ("fixture", "medium", "global", 5))
            self.assertEqual(row["model_source"], "project:" + str(self.repo))
            self.assertEqual(row["profile_source"], str(self.path))
            self.assertEqual(config.resolve_settings(path, timeout=0)["timeout_source"], "timeout")
        self.write(projects={"~/group/**": {"profile": "tree"}, "~/group/*": {"timeout": 4}})
        nested = self.repo.parent / "other" / "child"
        nested.mkdir(parents=True)
        row = config.resolve_settings(nested)
        self.assertEqual((row["timeout_seconds"], row["profile"]), (0, "tree"))

    def test_cli_validation_and_atomic_edits(self):
        def cli(*args, code=0):
            result = subprocess.run([sys.executable, str(ROOT / "scripts/config.py"), *args],
                                    capture_output=True, text=True, check=False)
            self.assertEqual(result.returncode, code, result.stderr)
            return result.stdout

        cli("set", "--timeout", "7", "--max-wait", "98")
        defaults = json.loads(cli("show", "--json"))
        self.assertIs(defaults["report_progress"], False)
        self.assertEqual(defaults["report_progress_source"], "default")
        for flag, expected, key in (("--report-progress", True, "report_progress"),
                                    ("--no-report-progress", False, "report-progress")):
            cli("set", flag)
            report = json.loads(cli("show", "--json"))
            self.assertIs(report["report_progress"], expected)
            self.assertEqual(report["report_progress_source"], str(self.path))
            cli("unset", key)
            self.assertNotIn("report_progress", json.loads(self.path.read_bytes()))
            cli("set", "--workdir", str(self.repo), flag, code=2)
            cli("unset", "--workdir", str(self.repo), key, code=2)
        cli("set", "--report-progress", "--no-report-progress", code=2)
        self.assertEqual(json.loads(cli("show", "--json"))["show_steps_source"], "default")
        for flag, expected, key in (("--show-steps", True, "show_steps"), ("--no-show-steps", False, "show-steps")):
            cli("set", flag)
            report = json.loads(cli("show", "--json"))
            self.assertIs(report["show_steps"], expected)
            self.assertEqual(report["show_steps_source"], str(self.path))
            cli("unset", key)
            self.assertNotIn("show_steps", json.loads(self.path.read_bytes()))
        cli("set", "--workdir", str(self.repo), "--show-steps", code=2)
        cli("set", "--show-steps", "--no-show-steps", code=2)
        cli("set", "--workdir", "~/group/*", "--profile", "work", "--effort", "low")
        before = self.path.read_bytes()
        for args in (("--timeout", "-1"), ("--effort", "bad"), ("--max-wait", "0"),
                     ("--max-wait", "1801"), ("--workdir", "~/group/*", "--max-wait", "99"), ("--model", " ")):
            cli("set", *args, code=2)
        cli("unset", "unknown", code=2)
        self.assertEqual(self.path.read_bytes(), before)
        row = json.loads(cli("show", "--workdir", str(self.repo), "--json"))
        self.assertEqual((row["max_wait_seconds"], row["timeout_seconds"], row["profile"]), (98, 7, "work"))
        cli("unset", "--workdir", "~/group/*", "effort")
        cli("unset", "--workdir", "~/group/*")
        cli("unset", "max_wait_seconds")
        self.assertEqual(json.loads(self.path.read_bytes()), {"timeout": 7})
        self.assertEqual(list(self.repo.iterdir()), [])
        self.path.write_text("{")
        cli("set", "--model", "fixture", code=2)
        self.assertEqual(self.path.read_text(), "{")
