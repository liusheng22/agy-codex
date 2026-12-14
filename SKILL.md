---
name: agy-codex
description: Delegate implementation or read-only review to the local Codex CLI from Antigravity (agy). Use when the user asks for Codex or the project enables handoff; handle pure questions and plans locally. 用户指定 Codex 或项目启用交接时，把实施或只读审查交给本机 Codex CLI；纯问答和仅要方案由当前会话处理。
---

# AGY Codex for Antigravity (`agy`)

## Prepare the handoff

When the user asks for implementation, announce the handoff and call `start_codex` in the same turn; do not end the turn after only announcing it.

Use the user's language for the task, progress reports and final result. Include the authorized goal, relevant files, constraints and runnable acceptance checks. Use `read` for a general read-only task, `review` for a code review of the working tree, a base branch or one commit (`review_base` / `review_commit`), and `apply` for authorized changes. For screenshots, pass readable local image paths in `images` and explain in `task` what Codex should examine or reproduce.

Before editing a Git repository, check `git status --short` and `git worktree list`. Identify existing edits and dependencies. A new worktree starts from a commit. Account for any uncommitted inputs the task needs.

Resolve `model`, `effort`, `profile` and `timeout` per field from explicit arguments, matching user `config.json` projects, global settings, then environment. Linked worktrees inherit main-repository rules. Use `agy-codex-config show --workdir DIR` to check sources. Keep configuration outside the project.
Only the operator sets `AGY_CODEX_APPLY_SANDBOX` in the executor environment. When an `AGY_CODEX_*` setting is unset or blank, its `CODEX_EXECUTOR_*` alias is used. `apply` defaults to `workspace-write` and can opt into `danger-full-access`. `read` always uses `read-only`.

- Run independent `read` jobs in parallel in the same directory. Read jobs have no concurrency limit.
- For independent Git edits, use `worktree: true`. Inspect each returned `worktree_path` before integrating and testing the changes together.
- For concurrent in-place `apply` jobs (including shared `add_dirs`), plan disjoint `write_scope` lists for every writer before starting the first. Include generated outputs and pass `allow_concurrent: true` on concurrent launches. If a running writer has no declared scope, wait or use a separate Git worktree.
- A single Codex task can use native subagents if its environment supports them. Specify independent scopes and have the parent Codex session collect, integrate and verify their work.

## Start, monitor and recover

Call `start_codex` with an absolute `workdir` and the chosen `mode`. Supply a self-contained `task` for `read`, `apply` or `review_custom: true`. For Git-scoped reviews, omit `task` and use `mode: review` for uncommitted changes, `review_base` for a base branch or `review_commit` for a single commit. To send custom review instructions, use `review_custom: true` and describe the scope in `task`. Pass `model`, `effort`, `profile` and `timeout` when specified. Omitting `timeout` inherits the configured execution limit. Use `add_dirs` for additional directories the task needs. Keep the returned `job_id`. Sessions persist by default. Use `ephemeral: true` for a one-off job, or `worktree: true` for a separate worktree in `read` or `apply`.

For normal polling, call `get_codex_result` with only `job_id`. Reserve `include_progress` and `after_progress` for diagnostics. On `running` without `report_progress: true`, stay completely silent. Skip analysis and progress updates. Let `statusLine` or `agy-codex-watch` show live progress. With `report_progress: true`, post one short line in the user's language in the main conversation only when `progress_summary` shows a substantive new stage. Ignore timer and counter changes. Never repeat a waiting message. In either case immediately call `get_codex_result` again in the same turn until the job ends. The poll window defaults to 55 seconds. Changes to global `max_wait_seconds` take effect on the next call.

For parallel jobs, call `wait_codex_jobs` with only `job_ids`. Apply the same reporting rule per job. It wakes on the first completion. Continue with `running_job_ids`, or pass `wait_all: true` to wait for all jobs within the window.

For suspected stalls, compare `idle_seconds`, `progress_seq`, `active_command_seconds` and `last_note`. Inspect raw events with `wait_seconds: 0` and `include_progress: true` or run `agy-codex-watch --once`. Reserve `after_progress` for incremental diagnostics because any new event wakes the poll. Advance with `next_cursor` when present, otherwise `last_progress.seq`.

After `/compact`, an MCP restart or `agy --resume`, use `list_codex_jobs` and `get_codex_result` to recover the job from its persisted `<job_id>.jsonl` record. If the result is `timeout` or `interrupted`, inspect partial work. Submit a new job with the saved `session_id`, effective workdir and remaining task. Set a suitable `timeout` when needed. `AGY_CODEX_STATE_DIR` selects the ledger directory.

Use `cancel_codex` when the user stops the task or continued execution would compound a known mistake. Confirm the final status and inspect partial edits.

For a launch, registration or CLI capability failure, run `agy-codex-doctor` for a Python package installation or `python3 scripts/doctor.py` from the bundled executor. If the installed Codex CLI lacks native review support, update Codex or send a `read` task with explicit review instructions.

## Verify and follow up

In the default restricted sandboxes, especially on macOS, keep Chrome and other GUI apps on the host. Verify rendered pages and WebGL in the host browser and pass screenshots via `images` for follow-up.

On hosts such as Antigravity (`agy`) with a fast, lightweight subagent, you may delegate dispatch, polling and evidence collection, including running agreed tests and gathering `git diff --stat` and relevant diff snippets. The primary model must follow the reporting rule above, plan the work, inspect critical diffs and behavior, and decide final acceptance.

Read the files and diff hunks needed for the decision. Avoid repeat full-file reads before and after Codex. Between independent milestones, use `/compact` or start a fresh conversation.

Inspect `files_changed` and any `scope_violations` in the returned `worktree_path` or original directory. Apply results include shell writes from Git or directory snapshots. `files_changed_complete: false` signals a missing or truncated scan. With `files_changed_shared_workdir: true`, verify which writer made each edit.

Check critical diffs, commands and behavior against the acceptance criteria. Confirm review findings against source. To resume a `read` or `apply` task, pass the saved `session_id`, effective workdir, mode and concrete failure to `start_codex`. Verify the fix and report outstanding gaps in the user's language.
