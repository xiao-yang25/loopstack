# 使用案例与 Skill

[返回 CodeLoop](../README.md)

## 按场景试用

三个示例可以单独使用。它们分别从日志、客户端和服务端分析重试能否引起重复执行。

| 场景 | 可以直接使用的材料 | 关键判断 |
| --- | --- | --- |
| [从零开发](../examples/greenfield/README.md) | 命令行工具的任务描述、输入和预期输出 | 首次发送算不算重试？ |
| [接手已有项目](../examples/existing-project/README.md) | 一段故障代码、既有契约和只读排查提示 | 两次发送能否证明两次扣减？ |
| [多模型协作](../examples/multi-agent/README.md) | 并发修复任务、分工示例和验收方法 | 怎样识别用全局串行换来的测试通过？ |

新项目可选用 [README 模板](../templates/project/README.md)和[项目入口模板](../templates/project/AGENTS.md)。复制到项目后替换尖括号内容，删除不适用的行。已有项目只补缺失信息。跨会话时优先复用任务记录，缺少入口再用[交接模板](../templates/handoff.md)。

## 用 codeloop-init 接入项目

在目标项目的会话里，明确要求读取 [codeloop-init](../skills/codeloop-init/SKILL.md)。把下方占位符换成源码的 `loops/codeloop/` 或安装副本的 `.loopstack/current/` 路径，任选一个例子。

```text
用 <CodeLoop 模块目录>/skills/codeloop-init/SKILL.md 初始化当前空仓。
目标是统计每个请求的重试次数。先只写首版用法和验收条件，不写代码。
```

```text
用 <CodeLoop 模块目录>/skills/codeloop-init/SKILL.md 接入现有仓库。
围绕超时重试，核对文档、实现和测试。只读列出缺口，先不修改。
```

## 用 codeloop-council 组织专家团

已采用宿主入口时，直接说「请专家团挑战这个方案」或「请专家团分别出案」即可。需要显式指定 [codeloop-council](../skills/codeloop-council/SKILL.md) 时，把下方占位符换成源码的 `loops/codeloop/` 或安装后的 `.loopstack/current/`，任选一种问法。

**Challenge · 挑战原案**

```text
用 <CodeLoop 模块目录>/skills/codeloop-council/SKILL.md 挑战当前判断。
我认为重复扣减是因为客户端重试时更换了请求 ID。
哪些证据能把它与服务端并发去重失效区分开？只讨论，不做实验。
```

**Arena · 独立出案**

```text
用 <CodeLoop 模块目录>/skills/codeloop-council/SKILL.md 分别设计两套方案。
同一租户的同一请求只允许一个回调执行，不同请求可并行。
请比较正确性、锁竞争和失败后的重试行为。只出方案，不改代码。
```

两种模式的区别见[专家团原理图](../docs/council.md)。执行者和调用边界见[专家团分工](../core/agent_selection.md#专家团)。两种问法都可能产生模型调用费用。

## 用 codeloop-handoff 交出或接手任务

在原会话中选「交出」，在接收方会话中选「接手」。也可以单独使用其中一种。下方的任务记录路径是示例，请换成目标项目中已有的记录。

**交出任务**

```text
用 <CodeLoop 模块目录>/skills/codeloop-handoff/SKILL.md 把重试修复交给 Antigravity。
只给可复制的启动提示，引用 docs/retry.md 的回归章节。说明仍在运行的测试由谁负责，不写文件。
```

**接手任务**

```text
用 <CodeLoop 模块目录>/skills/codeloop-handoff/SKILL.md 接手 docs/retry.md 中的回归任务。
先核对测试状态和未提交差异。只读说明哪些结果仍然有效、下一步做什么。
```

## 调用方式

上述 [项目接入](../skills/codeloop-init/SKILL.md)、[专家团](../skills/codeloop-council/SKILL.md)和[任务交接](../skills/codeloop-handoff/SKILL.md)均随副本分发。保留它们与共享指南、模板的相对位置。安装器不向宿主注册或自动调用 Skill。若宿主已另行注册并能发现，可直接点名 `$codeloop-init`、`$codeloop-council` 或 `$codeloop-handoff`。
