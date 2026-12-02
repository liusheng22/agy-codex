English | [简体中文](README.zh-CN.md)

# AGY Codex

AGY Codex (`agy-codex`) is a native Antigravity (`agy`) plugin for delegating project implementation and read-only reviews to your local Codex CLI. Follow the job and verify its results in the same conversation. Other MCP clients can connect to the bundled stdio server.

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
| Operating system | macOS and Linux use POSIX process groups. Native Windows uses a process termination fallback and has not been tested here. To use the POSIX behavior on Windows, run the client, Python and Codex together in WSL. | macOS |

## Installation

### Option A — Native Antigravity (`agy`) plugin

Install the skill and MCP server together from GitHub.

```sh
agy plugin install https://github.com/liusheng22/agy-codex
agy plugin list
```

For an optional check before installation, run `agy plugin validate --strict https://github.com/liusheng22/agy-codex`. To install from a local clone instead, run the following commands.

```sh
git clone https://github.com/liusheng22/agy-codex
cd agy-codex
agy plugin install "$PWD"
agy plugin list
```

If switching from manual registration, use `agy mcp remove` with the previously registered server name to avoid duplicate tools. Open a new Antigravity (`agy`) conversation in the project you want Codex to inspect or edit.

### Option B — standalone skill and manual MCP registration

Keep the root `SKILL.md` and its entire `scripts/` directory together. Run the following from this repository to install them under agy's default user skill directory and register the server from that copy.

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

### Verify the installation

Run the diagnostic from the repository root or the directory where you installed the standalone skill. Use the JSON form for automation.

```sh
python3 scripts/doctor.py
python3 scripts/doctor.py --json
```

The JSON report includes `ok` and `checks`. A zero exit code means the Python and core Codex checks passed. Look at individual checks for optional CLI features and agy integration. In the client, check that `start_codex`, `get_codex_result`, `wait_codex_jobs`, `cancel_codex` and `list_codex_jobs` are available. The conversation below exercises the connection and model access.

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
| In-place edits | Set `allow_concurrent: true` and give each job disjoint `write_scope` paths, including generated files and test outputs. If one writer declares a scope, all concurrent writers must declare one. Unscoped jobs retain the previous opt-in behavior. A Git checkout with a HEAD commit returns an advisory to use worktrees. |
| One task with independent parts | If the local Codex configuration supports native subagents, ask one Codex job to delegate specific parts and verify the combined result. The MCP client tracks the parent job. |

The concurrency guard is local to one MCP server. A given `session_id` can only have one active job on that server, including read-only jobs. Wait for the current turn to finish before resuming it.

## Controlling host token usage

Poll a single job with just its ID. For several jobs, call `wait_codex_jobs` once and pass only `running_job_ids` on the next call. Use `wait_all: true` when the next step needs every result. Request detailed events only for a live update or a suspected stall.

On hosts such as agy, a lightweight subagent can dispatch jobs, poll quietly, run agreed tests and gather `git diff --stat` and key diff snippets. The primary model retains planning, inspects critical diffs and behavior, and makes the final acceptance decision. Avoid rereading entire files. Use `/compact` or start a fresh conversation between independent milestones.

## Tool reference

| Tool | Arguments | Result and use |
| --- | --- | --- |
| `start_codex` | `workdir` and `task` required. Options below. | Starts a job and returns its `job_id`. |
| `get_codex_result` | `job_id`, optional `wait_seconds` (0–55, default and maximum set by `AGY_CODEX_MAX_WAIT`), `include_progress` (default `false`), `after_progress` (integer ≥ 0) | By default, waits for completion or expiry. A running reply gives ID, status, elapsed time and, when available, session ID, latest event sequence and kind, and changed-file count. A terminal reply includes launch parameters, result and reported file paths. `include_progress: true` adds up to 20 recent events and any reported paths. A cursor also wakes on new events and returns up to 20 events after it. Advance the cursor to `last_progress.seq`. |
| `wait_codex_jobs` | Nonempty `job_ids`, optional `wait_seconds` (same limits), `wait_all` and `include_progress` (both default `false`) | Waits until any listed job finishes, all finish with `wait_all: true`, or the window expires. Returns `all_done`, finished and running IDs, and one snapshot per distinct ID in input order. Check individual statuses for failures, cancellations and timeouts. |
| `cancel_codex` | `job_id` | Stops a running job. A repeated call on a finished job returns its result with `already_finished: true`. Inspect partial edits after cancellation. |
| `list_codex_jobs` | Optional `status` (`all` by default, `running` or `finished`), optional absolute `workdir` | Lists live and persisted jobs with their IDs, statuses, working directories and task previews. Use a listed ID to inspect its result. |

`start_codex` accepts the following fields.

