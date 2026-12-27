# LoopStack

[English](README.md) · **简体中文**

LoopStack 当前提供 [CodeLoop](loops/codeloop/README.md)，用于在 Codex 和 Antigravity 中组织工程开发、排障、独立审查和交接。WorkLoop 和 WriteLoop 留待独立重建，当前不参与安装和验证。

## 从一次请求重试开始

一个订单请求超时后，客户端重试了一次。日志里有两次发送，用户反馈库存扣了两次。怎样区分客户端更换请求 ID 和服务端去重失效？

将[示例代码和提示词](loops/codeloop/examples/existing-project/README.md)交给 Agent，先让它沿调用链定位问题，列出判断所需的服务端证据。试用时可以直接引用 [Codex 入口](loops/codeloop/adapters/codex/AGENTS.md)或 [Antigravity 入口](loops/codeloop/adapters/antigravity/AGENTS.md)，无需安装。

## 预览安装

在仓库根目录使用 Python 3.11 或更高版本运行以下命令。只接入一个宿主时，将 `all` 换成 `codex` 或 `antigravity`。

```sh
python3 -B install.py --host all --dry-run
```

确认预览中的宿主、目录和受管范围后，按[安装说明](docs/installation.md)操作。

[模块边界](docs/architecture.md) · [CodeLoop 使用指南](loops/codeloop/docs/README.md) · [更新记录](CHANGELOG.md) · [贡献指南](CONTRIBUTING.md)
