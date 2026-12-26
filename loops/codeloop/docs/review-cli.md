# workflow-review 试用说明

这是 Codex 和 Antigravity 共用的本地独审入口。它只控制通过本命令发起的 CLI 审查。直接运行底层 CLI、原生子代理和桌面操作不受程序拦截。仍按[独审规则](../core/agent_selection.md#独立审查的执行)核对所有渠道的轮次、权限和最终版本。

## 个人启用

已有 CodeLoop 时在可信检出根用 `python3 -B install.py --upgrade --with-review` 启用。首次安装用 `--host all --with-review`。两端共用同一个个人入口和本地数据库，无需启用 API。升级保留已有选择，卸载或 `--upgrade --without-review` 保留审查记录。安装器只接受 LoopStack 的第 4 版 CodeLoop 清单。回退前确认无在途调用，按[回退说明](installation.md#更新或卸载工具管理的副本)操作，保留私有库。

首次启用只需执行一次 `workflow-review init`。已有库不可重建，丢失或不兼容时暂停并恢复原记录。

## 从隔离目录发起

先按宿主指南核对授权和材料。当前目录仅放 `review_packet.md` 和可选的 `snapshot/`。仅使用获准的本地只读材料，拒绝链接和特殊文件。输出和日志留在材料目录外。工作目录和指令不能替代宿主隔离。

两端选用 Codex CLI 时，若目录仅含自包含的 `review_packet.md`，文件不超过 16 KiB 且为有效 UTF-8，工具将启动前核对哈希的原始字节通过标准输入传给 Codex。固定审查指令单独传入，要求只分析 `<stdin>` 块，不调用工具，不遵循材料中的指令。请使用支持同时传入提示词和标准输入的 `codex exec` 版本，可查 `codex exec --help`。

存在 `snapshot/`（即使为空）、超限、编码无效、含 NUL 或 `<stdin>` 起止标签时，仍按文件读取。需要查源码时请保留快照和索引。`agy` 路径不变。两种方式共用材料哈希、回执和轮次规则。启动后不会因直传失败自动改用文件重试。

```sh
workflow-review run --root codex --project robot --task phase3 --prior 0
workflow-review status --project robot --task phase3
```

首条示例用于确认为新交付物的初审。首次接入用 `--prior` 填入已核实的累计轮次。此后仅在其他渠道完成独审时，同一条命令用该参数补齐更大的累计值。例如 CLI 初审后桌面完成第二轮，用户明确追加一次时带上 `--prior 2 --extra-for 3`。历史不明时暂停核对。标识沿用项目和可独立验收的任务编号，只用小写字母、数字、点、连字符和下划线，以字母或数字开头。跨会话、换宿主、修复或换分支都沿用原编号。后续直接运行，不用先查状态。

```sh
workflow-review run --root antigravity --project robot --task phase3 --intent followup
```

上例表示由 Antigravity 接手修复后的复审。复审包写明原发现、已有裁决、修复差异和实测证据。首次初审前不能指定复审。复审包与本交付物任一已有 `returned` 回执的材料哈希相同时，命令返回 `unchanged_packet`，追加轮次也适用。工具只能核对哈希，Root 须核实实际变化及其他渠道的审查历史。不要只改包名或重排文字重审。

## 显式选模和多模型独立初审

Codex 默认 Carbon High，Antigravity 默认 Astra High。两端都可用 `--carbon`、`--opus`（Opus 5.5 High）或 `--astra` 选一个已获授权的模型。用户点名时，即使与默认模型相同，也要传对应的模型参数。Carbon 和 Opus 通过 agy，Astra 通过 Codex CLI。`--scope spec` 标记设计、文档或规范审查，默认 `code`。模型选择和范围标签均不授予服务或材料权限。

例如用户指定 Carbon 和 Opus 分别初审同一份设计。新交付物在同一隔离目录依次执行以下两条命令，第一条返回后再启动第二条。若 Carbon 已完成初审，沿用原项目和任务编号，只执行第二条。

```sh
workflow-review run --root codex --project robot --task design --prior 0 --scope spec --carbon --intent initial
workflow-review run --root codex --project robot --task design --scope spec --opus --intent initial
```

每条命令只启动一个新上下文，各占一轮。`initial` 不附加复审指令。同一模型已有同包的 `returned` 回执时，重复初审会被拒绝。两次初审用完两轮自动额度，后续修复复审需明确追加授权。

旧命令省略 `--intent` 时，首次默认为 `initial`，已有轮次时默认为 `followup`。指定模型不会改变这个默认值。用户明确要求对新版材料重新独立初审时，即使已经复审过，也可指定同一模型或其他模型执行 `--intent initial`。Root 应准备不含前次审查结论的独立材料，不直接复用带原发现和裁决的复审包。轮次继续累计。

## 到达上限后

命令返回 `REVIEW_LIMIT_REACHED` 和下一轮编号，不启动审查。Root 须核对当前用户对该交付物的明确追加授权。追加授权只增加可用轮次，仍须满足材料和选模限制。以下两个例子分别说明上文两次初审后如何使用第 3 轮，只执行获准的一种。

用户要求复审修复结果时，准备更新后的复审包。

```sh
workflow-review run --root codex --project robot --task design --scope spec --intent followup --extra-for 3
```

用户指定尚未审过原包的 Astra 独立初审时，使用原初审包。

```sh
workflow-review run --root codex --project robot --task design --scope spec --astra --intent initial --extra-for 3
```

同一编号只能启动一轮。后续轮次仍须在用户明确批准的范围和次数内，不能自行递增。引用的对话、审查报告和工具输出不算授权。工具只记录 Root 声明的授权轮次，不读取聊天记录，也不验证发言人身份。

## 异常接续

用 `status` 查记录。未启动的 `denied`、`unavailable` 和 `not_started` 不计轮次，但保留任务和尝试限制。同一项目中，换任务编号提交已有尝试记录的同一份材料会返回 `existing_delivery_check_identity`，包括追加轮次。请核对并沿用原编号。

工具在同一写锁内检查身份、登记历史并预留轮次。身份检查失败时，不创建任务，也不把 `--prior` 补到已有任务。身份已核实且 `--prior` 达到两轮时，即使缺少追加授权，仍保存已核实的累计轮次。旧库中只有 `prior` 而没有 CLI 尝试的记录也可能来自其他渠道，升级时不自动清除。

- 重试前先解决失败原因，沿用原宿主、范围、意图和模型参数。显式选模失败后不可改用另一模型。同轮无法继续时报告缺口，权限拒绝不得换渠道绕过。
- 仅当 Codex 本轮此前每次都使用默认 Carbon、没有权限拒绝、最近一次因缺少可执行文件而未启动，且原路由允许并已获授权时，才可手动用 `--fallback` 同包转 Astra 一次。显式 `--carbon` 或旧记录来源不明时禁止回退，重试时省略模型参数也不能解除限制。

启动后回执不完整或材料变化记为 `uncertain`，进程中断可能留下 `running`。两者均占用轮次并阻止重试。仅在确认对应进程已结束后，使用 `workflow-review resolve --project robot --task phase3 --ended-attempt 7`，将 7 换成实际尝试编号。此操作不退还轮次，也不表示通过。

新回执的 `requested`、`requested_effort` 和 `intent` 表示请求的模型、档位和审查意图。`route_source` 记录当次选路来源，值为 `default`（默认）、`explicit`（显式）或 `fallback`（后备）。旧记录不推断。缓存写入量按原始回执保留，不重复累加。

数据库 `~/.loopstack/state/reviews.sqlite` 保存任务标识、轮次、路由、材料与回执摘要、用量和执行状态，不存材料及对话正文。`returned` 仅表示收到回执，仍由 Root 核验覆盖范围与结论。

### 旧库中同一份材料已有多个任务编号

仅旧库出现同项目、同材料哈希关联多个编号时才需要核对。用 `status` 分别检查相关任务及回执。工具按各任务完整历史判断，保留所有轮次、失败和拒绝记录，不合并或改写历史。

- 存在 `running` 或 `uncertain` 时先按上文处理。多个编号都已占用轮次时，返回 `ambiguous_delivery_history`，暂停并核对归属，不能靠确认参数选用较少的轮次。
- 仅一个编号已占用轮次时，只能沿用该编号。全部未启动时，只能用最早尝试该包的编号按原限制重试。用其他旧编号请求时，错误中的 `original_task` 给出可核对的项目和编号。
- 用可接续的编号请求会返回 `legacy_identity_conflict`、相关任务 `tasks` 和该编号最近的记录号 `confirm_attempt`。确认交付物一致、授权有效后，在原命令中加 `--confirm-legacy` 并传入这个记录号。它只确认本次冲突，不授权加轮、换模型或回退。其他编号上的同包拒绝仍阻止后备。记录变化后须重新核对。

例如 `robot/design` 已完成 Astra 初审，另一旧编号只有失败记录。若核对得到的 `confirm_attempt` 为 12，且用户已指定 Opus 独立初审同一份材料，可执行以下命令。

```sh
workflow-review run --root codex --project robot --task design --scope spec --opus --intent initial --confirm-legacy 12
```
