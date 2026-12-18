[English](README.md) | 简体中文

# AGY Codex

[![Indexed on TensorBlock MCP Index](https://mcp-index.tensorblock.co/v1/servers/github-liusheng22-agy-codex-4e1c23f4/badge.svg)](https://www.tensorblock.co/mcp/servers/github-liusheng22-agy-codex-4e1c23f4)

**Antigravity + Codex 桥。** 规划和验收留在 Antigravity（`agy`），实施和代码审查交给本机 Codex CLI；每次交接都是一个可追踪的任务。

[![M8ven Score](https://m8ven.ai/badge/mcp/liusheng22/agy-codex)](https://m8ven.ai/mcp/liusheng22/agy-codex?s=readme)
[![liusheng22/agy-codex MCP server](https://glama.ai/mcp/servers/liusheng22/agy-codex/badges/score.svg)](https://glama.ai/mcp/servers/liusheng22/agy-codex)
[![Listed on mcpservers.org](https://mcpservers.org/badge.svg)](https://mcpservers.org/servers/liusheng22/agy-codex)
[![AGY Codex MCP on mcprush](https://mcprush.com/badge/agy-codex-mcp/compact.svg)](https://mcprush.com/to/agy-codex-mcp?ref=badge)

> Codex 降智但额度多，Antigravity 好用但额度不够。选谁呢？小孩子才做选择，成年人全都要！

装上之后你还是在 Antigravity 里干活。每次交接都会变成一个任务：Antigravity 写清楚要做什么，本机 Codex 去执行，回来的结果带编号——可以等、可以取消，重启后还能找回。规划和验收留在你手上，长时间的改动和审查不再打断你。

**目录**：[为什么存在](#agy-codex-为什么存在) · [工作原理](#工作原理) · [环境要求](#环境要求) · [安装](#安装) · [交接示例](#antigravity-agy-完整交接示例) · [代码审查](#用-codex-做代码审查) · [并行执行](#在同一目录并行执行) · [Token 消耗](#控制宿主-token-消耗) · [工具参考](#工具参考) · [常见问题](#常见问题) · [故障排查](#恢复与故障排查)

![Antigravity CLI 示例，两项 Codex 任务并行执行并通过测试](assets/agy-codex-demo.gif)

## AGY Codex 为什么存在

Antigravity 擅长规划、查资料和验收；Codex 更扛得住长实施和挑刺式审查。真正麻烦的是交接本身：多开一个窗口、把需求再讲一遍、跑到一半不知道还活着没有。

AGY Codex 把每次交接变成一个任务：把 `codex exec --json` 封装成本地 MCP 服务，可以创建任务、等一个或多个任务、取消任务，重启后还能查回结果。规划和验收留在 Antigravity，Codex 沿用你已有的服务商和模型配置。

## 工作原理

```mermaid
flowchart LR
    U[用户] <--> C["Antigravity (agy) 或其他 MCP 客户端"]
    S[SKILL.md] -. 交接指引 .-> C
    C <-->|MCP 标准输入输出| M[scripts/server.py]
    M <-->|任务进程与事件| E[scripts/execute.py]
    E <-->|任务与 JSONL 事件| X[Codex CLI]
    X <--> W[工作区或 Git 工作树]
```

客户端传入完整的任务描述和项目绝对路径。服务为每次启动分配 `job_id`，在内存中跟踪任务，并将记录保存到独立的 `<job_id>.jsonl`。Codex 沿用本地认证、服务商和模型配置。持久化的 Codex `session_id` 可供后续任务续接同一次对话。

## 环境要求

| 组件 | 支持范围 | 本机核对版本 |
| --- | --- | --- |
| Python | 3.9 及以上，仅使用标准库 | 3.9.6、3.14.6 |
| Codex CLI | 已完成本地配置，支持 `exec --json` 和 `--sandbox`。续接会话、图片及托管工作树需要 CLI 支持对应功能。 | `codex-cli 0.172.0` |
| Antigravity (`agy`) CLI | 原生插件和下文的 `agy` 命令需要此 CLI。其他支持 MCP stdio 的客户端可以使用独立服务。 | `agy 1.5.21` |
| 操作系统 | 测试工作流覆盖 Linux、macOS 和原生 Windows。如需在 Windows 使用 POSIX 行为，可在同一个 WSL 环境中运行客户端、Python 和 Codex。 | macOS |

## 安装

### 方案 A — Antigravity (`agy`) 原生插件

从 GitHub 安装插件，会一起安装 Skill 并注册 MCP 服务。

```sh
agy plugin install https://github.com/liusheng22/agy-codex
agy plugin list
```

安装前可用 `agy plugin validate --strict https://github.com/liusheng22/agy-codex` 校验。改为本地克隆时，在克隆目录执行 `agy plugin install "$PWD"`。若之前手工注册过同名服务，先用 `agy mcp remove` 移除，避免重复工具；然后在项目里新开 agy 会话。

### 方案 B — 独立 Skill 与手工 MCP 注册

保留根目录的 `SKILL.md` 及完整的 `scripts/` 目录。以下命令从仓库根目录执行，把两者安装到 agy 的默认用户 Skill 目录，并从安装位置注册 MCP 服务。插件安装使用 `skills/agy-codex/SKILL.md`；根目录这份供独立安装和直接投放使用，CI 会校验两份一致。

```sh
skill_dir="$HOME/.gemini/config/skills/agy-codex"
mkdir -p "$skill_dir"
cp SKILL.md "$skill_dir/"
cp -R scripts "$skill_dir/"
agy mcp add agy-codex python3 "$skill_dir/scripts/server.py"
agy mcp list
```

其他支持 Skill 的平台可以把同一套文件放入自己的 Skill 目录。对于使用 `mcpServers` 配置的客户端，把下面的条目合并到 MCP 配置里，将脚本路径换成实际安装位置的绝对路径。如果客户端使用其他配置格式，填写相同的 stdio 命令和参数即可。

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

修改配置后重启客户端或重新加载配置。示例提供项目级交接规则、可复用的 agy Agent 和恢复对话时使用的 Hook。[项目规则](examples/agy-project-rule.md) · [agy 配置指南](examples/agy-cli-setup.md)

插件还附带 `codex-orchestrator` Agent：安装后在 `agy agents` 里可见，运行 `agy --agent codex-orchestrator` 即可让规划留在 Antigravity、执行交给 Codex。手工安装时也可以使用 `examples/agy/codex-orchestrator.md`。

### 方案 C — PyPI 包（通用 MCP 客户端）

把 stdio 服务作为 Python 包安装（Python 3.9+）。方案 A/B 仍然使用自带的 `scripts/` 副本；这一方案适合其他 MCP 客户端，或不想克隆仓库的场合。

```sh
pip install agy-codex
# 或免安装直接运行：
uvx --from agy-codex agy-codex-mcp
```

客户端配置指向 `agy-codex-mcp` 命令：

```json
{"mcpServers": {"agy-codex": {"command": "agy-codex-mcp"}}}
```

### Claude Code

在需要操作的项目目录下，用本地项目作用域注册独立服务。将脚本路径换成实际安装位置的绝对路径。

```sh
claude mcp add --scope local --transport stdio agy-codex -- \
  python3 /absolute/path/to/agy-codex/scripts/server.py
claude mcp list
```

看到 `agy-codex` 已连接后，在同一项目打开 Claude Code，让它把只读审查交给 AGY Codex，等任务完成，再对照文件核验结论。

### 验证安装

安装 Python 包后，运行 `agy-codex-doctor` 或 `agy-codex-doctor --json`。从源码或独立 Skill 安装时，运行随附的诊断脚本。

```sh
python3 scripts/doctor.py
python3 scripts/doctor.py --json
```

JSON 报告包含 `ok` 和 `checks`。退出码为零表示 Python 和 Codex 核心检查通过，可选 CLI 功能及 agy 集成的结果见对应检查项。读取 `config.toml` 中的服务商设置需要 Python 3.11 或更新版本。在客户端确认能找到 `start_codex`、`get_codex_result`、`wait_codex_jobs`、`cancel_codex` 和 `list_codex_jobs` 五个工具。下面的对话可以实际检验工具连接和模型访问。

## Antigravity (`agy`) 完整交接示例

在空临时目录里打开 agy。以下是一次示例对话和客户端对应的工具调用。将示例中的目录替换为 `pwd` 输出的绝对路径，编号以工具实际返回为准。

```sh
demo_dir="$(mktemp -d)"
cd "$demo_dir"
pwd
agy
```

1. **用户**「`/agy-codex` 请让 Codex 创建 `check.txt`，内容恰好为 `ok` 加一个换行。读回文件，核对内容。」
2. **客户端**调用 `start_codex`，传入 `{"workdir":"/absolute/path/to/demo","task":"创建 check.txt，内容恰好为 ok 加一个换行，并验证。","mode":"apply"}`，保存返回的 `job_id`。
3. **客户端**调用 `get_codex_result`，只传 `{"job_id":"JOB_ID"}`，静默等待任务结束，默认最多等 55 秒。若返回 `running`，重复同一调用。排障时再加上 `"wait_seconds":0` 和 `"include_progress":true`。
4. **客户端**收到 `completed` 后读取摘要，在示例目录执行 `printf 'ok\n' | cmp - check.txt`。**核对通过后回复**「Codex 已创建 `check.txt`，内容恰好是 `ok` 加一个换行。」
5. **用户**「继续刚才的 Codex 会话，解释你怎么验证的。」**客户端**再次调用 `start_codex`，传入相同的 `workdir`、新的 `task`、`mode: "read"` 和上次结果中的 `session_id`。客户端轮询**新的** `job_id`，再转述验证方法。

审查截图时，可以传入 `"images":["/absolute/path/to/checkout.png"]`，并在任务里指出要核查的现象，例如指定屏幕宽度下按钮是否被截断。运行 Codex 的机器需要能读取图片文件。

## 在同一目录并行执行

| 任务 | 操作方式 |
| --- | --- |
| 独立只读审查 | 对同一 `workdir` 启动多个 `mode: "read"` 任务，也可以与实施任务同时运行。将这些编号一起传给 `wait_codex_jobs`。 |
| 独立修改 Git 项目 | 在至少有一次提交的仓库中，为每个任务设置 `mode: "apply"` 和 `worktree: true`。按返回的 `worktree_path` 核对改动，再合入目标分支。如果同时出现多个工作树且事件无法确认归属，需手工核对。 |
| 在原目录修改 | 从首个写任务开始逐一声明互不重叠的 `write_scope`，范围包含生成文件和测试输出。追加并发任务时传 `allow_concurrent: true`。已有任务未声明范围时，等待它结束或使用独立 Git 工作树。所有任务都省略范围且不使用 `add_dirs` 时，沿用旧版显式开启并发的行为。 |
| 一个任务包含多个独立部分 | 如果本机 Codex 配置支持原生子 Agent，可在同一个 Codex 任务中指定分工，由主 Agent 汇总和验收。MCP 客户端只需跟踪主任务。 |

并发保护在单个 MCP 服务进程内生效。同一个 Git 工作树下的不同子目录按同一工作树检查。即使使用托管工作树，共享的 `add_dirs` 也参与并发检查。一个 `session_id` 同时只能运行一个任务，只读任务也受此限制。等待当前轮次结束后即可续接。

并发写入被拒绝时，返回的 `blocking_job_id` 和 `reason` 会指出阻塞任务与原因。缺少并发许可或本次写入范围时，补齐参数再重试。已有任务缺少范围时，等待或使用独立 Git 工作树。双方范围重叠时，也可改用实际互不重叠的范围。

## 控制宿主 Token 消耗

单任务只传编号，静默等待。多个任务用一次 `wait_codex_jobs` 查询，下次只传返回的 `running_job_ids`。后续步骤需要全部结果时，传 `wait_all: true`。仅在排障时查询详细事件。

在 agy 等支持轻量子 Agent 的宿主中，可以委派子 Agent 派发任务、静默轮询、运行约定测试，并收集 `git diff --stat` 和关键差异片段。主模型负责规划、检查关键差异和实际行为，并作出最终验收判断。按需读取相关代码，避免反复通读整个文件。独立里程碑之间可执行 `/compact` 或开启新会话。

## 用 Codex 做代码审查

`mode: review` 在只读沙箱中运行 `codex exec review`。每次调用都要提供绝对路径 `workdir`。

| 需求 | 传参 |
| --- | --- |
| 审查已暂存、未暂存和未跟踪的改动 | `mode: "review"` |
| 审查相对某个分支的改动 | `mode: "review"`，`review_base: "main"` |
| 审查某个提交 | `mode: "review"`，`review_commit: "<sha>"` |
| 按指令指定审查范围和侧重点 | `mode: "review"`，`review_custom: true`，`task: "审查未提交改动，重点检查错误处理。"` |

按 Git 范围审查时，`task` 可用来描述任务。传入描述时，返回的 `review_note` 会说明这段文字未作为指令发给 Codex。自定义审查需要非空 `task`，且不能同时指定分支或提交。

用安装诊断检查审查支持。所装 Codex CLI 缺少审查命令或所需选项时，可升级 Codex，或用 `mode: "read"` 提供明确的审查指令。

## 工具参考

| 工具 | 参数 | 返回值与用法 |
| --- | --- | --- |
| `start_codex` | 必填 `workdir`，其余参数按模式填写，见下表。 | 启动任务，返回 `job_id`。 |
| `get_codex_result` | `job_id`，可选 `wait_seconds`（0 到当前等待窗口，默认 55，见[环境变量](#环境变量)）、`include_progress`（默认 `false`）、`after_progress`（非负整数）。 | 默认等到任务结束或本次等待到期。普通轮询在运行中仅返回 `job_id`、`status`、`elapsed_seconds`、`idle_seconds`、`progress_seq`，文件变更数非零时附 `files_changed_count`。开启播报后在开头增加 `progress_summary` 和 `report_progress: true`。结束时返回启动参数、结果和已报告的文件路径。传 `include_progress: true` 可查看最近最多 20 条事件及已报告的路径。传游标还会在有新事件时提前返回最多 20 条增量事件。出现 `progress_truncated` 时检查 `oldest_available_seq` 是否存在缺口。`has_more` 为真时用 `next_cursor` 翻页，否则用 `last_progress.seq`。 |
| `wait_codex_jobs` | 非空的 `job_ids` 数组，可选 `wait_seconds`（同上）、`wait_all` 和 `include_progress`（均默认 `false`）。 | 默认等任一任务结束，传 `wait_all: true` 则等全部结束，到达本次等待时限也会返回。结果含 `all_done`、已结束和运行中的编号，以及按输入顺序去重的任务快照。检查 `all_succeeded`、`failed_job_ids`、`timeout_job_ids` 和 `cancelled_job_ids`。 |
| `cancel_codex` | `job_id` | 停止正在运行的任务。再次取消已结束的任务会返回原结果及 `already_finished: true`。取消后核查已写入的文件。 |
| `list_codex_jobs` | 可选 `status`（默认 `all`，也可用 `running` 或 `finished`）及 `workdir`（绝对路径）。 | 返回内存和磁盘中的任务，包含编号、状态、工作目录和任务预览。按工作树过滤时包含子目录任务，可查看 `model`、`effort`、`progress_summary` 和 `effective_workdir`。 |

`start_codex` 支持以下字段。

| 字段 | 含义 |
| --- | --- |
| `workdir` | 已存在的项目目录绝对路径。 |
| `task` | `read`、`apply` 和自定义审查要求非空指令。按 Git 范围审查时，可填写任务描述。 |
| `mode` | `read`（默认）和 `review` 使用 `read-only`，`apply` 默认使用 `workspace-write`。 |
| `review_base`、`review_commit`、`review_custom` | `mode: "review"` 时最多选择一项。全部省略时审查未提交改动。详见[代码审查](#用-codex-做代码审查)。 |
| `model`、`effort`、`profile` | 覆盖模型 ID、推理档位或本地 Codex 配置档案。执行器接受 `none`、`minimal`、`low`、`medium`、`high`、`xhigh`、`max` 和 `ultra` 档位，实际选择还须由模型和服务商支持。 |
| `timeout` | 任务执行时限，以秒为单位，须为非负整数。省略时使用服务默认值，传 `0` 表示本次不限时。 |
| `session_id`、`ephemeral` | 在 `read` 或 `apply` 中提供已保存的 Codex 会话 ID 可续接该会话。新会话默认持久化。一次性任务可设置 `ephemeral: true`。 |
| `images` | 在 `read` 或 `apply` 中随任务发送的本地图片路径列表。 |
| `worktree` | `true` 让 `read` 或 `apply` 任务在托管 Git 工作树中运行，默认 `false`。不能与 `ephemeral` 同时启用。 |
| `add_dirs` | 通过 `--add-dir` 传给 Codex 的额外本地目录列表，只填写任务所需的目录。 |
| `allow_concurrent` | 允许在同一个项目的原目录并发写入，默认 `false`。 |
| `write_scope` | `apply` 可填写允许修改的文件或目录，如 `["src/parser", "tests/test_parser.py"]`。列表至少包含一项，路径可以尚未创建，解析后须在 `workdir` 或某个 `add_dirs` 内。启动时检查并发范围重叠，结束时通过 `scope_violations` 报告观察到的越界路径。 |

`apply` 的 `files_changed` 合并 Codex 文件事件与 Git 或普通目录的前后快照，可捕获 shell 写入。事件路径优先，最多返回 200 个绝对路径。服务先审计全部已观察路径，超限时返回 `files_changed_count` 和 `files_changed_truncated: true`。Git 快照能识别已有脏文件的后续修改和提交间差异。普通目录扫描跳过依赖、缓存和构建目录；超过 20,000 个文件时退回到事件记录。快照被截断或不可用时返回 `files_changed_complete: false`。若有 `files_changed_shared_workdir: true`，变更和越界清单都可能包含其他并发任务的写入。

### 实时进度与恢复

两个等待工具对每个运行中任务使用相同的返回格式。默认静默，立即继续轮询。仅当返回含 `report_progress: true` 且 `progress_summary` 显示实质新阶段时，用用户语言简短播报一行，随即继续轮询。怀疑停滞时，传 `include_progress: true` 或用单任务游标 `after_progress` 获取详情，对照 `idle_seconds`、`progress_seq`、`active_command_seconds` 和 `last_note` 判断命令是否仍在执行。两个等待工具均支持 `params._meta.progressToken`。提供令牌后，进度变化或静默满 15 秒时收到 `notifications/progress`。Codex 提供的 `usage` 会保留在最终结果中。

启用持久化时，多个服务进程共用任务目录下的 `active.json`。其中包含命令和消息预览、每个活跃任务最近 8 条事件，请妥善保管。用 `agy-codex-watch JOB_ID` 跟踪指定任务。状态栏空闲时输出为空，源码版可用 `python3 scripts/watch.py --statusline`。续接前检查 `resumable`、`effective_workdir` 和 `write_scope`。

### 在 agy 状态栏查看 Codex 进度

最省宿主额度的组合是保持 `report_progress` 默认值 `false`，用 `statusLine` 或 `agy-codex-watch` 直接读取本地进度，并在客户端已验证的超时范围内调大 `max_wait_seconds`，减少轮询轮次。单次等待可设为 1–1800 秒，默认 55 秒，为 60 秒超时的客户端留出通信余量。

实测 `agy 1.5.30` 的单次 MCP 调用硬超时为 `3m0s`（180 秒）。在 `agy` 中，建议将 `max_wait_seconds` 设为 100–150 秒，为通信留出余量。不要超过 180 秒。

未配状态栏时，可用 `agy-codex-config set --report-progress` 开启对话播报，用 `--no-report-progress` 关闭，或用 `agy-codex-config unset report_progress` 恢复默认。运行中任务下次轮询即可生效。普通轮询只在摘要里展示一次阶段说明或命令。任务列表、进度通知和排障详情保持完整。

`report_progress`、`show_steps` 和 `max_wait_seconds` 仅可写在用户 `config.json` 顶层，两个开关只接受 JSON 布尔值。

已在 macOS 的 agy 1.5.30 交互终端验证。安装原生插件后，将以下字段合并到 `~/.gemini/antigravity-cli/settings.json`，保留其他设置，再新开会话。

~~~json
{
  "statusLine": {
    "type": "command",
    "command": "python3 \"$HOME/.gemini/config/plugins/agy-codex/scripts/watch.py\" --statusline",
    "enabled": true,
    "stack_with_default": true
  }
}
~~~

`stack_with_default` 保留内置状态栏。进度示例为 `⠋ Codex ×2 (模型名/high) · 1m45s · 3 files · 正在核对测试结果`。旋转符号随刷新切换，并行时显示任务总数，括号中只显示已知的模型和档位。摘要优先显示最新阶段说明，缺少说明时显示当前命令或最近结束的命令。连续 30 秒没有新事件时加上 `(quiet 30s)`。JSON 仍保留命令和事件序号。

全局配置 `show_steps` 默认为 `false`，不支持项目覆盖。顶层设置 `"show_steps": true` 后，下次刷新就会显示事件步数。也可用 `agy-codex-config set --show-steps` 开启、`agy-codex-config set --no-show-steps` 关闭，或用 `agy-codex-config unset show_steps` 恢复默认值。

状态栏按 `terminal_width` 预留两列，最少使用 40 列，缺少有效宽度时使用 140 列。中文宽字符和全角字符按两列计算，超长时以 `…` 收尾。空闲、关闭持久化或状态不可读时，命令不输出内容并以 0 退出。请确保状态栏和 MCP 服务使用同一个 `AGY_CODEX_STATE_DIR`。如果单独为 MCP 服务指定了 `AGY_CODEX_CONFIG`，请为 `statusLine` 设置相同路径，以同步 `show_steps` 等展示设置。

在 macOS 和 Linux 上，状态栏默认只显示并统计当前 agy 进程启动的任务。两个窗口即使打开同一目录也分别计数，切到其他工作树执行的任务仍归启动它的窗口。旧任务没有 `host_pid` 时，通过仍在运行的 `server_pid` 反查宿主。

状态栏从标准输入读取一个 JSON 对象，最多等待 250 毫秒接收延迟或分段写入的数据。`cwd`、`workspace.current_dir`、`workspace.project_dir` 中至少要有一个绝对路径。输入缺失、无效、超时、进程查询失败或没有匹配任务时，状态栏留空。Windows 或没有 agy 祖先进程的客户端按目录匹配，优先当前目录，其次同一 Git 工作树。非 Git 目录可包含普通子目录，遇到独立仓库即停止。目录匹配无法区分打开同一目录的窗口。

追加 `--all` 可跨窗口计数并标注 `[项目名]`，优先显示本窗口任务，无匹配时显示最早启动的任务。`--workdir 路径` 跨窗口精确筛选指定目录。在交互终端直接运行时默认显示全局进度。`agy -p` 不启动状态栏。

### 环境变量

使用方案 A 的原生插件时，优先在 `~/.codex/config.toml` 中设置模型与推理档位，或在单次 `start_codex` 调用中传入 `model` 和 `effort`。也可在启动 `agy` 的 shell 中导出 `AGY_CODEX_*` 环境变量。

MCP 服务进程读取以下环境变量。工具调用显式传入的参数优先。`AGY_CODEX_*` 变量未设置或为空白时，仍会读取对应的旧变量 `CODEX_EXECUTOR_*`。

| 变量 | 含义 |
| --- | --- |
| `AGY_CODEX_BIN` | 要启动的 Codex 可执行文件。默认从 `PATH` 查找 `codex`。 |
| `AGY_CODEX_APPLY_SANDBOX` | 仅由操作者设置。默认 `workspace-write`，显式设为 `danger-full-access` 可关闭 `apply` 的 Codex 沙箱。无效值会向标准错误输出警告并回退到默认值。 |
| `AGY_CODEX_MODEL` | 默认 Codex 模型 ID。 |
| `AGY_CODEX_EFFORT` | 默认推理档位。 |
| `AGY_CODEX_PROFILE` | 默认的 Codex 命名配置档案。 |
| `AGY_CODEX_TIMEOUT` | 默认执行时限，以秒为单位，默认为 `0`。 |
| `AGY_CODEX_STATE_DIR` | 任务记录目录，默认使用 `$XDG_CACHE_HOME/agy-codex/jobs` 或 `~/.cache/agy-codex/jobs`。设为 `off` 或 `none` 可关闭持久化。目录不可写时退回内存。 |
| `AGY_CODEX_CONFIG` | 用户配置文件路径，默认 `$XDG_CONFIG_HOME/agy-codex/config.json` 或 `~/.config/agy-codex/config.json`。文件在插件目录之外，升级插件不会覆盖；其中的 `max_wait_seconds` 优先于环境变量。 |
| `AGY_CODEX_MAX_WAIT` | 单次等待的默认秒数和上限。配置文件未提供有效值时生效。默认为 55，可设为 1–1800。[agy 1.5.30 本地帮助与更新日志](examples/agy-cli-setup.md)未说明单次调用的超时秒数或进度通知能否续期。 |

### 用户与项目配置

直接修改用户 JSON 或使用以下命令，下一次调用立即生效。运行中的任务保留启动时的选择。旧格式 `{"max_wait_seconds": 100}` 继续有效。

~~~sh
agy-codex-config set --max-wait 100 --timeout 1800
agy-codex-config set --workdir '~/Projects/**' --effort high
agy-codex-config show --workdir "$PWD" --json
agy-codex-config unset --workdir '~/Projects/**' effort
agy-codex-doctor --workdir "$PWD" --json
agy-codex-watch --once --json
agy-codex-watch --interval 2 --workdir "$PWD"
agy-codex-statusline
~~~

源码版用 `python3 scripts/config.py` 加相同子命令。每个字段单独解析，`model`、`effort`、`profile` 和 `timeout` 依次采用显式参数、匹配的 `projects` 规则、全局 JSON 值、`AGY_CODEX_*`、`CODEX_EXECUTOR_*`。任务启动和结束时会报告来源。等待窗口仅支持全局设置。未知字段和安全设置会被忽略，并在标准错误中告警。

~~~json
{"timeout": 1800, "projects": {"~/Projects/*": {"effort": "high"}, "~/Projects/demo": {"timeout": 0}}}
~~~

规则使用绝对路径，支持展开 `~`。优先精确匹配，其次选更深的祖先目录，再选更长的通配符规则。`*` 匹配单层，`**` 可以跨层。子目录和关联工作树都能继承主仓库的设置。执行器不会在项目中创建配置文件。

在服务进程的环境下运行[安装诊断](#验证安装)，可查看单次等待窗口和默认执行时限。任务启动与结束时，返回的 `timeout_seconds` 和 `timeout_source` 分别给出本任务的执行时限及来源。

若各层均未指定模型、档位或配置档案，Codex 会沿用自身配置。手工注册 agy MCP 服务时，将各个 `--env` 放在服务名称前面。把示例中的 Codex 路径换成你本机 `command -v codex` 的输出。

```sh
agy mcp add --env AGY_CODEX_BIN=/absolute/path/to/codex \
  --env AGY_CODEX_TIMEOUT=900 agy-codex python3 "$skill_dir/scripts/server.py"
```

### macOS 浏览器与 GUI 验证

受限沙箱里启动 Chrome 等 GUI 应用包可能触发 `SIGABRT` 崩溃弹窗。浏览器与 WebGL 验证留在宿主，通过 `images` 传截图给 Codex 复查；已结束命令的崩溃会记录 `macos_sandbox_gui_app_crash`。需要启动前拦截时，按 [GUI Hook 示例](examples/codex/block-sandbox-gui-apps.py)合并用户级 `~/.codex/hooks.json`（codex-cli 0.172.0 需在交互式会话信任一次）。Hook 只在受限沙箱中生效，模式经 `AGY_CODEX_SANDBOX` / `CODEX_EXECUTOR_SANDBOX` 传入；操作者设置见 `checks.codex.apply_sandbox`。

### 直接运行执行器

从仓库根目录把任务写入执行器的标准输入，默认只输出一条最终 JSON 结果。加上 `--stream` 可以查看运行中的进展。

```sh
printf '%s\n' 'List the main entry points.' | python3 scripts/execute.py --mode read --workdir "$PWD"
```

## 常见问题

**怎么在 Antigravity 里用 Codex？**
装好插件后照常在 Antigravity 里提需求即可。交接通过 MCP 完成：Antigravity 负责规划和验收，Codex 负责实施和审查。

**必须订阅 ChatGPT 吗？用 API key 或自定义服务商可以吗？**
都可以。在 Codex 中配置登录方式或服务商。安装诊断会报告它检测到的认证信息，且省略凭据值。

**支持 Windows 吗？**
执行器支持原生 Windows，测试工作流包含 Windows 环境。WSL 用法见[环境要求](#环境要求)。

**和直接在终端里跑 `codex` 有什么区别？**
每个任务都有编号。服务重启后可查询已保存的任务记录。服务支持批量等待、取消任务，也能把 apply 任务放在独立的 Git 工作树中运行，并报告观察到的文件变更。

**和「让 Codex 调用 Antigravity」的插件是一回事吗？**
不是，方向相反。那类插件让 Codex 找 Antigravity 要第二意见；AGY Codex 是让 Antigravity 把实施和审查交给 Codex，并额外提供任务跟踪、工作树和变更清单。

## 恢复与故障排查

| 现象 | 排查方式 |
| --- | --- |
| 客户端看不到工具 | 重新打开客户端。方案 A 检查 `agy plugin list`，方案 B 检查 `agy mcp list`。手工注册时，确认脚本绝对路径正确且客户端能启动 `python3`。 |
| Codex 启动或认证失败 | 用服务进程的环境运行诊断脚本。如果客户端的 `PATH` 不同，设置 `AGY_CODEX_BIN`。检查 Codex 服务商配置。使用登录方式认证时，可运行 `codex login status`。 |
| `get_codex_result` 静默查询返回 `running` | 本次等待已到期，默认等 55 秒；可在用户配置文件写 `max_wait_seconds`，或设置 `AGY_CODEX_MAX_WAIT`。继续轮询同一编号。实时进度可用 `agy-codex-watch` 查看。排查停滞时，传 `wait_seconds: 0` 和 `include_progress: true`，可查看最近最多 20 条事件。 |
| 客户端重连或遗失任务编号 | MCP 重启或 `agy --resume` 后，使用同一状态目录，调用 `list_codex_jobs` 和 `get_codex_result` 找回结果及 `session_id`。若缺少结束记录且服务进程已退出，状态为 `interrupted`。检查已有改动后，按需续接剩余工作。仍在运行的任务由原服务负责取消。 |
| 任务返回 `timeout` | 任务达到执行时限。检查已留下的修改，以及 `timeout_seconds` 和 `timeout_source`。继续时，用保存的 `session_id`、实际工作目录和合适的 `timeout` 启动新任务。 |
| 任务被取消 | 先检查实际文件和最近一次结果，再把剩余工作交给 Codex。 |
| 工作树、续接或图片选项报错 | 核对所选可执行文件的 `codex exec --help`、`codex exec resume --help` 和诊断报告的功能检查项，再按出错选项核对 Git 目录、会话 ID 或本地图片路径。 |

每份记录保存最多 120 个字符的任务预览、会话编号更新和最终结果。磁盘保留最近 100 个已结束任务。要找回旧版保存在默认位置的记录，将 `AGY_CODEX_STATE_DIR` 指向原有的任务记录目录即可。

[更新日志](CHANGELOG.md) · [MIT 许可证](LICENSE)
