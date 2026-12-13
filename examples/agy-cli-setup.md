# 在 Antigravity (`agy`) CLI 中启用自动交接

先在 Antigravity (`agy`) 中安装 `agy-codex` 原生插件，或使用独立 Skill 并注册 MCP。Codex 沿用本机配置的模型、服务商和认证。 [安装与配置](../README.zh-CN.md)

## 按目录设置默认值

在执行器目录运行以下命令。配置保存在用户目录，项目里无需新增文件。按字段依次采用显式参数、项目规则、全局配置、环境变量和默认值。修改 JSON 后下一次调用生效。

~~~sh
python3 scripts/config.py set --max-wait 100
python3 scripts/config.py set --workdir '~/Projects/**' --effort high
python3 scripts/config.py show --workdir "$PWD" --json
python3 scripts/watch.py --once
python3 scripts/watch.py --statusline
~~~

安装 Python 包后可将 `agy-codex-statusline` 用作状态栏命令。空闲时输出为空。需要查看特定任务时运行 `agy-codex-watch JOB_ID`。

## 叠加显示 Codex 进度（v2.8.0）

以下配置已在 macOS 的 agy 1.5.30 交互终端验证。先安装原生插件，再把 `statusLine` 合并到 `~/.gemini/antigravity-cli/settings.json`。若已有此字段，请更新原对象，保留其他设置。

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

新开 agy 会话。启动 Codex 任务后，内置状态栏下方会显示类似 `⠋ Codex (模型名/high) · 42s · 1 file · 正在运行测试` 的进度。旋转符号随刷新切换，并行时显示 `Codex ×N`。有阶段说明时只显示说明，没有说明时回退到当前或最近命令。静默满 30 秒后显示 `quiet` 时长。

全局 `show_steps` 默认为 `false`，仅接受 JSON 布尔值。需要查看事件步数时运行 `python3 scripts/config.py set --show-steps`，下次刷新即生效。用 `python3 scripts/config.py set --no-show-steps` 关闭，或用 `python3 scripts/config.py unset show-steps` 恢复默认。

默认每个窗口只统计并展示当前工作区的任务。命令从标准输入的 JSON 中读取 `cwd` 或 `workspace.current_dir`、`workspace.project_dir`，按当前目录、同一 Git 工作树、当前目录下的子项目依次匹配。没有匹配任务时不输出。例如 A 项目有两个任务、B 项目有一个任务，两个窗口分别显示 `Codex ×2` 和 `Codex`。

需要跨项目总览时，将命令末尾改为 `--statusline --all`。此时按全局计数，优先展示本地任务。没有匹配任务时，展示最早启动的任务并标注 `[项目名]`。如果没有传入工作目录，例如在 tmux 中直接调用，两种模式均按全局计数，显示最早的任务且不加目录标签。显示预算为 `max(40, terminal_width - 2)` 列，未提供有效宽度时使用 140 列。中文宽字符占两列，超长时显示省略号。

直接运行下面的命令即可模拟 agy 输入，空闲时应无输出。若任务运行中仍没有进度，请检查两端的 `AGY_CODEX_STATE_DIR` 是否一致且已启用持久化。如果单独为 MCP 服务指定了 `AGY_CODEX_CONFIG`，请让 `statusLine` 使用相同路径，以同步 `show_steps` 等展示设置。`agy -p` 不运行状态栏命令。

~~~sh
printf '{"cwd":"%s","terminal_width":180}\n' "$PWD" | python3 "$HOME/.gemini/config/plugins/agy-codex/scripts/watch.py" --statusline
~~~

## 单个项目

把规则示例合并进该项目由 agy 加载的指令文件。然后在项目目录运行 `agy`，直接描述需要实施的任务。 [项目规则示例](agy-project-rule.md)

## 跨项目使用同一个 Agent

在仓库根目录执行下面的命令。将示例 Agent 放到你的 agy 用户配置目录，此处为默认位置。

~~~sh
mkdir -p "$HOME/.gemini/config/agents"
cp examples/agy/codex-orchestrator.md "$HOME/.gemini/config/agents/"
agy agent
~~~

在 `agy agent` 的列表里看到 `codex-orchestrator` 后，就可以用原生命令启动。规划端沿用 agy 的模型配置，也可以用 `agy models` 查看账号可用的模型，并在启动新会话时用 `--model` 选择。

~~~sh
agy --agent codex-orchestrator
agy --agent codex-orchestrator --continue
agy --agent codex-orchestrator --resume CONVERSATION_ID
~~~

三条命令依次用于新会话、最近会话和指定会话。把 `CONVERSATION_ID` 换成实际会话 ID。可以按个人习惯添加终端快捷命令。

## 恢复时加载当前版本的交接规则

希望恢复旧会话时加载当前 Skill，可以选装 agy 的 `PreInvocation` 钩子。它只在启用后的首轮调用时读取规则，相同版本依据正文哈希去重。

~~~sh
cp examples/agy/codex-handoff.py "$HOME/.gemini/config/agents/"
~~~

