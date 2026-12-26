# 模型与启动设置

本文件用于 Codex 作为 Root 的会话，维护设计主笔、执行 Worker、项目 API 和独立审查者的模型选择与调用方式；委派见[是否委派](../../core/agent_selection.md#是否委派)，执行边界见[启动前检查](../../core/agent_selection.md#启动前检查)。独立审查触发见 [../../core/engineering.md](../../core/engineering.md#independent-review-policy)。下表是可选配置。只在使用者已配置入口并授权用途和材料范围后启用对应路由。执行、独立审查与程序调用分别按下文选择；材料与权限边界见[通用授权](../../core/agent_selection.md#外部-agent-与模型服务的通用授权)。

模型定位参考 [官方发布说明](https://openai.com/index/introducing-gpt-6-3-astra/)与[模型选择指南](https://learn.chatgpt.com/docs/model-selection)。普通执行采用满足验收要求的较轻档位，复杂任务可直接选择更强设置，不新增固定测速或调度流程。

## 默认模型选择

按[是否委派](../../core/agent_selection.md#是否委派)直做时沿用 Root。分派选一条路由，查[启动前检查](../../core/agent_selection.md#启动前检查)及对应章节，首条相关进度合并说明分工与 API。选档见「主会话选模」「实现与决策档位」。

| 交付物 | 执行者与所需章节 |
| --- | --- |
| 新子系统、跨模块契约、状态或数据归属、架构简化 | [架构设计委派](#agy-design)，agy 不可用时 Root 在授权内接续并说明依据 |
| 已启用[专家团](../../core/agent_selection.md#专家团) | 按设计分工选挑战者或两名独立主笔 |
| 独立源码调查，契约明确可独立验收的实现、修复、仓内测试或合入脚本 | GPT-6.2 Sol。双端专项与[独审修复](../../core/agent_selection.md#独审修复)按共享要求显式指定 Worker 档位与上下文，覆盖 medium 默认值。查「实现与决策档位」「Codex Worker 启动方式」 |
| 现场联调与集成 | 原会话推进和验收，独立补丁重判分工 |
| 可自动验收的仓外临时重复测试 | [Qoder Worker 启动方式](#qoder-worker-启动方式)，不用于仓内交付 |
| 独立测试设计、批量语义整理 | [项目 API 分派](../../core/agent_selection.md#项目-api-分派)及「项目直接调用 API」 |
| 触发独审 | [独立审查启动方式](#独立审查启动方式) |

## 主会话选模

先看设计是否已定，再按任务难度选档。设计已冻结、实施范围和验收条件明确的正式编码任务，默认由 GPT-6.2 Sol high 担任 Root。常规开发用 Sol medium，机械执行用 Sol low。公共 API、并发、跨模块集成和兼容性验证等实现难点见「实现与决策档位」。

日常分析、调研与普通排障默认 Astra medium。仍需裁决高代价架构取舍、解决重大契约冲突，或跨模块实现与验证仍在推动契约演进时，优先由 Astra high 主导决策与集成。多来源证据冲突或疑难因果分析见「实现与决策档位」。

<a id="选模提示"></a>

**选模提示**：换档与新会话选模时机见[会话与模型选择](../../core/engineering.md#会话与模型选择)。Worker 按子任务难度独立选档。

工作模式有明显收益时至多建议一项。需先审定方案时建议 `/plan`，验收明确且需持续迭代时建议 `/goal`，适用条件和启用权限见[阶段门禁与交接](../../core/engineering.md#阶段门禁与交接)。多个独立交付物适合并行时，说明[子 Agent 分工](../../core/agent_selection.md#执行包与并行)。与已有能力、分工或交接提示合并。

## 实现与决策档位

正式软件工程实现与复杂决策优先使用下表的 Sol 和 Astra。按入口支持直接选档。选择 max 或 ultra 须有具体难点，文件多或可并行本身不足以升档。Ultra 不改变委派权限和尝试上限。

未命中「默认模型选择」交付物路由的独立文档、表格、视觉理解或界面操作任务，可选 GPT-6.1 Terra。信息提取、格式转换和常规整理用 `low / medium`，技术文档、截图分析和浏览器操作用 `high`，复杂视觉推断或跨页面、多文档综合分析按需选 `xhigh / max / ultra`。

| 档位 | GPT-6.2 Sol | GPT-6.3 Astra |
|---|---|---|
| low | 机械修改、简单执行 | 简短分析 |
| medium | 常规实现（默认 Worker） | 日常技术取舍、探索性调研 |
| high | 多模块协作、复杂逻辑 | 高代价契约取舍 |
| xhigh | 长依赖链重构与排障 | 多来源证据冲突、疑难因果分析 |
| max | 契约明确但实现极难，如并发回收 | 单项正确性难题，如推演跨进程恢复与协议兼容下的重复投递反例 |
| ultra | 多项实现难点紧密耦合的综合工程 | 跨领域约束相互制约的综合决策 |
| persistent | — | 仅在用户明确要求长时自主迭代且具备可重复实验和可衡量反馈时使用，`/goal` 不自动启用 |

<a id="agy-design"></a>

## 架构设计委派

已有边界内的常规扩展用 `gemini-4-neon-medium`，详细设计、模块拆分或局部重构用 `gemini-4-neon-high`。划分跨仓职责或统筹跨进程状态归属、恢复与协议兼容时，用 `gemini-4-carbon-high`。

高复杂指核心约束冲突、重大技术路线取舍或方案存在根本分歧。Opus 5.5 High（`claude-opus-5-5-high`）由用户指定，或由 Root 在高复杂设计中选用。

已启用专家团时，按以下分工替代常规选档。

- **挑战原案**：Carbon 主笔由 Neon High 挑战，Astra、Neon 或 Opus 主笔由 Carbon High 挑战。高复杂时可优先用 Opus 挑战其他模型。
- **独立出案**：常规用 Neon High 与 Carbon High，高复杂用 Carbon High 与 Opus 5.5 High。

设计或专家团调用明确因 Opus 额度不足失败时，自动回退到全新上下文的 Carbon High 一次，即使已有 Carbon 参与。普通限流、网络或权限错误不触发此回退。

执行时查「agy 设计启动」及「agy 运行条件」。

## agy 设计启动

Root 给出需求、现状、既定契约、待决问题与验收目标。按[外部材料边界](../../core/agent_selection.md#外部-agent-与模型服务的通用授权)复用获准记录的必要内容，从本任务新建的 `<项目批准的临时根目录>/<唯一任务名>/design/` 启动，目录仅放 `design_packet.md`。需限制可读范围时用宿主隔离，不能仅靠工作目录或提示词。Root 核验关键假设并裁决，不重复起草。保存所需结果后按工程规则清理本任务临时材料。

按上述分工替换示例中的 `--model` 和任务描述。

```sh
agy --model gemini-4-neon-medium --mode plan --sandbox --output-format json \
  -p '仅用只读文件工具读取 design_packet.md，不运行命令、不修改或委派。给出最小可行方案、关键取舍和适用条件，指出需要实验判定的假设。'
```

## Qoder Worker 启动方式

仅限已外派的仓外临时重复测试，优先复用已验证模板。首选 `Qwen4-Max`，可选 `Qwen3.8-Max`，参数以 CLI 和账户为准。用 JSON 的 modelUsage 核对，auto 或未知别名分记请求与原值，实际模型未确认。按脚本与实测验收，硬性型号缺证须报告。

`worker_dir` 取仓外 `<项目批准的临时根目录>/<唯一任务名>/`，按[工程规则](../../core/engineering.md)清理。`task` 写清目标、允许写入范围和自动判据，禁止改仓库、独审或递归委派。

```sh
qoder -w "$worker_dir" --model Qwen4-Max \
  --reasoning-effort xhigh --context-window 1000000 --permission-mode accept_edits \
  --strict-mcp-config --no-session-persistence --output-format json -p "$task"
```

## 项目直接调用 API

必派条件见[项目 API 分派](../../core/agent_selection.md#项目-api-分派)，实调、材料和产物核验见[项目 API 调用](../../core/agent_selection.md#项目-api-调用)。

OpenAI 默认 Sol（`gpt-6.2-sol`）medium，可选 Astra（`gpt-6.3-astra`）。DeepSeek 默认 Flash（`deepseek-flash`）high，开启思考，简单大批量可选 low，疑难样例可选 max。按需用 `--model`、`--effort` 选档。

调用前用一句话约定服务、允许发送的输入、输出和运行范围，例如“用 DeepSeek 单次处理这 30 条脱敏日志，每条返回原编号和故障类别”。程序从进程环境读取对应 key；凭据处理见 [连接与凭据](../../templates/environments.md#连接与凭据)。单次与持续运行的授权见[协作规则](../../core/agent_selection.md#外部-agent-与模型服务的通用授权)。

## 可选 API 场景

以下只作选型参考，不增加必派条件或授权。优先用已有提取与验收工具，避免 Root 整理全文或重做。

- Sol medium 处理可独立核验的技术推理，如按契约找覆盖缺口、解释异常指标或依据变更起草迁移说明。标明条款或实验编号，预期取自契约和已确认样例。
- Flash 处理低歧义批量语义，如按问题归并工单、归类脱敏告警。程序核对编号与来源，保留冲突、未知项和低频异常。根因与验收归 Root。
- 模型回归固定输入、档位和判据，使用目标上线模型。复现旧版纯文本结果时可用 `deepseek-v4-pro`，开启思考。

## Codex 执行后备

修正与替代次数见[启动前检查](../../core/agent_selection.md#启动前检查)，失败分类、取消确认与停止条件见 [排队与可用性回退](../../core/agent_selection.md#排队与可用性回退)及[失败与升级](../../core/agent_selection.md#失败与升级)。在其允许范围内，按「默认模型选择」中的任务条件选择替代设置，不固定串联模型；首次可直接选择适合档位，无需先尝试默认值。独立审查沿用下文专用启动方式。

## 使用与成本核验

- 按 [Codex 标准费率](https://learn.chatgpt.com/docs/pricing)，普通输入、缓存输入和输出数量分别相同时，6.3 Astra 的 credits 用量为 6.2 Sol 的 4 倍。推理档位没有固定消耗倍数，不能按单价推算套餐余额。
- 比较同类任务时合计 Root、Worker、修正和验收的用量，计入重新读取、缓存命中及推理输出。订阅额度、各渠道 credits 与 API 费用分开看，缺数据记为未知。
- 以节省额度为目标时优先标准速度；Fast mode 与推理强度分别设置。沿用现有记录，不另建遥测系统。
- 任务完成且相关验证充分后停止；不因模型表更新重复扩大测试。模型标识、可用性、参数和上下文容量以当前入口和账号核验，不预设 1M 上下文，也不默认请求最高推理强度。

## 推理与上下文

仅传当前子任务必要的项目材料、规则、差异与验证证据，不复制 Root 全段会话。使用者采用此偏好时，可在自身配置中设置原生子 Agent 默认值：由 `config.toml` 中 `[agents]` 的 `default_subagent_model = "gpt-6.2-sol"` 和 `default_subagent_reasoning_effort = "medium"` 提供；模板不写入配置，未设置时不能假定这些默认值已生效。具体任务可显式覆盖模型与推理强度，不改变当前 Root。CLI 模板显式指定 6.2 Sol medium，不依赖原生子 Agent 配置。设置被入口接受不证明服务端实际采用，能获取时核验运行信息，否则标记未确认。配置变化不证明已有会话热加载成功。容量和枚举按实际模型与入口核验。

<a id="codex-worker-启动方式"></a>
<a id="codex-后备启动方式"></a>

## Codex Worker 启动方式

初始和替代 Worker 均优先使用原生子 Agent。查[推理与上下文](#推理与上下文)核实默认值或显式选档，说明目标、范围、规则入口、验收与排除项，不新建用户侧任务。[独立执行](../../core/agent_selection.md#最小任务说明与结果)时宿主支持则显式设置 `fork_turns="none"`。原生不适用才查[Worker CLI 模板](#worker-cli-模板)与[Codex CLI 回执](#codex-cli-回执)。入口转换不重置尝试次数。

## Worker CLI 模板

只读 Worker CLI 模板：

```sh
codex exec --json --model gpt-6.2-sol \
  --effort medium \
  --sandbox read-only --skip-git-repo-check --ephemeral \
  --cd /absolute/project/path \
  '明确目标、文件范围、排除项、验收证据和交付要求；作为 Worker 执行，不切换 Root 或递归委派'
```

- 上述 Worker CLI 模板使用 6.2 Sol medium，具体任务可显式选择 6.2 Sol 或 6.3 Astra 的受支持档位。不继承当前 Root 设置。`codex exec --help` 可用于核验当前入口参数。
- 写入仅在授权范围内选择 `workspace-write` 与必要目录，或只读交回修改稿。只改本次请求，不改全局配置、登录或 Root。网络及目录权限按宿主机制申请，不默认关闭沙箱或审批。
- 同读[Codex CLI 回执](#codex-cli-回执)。需复用会话时在首次启动前查「CLI 接续」。

## Codex CLI 回执

- 本机 Worker 和 Astra 独审统一使用 `codex exec --json`。核对 JSON 事件和标准错误，记录模型、档位、退出结果与证据。即使退出码为 0，出现错误事件、模型元数据缺失或回退时也标记异常，停止同配置追加调用，先核对 CLI 版本、模型目录和刷新错误。批量评测按[评测入口](../../evals/README.md#codex-配对执行)固定临时模型目录，不改全局配置。
- 保留真实请求和回执，按[回执与证据](../../core/agent_selection.md#回执与证据)核对版本、结果与验收。需要修正或复审时见「CLI 接续」。

## CLI 接续

- `--skip-git-repo-check` 允许非 Git 目录；可同传 `-o <file>` 将末条回复单独落盘直读，同时保留标准输出 `--json` 事件流用于核对用量与异常。`--ephemeral` 不保留会话；预计同一 Worker 需局部修正或同一 Reviewer 需修复后复审时（不突破既有修正与复审轮次上限）可省略该参数，从首轮事件流记录会话 ID，后续用 `codex exec resume --json -o <file> <session_id> '<增量指令>'` 复用上下文（`resume` 不接受 `-s`/`-C`，变更沙箱改用 `-c`）。

<a id="独立审查启动方式"></a>
<a id="codex-独立审查启动方式"></a>

## 独立审查启动方式

用户指定模型（含设计、文档或规范审查指定 Opus 5.5 High）时按[共享审查规则](../../core/agent_selection.md#独立审查的执行)执行。未指定时默认用全新 agy 会话的 `gemini-4-carbon-high`。仅限 Codex、项目指定 Astra 或默认 Carbon 明确不可用时，在已有授权内用独立 GPT-6.3 Astra high。切换后备仅限一次，须确认首选请求已结束或已取消，不占执行替代次数。权限拒绝、材料限制、指定不可替代的渠道和终态不明均不触发切换。后备失败或无获准渠道时报告缺口，不串联其他服务。调整首次 Astra 档位需说明风险依据，不能因执行失败降低审查要求。

按 [../../modes/review.md](../../modes/review.md#适用范围与深度) 区分审查对象。需求与设计看契约、取舍与可验收性，规范看一致性与可执行性，实验看对照与因果，代码与发布核对受影响行为和对应版本证据。审查包与隔离工作目录按[共享审查规则](../../core/agent_selection.md#独立审查的执行)准备。桌面交接沿用本端审查路由。已授权的原生 Reviewer 仅用 Packet，显式指定 `fork_turns="none"`。需要复用会话时在首次启动前查「CLI 接续」。

全局入口已启用时，Packet 和增强型均用 [`workflow-review run --root codex --project <项目> --task <交付物>`](../../docs/review-cli.md)，首次登记及选路参数见链接。沿用所选渠道的运行条件和回执要求。

## agy 运行条件

agy 需联网和读写 `~/.gemini/antigravity-cli/` 运行日志，保留 Plan 模式，勿与 `--disable-slash-commands` 合用。

<a id="agy-review-cli"></a>

## agy 独审模板

仅限未启用 `workflow-review` 的 CLI 独审。

```sh
agy --model gemini-4-carbon-high --mode plan --sandbox --output-format json \
  -p '独立审查，仅用只读文件工具，不执行终端命令。先读 review_packet.md。无快照索引时只读此包；有索引时仅按疑点只读检索 snapshot/ 中列明的文件，优先定位符号和行段。不修改、不委派。按严重度报告位置、触发条件、后果、实际读取范围及证据缺口。'
```

<a id="astra-review-cli"></a>

## Astra 独审模板

仅未启用 `workflow-review` 时直调。Astra CLI 在隔离目录启动，不用 `--add-dir` 扩展写权限。

```sh
codex exec --json --model gpt-6.3-astra --effort high \
  --sandbox read-only --skip-git-repo-check --ephemeral \
  '独立审查，禁止构建、测试和外部访问。先读 review_packet.md。无快照索引时只读此包；有索引时仅按疑点只读检索 snapshot/ 中列明的文件，优先定位符号和行段。不修改、不委派。按严重度报告位置、触发条件、后果、实际读取范围及证据缺口。'
```

## 当前 Root 与其他执行后备

保持当前 Root 模型与设置，不为匹配表格启动另一个 Root。执行后备遵循已确认的 Codex 路由。入口不支持目标设置时报告实际值或未确认状态，不把推断记成已生效。
