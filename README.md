English | [简体中文](README.zh-CN.md)

# AGY Codex

**Antigravity + Codex bridge.** Plan and accept in Antigravity (`agy`); hand implementation and code review to your local Codex CLI as tracked jobs you can wait on, cancel, and resume after a restart.

<!-- mcp-name: io.github.liusheng22/agy-codex -->

[![M8ven Score](https://m8ven.ai/badge/mcp/liusheng22/agy-codex)](https://m8ven.ai/mcp/liusheng22/agy-codex?s=readme)
[![liusheng22/agy-codex MCP server](https://glama.ai/mcp/servers/liusheng22/agy-codex/badges/score.svg)](https://glama.ai/mcp/servers/liusheng22/agy-codex)
[![Listed on mcpservers.org](https://mcpservers.org/badge.svg)](https://mcpservers.org/servers/liusheng22/agy-codex)
[![AGY Codex MCP on mcprush](https://mcprush.com/badge/agy-codex-mcp/compact.svg)](https://mcprush.com/to/agy-codex-mcp?ref=badge)

> Codex is getting dumb but the quota is huge. Antigravity is great but the quota is never enough. Why choose? Run both.

Once installed you keep working in Antigravity. Every handoff becomes a job: Antigravity writes the task, your local Codex CLI runs it, and the result comes back with an ID — wait on one or many, cancel it, or reopen it after a restart. Planning and acceptance stay with you, and the long edits and the review pass stop breaking your flow.

**Contents**: [Why](#why-agy-codex-exists) · [How it works](#how-it-works) · [Requirements](#requirements) · [Install](#install) · [Handoff example](#antigravity-agy-full-handoff-example) · [Code review](#code-review-with-codex) · [Parallel jobs](#parallel-jobs-in-the-same-directory) · [Token use](#controlling-host-token-use) · [Tool reference](#tool-reference) · [FAQ](#faq) · [Troubleshooting](#recovery-and-troubleshooting)

![Example workflow in Antigravity CLI showing two parallel Codex jobs and the final test results](assets/agy-codex-demo.gif)

## Why AGY Codex exists

Antigravity is good at planning, research and acceptance. Codex is better at long implementation runs and a skeptical review pass. The friction is the handoff itself: another window, a task you have to explain twice, a run that may or may not still be alive.

AGY Codex turns each handoff into a job. It wraps `codex exec --json` as a local MCP service: start a job, wait for one or several, cancel it, and read the persisted result after a restart. Planning and acceptance stay in Antigravity, and Codex uses your existing provider and model configuration.

## How it works

```mermaid
flowchart LR
    U[User] <--> C["Antigravity (agy) or another MCP client"]
    S[SKILL.md] -. handoff instructions .-> C
    C <-->|MCP over stdio| M[scripts/server.py]
    M <-->|job process and events| E[scripts/execute.py]
    E <-->|prompt and JSONL events| X[Codex CLI]
    X <--> W[Workspace or Git worktree]
```

The client sends a self-contained task and an absolute project directory. In v2.2.0 the MCP server tracks each `job_id` in memory and saves a per-job `<job_id>.jsonl` record. Codex uses its local credentials, provider and model configuration. A persistent Codex `session_id` lets a later job continue the conversation.

## Requirements

| Component | Supported use | Versions checked locally |
| --- | --- | --- |
| Python | 3.9+ with the standard library | 3.9.6 and 3.14.6 |
| Codex CLI | Configured for local use, with `exec --json` and `--sandbox`. Resume, images and managed worktrees require the corresponding CLI features. | `codex-cli 0.172.0` |
| Antigravity (`agy`) CLI | Required for the native plugin and the `agy` commands below. Other MCP stdio clients can use the standalone server. | `agy 1.5.21` |
| Operating system | The test workflow includes Linux, macOS and native Windows. For POSIX behavior on Windows, run the client, Python and Codex together in WSL. | macOS |

## Installation

### Option A — Native Antigravity (`agy`) plugin

Install the plugin from GitHub; it installs the skill and registers the MCP server together.

```sh
agy plugin install https://github.com/liusheng22/agy-codex
agy plugin list
```

Optionally validate first with `agy plugin validate --strict https://github.com/liusheng22/agy-codex`. To install from a local clone, run `agy plugin install "$PWD"` in the clone. If you previously registered the server manually, remove it with `agy mcp remove` to avoid duplicate tools, then open a new agy conversation in your project.

### Option B — standalone skill and manual MCP registration

Keep the root `SKILL.md` and its entire `scripts/` directory together. Run the following from this repository to install them under agy's default user skill directory and register the server from that copy. The plugin install uses `skills/agy-codex/SKILL.md`; the root copy serves standalone installs and direct drops, and CI keeps the two identical.

```sh
skill_dir="$HOME/.gemini/config/skills/agy-codex"
mkdir -p "$skill_dir"
cp SKILL.md "$skill_dir/"
cp -R scripts "$skill_dir/"
agy mcp add agy-codex python3 "$skill_dir/scripts/server.py"
agy mcp list
```

For another skill-enabled platform, put the same bundle in its skill directory. For a client that accepts `mcpServers`, merge the following entry into its MCP settings and replace the script path with the absolute path to your copy. Clients with a different configuration format need the same stdio command and arguments.

```json
{
  "mcpServers": {
    "agy-codex": {
      "command": "python3",
      "args": ["/absolute/path/to/agy-codex/scripts/server.py"]
    }
  }
}
```

Restart or reload the client after changing its configuration. Optional examples cover project-wide handoff rules, a reusable agy agent and a conversation-resume hook. [Project rule](examples/agy-project-rule.md) (Chinese) · [agy setup](examples/agy-cli-setup.md) (Chinese)

The plugin also ships a `codex-orchestrator` agent: after installation it appears in `agy agents`, and `agy --agent codex-orchestrator` keeps planning in Antigravity while Codex executes. For manual installs, use `examples/agy/codex-orchestrator.md` instead.

### Option C — PyPI package (any MCP client)

Install the stdio server as a Python package (Python 3.9+). The plugin and standalone installs above keep using their bundled `scripts/` copy; this option is for other MCP clients or for running without cloning the repository.

```sh
pip install agy-codex
# or run without installing:
uvx --from agy-codex agy-codex-mcp
```

Point the client at the `agy-codex-mcp` command:

```json
{"mcpServers": {"agy-codex": {"command": "agy-codex-mcp"}}}
```

### Claude Code

From the project you want to work on, register the standalone server with local project scope. Replace the script path with the absolute path to your installed copy.

```sh
claude mcp add --scope local --transport stdio agy-codex -- \
  python3 /absolute/path/to/agy-codex/scripts/server.py
claude mcp list
```

After `agy-codex` shows as connected, open Claude Code in that project and ask it to send a read-only review to AGY Codex, wait for the job, and verify the findings against the files.

### Verify the installation

After installing the Python package, run `agy-codex-doctor` or `agy-codex-doctor --json`. From a source checkout or standalone skill installation, run the bundled script.

```sh
python3 scripts/doctor.py
python3 scripts/doctor.py --json
```

The JSON report includes `ok` and `checks`. A zero exit code means the Python and core Codex checks passed. Look at individual checks for optional CLI features and agy integration. Reading provider settings from `config.toml` requires Python 3.11 or newer. In the client, check that `start_codex`, `get_codex_result`, `wait_codex_jobs`, `cancel_codex` and `list_codex_jobs` are available. The conversation below exercises the connection and model access.

## A complete handoff in Antigravity (`agy`)

Open agy in an empty temporary directory. The example shows the messages and tool arguments the client would use. Substitute the directory printed by `pwd` and IDs from the actual tool replies.

```sh
demo_dir="$(mktemp -d)"
cd "$demo_dir"
pwd
agy
```

1. **User** — “`/agy-codex` Use Codex to create `check.txt` containing exactly `ok` followed by a newline. Read it back and verify the contents.”
2. **Client** calls `start_codex` with `{"workdir":"/absolute/path/to/demo","task":"Create check.txt containing exactly ok followed by a newline, then verify it.","mode":"apply"}` and saves the returned `job_id`.
3. **Client** calls `get_codex_result` with `{"job_id":"JOB_ID"}`. It waits quietly for completion for up to 55 seconds by default. If the job is still `running`, repeat the call. For an on-demand progress report, add `"wait_seconds":0` and `"include_progress":true`.
4. **Client**, after `completed`, reads the summary and verifies with `printf 'ok\n' | cmp - check.txt` from the demo directory. **Reply after that check succeeds** — “Codex created `check.txt`. Its contents match `ok` followed by one newline.”
5. **User** — “Continue in that Codex session. Explain how you checked the file.” **Client** calls `start_codex` again with the same `workdir`, the new `task`, `mode: "read"` and the previous result's `session_id`. It polls the **new** `job_id` and relays the explanation.

For a screenshot review, add `"images":["/absolute/path/to/checkout.png"]` and name what to inspect in the task, such as a clipped button at a given screen width. The image files must be readable on the machine running Codex.

## Parallel jobs in one directory

| Work | How to run it |
| --- | --- |
| Independent reviews | Start multiple `mode: "read"` jobs on the same `workdir`. Each can run alongside an apply job. Pass their IDs together to `wait_codex_jobs`. |
| Independent Git changes | Use a repository with at least one commit. Set `mode: "apply"` and `worktree: true` for each job. Review each returned `worktree_path` before integration. If several trees appear and events cannot identify the job's tree, inspect the worktrees manually. |
| In-place edits | Give every writer disjoint `write_scope` paths before starting the first job. Include generated files and test outputs. Set `allow_concurrent: true` on each additional launch. If a running writer has no declared scope, wait for it to finish or use a separate Git worktree. Jobs that all omit a scope retain the previous opt-in behavior. |
| One task with independent parts | If the local Codex configuration supports native subagents, ask one Codex job to delegate specific parts and verify the combined result. The MCP client tracks the parent job. |

The concurrency guard is local to one MCP server and treats subdirectories of a Git worktree as the same checkout. A given `session_id` can only have one active job on that server, including read-only jobs. Wait for the current turn to finish before resuming it.

When the concurrency guard rejects a write, the response includes `blocking_job_id` and `reason`. An opt-in or missing-scope error can be retried with the requested parameters. If the active job lacks a scope or its scope overlaps yours, wait, use a separate Git worktree, or choose a genuinely disjoint scope where possible.

## Controlling host token usage

Poll a single job with just its ID. For several jobs, call `wait_codex_jobs` once and pass only `running_job_ids` on the next call. Use `wait_all: true` when the next step needs every result. Request detailed events only for a live update or a suspected stall.

On hosts such as agy, a lightweight subagent can dispatch jobs, poll quietly, run agreed tests and gather `git diff --stat` and key diff snippets. The primary model retains planning, inspects critical diffs and behavior, and makes the final acceptance decision. Avoid rereading entire files. Use `/compact` or start a fresh conversation between independent milestones.

## Code review with Codex

`mode: review` runs `codex exec review` in the read-only sandbox. Include an absolute `workdir` in each call.

| Goal | Call |
| --- | --- |
| Review staged, unstaged and untracked changes | `mode: "review"` |
| Review against a base branch | `mode: "review"`, `review_base: "main"` |
| Review one commit | `mode: "review"`, `review_commit: "<sha>"` |
| Review a scope described in the instructions | `mode: "review"`, `review_custom: true`, `task: "Review the uncommitted changes, focusing on error handling."` |

The Git scopes take an optional `task` as a job description. When supplied, `review_note` explains that Codex did not receive it as instructions. Custom review takes a nonempty `task` and cannot be combined with either Git scope field.

Use the installation diagnostic to check review support. If your Codex CLI lacks the native review command or flags, update Codex or use `mode: "read"` with explicit review instructions.

## Tool reference

| Tool | Arguments | Result and use |
| --- | --- | --- |
| `start_codex` | Required `workdir` and mode-specific arguments below. | Starts a job and returns its `job_id`. |
| `get_codex_result` | `job_id`, optional `wait_seconds` (0 up to the configured wait window, 55 by default — see [Environment](#environment)), `include_progress` (default `false`), `after_progress` (integer ≥ 0) | By default, waits for completion or expiry. A running reply gives ID, status, elapsed time and, when available, session ID, latest event sequence and kind, and changed-file count. A terminal reply includes launch parameters, result and reported file paths. `include_progress: true` adds up to 20 recent events and any reported paths. A cursor also wakes on new events and returns up to 20 events after it. Advance the cursor to `last_progress.seq`. |
| `wait_codex_jobs` | Nonempty `job_ids`, optional `wait_seconds` (same limits), `wait_all` and `include_progress` (both default `false`) | Waits until any listed job finishes, all finish with `wait_all: true`, or the window expires. Returns `all_done`, finished and running IDs, and one snapshot per distinct ID in input order. Check individual statuses for failures, cancellations and timeouts. |
| `cancel_codex` | `job_id` | Stops a running job. A repeated call on a finished job returns its result with `already_finished: true`. Inspect partial edits after cancellation. |
| `list_codex_jobs` | Optional `status` (`all` by default, `running` or `finished`), optional absolute `workdir` | Lists live and persisted jobs with their IDs, statuses, working directories and task previews. Use a listed ID to inspect its result. |

`start_codex` accepts the following fields.

| Field | Meaning |
| --- | --- |
| `workdir` | Absolute path to an existing project directory. |
| `task` | Required nonempty instructions for `read`, `apply` and custom review. Optional description for a Git-scoped review. |
| `mode` | `read` (default) and `review` use `read-only`. `apply` defaults to `workspace-write`. |
| `review_base`, `review_commit`, `review_custom` | Choose at most one with `mode: "review"`. Omit all three for uncommitted changes. See [code review](#code-review-with-codex). |
| `model`, `effort`, `profile` | Override the model ID, reasoning effort or local Codex profile. The launcher accepts `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max` and `ultra` for effort. Choose a value supported by the selected model and provider. |
| `timeout` | Execution limit in seconds, a nonnegative integer. Omit it to inherit the server default. Pass `0` for an unlimited job. |
| `session_id`, `ephemeral` | Supply a saved Codex session ID with `read` or `apply` to continue that session. New sessions are persistent by default. Set `ephemeral: true` for a one-off task. |
| `images` | List of local image paths to attach in `read` or `apply` mode. |
| `worktree` | `true` runs a `read` or `apply` task in a managed Git worktree. Default `false`. Mutually exclusive with `ephemeral: true`. |
| `add_dirs` | List of additional local directories to pass to Codex with `--add-dir`. Use only directories the task needs. |
| `allow_concurrent` | Opt into concurrent in-place writes in the same project. Default `false`. |
| `write_scope` | Optional nonempty list of allowed files or directories for `apply`, for example `["src/parser", "tests/test_parser.py"]`. Paths may be new and must resolve inside `workdir` or an `add_dirs` root. The server checks for overlap at launch and reports observed out-of-scope edits in `scope_violations` at completion. |

Apply results merge Codex file events with changes observed between Git or directory snapshots, including shell writes. `files_changed` contains up to 200 absolute paths, with event paths first. Git snapshots include dirty-file edits and changes between commits. Outside Git, scans skip dependency, cache and build directories. A scan exceeding 20,000 files falls back to events. `files_changed_complete: false` indicates a truncated or unavailable scan. When `files_changed_shared_workdir: true`, concurrent writers shared the directory and the observed changes and scope violations may include a peer's writes.

### Environment

With the native plugin (Option A), prefer setting the model and reasoning effort in `~/.codex/config.toml`, or pass `model` and `effort` to `start_codex` for a single job. You can also export `AGY_CODEX_*` variables in the shell that launches `agy`.

The MCP server reads the following environment variables. An explicit tool argument takes precedence. If an `AGY_CODEX_*` variable is unset or blank, its `CODEX_EXECUTOR_*` alias supplies the fallback.

| Variable | Meaning |
| --- | --- |
| `AGY_CODEX_BIN` | Codex executable to launch. By default the executor finds `codex` on `PATH`. |
| `AGY_CODEX_APPLY_SANDBOX` | Operator-only. Defaults to `workspace-write`. Set `danger-full-access` to run `apply` jobs without the Codex sandbox. Invalid values warn on stderr and use the default. |
| `AGY_CODEX_MODEL` | Default Codex model ID. |
| `AGY_CODEX_EFFORT` | Default reasoning effort. |
| `AGY_CODEX_PROFILE` | Default named Codex profile. |
| `AGY_CODEX_TIMEOUT` | Default execution timeout in seconds, `0` by default. |
| `AGY_CODEX_STATE_DIR` | Directory for job records. Defaults to `$XDG_CACHE_HOME/agy-codex/jobs` or `~/.cache/agy-codex/jobs`. Set to `off` or `none` to disable persistence. An unwritable directory falls back to memory. |
| `AGY_CODEX_CONFIG` | Path to the user config file. Defaults to `$XDG_CONFIG_HOME/agy-codex/config.json` or `~/.config/agy-codex/config.json`. It lives outside the plugin, so upgrades keep it, and its `max_wait_seconds` takes precedence over the environment variable. |
| `AGY_CODEX_MAX_WAIT` | Default and maximum seconds per poll, used when the config file has no value. Defaults to 55, range 1–300. Standard MCP clients often time out at 60 seconds. Hosts with longer request timeouts, such as agy, can use 120–150 seconds. |

Set the wait window in the user config file and restart the client (start a new agy session) for it to take effect. The file survives plugin upgrades:

```json
{"max_wait_seconds": 100}
```

Run the [installation diagnostic](#verify-the-installation) in the server's environment to see the polling window and default execution limit. Job start and terminal responses report the effective limit in `timeout_seconds` and its origin in `timeout_source`.

When the model, effort or profile is omitted at both levels, Codex uses its own settings. With manual agy registration, place each `--env` before the server name. Replace the binary path with the output of `command -v codex` on your machine.

```sh
agy mcp add --env AGY_CODEX_BIN=/absolute/path/to/codex \
  --env AGY_CODEX_TIMEOUT=900 agy-codex python3 "$skill_dir/scripts/server.py"
```

### macOS browser and GUI verification

Starting a GUI bundle such as Chrome in a restricted sandbox can abort in `_RegisterApplication` with `SIGABRT`. Keep browser and WebGL checks on the host and pass screenshots via `images`; a completed command that crashed adds `macos_sandbox_gui_app_crash` to the result's `warnings`. For a pre-launch block, merge the [GUI hook example](examples/codex/block-sandbox-gui-apps.py) into user-level `~/.codex/hooks.json` (codex-cli 0.172.0 needs one interactive approval). The hook only runs in restricted executor jobs; the mode arrives in `AGY_CODEX_SANDBOX` / `CODEX_EXECUTOR_SANDBOX`. The operator setting is reported in `checks.codex.apply_sandbox`.

### Run the launcher directly

From the repository root, pipe a task into the launcher. It prints a single final JSON result by default. Add `--stream` to receive progress while the process runs.

```sh
printf '%s\n' 'List the main entry points.' | python3 scripts/execute.py --mode read --workdir "$PWD"
```

## FAQ

**How do I use Codex from Antigravity?**
Install the plugin, then keep asking in Antigravity as usual. The handoff happens over MCP: Antigravity plans and accepts, Codex implements and reviews.

**Do I need a ChatGPT subscription, or can I use an API key or a custom provider?**
Both work. Configure the login or provider in Codex. The installation diagnostic reports authentication signals without printing credential values.

**Does it work on Windows?**
The executor supports native Windows. The test workflow includes a Windows runner. See [requirements](#requirements) for the WSL option.

**How is this different from running `codex` in a terminal?**
Each task gets a job ID. The server retains job records across restarts, supports batch waits and cancellation, and can isolate apply tasks in Git worktrees. Apply jobs report observed file changes.

**Is this the same as a Codex plugin that calls Antigravity?**
No, it is the opposite direction. Those plugins let Codex ask Antigravity for a second opinion; AGY Codex lets Antigravity hand implementation and review to Codex, and adds job tracking, worktrees and change audits.

## Recovery and troubleshooting

| Symptom | What to check |
| --- | --- |
| Client cannot see the tools | Reopen the client and check `agy plugin list` for Option A or `agy mcp list` for Option B. For a manual registration, verify the absolute script path and that the client can launch `python3`. |
| Codex fails to start or authenticate | Run the doctor with the server's environment. Set `AGY_CODEX_BIN` if the client has a different `PATH`. Check your Codex provider settings and, for a login-based configuration, `codex login status`. |
| A quiet `get_codex_result` call returns `running` | The wait window expired (55 seconds by default; configure `max_wait_seconds` in the user config file or `AGY_CODEX_MAX_WAIT`, then restart the client). Continue polling the same ID. For live progress or a suspected stall, use `wait_seconds: 0` with `include_progress: true`. A response contains at most 20 recent events. |
| Client reconnects or loses the job ID | After an MCP restart or `agy --resume`, use the same state directory. Call `list_codex_jobs` and `get_codex_result` to recover the result and saved `session_id`. An unfinished record with a dead launcher is `interrupted`. Inspect partial edits before resuming remaining work. Only the owning server can cancel a running job. |
| Job returns `timeout` | The job reached its execution limit. Inspect partial edits and check `timeout_seconds` and `timeout_source`. To continue, start a new job with the saved `session_id`, the effective workdir and a suitable `timeout`. |
| Job is cancelled | Inspect the actual files and the latest result before asking Codex to finish the remaining work. |
| Worktree, resume or image option fails | Check `codex exec --help`, `codex exec resume --help` and the doctor's feature results for the selected binary. Verify the Git working directory, saved session ID or local image path as appropriate. |

Each ledger stores a task preview of up to 120 characters, session updates and the terminal result. The server keeps the most recent 100 finished records. To recover jobs saved under the old default, set `AGY_CODEX_STATE_DIR` to that existing jobs directory.

[Changelog](CHANGELOG.md) · [MIT license](LICENSE)
