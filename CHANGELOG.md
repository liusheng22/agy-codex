# Changelog

## v2.9.0

- Fixed status lines showing another agy window's jobs. On macOS and Linux, the status line matches the agy process that launched the MCP server, including older jobs with only a server PID. Directory fallback respects Git checkout boundaries. Missing, invalid or timed-out pipe input now leaves the line empty. Use `--all` for a labeled global view or `--workdir PATH` for one directory.
- Normal running polls now return only the job ID, status, elapsed and idle seconds, event sequence and any nonzero changed-file count. This applies to single jobs, batches and jobs owned by another server. Launch replies omit the initial time-only summary.
- Enable global `report_progress` with `agy-codex-config set --report-progress` for one summary per running job and a short chat update on new stages. It defaults to `false` and reloads on each poll. The status line, watch, job list, MCP progress notifications and diagnostics retain their progress information.
- Raised the global `max_wait_seconds` ceiling to 1800 seconds. The default remains 55 seconds for clients with a 60-second timeout. See the [agy setup guide](examples/agy-cli-setup.md) for client timeout considerations.

## v2.8.0

- The status line now shows and counts only current workspace jobs by default. Use `--all` for a global count and a labeled fallback to another project. Without a workspace, all jobs count. POSIX readers wait up to 50 ms for delayed or split stdin JSON. Share `AGY_CODEX_STATE_DIR` and any custom `AGY_CODEX_CONFIG` with the MCP server to keep jobs and `show_steps` in sync.
- The status line now shows a spinner, parallel job count and available model/effort. It fits wide text to `terminal_width`, prefers stage notes over commands and marks quiet periods from 30 seconds. Event counts are hidden by default. Enable them globally with `agy-codex-config set --show-steps` or `"show_steps": true` in the user JSON. Changes apply on the next refresh.
- Integrated the interactive agy 1.5.30 status line. Set `statusLine` to `{"type":"command","command":"agy-codex-statusline","enabled":true,"stack_with_default":true}` for the Python package. The [native plugin example](examples/agy-cli-setup.md) uses the installed script. The line prefers current workspace jobs, shows the active count for parallel jobs and stays silent when idle.
- Added hot-reloaded user and project settings, per-field sources and `agy-codex-config`. Linked worktrees inherit repository rules.
- Added local progress summaries, command and stage previews, usage metadata, MCP progress tokens and a shared live view for `agy-codex-watch` and `agy-codex-statusline`.
- Audited all observed paths before limiting file lists to 200. Concurrent write checks now include additional roots. Managed read jobs report attributable worktrees.
- Added cursor gap reporting, batch failure groups, recovery context, option-like session ID rejection and project diagnostics with directory and sandbox checks.

## v2.7.0

- Execution limits are resolved per job: `start_codex.timeout` wins, otherwise `AGY_CODEX_TIMEOUT` or `CODEX_EXECUTOR_TIMEOUT`. An invalid value now fails fast and names the variable instead of raising later during execution.
- Start and terminal responses report `timeout_seconds` and `timeout_source`. A timeout error states the limit and its source, reminds `apply` jobs to inspect partial edits, and points to `session_id` for resuming.
- The concurrency guard compares Git worktree roots, so two subdirectories of one checkout can no longer run in-place writes in parallel. Rejections return `blocking_job_id` and a machine-readable `reason` (`blocking_job_unscoped`, `write_scope_required`, `write_scope_overlap`, `concurrent_write_requires_opt_in`).
- macOS: stopping a process group that only holds zombies retries instead of raising `PermissionError`.
- `agy-codex-doctor` reports the default execution limit and fails when the configured value is invalid.

## v2.6.2

- Package summary: `pyproject.toml` description now matches the coordination-first positioning used by the README and the MCP Registry. PyPI and directory listings read this field. No code changes.

## v2.6.1

- Registry metadata fix: `server.json` description shortened to the registry's 100-character limit, so the tagged publish workflow can validate. No code changes.

## v2.6.0

- `mode: review` runs `codex exec review` against uncommitted changes, a base branch or a single commit, so git computes the diff and Codex only reviews it. `review_custom: true` sends free-form review instructions instead of a Git scope.
- `task` is optional for Git-scoped reviews. A scoped review records the text as a description and returns `review_note` in the job event.
- Windows: cancellation writes a cooperative cancel file and falls back to an absolute `taskkill /T /F`, verifies that the process tree actually stopped, and reports `cleanup_failed` when it cannot. CI adds a `windows-latest` runner.
- Added the `agy-codex-doctor` console command. Doctor identifies the credential method (ChatGPT login, API key, workload identity, personal access token, Bedrock, auth file) without printing raw output, and detects `exec review` support.
- README: coordination-first positioning, a "Code review with Codex" section, FAQ, and badges for mcpservers.org and mcprush.

## v2.5.1

- Added MCP tool annotations to all five tools (`title`, `readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`), so hosts can show accurate permission hints and directory checks pass.
- README carries the M8ven Trust Index badge after publisher verification.

## v2.5.0

- Published to PyPI as `agy-codex`, with the `agy-codex-mcp` console command. `pip install agy-codex` or `uvx agy-codex-mcp` runs the stdio server without cloning the repository; the native plugin install keeps using the bundled `scripts/` copy.
- Added `server.json` and the README `mcp-name` ownership marker for the Official MCP Registry.
- Added `.github/workflows/publish-mcp.yml`: version tags publish the registry entry with GitHub OIDC, without a device code or long-lived token.
- Package modules now import relatively when installed, with the direct `scripts/*.py` execution path unchanged.

## v2.4.1

