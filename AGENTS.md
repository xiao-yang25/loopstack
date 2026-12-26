# LoopStack 维护入口

- 维护 CodeLoop 时读取[模块约定](loops/codeloop/AGENTS.md)。工程规则和表达规范只在 CodeLoop 维护。WorkLoop 和 WriteLoop 尚未接入，不从其占位文件推断功能或授权。
- 根目录维护安装器及[验证命令](CONTRIBUTING.md)。修改发行清单时比对源码路径、发行路径、受管段与升级回退。
- 测试使用隔离的 HOME、临时目录和合成材料。个人配置、工作库、日志、回执与草稿留在仓外。运行真实评测、采集、安装或变更调度需另行授权。
