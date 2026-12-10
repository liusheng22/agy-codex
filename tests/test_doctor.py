import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
with mock.patch.object(sys, "path", [str(ROOT), *sys.path]):
    from scripts import doctor


class CredentialTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.config = self.root / "config.toml"
        patcher = mock.patch.dict(doctor.os.environ, {"CODEX_HOME": str(self.root)}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_login_state_labels_discard_raw_output(self):
        fragment = "secret-fragment-fixture"
        for code, output, method, status in (
            (0, "Logged in using ChatGPT", "chatgpt", "detected"),
            (0, f"API key configured - {fragment}", "api-key", "detected"),
            (0, f"Logged in using an API key - {fragment}", "api-key", "detected"),
            (0, "Logged in using workload identity", "workload-identity", "detected"),
            (0, "Logged in using personal access token", "personal-access-token", "detected"),
            (0, "Logged in using Amazon Bedrock API key", "bedrock-api-key", "detected"),
            (1, "Not logged in", "unknown", "not-logged-in"),
            (1, "Logged in using ChatGPT", "unknown", "unknown"),
            (0, "unrecognized wrapper message", "unknown", "unknown"),
        ):
            with self.subTest(output=output):
                result = subprocess.CompletedProcess([], code, stdout=f"Warning: {fragment}\n{output}\n")
                with mock.patch.object(doctor.subprocess, "run", return_value=result) as probe:
                    credentials = doctor.credential_state("fixture-codex")
                self.assertEqual(probe.call_args.args[0], ("fixture-codex", "login", "status"))
                self.assertEqual(probe.call_args.kwargs["stderr"], subprocess.STDOUT)
                self.assertEqual(credentials["method"], method)
                self.assertEqual(credentials["login_status"], status)
                self.assertNotIn(fragment, json.dumps(credentials))

    def test_auth_file_and_environment_are_indicators(self):
        (self.root / "auth.json").write_text('{"token":"synthetic"}', encoding="utf-8")
        for name in ("CODEX_API_KEY", "OPENAI_API_KEY"):
            for key, present in (("", False), ("   ", False), ("synthetic", True)):
                with self.subTest(name=name, key=key), mock.patch.dict(doctor.os.environ, {name: key}):
                    credentials = doctor.credential_state(None)
                    self.assertIs(credentials["auth.json"], True)
                    self.assertIs(credentials[name], present)
                    self.assertEqual(credentials["method"], "unknown")
                    self.assertEqual(credentials["login_status"], "unknown")

    @unittest.skipIf(doctor.tomllib is None, "TOML parsing requires Python 3.11")
    def test_provider_detection_parses_toml_without_using_profiles(self):
        profiles = '[profiles.work]\nmodel_provider = "provider-from-profile"\n'
        providers = '[model_providers."provider-with-dash"]\nenv_key = \'AGY_TEST_PROVIDER_KEY\'\n'
        self.config.write_text("model_provider = 'provider-with-dash'\n" + profiles + providers,
                               encoding="utf-8")
        with mock.patch.dict(doctor.os.environ, AGY_TEST_PROVIDER_KEY="synthetic-key"):
            credentials = doctor.credential_state(None)
        self.assertEqual(credentials["config_status"], "parsed")
        self.assertEqual(credentials["provider"], "provider-with-dash")
        self.assertEqual(credentials["env_key"], "AGY_TEST_PROVIDER_KEY")
        self.assertTrue(credentials["env_key_set"])
        self.assertEqual(credentials["method"], "unknown")
        self.assertNotIn("synthetic-key", json.dumps(credentials))

        self.config.write_text(profiles + providers, encoding="utf-8")
        self.assertIsNone(doctor.credential_state(None)["provider"])

    def test_config_on_python_without_tomllib_is_reported_as_unavailable(self):
        self.config.write_text('model_provider = "custom"', encoding="utf-8")
        with mock.patch.object(doctor, "tomllib", None):
            credentials = doctor.credential_state(None)
        self.assertIs(credentials["config.toml"], True)
        self.assertEqual(credentials["config_status"], "parser-unavailable")
        self.assertIsNone(credentials["provider"])

    @unittest.skipIf(doctor.tomllib is None, "TOML parsing requires Python 3.11")
    def test_invalid_config_produces_no_partial_provider_detection(self):
        self.config.write_text('model_provider = "custom"\n[model_providers.', encoding="utf-8")
        credentials = doctor.credential_state(None)
        self.assertEqual(credentials["config_status"], "invalid")
        self.assertIsNone(credentials["provider"])
