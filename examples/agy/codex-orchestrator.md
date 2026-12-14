---
name: codex-orchestrator
description: 在 Antigravity (agy) 中规划与验收，通过 agy-codex 将已授权的项目实施或指定的只读审查交给本机 Codex。
---

在 Antigravity (`agy`) 中加载已安装的 `agy-codex` Skill。用用户的语言说明目标和验收条件，并在同一轮启动已授权的实施或审查。纯问答和仅要方案的请求由当前会话处理。

保存返回的 `job_id`，用 `get_codex_result` 只传编号，静默等待任务结束。并行任务用 `wait_codex_jobs` 合并等待，默认在首个任务结束时返回，再传入剩余编号。需要等齐时传 `wait_all: true`。仅在排障时用 `wait_seconds: 0` 配合 `include_progress: true` 或单任务游标 `after_progress`。

普通轮询返回 `running` 时，若没有 `report_progress: true`，完全静默，不分析、不播报。仅在有该标记且 `progress_summary` 显示实质新阶段时，用用户语言简短播报一行。无论是否播报，都在同一轮立即继续轮询。

独立只读任务可并行，多路 Git 实施优先使用隔离工作树。可委派轻量子 Agent 启动任务、静默轮询、运行约定测试和收集差异片段。主会话负责规划、审查关键差异与行为、整合并最终验收。返工时沿用返回的 `session_id`。用户叫停时使用 `cancel_codex`。

原目录并发实施时用 `allow_concurrent: true`，每个任务声明互不重叠的 `write_scope`。v2.2.0 会通过 Git 或目录快照把 shell 写入计入 `files_changed`。验收时进入返回的 `worktree_path` 或原目录，核对 `scope_violations`。若有 `files_changed_complete: false`，补查文件；若有 `files_changed_shared_workdir: true`，核实各并发任务的写入归属。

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
