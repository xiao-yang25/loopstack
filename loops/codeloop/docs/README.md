# CodeLoop 使用指南

[返回首页](../README.md) · [Codex 入口](../adapters/codex/AGENTS.md) · [Antigravity 入口](../adapters/antigravity/AGENTS.md)

第一次使用可以直接试跑[已有项目排障案例](../examples/existing-project/README.md)，无需安装。

| 我想做什么 | 从这里开始 |
| --- | --- |
| 理解主会话如何分工、验收和复盘 | [工作流架构](architecture.md#工作流架构) · [任务分流](architecture.md#任务分流) |
| 谁执行、谁审查、如何换会话 | [任务委派](architecture.md#谁负责交付) · [独立审查](architecture.md#独立审查与验收) · [任务接续](architecture.md#跨会话与跨宿主接续) |
| 跨会话控制 CLI 独审轮次 | [可选 workflow-review](review-cli.md) |
| 挑战已有判断或独立设计两套方案 | [专家团原理与模式选择](council.md) |
| 写技术文档、组织图表和检查排版 | [文档写作与排版](../modes/documentation.md) |
| 长期使用 CodeLoop | [安装结构](installation.md#安装后读取哪些文件) · [个人安装](installation.md#个人安装) · [项目安装](installation.md#项目安装) · [迁移已有配置](installation.md#个人偏好与旧入口迁移) |
| 初始化项目、组织专家团或跨会话交接 | [使用案例与 Skill](../examples/README.md) |
| 让 Agent 调用 OpenAI 或 DeepSeek | [调用与回执](api.md#调用与回执) · [启用 workflow-api](api.md#启用命令行入口) |
| 查看模型用量，核对任务分派 | [统计原理](statistics.md#从记录到结论) · [本地统计](statistics.md#本地统计) · [API 回执](statistics.md#可选的-api-回执统计) · [漏派与效果对照](statistics.md#可选的漏派筛选与效果对照) |
| 判断工作流改动是否有效 | [自进化原理](evolution.md) · [周期审视](../evolution/workflow_evolution.md) · [行为评测](../evals/README.md) |
| 升级或回退 | [版本与升级](installation.md#版本与升级) · [更新记录](../CHANGELOG.md) |
