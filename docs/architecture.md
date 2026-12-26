# 模块边界

- 仓库根目录负责[安装与卸载](installation.md)、发行文件清单和隔离测试。安装器只读取 `loops/codeloop/` 下明确列出的文件，安装后保留模块内相对路径。
- [CodeLoop](../loops/codeloop/README.md) 维护工程规则、宿主适配、专项模式、示例、工具和评测。执行者分工和验收流程见[工作原理](../loops/codeloop/docs/architecture.md)。
- WorkLoop 和 WriteLoop 暂不发布。两个目录可独立重建，内容变化不应影响 CodeLoop 的安装指纹、测试或宿主入口。

项目安装以项目目录为根，个人安装以用户主目录为根。`.loopstack/current/` 保存发行文件，`.loopstack/install.json` 记录内容摘要和受管入口。个人配置与审查记录分别在 `~/.loopstack/local/` 和 `~/.loopstack/state/`，不随发行文件分发或卸载。