- Bundled `agents/codex-orchestrator.md`: a `codex-orchestrator` agent that plans in Antigravity and hands implementation or review to Codex. It appears in `agy agents` after install and works with `agy --agent codex-orchestrator`. This packages the existing example; no tool or protocol changes.
- Marketplace metadata: added `$schema`, shortened the description to 154 characters, and scaled the bundled logo to 128×128.
- README and agent copy use Antigravity for the product and reserve Gemini for the model layer.

## v2.4.0

- The wait window is configurable from a user config file at `~/.config/agy-codex/config.json` (`max_wait_seconds`), outside the plugin directory so upgrades preserve it. The config file takes precedence; `AGY_CODEX_MAX_WAIT` applies when the file has no value. `doctor.py` reports the effective value and its source, `initialize` returns `max_wait_seconds`, and over-limit errors explain how to change the setting.
- README rewritten around the native-plugin workflow: planning and acceptance stay in Antigravity, implementation is handed to Codex automatically, and Codex's quota carries the heavy work. Docs slimmed with a contents list; macOS GUI notes condensed to the example.

## v2.3.0

- Publicly released as **AGY Codex (`agy-codex`)** for Antigravity (`agy`). The plugin and MCP server use the new name. Configuration now uses `AGY_CODEX_*` variables, with backward-compatible `CODEX_EXECUTOR_*` fallbacks when the corresponding new variable is unset or blank. To recover jobs from the old default cache, point `AGY_CODEX_STATE_DIR` at the existing jobs directory.
- Added the operator-only `AGY_CODEX_APPLY_SANDBOX` setting. `apply` defaults to `workspace-write` and accepts an explicit `danger-full-access` opt-in. `read` always uses `read-only`. The doctor reports the effective setting and unsandboxed jobs record it in responses and the ledger.
- Starting GUI app bundles in restricted macOS sandboxes can trigger `SIGABRT` in `_RegisterApplication` and open crash dialogs. New sessions receive a prompt to leave GUI verification to the host (layer 1). Matching command exits add the deduplicated `macos_sandbox_gui_app_crash` warning (layer 3).
- Added an optional Bash `PreToolUse` hook (layer 2) at `examples/codex/block-sandbox-gui-apps.py`. It is inactive outside restricted macOS executor jobs. Merge it into the user-level `~/.codex/hooks.json`. Codex exec ignores untrusted project `.codex/hooks.json` files. Substitute the script's absolute path and retain any existing hooks such as RTK.
  With codex-cli 0.172.0, `codex exec` silently skips the new hook until you approve the updated `~/.codex/hooks.json` once in an interactive `codex` session (Codex records approval under `~/.codex/.hook-trust/`).

```json
{
  "hooks": {
    "PreToolUse": [{
      "matcher": "Bash",
      "hooks": [
        {"type": "command", "command": "\"/absolute/path/to/agy-codex/examples/codex/block-sandbox-gui-apps.py\""},
        {"type": "command", "command": "rtk hook codex"}
      ]
    }]
  }
}
```

## v2.2.0

- Fixed launches with an explicit workdir after an in-place plugin upgrade removes the server's original working directory.
- Apply-mode `files_changed` includes shell writes from Git or directory snapshots, with `worktree_path` when a managed worktree can be identified. `files_changed_complete: false` flags unavailable or truncated scans.
- Concurrent in-place writers can declare disjoint `write_scope` paths. Terminal results report `scope_violations` and flag shared-directory snapshots with `files_changed_shared_workdir`. Git checkouts with a HEAD commit advise using worktrees for parallel writes.
- Added per-job `<job_id>.jsonl` records under `CODEX_EXECUTOR_STATE_DIR` for recovery after an MCP restart or `agy --resume`. Clients can recover finished results, interrupted jobs and saved session IDs. Set the variable to `off` or `none` to use memory only.

## v2.1.0

- `get_codex_result` now waits for completion by default. Running replies report elapsed time and available progress and file counts. Use `include_progress: true` for recent events and file paths, or keep using `after_progress` for incremental updates.
- Added `wait_codex_jobs` to wait for the first or all completions in one request. Both polling tools share a scheduler and leave request workers available.
- The default and maximum wait per call are now 55 seconds. Set `CODEX_EXECUTOR_MAX_WAIT` to configure both from 1 to 300 seconds.
- Updated host guidance for quiet polling, optional lightweight supervision, primary-model review and compacting between milestones.

## v2.0.0

- Added an agy plugin that installs the skill and its MCP server together, alongside the standalone skill and manual stdio installation.
- Added `cancel_codex` and `list_codex_jobs`. Polling now exposes an incremental window of up to 20 progress events and the file paths reported by Codex.
- Made new Codex sessions persistent by default. Use `session_id` for a follow-up job or `ephemeral: true` for one-off work.
- Added image attachments, managed Git worktrees and additional workspace directories. Independent read-only jobs can share a directory. In-place writers have a concurrency guard and an explicit override.
- Added `CODEX_EXECUTOR_BIN` for selecting the executable and `scripts/doctor.py` for diagnosing the local installation.
- Added English and Simplified Chinese installation, handoff and recovery guides.

## v1.0.0

- Introduced the standalone handoff skill, local Codex launcher and stdio MCP server with `start_codex` and `get_codex_result`.
- Supported read-only reviews and workspace edits with per-job selection of model, reasoning effort, profile and timeout.
- Reported job status, the latest progress event and the final summary. Sessions ran in ephemeral mode and each directory admitted one active job per server.
- Included examples for agy project rules, a reusable agent and a conversation-resume hook.
