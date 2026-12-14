## Antigravity (`agy`) 项目实施交接

在 Antigravity (`agy`) 中，用户要求实施或指定 Codex 审查项目时，按已安装的 `agy-codex` Skill 交接。纯问答和仅要方案的请求在当前会话完成。交接和汇报沿用用户语言，写清相关文件、约束和验收条件。截图通过 `images` 传入本地路径，并在任务中描述需要核对的细节。

模型、档位、配置档案和时限按显式参数、用户配置中的项目规则、全局值、环境变量逐项解析。不要在项目中写入执行器配置。

调用 `start_codex` 并保存 `job_id`。只读审查可以并行。Git 实施前检查已有改动和工作树，多个独立写任务优先各传 `worktree: true`。按返回的 `worktree_path` 核查、整合并测试。原目录并发写入时用 `allow_concurrent: true` 并为每个任务声明互不重叠的 `write_scope`。

单任务用 `get_codex_result` 只传 `job_id`，静默等到结束或本次等待到期。并行任务优先用 `wait_codex_jobs`，默认等首个任务结束，后续只传剩余编号。要等全部任务可传 `wait_all: true`。仅在排障时用 `wait_seconds: 0` 配合 `include_progress: true` 或单任务游标 `after_progress`。

可由轻量子 Agent 派发任务、静默轮询、运行约定测试并收集关键差异片段。主会话负责规划、检查关键差异与实际行为，并决定是否验收。验收发现缺口时，用返回的 `session_id` 继续返工。用户叫停时用 `cancel_codex`，检查部分改动。

普通轮询返回 `running` 时，若没有 `report_progress: true`，完全静默，不分析、不播报。仅在有该标记且 `progress_summary` 显示实质新阶段时，用用户语言简短播报一行。无论是否播报，都在同一轮立即继续轮询。疑似停滞时对比 `idle_seconds`、`progress_seq`、当前命令时长和最近说明。批量任务结束后检查 `all_succeeded`。

`files_changed` 合并文件事件和 Git 或目录快照，包含 shell 写入。检查 `scope_violations` 中的越界路径。若有 `files_changed_complete: false`，补查工作目录；若有 `files_changed_shared_workdir: true`，核对并发改动的归属。

MCP 重启、`/compact` 或 `agy --resume` 后，沿用同一 `AGY_CODEX_STATE_DIR`。用 `list_codex_jobs` 和 `get_codex_result` 从 `<job_id>.jsonl` 找回最终结果或 `interrupted` 状态。检查已有修改，再用记录中的 `session_id` 续接剩余工作。

## macOS 沙箱与浏览器验收

以下执行器设置优先读取 `AGY_CODEX_*`，未设置或为空白时使用对应的 `CODEX_EXECUTOR_*` 旧变量。

`AGY_CODEX_APPLY_SANDBOX` 仅由操作者设置。`apply` 默认使用 `workspace-write`，可显式启用 `danger-full-access`。`read` 始终使用 `read-only`。macOS 受限沙箱中启动 GUI 应用包可能在 `_RegisterApplication` 触发 `SIGABRT` 和系统崩溃弹窗。启动器会在新会话提示中禁止启动 GUI（第一层），并在命令事件符合该崩溃特征时记录 `macos_sandbox_gui_app_crash`（第三层）。由宿主浏览器验证页面和 WebGL，通过 `images` 将截图交给 Codex 复查。

可选的第二层防护使用 `examples/codex/block-sandbox-gui-apps.py` 在进程启动前拦截。操作者须将它合并到用户级 `~/.codex/hooks.json` 的 Bash `PreToolUse` 中，未受信任项目的 `.codex/hooks.json` 不会加载。仅在执行器的 macOS 受限沙箱中生效。将示例路径换成脚本的绝对路径，保留已有 Hook（如下面的 RTK 项）。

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
