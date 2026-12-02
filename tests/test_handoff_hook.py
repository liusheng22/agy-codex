import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


HOOK_FILE = Path(__file__).resolve().parents[1] / "examples/agy/codex-handoff.py"
spec = importlib.util.spec_from_file_location("codex_handoff", HOOK_FILE)
hook = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hook)


class HandoffHookTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.skill = self.root / "explicit/SKILL.md"
        self.skill.parent.mkdir()
        self.skill.write_text("Review the changes.", encoding="utf-8")
        self.transcript = self.root / "conversation.jsonl"
        self.event = {"invocationNum": 0, "transcriptPath": str(self.transcript)}
        self.plugin = self.root / "plugin"
        self.repo = self.root / "repo"
        self.home = self.root / "user"
        for mocker in (
            patch.dict(os.environ, {"AGY_CODEX_HANDOFF": "1", "AGY_CODEX_SKILL_PATH": str(self.skill),
                                    "PLUGIN_ROOT": str(self.plugin)}, clear=True),
            patch.object(hook, "__file__", str(self.repo / "examples/agy/codex-handoff.py")),
            patch.object(Path, "home", return_value=self.home),
        ):
            mocker.start()
            self.addCleanup(mocker.stop)

    def message(self):
        return hook.configure(self.event)["injectSteps"][0]["systemMessage"]["systemMessage"]

    def test_frontmatter_boundaries_and_body_separators(self):
        for newline in ("\n", "\r\n"):
            with self.subTest(newline=newline):
                body = newline.join(("# Skill", "text---text", "---", "more"))
                text = newline.join(("---", "name: test", "---", body))
                self.skill.write_bytes(text.encode("utf-8"))
                message = self.message()
                self.assertTrue(message.endswith(body))
                self.assertNotIn("name: test", message)
        for text in ("First\n---\nbody\n---\nlast", "---\nmissing closing delimiter",
                     "---\nname: test\n--- trailing", " ---\nname: test\n---",
                     "---\rname: test\r---\rbody", "---\rname: test\n---\nbody"):
            with self.subTest(text=text):
                self.skill.write_bytes(text.encode("utf-8"))
                self.assertIn(text.strip(), self.message())

    def test_search_paths_in_order_and_missing_skill(self):
        config = self.home / ".gemini/config"
        relative = Path("skills/agy-codex/SKILL.md")
        paths = [self.skill, self.plugin / relative, self.repo / "SKILL.md",
                 config / "plugins/agy-codex" / relative, config / relative]
        for path in paths[1:]:
            path.parent.mkdir(parents=True)
            path.write_text("rules", encoding="utf-8")
        for path in paths:
            self.assertEqual(hook.find_skill(), path)
            path.unlink()
        self.assertIsNone(hook.find_skill())
        self.assertEqual(hook.configure(self.event), {})

    def test_copied_hook_uses_installed_skill(self):
        del os.environ["AGY_CODEX_SKILL_PATH"]
        config = self.home / ".gemini/config"
        installed = config / "plugins/agy-codex/skills/agy-codex/SKILL.md"
        installed.parent.mkdir(parents=True)
        installed.touch()
        (config.parent / "SKILL.md").write_text("Unrelated skill", encoding="utf-8")
        with patch.object(hook, "__file__", str(config / "agents/codex-handoff.py")):
            self.assertEqual(hook.find_skill(), installed)

    def test_explicit_path_fallback_and_precedence(self):
        legacy = self.root / "old-skill.md"
        legacy.touch()
        os.environ["CODEX_EXECUTOR_SKILL_PATH"] = str(legacy)
        self.assertEqual(hook.find_skill(), self.skill)
        del os.environ["AGY_CODEX_SKILL_PATH"]
        self.assertEqual(hook.find_skill(), legacy)
        os.environ["AGY_CODEX_SKILL_PATH"] = "  "
        self.assertEqual(hook.find_skill(), legacy)

    def test_deduplicate_latest_system_revision_and_reload_changes(self):
        message = self.message()
        self.assertTrue(message.startswith("agy-codex "))
        for escaped in (True, False):
            with self.subTest(escaped=escaped):
                self.transcript.write_text(json.dumps({"type": "SYSTEM_MESSAGE", "content": message},
                                                      ensure_ascii=escaped), encoding="utf-8")
                self.assertEqual(hook.configure(self.event), {})
        self.skill.write_text("---\nname: new-metadata\n---\nReview the changes.", encoding="utf-8")
        self.assertEqual(hook.configure(self.event), {})
        self.skill.write_text("Revised rules.", encoding="utf-8")
        revised = self.message()
        self.assertNotEqual(message.splitlines()[0], revised.splitlines()[0])
        with self.transcript.open("a", encoding="utf-8") as stream:
            stream.write("\n" + json.dumps({"type": "SYSTEM_MESSAGE", "content": revised}) + "\n")
        self.skill.write_text("Review the changes.", encoding="utf-8")
        self.assertEqual(self.message(), message)

    def test_filter_transcript_before_json_parsing(self):
        message = self.message()
        parts = ["noise", json.dumps({"type": "SYSTEM_MESSAGE", "content": "unrelated"}),
                 hook.HEADING_PREFIX + "invalid JSON", json.dumps({"type": "USER_MESSAGE", "content": message})]
        self.transcript.write_text("\n".join(parts), encoding="utf-8")
        with patch.object(hook.json, "loads", wraps=json.loads) as loads:
            self.assertEqual(self.message(), message)
            self.assertEqual([call.args[0].rstrip("\n") for call in loads.call_args_list], parts[2:])

    def test_disabled_and_later_invocations_skip_io(self):
        with patch.object(hook, "find_skill", side_effect=AssertionError("unexpected skill lookup")):
            with patch.dict(os.environ, {"AGY_CODEX_HANDOFF": "0"}):
                self.assertEqual(hook.configure(self.event), {})
            self.assertEqual(hook.configure(dict(self.event, invocationNum=1)), {})
            self.assertEqual(hook.configure({"invocationNum": 0}), {})


if __name__ == "__main__":
    unittest.main()