| Field | Meaning |
| --- | --- |
| `workdir`, `task` | Existing absolute project directory and a nonempty, self-contained instruction. Include the intended result and how to check it. |
| `mode` | `read` (default) always uses `read-only`. `apply` defaults to `workspace-write`. |
| `model`, `effort`, `profile` | Override the model ID, reasoning effort or local Codex profile. The launcher accepts `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max` and `ultra` for effort. Choose a value supported by the selected model and provider. |
| `timeout` | Total execution time in seconds, a nonnegative integer. `0` means unlimited. |
| `session_id`, `ephemeral` | Supply a previously saved Codex session ID to continue it with a new task. New sessions are persistent by default. Set `ephemeral: true` for a one-off task that needs no later resume. |
| `images` | List of local image file paths to attach to the prompt. |
| `worktree` | `true` runs Codex in a managed Git worktree. Default `false`. Mutually exclusive with `ephemeral: true`. |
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
| `AGY_CODEX_MAX_WAIT` | Default and maximum seconds per poll. Defaults to 55, range 1–300. Standard MCP clients often time out at 60 seconds. Hosts with longer request timeouts, such as agy, can use 120–150 seconds. |

When the model, effort or profile is omitted at both levels, Codex uses its own settings. With manual agy registration, place each `--env` before the server name. Replace the binary path with the output of `command -v codex` on your machine.

```sh
agy mcp add --env AGY_CODEX_BIN=/absolute/path/to/codex \
  --env AGY_CODEX_TIMEOUT=900 agy-codex python3 "$skill_dir/scripts/server.py"
```

### macOS browser and GUI verification

On macOS, starting a GUI bundle such as Chrome in a restricted Seatbelt sandbox can abort in `_RegisterApplication` with `SIGABRT` and open a system crash dialog, even with `--headless`. New restricted sessions receive a prompt to leave GUI launches to the host (layer 1). Verify DOM, rendered pages and WebGL in the host browser and pass screenshots via `images` for follow-up. A completed command containing `.app/Contents/MacOS/` with exit code 134 or -6 adds `macos_sandbox_gui_app_crash` to the result's `warnings` once (layer 3).

For an optional pre-launch block (layer 2), merge the GUI hook into the Bash `PreToolUse` hooks in **user-level** `~/.codex/hooks.json`. Codex exec ignores untrusted project-level `.codex/hooks.json`. Replace the absolute example path and preserve existing hooks. The second entry illustrates an existing RTK hook and is only needed if you use RTK.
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

The launcher passes the effective sandbox to Codex in both `AGY_CODEX_SANDBOX` and `CODEX_EXECUTOR_SANDBOX`. The hook only intervenes in restricted macOS executor jobs. The doctor reports the operator setting in `checks.codex.apply_sandbox`. An unsandboxed apply job records `"sandbox": "danger-full-access"` in its launch response, final result and job ledger.

### Run the launcher directly

From the repository root, pipe a task into the launcher. It prints a single final JSON result by default. Add `--stream` to receive progress while the process runs.

```sh
printf '%s\n' 'List the main entry points.' | python3 scripts/execute.py --mode read --workdir "$PWD"
```

## Recovery and troubleshooting

| Symptom | What to check |
| --- | --- |
| Client cannot see the tools | Reopen the client and check `agy plugin list` for Option A or `agy mcp list` for Option B. For a manual registration, verify the absolute script path and that the client can launch `python3`. |
| Codex fails to start or authenticate | Run the doctor with the server's environment. Set `AGY_CODEX_BIN` if the client has a different `PATH`. Check your Codex provider settings and, for a login-based configuration, `codex login status`. |
| A quiet `get_codex_result` call returns `running` | The wait window expired (55 seconds by default, configurable via `AGY_CODEX_MAX_WAIT`). Continue polling the same ID. For live progress or a suspected stall, use `wait_seconds: 0` with `include_progress: true`. A response contains at most 20 recent events. |
| Client reconnects or loses the job ID | After an MCP restart or `agy --resume`, use the same state directory. Call `list_codex_jobs` and `get_codex_result` to recover the result and saved `session_id`. An unfinished record with a dead launcher is `interrupted`. Inspect partial edits before resuming remaining work. Only the owning server can cancel a running job. |
| Job times out or is cancelled | Inspect the actual files and the latest result before asking Codex to finish the remaining work. Cancellation and timeouts can leave partial changes. |
| Worktree, resume or image option fails | Check `codex exec --help`, `codex exec resume --help` and the doctor's feature results for the selected binary. Verify the Git working directory, saved session ID or local image path as appropriate. |

Each ledger stores a task preview of up to 120 characters, session updates and the terminal result. The server keeps the most recent 100 finished records. To recover jobs saved under the old default, set `AGY_CODEX_STATE_DIR` to that existing jobs directory.

[Changelog](CHANGELOG.md) · [MIT license](LICENSE)