Hook 依次查找 `AGY_CODEX_SKILL_PATH` 指定的文件、`$PLUGIN_ROOT/skills/agy-codex/SKILL.md`、源码仓库根目录的 `SKILL.md`、`~/.gemini/config/plugins/agy-codex/skills/agy-codex/SKILL.md`、`~/.gemini/config/skills/agy-codex/SKILL.md`。自定义安装路径时，可以在启动命令前加 `AGY_CODEX_SKILL_PATH=/absolute/path/to/SKILL.md`。此路径及执行器的 `AGY_CODEX_*` 设置未指定或为空白时，均回退到对应的 `CODEX_EXECUTOR_*` 旧变量。

把下面的 `codex-handoff` 对象合并到 `~/.gemini/config/hooks.json` 的顶层。已有同名条目时更新该条目。文件尚不存在时，可以直接用这个 JSON 创建。若 Hook 进程的 `PATH` 里没有 `python3`，用自己安装的 Python 可执行文件绝对路径替换它，含空格的路径需要加引号。

~~~json
{
  "codex-handoff": {
    "PreInvocation": [
      {
        "type": "command",
        "command": "python3 \"$HOME/.gemini/config/agents/codex-handoff.py\"",
        "timeout": 5
      }
    ]
  }
}
~~~

在希望启用 Hook 的启动命令前加 `env AGY_CODEX_HANDOFF=1`。这只给本次启动设置环境变量。

~~~sh
env AGY_CODEX_HANDOFF=1 agy --agent codex-orchestrator
env AGY_CODEX_HANDOFF=1 agy --agent codex-orchestrator --continue
env AGY_CODEX_HANDOFF=1 agy --agent codex-orchestrator --resume CONVERSATION_ID
~~~

## macOS 沙箱与浏览器验收

`AGY_CODEX_APPLY_SANDBOX` 仅由操作者设置。`apply` 默认使用 `workspace-write`，可显式启用 `danger-full-access`。`read` 始终使用 `read-only`。macOS 受限沙箱中启动 GUI 应用包可能在 `_RegisterApplication` 触发 `SIGABRT` 和系统崩溃弹窗。启动器会在新会话提示中禁止启动 GUI（第一层），并在命令事件符合该崩溃特征时记录 `macos_sandbox_gui_app_crash`（第三层）。由宿主浏览器验证页面和 WebGL，通过 `images` 将截图交给 Codex 复查。

可选的第二层防护使用 `examples/codex/block-sandbox-gui-apps.py` 在进程启动前拦截。操作者须将它合并到用户级 `~/.codex/hooks.json` 的 Bash `PreToolUse` 中，未受信任项目的 `.codex/hooks.json` 不会加载。仅在执行器的 macOS 受限沙箱中生效。将示例路径换成脚本的绝对路径，保留已有 Hook（如下面的 RTK 项）。
在 codex-cli 0.172.0 中，添加 Hook 后须在交互式 `codex` 会话中确认信任更新后的 `~/.codex/hooks.json` 一次（信任记录保存在 `~/.codex/.hook-trust/`），在此之前 `codex exec` 会静默跳过新 Hook。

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

## 验证交接

在临时项目里启动会话，然后说「在这个项目里创建 check.txt，写入 ok，完成后核对文件」。终端应显示 `start_codex` 工具调用，例如 `agy-codex/start_codex` 或原生插件命名空间下的 `agy-codex_agy-codex/start_codex`。调用会返回任务编号，随后终端应显示对同一编号的查询。遇到 MCP 权限提示时，可为本次测试授权。

单任务调用 `get_codex_result` 时只传 `job_id`，默认静默等待最多 55 秒。并行任务用 `wait_codex_jobs` 一起等待，默认等首个任务结束，下次只传剩余编号。要等齐可传 `wait_all: true`。仅在用户询问实时进度或怀疑任务停滞时，才用 `wait_seconds: 0` 配合 `include_progress: true` 或进度游标。

在支持轻量模型的 agy 会话中，可由轻量子 Agent 派发任务、静默轮询、运行约定测试并收集差异摘要。规划、关键差异和行为审查、最终验收都由主会话负责。独立里程碑之间可执行 `/compact`。通过原 MCP 连接调用 `list_codex_jobs` 可找回任务编号。

阶段变化时用一行转述 `progress_summary`。空闲时间增长时对比事件序号、命令耗时和最近说明。批量等待结束后检查 `all_succeeded` 及各类失败编号。

原目录或共享 `add_dirs` 的并发写任务可用 `allow_concurrent: true` 并分别声明 `write_scope`，如 `["src/parser"]` 和 `["docs"]`。Git 项目优先用独立工作树，并到返回的 `worktree_path` 验收。检查 `files_changed`（含 Git 或目录快照捕获的 shell 写入）及 `scope_violations`。`files_changed_complete: false` 表示快照不完整，`files_changed_shared_workdir: true` 表示可能包含其他任务的改动。

重启 MCP 或使用上面的 `--resume` 命令后，`list_codex_jobs` 和 `get_codex_result` 可从同一 `AGY_CODEX_STATE_DIR` 的 `<job_id>.jsonl` 找回结果和 `session_id`。遇到 `interrupted` 时先核对工作区，再用该会话编号续接。设置 `AGY_CODEX_STATE_DIR=off` 时仅保留进程内记录。

若文件内容与要求不符，给出实际读到的内容和预期内容，由规划端沿用 `session_id` 返工并复验。叫停任务用 `cancel_codex`。排查启动问题时，在执行器目录运行 `python3 scripts/doctor.py` 查看失败的检查。
