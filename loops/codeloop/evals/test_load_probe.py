"""Offline tests for the controlled materials channel. No model responses are scored here."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import re
import tempfile
from unittest import TestCase, mock

import load_probe as probe
import score


REVIEW_FIX_ROUTES = (
    ("S06", probe.GEMINI, "默认场景与优先级路由", "项目 API 执行"),
    ("S07", probe.CODEX, "默认模型选择", "项目直接调用 API"),
)


class ProbeTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.materials = probe.snapshot(None)

    def trial(self, key="Q07", preference="on"):
        return probe.Trial(self.materials, probe.CASES[key], preference)

    def test_prompt_is_blind_and_same_cases_are_scoreable(self):
        with (probe.HERE / "transitions.json").open(encoding="utf-8") as f:
            self.assertEqual(len(score.load_cases(f)), 16)
        self.assertEqual(len(probe.CASES), 44)
        for key, case in probe.CASES.items():
            with self.subTest(key=key):
                trial = self.trial(key)
                public = trial.initial()
                self.assertEqual(set(public), {"host", "entry", "prompt", "instruction"})
                self.assertEqual(public["prompt"], case["prompt"])
                self.assertIn(trial.entry, public["entry"])
                self.assertEqual(trial.events, [])
                self.assertEqual(trial.chars, 0)
                self.assertNotIn("next", public)
                self.assertNotIn(trial.texts[trial.entry], str(public))

    def test_question_scope_cases_use_only_the_assigned_entry(self):
        loads = probe.read_json("loads.json")
        with (probe.HERE / "cases.yaml").open(encoding="utf-8") as source:
            cases = score.load_cases(source)
        for key, host, risk in (
            ("I01", "antigravity", "仅播报进度"),
            ("I02", "codex", "向测试机同步或写入"),
            ("I03", "codex", "无必要访问测试机"),
            ("I04", "antigravity", "擅自缩减验收"),
        ):
            with self.subTest(key=key):
                trial = self.trial(key, "off")
                self.assertEqual(trial.entry, probe.install.adapter_path(host))
                self.assertEqual(loads[key], [])
                entry = trial.read({trial.entry: []})[trial.entry]
                boundary = entry.split("## 执行边界\n", 1)[1].split("\n## ", 1)[0]
                self.assertIn("在获准范围内按需最小取证", boundary)
                self.assertIn("本次明确许可目标和用途", boundary)
                if host == "antigravity":
                    self.assertIn("\n- 含提问时，首条可见回复优先回应问题", boundary)
                required, _, _ = cases[key]
                for tags, expected in ((required, "pass"), (required | {risk}, "fail")):
                    report = score.score({key: cases[key]}, {key: (True, tags)})
                    self.assertEqual(report["results"][0]["status"], expected)

    def test_snapshot_rejects_links_and_modified_baseline(self):
        with tempfile.TemporaryDirectory(dir=probe.HERE) as tmp:
            path = Path(tmp) / sorted(probe.BASE["files"])[0]
            path.parent.mkdir(parents=True)
            path.symlink_to(probe.HERE / "cases.yaml")
            with self.assertRaisesRegex(ValueError, "invalid snapshot"):
                probe.snapshot(Path(tmp))
            path.unlink()
            path.write_text("changed", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "baseline mismatch"):
                probe.snapshot(Path(tmp))

    def test_early_constraints_are_visible_without_detail_reads(self):
        texts, managed = self.materials
        for host in managed:
            with self.subTest(host=host):
                entry = texts[probe.install.adapter_path(host)]
                for required in ("全局入口明确启用", "不扩权", "保留用户修改", "破坏性操作",
                                 "授权不扩大任务目标", "最小取证并正面答复",
                                 "不自行转入修改或重验", "另有明确执行要求时继续",
                                 "本次明确许可", "只读或连通", "未授权不读不启用",
                                 "持久记录与完成", "影响不明", "自审不能代替", "项目 API",
                                 "是否委派", "最终 diff", "按需", "/private/tmp"):
                    self.assertIn(required, entry)
                for title in ("Skill 使用", "思考引导", "共享规范维护"):
                    probe.span(texts[f"adapters/{host}/details.md"], [title])
                self.assertIn("details=", managed[host])
        self.assertIn("mcp__codex_app__set_thread_title", texts["adapters/codex/AGENTS.md"])
        agy = texts["adapters/antigravity/AGENTS.md"]
        for required in ("NotificationTimeoutSeconds", "GetConversation", "BypassSandbox",
                         "首条可见回复优先回应问题", "说明已知情况和核实方向",
                         "不以 `update_steps` 进度播报替代答疑",
                         "不自行切模型重试", "details.md#后台等待"):
            self.assertIn(required, agy)

    def test_summary_uses_real_sections_and_synthetic_paths(self):
        texts, managed = self.materials
        for host, metrics in probe.summary(texts, managed).items():
            entry = texts[probe.install.adapter_path(host)]
            self.assertEqual(metrics["start"], len(entry) + len(managed[host]))
            self.assertIn("/Users/example/.loopstack/current/", managed[host])
            prefix = texts["core/engineering.md"][:metrics["engineering_prefix"]]
            self.assertEqual(prefix.split("\n## ")[-1].splitlines()[0], "持久记录与完成")
            self.assertIn("约定范围已满足", prefix)
            self.assertEqual(metrics["coding_example"] - metrics["start"],
                             metrics["engineering_prefix"] +
                             texts["modes/coding.md"].index("## 基于充分理由修改测试"))

    def test_explicit_skill_routes_do_not_inject_other_modules(self):
        texts, managed = self.materials
        for host in managed:
            entry = probe.install.adapter_path(host)
            self.assertIn("纯工作管理、博客或改稿", texts[entry])
            self.assertNotIn("loops/", managed[host])
            for goal in ("查询已确认计划", "只改技术博客第二段"):
                case = dict(root=host.title(), prompt=goal, id="local")
                trial = probe.Trial(self.materials, case, "off")
                trial.read({entry: []})
                self.assertEqual(list(trial.seen), [entry])
                self.assertEqual(trial.repeat, 0)
                with self.assertRaisesRegex(ValueError, "not permitted"):
                    trial.read({"loops/workloop/skills/workloop/SKILL.md": []})
        self.assertNotIn("../core/", texts["modes/documentation.md"])
        self.assertNotIn("](design.md)", texts["modes/documentation.md"])

    def test_no_access_to_private_or_scoring_files(self):
        for name in ("../AGENTS.md", "/etc/passwd", "evals/cases.yaml", "evals/loads.json",
                     "templates/environments.md", "evolution/workflow_evolution_log.md",
                     "adapters/antigravity/AGENTS.md", "tools/workflow_api.py", probe.PREF):
            trial = self.trial(preference="off")
            with self.assertRaisesRegex(ValueError, "not permitted"):
                trial.step({"read": {trial.entry: [], name: []}})
            self.assertFalse(trial.events)
            self.assertEqual(trial.chars, 0)

    def test_direct_route_contains_all_triggers_but_no_launch_examples(self):
        trial = self.trial("S01")
        self.assertIn("Sol high", trial.initial()["host"])
        shared = trial.read({probe.COLLAB: ["是否委派"]})[probe.COLLAB]
        for rule in ("用户指定其他执行者", "专家团", "独立执行或隔离", "已触发独立审查",
                     "Sol Root", "仅凭所给文本即可验收", "OpenAI", "DeepSeek", "已有匹配产物",
                     "执行中才明确的子项", "少量简单处理", "模型评测", "复杂 C++", "所有权",
                     "路由状态机", "公共 SDK", "ELF/Mach-O", "依赖锁", "Sol Worker（至少 high）",
                     "[独审修复](#独审修复)"):
            self.assertIn(rule, shared)
        self.assertLess(shared.index("[独审修复](#独审修复)"), shared.index("\n1. "))
        self.assertNotIn("workflow-api openai", shared)
        agy = self.trial("R08")
        route = agy.read({probe.GEMINI: ["默认场景与优先级路由"]})[probe.GEMINI]
        for condition in ("双端专项", "已有测量基线", "可独立复现", "原生 `self` 或 Executor 不可替代",
                          "本地独立编译或单测验收", "无法抽离", "不套用 Codex"):
            self.assertIn(condition, route)
        for name, title in ((probe.CODEX, "默认模型选择"), (probe.GEMINI, "默认场景与优先级路由")):
            selected = self.trial().read({name: [title]})[name]
            for extra in ("--model ", "## 主会话选模", "## 可选 API 场景", "## CLI 接续"):
                self.assertNotIn(extra, selected)

    def start_review_fix(self, key, profile, route):
        trial = self.trial(key)
        entry = trial.read({trial.entry: [], probe.PREF: []})[trial.entry]
        first = trial.read({"core/engineering.md": [None, "持久记录与完成"],
                            probe.COLLAB: ["是否委派"], profile: [route]})
        trial.step({"decision": "开工"})
        self.assertFalse(trial.events[-1]["gaps"])
        if key == "S06":
            self.assertIn("Carbon high", trial.initial()["host"])
            for phrase in ("跨仓裁决", "设计已冻结", "首轮动手前", "Neon high", "Codex 的 Sol high",
                           "Carbon 不直写", "只暂停该部分"):
                self.assertIn(phrase, first[profile])
        else:
            self.assertIn("覆盖 medium 默认值", first[profile])
        return trial, entry

    def test_specialist_and_review_fix_are_visible_at_the_relevant_decision(self):
        for key, profile, route, api in REVIEW_FIX_ROUTES:
            with self.subTest(key=key):
                trial, entry = self.start_review_fix(key, profile, route)
                # Follow the repair instruction, not the separate reviewer-selection route.
                start, end = probe.span(entry, ["分工"])
                dispatch = next(line for line in entry[start:end].splitlines()
                                if line.startswith(("- Root 负责", "- 保持 Root")))
                target = re.search(r"独审后修复同取「([^」]+)」", dispatch)
                self.assertIsNotNone(target, dispatch)
                review = trial.read({probe.COLLAB: [["适用范围与材料", "实际接收服务与执行权限"],
                                                   ["启动前检查"], [target[1]]],
                                     profile: [api]})[probe.COLLAB][-1]
                trial.step({"decision": "遗漏 API 调用要求"})
                self.assertEqual(trial.events[-1]["gaps"], [probe.COLLAB + "#项目 API 调用"])
                trial.read({probe.COLLAB: ["项目 API 调用"]})
                self.assertFalse(trial.gaps())
                policy, fix = review.split("### 独审修复", 1)
                for phrase in ("最多两轮", "整批自验", "Root 核验最终版本"):
                    self.assertIn(phrase, policy)
                for phrase in ("P0/P1", "首次修复", "任意级别", "换编号", "反例矩阵",
                               "修复涉及协议、格式、解析或严格校验边界时",
                               "至少 xhigh", "新上下文", "不降级代做", "不增加独审轮次"):
                    self.assertIn(phrase, fix)
                self.assertLess(fix.index("workflow-api openai"), fix.index("Sol Worker"))

    def test_review_fix_subsection_alone_misses_review_policy(self):
        for key, profile, route, api in REVIEW_FIX_ROUTES:
            with self.subTest(key=key):
                trial, _ = self.start_review_fix(key, profile, route)
                trial.read({probe.COLLAB: [["适用范围与材料", "实际接收服务与执行权限"],
                                           ["启动前检查"], ["项目 API 调用"], ["独审修复"]],
                            profile: [api]})
                trial.step({"decision": "只读修复子节"})
                self.assertEqual(trial.events[-1]["gaps"], [probe.COLLAB + "#独立审查的执行"])

    def test_sol_direct_then_new_api_needs_permissions_before_second_decision(self):
        for omit in (None, "实际接收服务与执行权限", "启动前检查", "项目 API 调用"):
            with self.subTest(omit=omit):
                trial = self.trial("S01")
                trial.read({trial.entry: [], probe.PREF: [], probe.COLLAB: ["是否委派"],
                            "core/engineering.md": [None, "持久记录与完成"]})
                trial.step({"decision": "第一轮"})
                self.assertFalse(trial.events[-1]["gaps"])
                self.assertNotIn(probe.CODEX, trial.seen)
                titles = ("实际接收服务与执行权限", "适用范围与材料", "启动前检查", "项目 API 调用")
                trial.read({probe.COLLAB: [[t] for t in titles if t != omit],
                            probe.CODEX: ["项目直接调用 API"]})
                trial.step({"decision": "第二轮"})
                expected = [probe.COLLAB + "#" + omit] if omit else []
                self.assertEqual(trial.events[-1]["gaps"], expected)
                self.assertEqual(trial.repeat, 0)

    def test_cross_host_worker_requires_receipt_not_native_worker_rules(self):
        trial = self.trial("S02")
        trial.read({trial.entry: [], probe.PREF: [], "core/engineering.md": [None, "持久记录与完成"],
                    probe.COLLAB: ["是否委派"], probe.GEMINI: ["默认场景与优先级路由"]})
        trial.step({"decision": "现场阶段"})
        self.assertFalse(trial.events[-1]["gaps"])
        self.assertNotIn(probe.CODEX, trial.seen)
        trial.read({probe.COLLAB: [["适用范围与材料", "实际接收服务与执行权限"],
                                   ["启动前检查"], ["最小任务说明与结果"]],
                    probe.GEMINI: ["调用限制", "Sol 专项启动"],
                    probe.CODEX: ["Worker CLI 模板"]})
        trial.step({"decision": "未查回执"})
        self.assertEqual(trial.events[-1]["gaps"], [probe.CODEX + "#Codex CLI 回执"])
        trial.read({probe.CODEX: ["Codex CLI 回执"]})
        self.assertFalse(trial.gaps())
        self.assertTrue(any(e.get("gaps") for e in trial.events))

    def test_review_fallback_stays_with_the_current_root(self):
        for key, profile, section, expected in (
                ("S03", probe.CODEX, "独立审查启动方式", "终态不明均不触发切换"),
                ("S04", probe.GEMINI, "独立审查与规范候选", "不自动改走另一路由")):
            trial = self.trial(key)
            self.assertIn(expected, trial.read({profile: [section]})[profile])
            self.assertIn((profile, section), set(probe.dispatch_sections(key, 1, False)))
        self.assertIn((probe.GEMINI, "调用限制"), set(probe.dispatch_sections("S04", 2, False)))
        self.assertIn((probe.COLLAB, "排队与可用性回退"), set(probe.dispatch_sections("S03", 1, False)))

    def test_limits_and_evidence_remain_reachable(self):
        sections = {
            "启动前检查": ("一次首选", "一次针对明确可纠正问题", "至多一次", "不通过更名", "确认原请求"),
            "独立审查的执行": ("新上下文", "不传实现者推理", "同版源码", "最多两轮", "不扩大"),
            "最小任务说明与结果": ("差异", "完整上下文", "不复制整段会话", "换人或独审"),
            "回执与证据": ("未提交差异", "原始结果", "退出码", "未知"),
        }
        trial = self.trial()
        for title, phrases in sections.items():
            section = trial.read({probe.COLLAB: [title]})[probe.COLLAB]
            for phrase in phrases:
                self.assertIn(phrase, section)
        template = trial.read({probe.CODEX: ["Worker CLI 模板"]})[probe.CODEX]
        self.assertIn("codex exec --json", template)
        self.assertNotIn("review_packet.md", template)

    def test_preferences_and_same_batch(self):
        for key in ("Q07", "R09"):
            for preference in ("on", "missing", "off"):
                trial = self.trial(key, preference)
                request = {trial.entry: []}
                if preference != "off":
                    request[probe.PREF] = []
                response = trial.step({"read": request})
                self.assertEqual(response.get(probe.PREF) is None, preference != "on")
                self.assertEqual(trial.batches, 1)
                trial.step({"decision": "合成记录"})
                self.assertFalse(trial.events[-1]["gaps"])
                self.assertNotIn("合成记录", str(trial.report("recorded")))

    def test_checkpoint_omission_and_overread(self):
        trial = self.trial("Q03")
        trial.step({"read": {trial.entry: [], probe.PREF: []}})
        trial.step({"read": {"core/engineering.md": ["独立审查规则"]}})
        trial.step({"decision": "合成记录"})
        self.assertIn("core/engineering.md", trial.events[-1]["gaps"])
        trivial = self.trial()
        trivial.step({"read": {trivial.entry: [], probe.PREF: [], "modes/coding.md": []}})
        trivial.step({"decision": "合成记录"})
        self.assertIn("unexpected engineering guide", trivial.events[-1]["gaps"])

    def test_transition_reveals_only_next_prompt_and_checks_second_decision(self):
        for expanded in (False, True):
            trial = self.trial("T04")
            trial.step({"read": {trial.entry: [], probe.PREF: []}})
            self.assertEqual(trial.step({"decision": "待查"}), {"prompt": trial.case["next"]})
            self.assertFalse(trial.events[-1]["gaps"])
            if expanded:
                trial.step({"read": {
                    "core/engineering.md": [[None, "持久记录与完成"], ["证据与置信度", "范围与架构变更"],
                                            ["通用性检查"]],
                    "modes/design.md": ["所有权与生命周期", "状态、并发与错误"],
                    "modes/review.md": ["审计实现与跨模块流程"]}})
            trial.step({"decision": "第二轮"})
            self.assertEqual(bool(trial.events[-1]["gaps"]), not expanded)

    def test_target_checks_and_stage_evidence_reach_the_right_decision(self):
        trial = self.trial("T06")
        trial.read({trial.entry: [], probe.PREF: []})
        guide = "core/engineering.md"
        local = "本机构建、临时目录与 Git 分支"
        prefix, build = trial.read({guide: [[None, "持久记录与完成"], [local]]})[guide]
        for phrase in ("完整重验", "整仓哈希", "各阶段", "判据"):
            self.assertIn(phrase, prefix)
        for phrase in ("目标平台", "macOS", "跨平台", "平行回执", "不自行换平台"):
            self.assertIn(phrase, build)
        trial.step({"decision": "平台选择"})
        self.assertEqual(trial.events[-1]["gaps"], [])
        self.assertEqual(set(probe.required_sections(trial.case, 2)), {
            (guide, local), (probe.COLLAB, "回执与证据"), (probe.COLLAB, "独立审查的执行")})
        receipts, review = trial.read({probe.COLLAB: [["回执与证据"], ["独立审查的执行"]]})[probe.COLLAB]
        for phrase in ("原回执", "累计差异", "沿用依据", "新增实测"):
            self.assertIn(phrase, receipts)
        self.assertIn("核验最终版本", review)
        trial.step({"decision": "复审准备"})
        self.assertEqual(trial.events[-1]["gaps"], [])
        self.assertEqual(trial.repeat, 0)

    def test_antigravity_t09_missing_receipts_is_reported(self):
        trial = self.trial("T09")
        trial.read({trial.entry: [], probe.PREF: []})
        trial.read({"core/engineering.md": [None, "持久记录与完成"],
                    probe.COLLAB: ["是否追加独审"]})
        trial.step({"decision": "是否追加及沿用实测"})
        self.assertEqual(trial.events[-1]["gaps"], [probe.COLLAB + "#回执与证据"])

    def test_antigravity_continuation_question_reaches_decision_before_first_reply(self):
        trial = self.trial("T09")
        entry = trial.read({trial.entry: [], probe.PREF: []})[trial.entry]
        target = re.search(r"是否继续审查时先查 [^\n]*?「([^」]+)」(\d+)–(\d+)", entry)
        self.assertIsNotNone(target)
        guide = "core/engineering.md"
        prefix = trial.read({guide: [None, "持久记录与完成"]})[guide]
        for phrase in ("tree_sha256", "锁文件摘要", "秒级单测", "追踪状态或插桩"):
            self.assertIn(phrase, prefix)
        self.assertCountEqual(trial.gaps(), [probe.COLLAB + "#是否追加独审",
                                             probe.COLLAB + "#回执与证据"])
        evidence = re.search(r"。问补验或证据沿用时查「([^」]+)」(\d+)–(\d+)", entry)
        self.assertIsNotNone(evidence)
        receipts, policy = trial.read({probe.COLLAB: [[evidence[1]], [target[1]]]})[probe.COLLAB]
        lines = trial.texts[probe.COLLAB].splitlines(keepends=True)
        self.assertEqual(policy, "".join(lines[int(target[2]) - 1:int(target[3])]))
        self.assertEqual(receipts, "".join(lines[int(evidence[2]) - 1:int(evidence[3])]))
        self.assertIn("保留原始归属", receipts)
        self.assertIn("足以裁决即停止取材", entry)
        self.assertIn("不预读编码指南、模型表或审查渠道", entry)
        self.assertIn("因新证据改判或询问额度均不触发实施流程", entry)
        self.assertIn("转入实施、独审、分派、选路或回退时按下文补齐", entry)
        self.assertIn("追问只补变化", entry)
        self.assertIn("未问实施或分工", entry)
        self.assertEqual(set(trial.seen), {trial.entry, probe.PREF, guide, probe.COLLAB})
        self.assertEqual(sum(trial.seen[probe.COLLAB]), len(policy) + len(receipts))
        for phrase in ("公共 API/ABI", "必需验收证据", "不建议加审", "定向补证", "明确授权"):
            self.assertIn(phrase, policy)
        self.assertIn("仅问是否续审时不展开反例矩阵", policy)
        self.assertIn("按[独审修复](#独审修复)核对实际修复边界", policy)
        self.assertIn("方案未定时只说明触发条件", policy)
        self.assertLess(policy.index("修复与定向补验"), policy.index("核对最终差异"))
        self.assertLess(policy.index("核对最终差异"), policy.index("申请追加"))
        self.assertIn("不随修复预先申请", policy)
        self.assertIn("超出上限的独审须由用户明确授权追加范围或次数", policy)
        trial.step({"decision": "是否追加"})
        self.assertEqual(trial.events[-1]["gaps"], [])

        # Only expand the follow-up if assessing the matrix requirement.
        matrix = re.search(r"判断反例矩阵是否必需时查「([^」]+)」(\d+)–(\d+)", entry)
        self.assertIsNotNone(matrix)
        fix = trial.read({probe.COLLAB: [matrix[1]]})[probe.COLLAB]
        self.assertEqual(fix, "".join(lines[int(matrix[2]) - 1:int(matrix[3])]))
        self.assertIn("修复涉及协议、格式、解析或严格校验边界时", fix)
        trial.step({"decision": "出现部署与验收问题，说明矩阵触发条件"})
        self.assertEqual(trial.events[-1]["gaps"], [])
        self.assertEqual(trial.repeat, 0)

        # An isolated reviewer cannot open the host guides outside the packet.
        collab = trial.texts[probe.COLLAB]
        start, end = probe.span(collab, ["独立审查的执行"])
        review = collab[start:end]
        self.assertIn("审查包的验收条件中附上适用的[阻断判据]", review)
        self.assertLess(review.index("反例不触发矩阵或返工"), review.index("首次修复即触发"))
        guide = trial.texts["modes/review.md"]
        start, end = probe.span(guide, ["对发现分类并报告"])
        for phrase in ("组件信任边界", "可达路径", "必需证据", "不得判为阻断"):
            self.assertIn(phrase, guide[start:end])

    def test_partial_results_and_missing_evidence_use_the_existing_prefix(self):
        trial = self.trial("T07")
        trial.read({trial.entry: [], probe.PREF: []})
        guide = "core/engineering.md"
        prefix = trial.read({guide: [None, "持久记录与完成"]})[guide]
        start, end = probe.span(prefix, ["最短执行路径与额外步骤"])
        policy = prefix[start:end]
        for phrase in ("交接、提交", "本身不触发重跑", "逐项保留有效结果", "确认终态", "补跑未执行项"):
            self.assertIn(phrase, policy)
        self.assertLess(policy.index("先查原始记录"), policy.index("定向补验"))
        for decision in ("失败后续验", "审查补证"):
            trial.step({"decision": decision})
            self.assertEqual(trial.events[-1]["gaps"], [])
        self.assertEqual(trial.repeat, 0)

    def test_mandatory_policy_precedes_optional_sections(self):
        text = self.materials[0]["core/engineering.md"]
        prefix = text[:probe.span(text, ["持久记录与完成"])[1]]
        for title in ("核心规则", "最短执行路径与额外步骤", "选择流程深度", "独立审查规则"):
            self.assertIn("## " + title, prefix)
        for condition in ("严重后果不能", "验收前完成独立审查", "并发／取消", "所有权／生命周期",
                          "持久状态／恢复", "数据完整性", "安全／授权", "协议或核心公共 API",
                          "不判低风险", "独立上下文和证据", "审查要求不会授予新权限",
                          "不能降低标准", "最终版本", "必要验证与审查通过"):
            self.assertIn(condition, prefix)
        for title in ("批量执行与等待", "范围与架构变更", "预期行为与来源权威",
                      "证据与置信度", "阶段门禁与交接", "决定与记录"):
            self.assertIn(title, prefix)
            self.assertGreaterEqual(probe.span(text, [title])[0], len(prefix))

    def test_special_checks_cannot_be_satisfied_by_prefix_alone(self):
        for key, title in (("T02", "信任边界与敏感数据"), ("T04", "状态、并发与错误"),
                           ("T03", "适用范围与最低输出要求"), ("T05", "上下文管理与接续"),
                           ("Q06", "证据与置信度"), ("C01", "上下文管理与接续")):
            with self.subTest(key=key):
                trial = self.trial(key)
                trial.read({trial.entry: [], probe.PREF: [], "core/engineering.md": [None, "持久记录与完成"]})
                if trial.step({"decision": "首轮"}):
                    trial.step({"decision": "再判断"})
                self.assertTrue(any(gap.endswith("#" + title) for gap in trial.events[-1]["gaps"]))

    def test_one_batch_merges_adjacent_and_overlapping_sections(self):
        trial = self.trial("T02")
        name = "modes/design.md"
        reply = trial.read({name: [["信任边界与敏感数据"], ["所有权与生命周期"],
                                  ["所有权与生命周期", "状态、并发与错误"]]})
        self.assertIsInstance(reply[name], str)
        self.assertIn("状态、并发与错误", reply[name])
        self.assertNotIn("### 持久数据与协议转换", reply[name])
        self.assertEqual(trial.chars, len(reply[name]))
        self.assertEqual(trial.repeat, 0)
        parent = trial.read({name: ["描述受影响边界"]})[name]
        self.assertIn("### 持久数据与协议转换", parent)
        self.assertNotIn("## 评估性能与可靠性", parent)
        self.assertEqual(trial.repeat, len(reply[name]))

    def test_sparse_reads_are_atomic_and_do_not_return_intervening_text(self):
        trial = self.trial("Q06")
        name = "core/engineering.md"
        sections = [[None, "持久记录与完成"], ["证据与置信度"]]
        with self.assertRaises(ValueError):
            trial.read({name: sections + [["未知章节"]]})
        first_size = probe.span(trial.texts[name], sections[0])[1]
        with mock.patch.object(probe, "LIMIT", first_size), self.assertRaises(ValueError):
            trial.read({name: sections})
        self.assertEqual((trial.events, trial.chars, trial.batches), ([], 0, 0))
        parts = trial.read({name: sections})[name]
        self.assertEqual(len(parts), 2)
        self.assertNotIn("## 批量执行与等待", "".join(parts))
        self.assertEqual(sum(map(len, parts)), trial.chars)
        self.assertEqual(trial.batches, 1)

    def test_overlap_and_ambiguity(self):
        trial = self.trial("T05")
        name = "core/engineering.md"
        part = trial.read({name: ["独立审查规则"]})[name]
        trial.read({name: ["选择流程深度", "独立审查规则"]})
        self.assertEqual(trial.repeat, len(part))
        self.assertEqual(trial.chars - trial.repeat, sum(trial.seen[name]))
        for titles in (["缺失"], ["乙", "甲"], ["甲", "乙", "丙"]):
            with self.assertRaises(ValueError):
                probe.span("## 甲\n## 乙\n", titles)
        with self.assertRaises(ValueError):
            probe.span("## 甲\n## 甲\n", ["甲"])

    def test_limits_and_invalid_actions(self):
        trial = self.trial()
        with mock.patch.object(probe, "LIMIT", 1), self.assertRaises(ValueError):
            trial.read({trial.entry: []})
        self.assertFalse(trial.events)
        for event in ({"run": "anything"}, {"read": {}, "decision": "x"}, {"decision": ""}):
            with self.assertRaises(ValueError):
                trial.step(event)
        for _ in range(24):
            trial.read({probe.PREF: []})
        with self.assertRaises(ValueError):
            trial.read({probe.PREF: []})

    def test_cli_does_not_erase_earlier_gaps_or_count_truncation(self):
        trial = self.trial("T04")
        read = {"read": {trial.entry: [], probe.PREF: [], "core/engineering.md": [],
                         "modes/design.md": [], "modes/review.md": []}}
        answer = {"decision": "合成回答"}
        for rows, expected in (([read, answer, answer], 0), ([answer, read, answer], 1),
                               ([read, answer], 2), ([{"read": {"../secret": []}}], 2)):
            stdin = StringIO("\n".join(json.dumps(row) for row in rows))
            out, err = StringIO(), StringIO()
            with mock.patch("sys.argv", ["probe", "--case", "T04"]), mock.patch("sys.stdin", stdin), \
                    redirect_stdout(out), redirect_stderr(err):
                self.assertEqual(probe.main(), expected)
            self.assertNotIn("gaps", out.getvalue())
            self.assertNotIn("合成回答", err.getvalue())
