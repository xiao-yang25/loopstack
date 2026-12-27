# CodeLoop

[English quick start](#english-quick-start) · [简体中文](#从一次排障开始)

**一套面向 Codex 和 Antigravity 的自进化工程工作流。**

CodeLoop 的愿景是让团队在一个项目中解决过的问题，成为下一个项目可以复用的经验。开发者决定目标和取舍，Agent 按项目约束执行，团队用可复现的结果验收。

## 从一次排障开始

源码中的模块根目录是 `loops/codeloop/`，安装后为 `.loopstack/current/`。在你的项目里打开会话。把下方路径换成本地 [Codex 入口](adapters/codex/AGENTS.md) 或 [Antigravity 入口](adapters/antigravity/AGENTS.md) 的实际路径，即可试用。

```text
按 <模块根目录>/adapters/codex/AGENTS.md 只读排查一个问题。
请求超时重试后偶尔重复扣减库存。请沿调用链找出可能重复执行的位置，
说明还需要什么证据，以及怎样用最小用例验证。不要改代码或访问外部服务。
```

没有现成项目？[用一段示例代码试跑](examples/existing-project/README.md)。如果你想长期使用，可[安装到个人环境或项目](docs/installation.md)。

## 工作流如何进化

假设一次排障发现，两个并发请求可能同时通过去重检查。修复代码后，可以把这次教训变成一条可重复验证的工程经验。

1. **留下证据**。在项目里保留能复现重复扣减库存的并发测试。
2. **提炼规则**。如果多个项目都漏掉了这类问题，在审查指南中补一个问题——两个请求能否同时通过检查？
3. **验证改进**。用同一组案例对比新旧指南，检查能否发现并发缺陷，也检查是否误报正常重试。

[自进化原理图](docs/evolution.md)展示了如何从任务证据走到规则改进。[周期审视](evolution/workflow_evolution.md)用于发现反复出现的问题，[行为评测](evals/README.md)用于检验改进。团队决定哪些建议进入共享规则。安装不会自动启动周审。

## 继续探索

[文档导航](docs/README.md) · [工作原理](docs/architecture.md) · [专家团](docs/council.md) · [案例与 Skill](examples/README.md) · [更新记录](CHANGELOG.md) · [贡献指南](CONTRIBUTING.md)

## English quick start

CodeLoop helps teams turn a bug they fixed in one project into a check they can reuse in the next. You choose the task and set limits on what the agent may do. The agent follows the project's rules and reports what it could verify.

**Trying CodeLoop for the first time?** The [retry example](examples/existing-project/README.md#retry-example) includes a small Python client, a prompt, and a way to check the answer. You can use it without installing anything.

For installation instructions in English, open `docs/installation.en.md` at the root of the LoopStack repository. The [detailed installation guide](docs/installation.md) and the adapter instructions are in Chinese.

### Investigate a bug in your own project

Open a session in your project. Replace `<symptom>` with what you observed and what you expected to happen.

- **Without installation**, replace `<adapter-file>` with the absolute path to [`adapters/codex/AGENTS.md`](adapters/codex/AGENTS.md) or [`adapters/antigravity/AGENTS.md`](adapters/antigravity/AGENTS.md) under `loops/codeloop/` in your LoopStack checkout.
- **After installation**, omit the first line if your host already loaded the adapter. Otherwise, use the same adapter path under `.loopstack/current/` in your home directory or project root.

```text
Follow <adapter-file>.
Reply in English. Investigate this issue using only local files.
<symptom>
Trace the relevant call path and identify possible causes.
What evidence would distinguish the possible causes?
Propose the smallest offline test. Do not edit files or contact external services.
```

### Turn a finding into a review check

Suppose the investigation shows that two concurrent requests can both pass a duplicate check. Keep a test that reproduces the race. If the same mistake recurs across projects, add a review question asking what prevents both requests from committing. Compare the old and new guidance on the same examples, including safe retries, to see whether reviewers catch the race without raising false alarms.

Your team decides which findings become shared rules. Installation does not schedule periodic workflow reviews. See the [workflow diagram](docs/evolution.md) and [evaluation guide](evals/README.md) for details in Chinese.
