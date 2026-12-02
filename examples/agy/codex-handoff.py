"""Load the AGY Codex skill for opted-in Antigravity (agy) conversations."""

import hashlib
import json
import os
import re
import sys
from pathlib import Path


SKILL_PATH = Path("skills/agy-codex/SKILL.md")
HEADING_PREFIX = "agy-codex 交接规则 ["
ESCAPED_PREFIX = json.dumps(HEADING_PREFIX, ensure_ascii=True)[1:-1]


def find_skill():
    explicit = (os.getenv("AGY_CODEX_SKILL_PATH", "").strip()
                or os.getenv("CODEX_EXECUTOR_SKILL_PATH", "").strip())
    plugin_root = os.getenv("PLUGIN_ROOT")
    candidates = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    if plugin_root:
        candidates.append(Path(plugin_root).expanduser() / SKILL_PATH)
    hook_dir = Path(__file__).resolve().parent
    if hook_dir.parts[-2:] == ("examples", "agy"):
        candidates.append(hook_dir.parent.parent / "SKILL.md")
    config = Path.home() / ".gemini/config"
    candidates.extend([config / "plugins/agy-codex" / SKILL_PATH, config / SKILL_PATH])
    return next((path for path in candidates if path.is_file()), None)


def strip_frontmatter(text):
    return re.sub(r"\A---\r?\n.*?^---(?:\r?\n|\Z)", "", text,
                  count=1, flags=re.MULTILINE | re.DOTALL)


def configure(event):
    if os.getenv("AGY_CODEX_HANDOFF") != "1" or event.get("invocationNum") != 0:
        return {}
    transcript_path = event.get("transcriptPath")
    if not isinstance(transcript_path, str) or not transcript_path:
        return {}
    transcript = Path(transcript_path).expanduser()

    skill = find_skill()
    if skill is None:
        return {}
    rules = strip_frontmatter(skill.read_bytes().decode("utf-8")).strip()
    revision = hashlib.sha256(rules.encode("utf-8")).hexdigest()[:12]
    heading = f"{HEADING_PREFIX}{revision}]"
    previous_heading = None
    try:
        with transcript.open(encoding="utf-8") as stream:
            for line in stream:
                if HEADING_PREFIX not in line and ESCAPED_PREFIX not in line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(record, dict) and record.get("type") == "SYSTEM_MESSAGE":
                    content = record.get("content")
                    if isinstance(content, str) and HEADING_PREFIX in content:
                        revision_text = content.partition(HEADING_PREFIX)[2]
                        previous_heading = HEADING_PREFIX + revision_text.partition("]")[0] + "]"
    except FileNotFoundError:
        pass

    if heading == previous_heading:
        return {}

    message = f"{heading}\n本条是当前安装的交接规则。\n\n{rules}"
    return {"injectSteps": [{"systemMessage": {"systemMessage": message}}]}


if __name__ == "__main__":
    print(json.dumps(configure(json.load(sys.stdin)), ensure_ascii=False))
