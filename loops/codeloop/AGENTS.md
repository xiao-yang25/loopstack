# CodeLoop 模块维护

本文件供维护 CodeLoop 的 Agent 使用。使用工作流时，从 [README](README.md) 选择 [Codex](adapters/codex/AGENTS.md) 或 [Antigravity](adapters/antigravity/AGENTS.md) 入口。

- 共享规则维护在 `core/`，专项指南在 `modes/`，宿主差异在 `adapters/`。修改时检查引用和相对路径。
- `templates/` 与 [改进记录](evolution/workflow_evolution_log.md) 只放空白示例，实际凭据、授权、回执和会话标识留在仓外。
- 评测材料或加载逻辑改变时，按 [评测说明](evals/README.md) 做离线检查。运行真实模型需另获授权。
