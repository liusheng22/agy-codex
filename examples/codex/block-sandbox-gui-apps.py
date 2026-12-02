#!/usr/bin/env python3
"""Codex PreToolUse hook for GUI launches in restricted macOS executor jobs."""

import json
import os
import re
import shlex
import sys


MESSAGE = (
    "Blocked by agy-codex hook: launching a macOS GUI .app inside a restricted Seatbelt "
    "sandbox triggers SIGABRT (_RegisterApplication) and system crash dialogs. Skip browser/GUI "
    "launch in the sandbox and leave browser/WebGL verification to the host (or configure "
    "AGY_CODEX_APPLY_SANDBOX=danger-full-access if you explicitly want unsandboxed apply jobs)."
)
# Split at shell operators, preserving quoted arguments (including inline scripts).
SEGMENT = re.compile(r"""(?:(?<![^\s;&|])\#[^\n]*|[^;&|\n'"\\]|\\.|'[^']*'|"(?:[^"\\]|\\.)*")+""",
                     re.DOTALL)
LAUNCHERS = {"node", "python", "python3", "ruby", "perl", "sh", "zsh", "bash", "env",
             "timeout", "xargs", "osascript", "exec", "spawn", "execFile", "Popen", "subprocess"}
HEREDOC = re.compile(r"""(?<!<)<<-?[ \t]*(['"]?)([\w-]+)\1\s*$""")


def references_app(text):
    return ".app/contents/macos/" in text.replace("'", "").replace('"', "").lower()


def command_segments(command):
    """Keep literal heredoc input with its command instead of parsing it as shell code."""
    end = 0
    while segment := SEGMENT.search(command, end):
        piped = command[end:segment.start()].strip() == "|"
        source = segment.group().strip()
        end = segment.end()
        body = ""
        heredoc = HEREDOC.search(source)
        if heredoc and command[end:end + 1] == "\n":
            delimiter = re.compile(r"^\t*" + re.escape(heredoc[2]) + r"$", re.MULTILINE)
            close = delimiter.search(command, end + 1)
            body = command[end:close.start() if close else len(command)]
            end = close.end() if close else len(command)
        yield source, body, piped


def should_block_command(command):
    command = command.replace("\\\n", "")
    if not references_app(command) and "open" not in command.replace("'", "").replace('"', ""):
        return False
    pipeline_app = False
    for source, body, piped in command_segments(command):
        pipeline_app = references_app(source) or references_app(body) or (piped and pipeline_app)
        try:
            words = shlex.split(source, comments=True)
        except ValueError:
            continue
        while words and (re.match(r"^[A-Za-z_]\w*=", words[0])
                         or words[0] in ("command", "if", "then", "do", "!")):
            words.pop(0)
        if not words:
            continue
        executable = words[0].lstrip("(")
        name = os.path.basename(executable)
        if name == "open" and words[1:2] == ["-a"] and len(words) > 2:
            return True
        if name in ("sh", "bash", "zsh"):
            if body and should_block_command(body):
                return True
            if len(words) > 2 and words[1].startswith("-") and "c" in words[1]:
                if should_block_command(words[2]):
                    return True
        if not pipeline_app:
            continue
        if references_app(executable):
            return True
        # Also recognize the unquoted spelling of an Applications path containing spaces.
        if executable.startswith(("/Applications/", "~/Applications/")) and references_app(source):
            return True
        if name in LAUNCHERS:
            return True
    return False


def main():
    sandbox = os.environ.get("AGY_CODEX_SANDBOX", "").strip() or os.environ.get("CODEX_EXECUTOR_SANDBOX")
    if sys.platform != "darwin" or sandbox not in ("read-only", "workspace-write"):
        return 0
    try:
        payload = json.load(sys.stdin.buffer)
    except (ValueError, RecursionError):
        return 0
    if not isinstance(payload, dict) or payload.get("tool_name", "Bash") != "Bash":
        return 0
    tool_input = payload.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if isinstance(command, str) and command.strip() and should_block_command(command):
        print(MESSAGE, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
