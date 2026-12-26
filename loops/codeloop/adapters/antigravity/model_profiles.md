# Gemini 模型与 Antigravity 路由设置

本指南用于 Antigravity/Gemini 作为 Root 的会话，由 `~/.gemini/AGENTS.md` 引用。
先查[是否委派](../../core/agent_selection.md#是否委派)，分派前查[启动前检查](../../core/agent_selection.md#启动前检查)。独立审查触发见 [../../core/engineering.md](../../core/engineering.md#independent-review-policy)；外部服务与材料边界见 [通用授权](../../core/agent_selection.md#外部-agent-与模型服务的通用授权)。

## 模型定位与档位边界

| 模型／模式 | `agy` CLI 标识（花括号内为可选档位） | 定位与已核验边界 |
| --- | --- | --- |
| Neon | `gemini-4-neon-{low,medium,high,xhigh}` | 日常 C++ 核心逻辑实现、联调与排障首选单模型 `high`。复杂 C++ 分析、跨模块重构、疑难根因定位或架构推演可选单模型 `xhigh`（界面为 `Extra`）。**上下文上限 512K tokens** |
| Helium | `gemini-helium-{low,medium,high,xhigh}` | 套餐、地区和客户端支持时为 Orchestrator 默认 Executor。`high` 用于高频编码、构建、测试与确定性批量执行。契约明确但控制流、模块联动或排障存在具体难点时可选 `xhigh`。**上下文上限 512K tokens** |
| Hydrogen | `gemini-4-hydrogen-{low,medium,high,xhigh}` | Helium 不可用时的默认后备 Executor（上限 1M tokens） |
| Carbon | `gemini-4-carbon-{low,medium,high}` | 跨仓架构取舍、深层并发与安全分析、多源证据冲突的根因判断（**上下文上限 1M tokens**） |
| Orchestrator | `gemini-pro-orchestrator-neon` / `gemini-pro-orchestrator` | `Planner → Executor`。桌面端在 `Orchestrator Settings` 设默认组合，悬停模型菜单中的 Orchestrator 可仅覆盖当前会话的 Planner。CLI 用 `/model`。Planner 和 Executor 均为同档 Neon 时直接选单模型 |
| Claude Opus 5.5 | `claude-opus-5-5-{low,medium,high}` | Ultra 套餐原生直供，计入独立 `Claude and GPT models` 配额桶；可作为下文文档／规范审查候选 |

当前账号实际可用项以 `agy models` 结合套餐权限为准（`agy models` 会列出 `gemini-pro-orchestrator-argon`，其依赖的 `Gemini 4 Argon` 仅限 Enterprise，Ultra 账号不可用）。除本指南列明的路由外，第三方模型仅在用户明确指定时选用。常规任务采用 `medium` 或 `high`；选择 `Neon/Helium/Hydrogen xhigh` 或 `Carbon high` 须有具体高代价正确性或因果难点，文件多、代码长或工作量大本身不构成升档依据。

## 默认场景与优先级路由

沿用主会话或 Orchestrator，不重复启动 agy 或替换 Root。实现前按协作指南「是否委派」逐模块判断，独审后修复同取「独立审查的执行」。专家团见「专家团分工」。

**开工选模**。当前由 Carbon high 主持且仍需跨仓裁决时，保留它做规划与裁决，已定模块按专项分派。设计已冻结、以重型实现为主的 Carbon high 会话，须在首轮动手前随分工提示一次，建议改用 Neon high 或转 Codex 的 Sol high 会话。档位未知只作条件提示。建议不阻塞已获准分工。其他选档见「主会话选模」。

**Sol 专项**。双端专项和升级修复按共享规则在编码前实派，原生 `self` 或 Executor 不可替代。已有测量基线且瓶颈明确的专项性能优化、根因已定位且可独立复现的疑难修复，在契约和范围明确、可在本地独立编译或单测验收时也须派 Sol 实现并自测。见「Sol 专项启动」。

先抽离可独立自测的部分。无法抽离时 Root 保留现场诊断、联调和验收，条件变化后重判。现场依赖不豁免升级修复。

未命中必派时，现场实现或无需隔离且无并行收益的常规实现可由本会话或 Executor 直做。Carbon 不直写大段实现或边界解析。此类剩余工作可交给 Executor 或隔离的原生 `self`，须确认执行者非 Carbon、已获授权且具备所需现场条件。无合适执行者时只暂停该部分，说明缺口并请用户决定是否改用 Neon high/xhigh，沿用已给提示。

跨文件本身不决定分工。并行、隔离或独立调研查「1. Antigravity 原生子代理」。不套用 Codex 的 Qoder 或收益例外。分派先查协作指南「启动前检查」与本端「调用限制」，首条相关进度点明分工。

## 调用限制

- **严禁静默切模**：当原生子代理、Sol Worker 或当前模型遇到配额耗尽（Quota Exhaustion）、限流或模型不可用错误时，必须如实报告用户并询问处理方式，**不得由 Agent 自行切换 `Model` 参数重试**。
- **权限边界不可绕过**：沙箱拦截、目录未授权或网络拒绝属于权限边界问题，通过宿主机制正式申请或缩小范围，不得通过更换模型、改用外部 CLI 或命令包装绕过限制。

## Sol 专项启动

用本机 `codex exec --model gpt-6.2-sol`，升级修复遵守协作指南「独审修复」的最低档位与上下文要求。显式选 `high`（默认）、长依赖链选 `xhigh`，并发回收或无锁原语等极难实现选 `max`。只复用 Codex 的[Worker CLI 模板](../codex/model_profiles.md#worker-cli-模板)和[Codex CLI 回执](../codex/model_profiles.md#codex-cli-回执)，替换示例档位。授权写入限目标工作区，否则只读返回补丁。现场验收归 Root。

## 项目 API 执行

按[项目 API 调用](../../core/agent_selection.md#项目-api-调用)合并说明服务、输入、产出和范围。Orchestrator 可指定本会话 Executor 代调，同一子项仅由一方发起。原生子代理和 Sol 不代调。

## 专家团分工

**[专家团](../../core/agent_selection.md#专家团)**：挑战原案只调 Codex `gpt-6.3-astra` high。独立出案由 Astra 和[原生子代理](#1-antigravity-原生子代理) `pro` 或 `inherit` 各出一案，核对材料可达性，不推断具体型号。仅在 Astra 候选用途获明确授权后，从本任务专用目录启动全新 `codex exec --model gpt-6.3-astra --effort high --sandbox read-only --skip-git-repo-check --ephemeral`，提示只读 `design_packet.md`、按角色作答、不委派。独审授权不延伸到候选设计。

## 独立审查与规范候选

全局入口已启用时，Packet 和增强型均用 [`workflow-review run --root antigravity --project <项目> --task <交付物>`](../../docs/review-cli.md)，首次登记及选路参数见链接。仅未启用时用 [Astra CLI 模板](../codex/model_profiles.md#astra-review-cli) 或 [agy 审查模板](../codex/model_profiles.md#agy-review-cli)（选用 Opus 时替换 `--model`）。

- **独立审查（默认路由）**：按 [../../core/engineering.md](../../core/engineering.md#independent-review-policy) 触发时，默认调用全新上下文的 **GPT-6.3 Astra high**；任一路由不可用时均报告独立验收缺口，不自动改走另一路由（候选须在审查开始前按审查对象选定）。按[共享审查规则](../../core/agent_selection.md#独立审查的执行)选择 Packet、增强型 CLI 或按需桌面交接。桌面交接沿用选定路由。
- **文档／规范审查候选**：审查对象主要是需求可验收性、技术设计／ADR 或多文件规范自洽性时，Root 可改用全新上下文的 **Claude Opus 5.5 High**（`claude-opus-5-5-high`）。Root 自选时两条路由择一，不叠加。用户明确指定模型或多模型独立初审时按[共享审查规则](../../core/agent_selection.md#独立审查的执行)执行。在 Orchestrator Planner 或当前会话中选用 Claude 仅属规划，不算独立审查。

使用 Astra CLI 时同读 [Codex CLI 回执](../codex/model_profiles.md#codex-cli-回执)，使用 agy 时同读 [agy 运行条件](../codex/model_profiles.md#agy-运行条件)。仅复用所选模板及执行限制，禁止沿用 Codex Root 的审查后备策略。

## 主会话选模

- **主会话模式**：桌面或 IDE 沿用已选模型或 Orchestrator，不重复启动 `agy`，不自动切换 Root。按决策难度选择组合，按交付物决定执行者。
  1. **复杂工程与高风险 C++**。先按「默认场景与优先级路由」处理开工提示和专项分派。剩余本端实现与联调可用 `Neon high`，无法确认 Executor 档位时建议单模型，疑难控制流或根因定位可用 `Neon xhigh`。
  2. **常规开发**。已有边界内且未命中必派的功能、脚本、测试和文档，可用 `Neon high` 规划、`Helium high` 执行。涉及关键架构取舍但实现边界清晰、风险低时，可用 `Carbon high` 规划，按实现难度搭配 `Helium high` 或 `Helium xhigh`。仅做设计时，常规扩展用 `Neon medium`，模块拆分或详细设计用 `Neon high`。
  3. **明确的小任务**：小修、单测和文档维护可直接用单模型 `Helium high` 或 `Neon medium`。设计已定时按实现难度选档，不因原方案复杂或任务耗时长而升档。
- <a id="选模提示"></a>**选模提示**：换档时机见[会话与模型选择](../../core/engineering.md#会话与模型选择)。本端执行按上述场景选档，确需规划与执行协同时才推荐 `Orchestrator`。仅在收益明显时顺带推荐至多一项宿主工作模式（只建议不自动启动）：需求模糊或设计分歧推荐 `/grill-me` 或 `/plan`；多模块且写边界互不重叠可并行推进的大任务推荐 `/teamwork`（或 `/swarm`）；验收明确、需长时自主迭代或过夜跑测收敛的任务推荐 `/goal`；高难度架构推演与多视角深度验证推荐 `/boost`；长会话上下文明显膨胀且已收敛阶段成果时推荐 `/compact` 或新开交接会话。将分工、选模或交接提示合并。

同一阶段避免频繁切换模型家族或开关插件。单点异模型需求走已获准的独立子代理或隔离 CLI。

## 配额、异常与回退规则

失败分类与取消确认遵循 [../../core/agent_selection.md](../../core/agent_selection.md#排队与可用性回退)。单一尝试上限见[启动前检查](../../core/agent_selection.md#启动前检查)，限流或权限问题见[调用限制](#调用限制)。

- **双配额桶与 BYOK 边界**：通过 `agy usage` 区分 `Gemini Models` 与 `Claude and GPT models` 两个独立的 5 小时／周限额桶。若在桌面端启用个人 BYOK Gemini API Key，本地会话改走 Gemini API 计费（不再计入 `agy usage` 订阅桶），且无法使用 Claude 等第三方模型。
- **Gemini 周审观测口径**：[统一周审](../../evolution/workflow_evolution.md) 仅依据已授权桌面样本及回执，按本指南观察模型与 Orchestrator 选用、子代理和 Sol 专项委派、耗时与返工。区分用户任务、周期调度、重启恢复和未知来源。证据不足标明缺口，不套用 Codex 的外部渠道计数或 Credits 倍数。
- **区分配置默认值与会话实际设置**：报告状态时区分本文档建议值、用户界面当前选择与已核验运行信息，不用默认值覆盖当前会话选择，缺少运行证据时标明未确认。

## 启动与调用方式

### 1. Antigravity 原生子代理

原生子代理默认继承父会话的权限范围、沙箱与工作区（`research` 另受更严格的只读无网络限制），并拥有全新独立上下文（不继承父对话历史）；`invoke_subagent` 的 `Model` 参数默认按子任务难度从 `inherit`、`pro`、`flash`、`flash_lite` 四个通用档位中显式选择。仅在用户明确指定子代理型号且当前宿主支持时使用具名选项，可选值以当前工具声明为准。

- **只读调研（`research`）**：5～6 个已知或邻近文件内直接由主会话单轮并发 `read_file` 直读，不派子代理；仅在大范围未知代码搜索、调用链初筛、长日志隔离排查，或两个独立模块可同回合并发双子代理时调用，默认显式传 **`Model: "flash"`**（仅跨模块深层语义推理传 `"pro"`；根因判定由 Root 完成）。运行在无网络只读沙箱且仅能读当前打开的工作区；跨仓或引用共享指南时，由 Root 提取适用条款摘要写入 Prompt，不假定 `research` 能直读仓外路径。
- **并行与隔离实现（`self`）**：用于写入边界互不重叠的并行子任务，或需隔离长上下文噪音的单一独立交付；涉及并行写入时设置 `Workspace: "share"`，并行与运行资源隔离要求见 [../../core/agent_selection.md](../../core/agent_selection.md#执行包与并行)。按子任务难度在 `pro`／`flash` 间显式选择，确需与当前 Root 同模型同档时用 `inherit`。仍须传递适用的共享／项目规则入口或摘要，并核验 `share` 工作区内路径可达。
- **前端与网页验证（`browser`）**：默认传 **`Model: "flash"`**；本地文件上传或视觉参考图须先按宿主规范暂存至会话 Artifact 目录下的 `browser_sandbox/uploads/` 或 `browser_sandbox/references/`。已启用 Chrome DevTools 插件时，本地页面抓 Console 报错、Network 载荷、DOM 状态与性能剖析优先用 Chrome DevTools MCP；跨页多步交互点击与视觉验收用 `browser` 子代理。

### 2. Antigravity CLI（`agy`）非交互调用

非交互只读规划示例（在仅含获准材料的隔离目录中运行）：

```sh
agy --model gemini-4-neon-medium --mode plan --sandbox \
  -p "仅使用只读文件工具读取当前目录材料（不执行终端命令），明确目标、范围与输出要求" --output-format text
```

- `--model` 直接传入含档位的具体模型标识（如 `gemini-4-neon-medium`、`gemini-4-neon-high`、`gemini-helium-high`［注意不带 `-4-`］、`gemini-4-carbon-medium`、`gemini-4-carbon-high`、`gemini-4-hydrogen-high`、`claude-opus-5-5-high`；可用 `agy models` 核验）；传入已含档位的模型标识时不再重复传 `--effort`。CLI 单次调用不自动选用 `Orchestrator` 标识；若显式指定 `Orchestrator` 标识，其内部档位由 CLI `/model` 配置决定，`--effort` 不生效。
- `--mode plan` 选择只读规划模式，与 `--disable-slash-commands` 同用时会失效；无头 `-p` 模式无法交互审批终端命令，提示词应明确仅用只读文件工具读取材料、不执行终端命令。`--sandbox` 启用终端限制。通过实际目录隔离控制可访问的文件，仅提供任务所需的规则摘录、设计材料或 diff。
- `--output-format text` 用于正文，`json` 用于结构化回执。`agy` 运行需要联网并读写 `~/.gemini/antigravity-cli/` 下的运行日志；宿主限制这些操作时按共享授权申请所需权限。
