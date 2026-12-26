# LoopStack 更新记录

## 未发布

- 当前发行范围为 [CodeLoop](loops/codeloop/CHANGELOG.md)。WorkLoop 和 WriteLoop 留待重建，安装器拒绝直接选择这两个模块。
- 安装目录统一为 `.loopstack/`。宿主入口使用 `loopstack:begin` 和 `loopstack:end` 标记。新安装不读取其他工具的安装清单或个人配置。
- 项目接入、任务交接和专家团分别使用 `codeloop-init`、`codeloop-handoff` 和 `codeloop-council`。使用时按[示例](loops/codeloop/examples/README.md)显式指定。
