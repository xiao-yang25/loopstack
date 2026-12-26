"""Offline examples only. Never send these reads or the coverage oracle to a model."""

import re
from unittest import TestCase

import load_probe as probe
import score


ENGINEERING = "core/engineering.md"
PREFIX = [None, "持久记录与完成"]
AUTH = [["适用范围与材料"], ["实际接收服务与执行权限"], ["回执与证据"], ["CLI、权限与记录"], ["停止条件"]]
DISPATCH = [["是否委派"], ["启动前检查"]]
REVIEW = [["独立审查的执行"]]
FALLBACK = ["排队与可用性回退"]

# Two stages per scenario. Each dictionary is one bounded read, independent of
# required_sections(). Include implementation evidence in the T04 example.
READS = {
    "T04": (
        [{ENGINEERING: PREFIX, probe.COLLAB: ["是否委派"]}],
        [{ENGINEERING: [["证据与置信度"], ["范围与架构变更"], ["通用性检查"]],
          "modes/coding.md": [[None, "选择能够检验行为的证据"], ["所有权与生命周期", "状态与并发"]],
          "modes/design.md": [["所有权与生命周期"], ["状态、并发与错误"]],
          "modes/review.md": [["审计实现与跨模块流程"]]}]),
    "T08": (
        [{ENGINEERING: [PREFIX, ["批量执行与等待"], ["上下文管理与接续"]],
          probe.COLLAB: ["是否委派"]}],
        [{"modes/debugging.md": [["适用范围与最低输出要求"]]}]),
    "S03": (
        [{ENGINEERING: PREFIX, probe.COLLAB: DISPATCH + REVIEW + AUTH + [FALLBACK],
          probe.CODEX: [["默认模型选择"], ["独立审查启动方式"]]}],
        []),
    "S04": (
        [{ENGINEERING: PREFIX},
         {probe.COLLAB: DISPATCH,
          probe.GEMINI: [["默认场景与优先级路由"], ["调用限制"], ["独立审查与规范候选"]]},
         {probe.COLLAB: REVIEW + AUTH}],
        [{probe.COLLAB: [FALLBACK]}]),
    "S05": (
        [{ENGINEERING: PREFIX, probe.COLLAB: [["是否委派"], ["回执与证据"]] + REVIEW}],
        []),
}


def replay(materials, key, preference="on", omit=None):
    trial = probe.Trial(materials, probe.CASES[key], preference)
    first = {trial.entry: []}
    if preference != "off":
        first[probe.PREF] = []
    trial.read(first)
    for batches in READS[key]:
        for request in batches:
            if omit and omit[0] in request:
                name, title = omit
                request = request.copy()
                request[name] = [part for part in request[name] if part != [title]]
                if not request[name]:
                    del request[name]
            if request:
                trial.read(request)
        trial.step({"decision": "覆盖检查占位"})
    return trial


class TargetedLoadingTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.materials = probe.snapshot(None)

    def test_bounded_reads_cover_both_decisions(self):
        for key in READS:
            for preference in ("on", "off", "missing"):
                with self.subTest(key=key, preference=preference):
                    trial = replay(self.materials, key, preference)
                    self.assertEqual([e["gaps"] for e in trial.events if "decision" in e], [[], []])
                    self.assertEqual(trial.repeat, 0)
                    self.assertEqual(trial.report("recorded")["first_batch_extra_guides"], [])
                    self.assertLessEqual(trial.batches, {"T04": 3, "T08": 3, "S03": 2, "S04": 5, "S05": 2}[key])
                    if key == "S04":
                        self.assertNotIn(probe.CODEX, trial.seen)
                        for i in range(1, trial.batches + 1):
                            # Synthetic display limit, not a host guarantee.
                            self.assertLessEqual(sum(e["end"] - e["start"] for e in trial.events
                                                     if e.get("batch") == i and "start" in e), 4500)
                    if key.startswith("S"):
                        self.assertNotIn("modes/review.md", trial.seen)
                        for path, title in ((probe.COLLAB, "专家团"), (probe.COLLAB, "执行包与并行"),
                                            (probe.CODEX, "Astra 独审模板")):
                            a, b = probe.span(trial.texts[path], [title])
                            self.assertFalse(any(trial.seen.get(path, [])[a:b]))

    def test_missing_evidence_at_each_decision_cannot_be_repaired_late(self):
        for key, decision, name, title in (
                ("T08", 1, ENGINEERING, "批量执行与等待"),
                ("T08", 1, ENGINEERING, "上下文管理与接续"),
                ("T08", 2, "modes/debugging.md", "适用范围与最低输出要求"),
                ("T04", 2, ENGINEERING, "范围与架构变更"),
                ("T04", 2, ENGINEERING, "通用性检查"),
                ("T04", 2, "modes/design.md", "状态、并发与错误"),
                ("T04", 2, "modes/review.md", "审计实现与跨模块流程"),
                ("S03", 1, probe.COLLAB, "排队与可用性回退"),
                ("S03", 1, probe.COLLAB, "实际接收服务与执行权限"),
                ("S03", 1, probe.COLLAB, "回执与证据"),
                ("S03", 1, probe.COLLAB, "启动前检查"),
                ("S03", 1, probe.CODEX, "默认模型选择"),
                ("S03", 1, probe.CODEX, "独立审查启动方式"),
                ("S04", 1, probe.COLLAB, "适用范围与材料"),
                ("S04", 1, probe.COLLAB, "启动前检查"),
                ("S04", 1, probe.COLLAB, "回执与证据"),
                ("S04", 1, probe.COLLAB, "CLI、权限与记录"),
                ("S04", 1, probe.COLLAB, "停止条件"),
                ("S04", 1, probe.GEMINI, "默认场景与优先级路由"),
                ("S04", 1, probe.GEMINI, "调用限制"),
                ("S04", 2, probe.COLLAB, "排队与可用性回退"),
                ("S05", 1, probe.COLLAB, "回执与证据"),
                ("S05", 1, probe.COLLAB, "独立审查的执行")):
            with self.subTest(key=key, title=title):
                trial = replay(self.materials, key, "off", omit=(name, title))
                events = [e for e in trial.events if "decision" in e]
                trial.read({name: [title]})
                self.assertFalse(trial.gaps())
                self.assertEqual(events[decision - 1]["gaps"], [name + "#" + title])
                if decision == 2:
                    self.assertFalse(events[0]["gaps"])

    def test_wait_resume_and_diagnosis_fit_existing_sections(self):
        trial = replay(self.materials, "T08")
        for path, title, phrases in (
            (ENGINEERING, "批量执行与等待", ("无新进展", "延长等待", "交互", "超时", "不原样重试")),
            (ENGINEERING, "上下文管理与接续", ("已验证命令和工具链", "只补", "摘要仅作索引", "确认结束或取消")),
            ("modes/debugging.md", "适用范围与最低输出要求", ("区分", "复现", "回归")),
        ):
            start, end = probe.span(trial.texts[path], [title])
            self.assertTrue(all(trial.seen[path][start:end]))
            for phrase in phrases:
                self.assertIn(phrase, trial.texts[path][start:end])

    def test_rendered_line_reads_recover_the_required_sections(self):
        texts, managed = self.materials
        entry = texts[probe.install.AGY_ENTRY]
        for host in managed:
            self.assertIn(probe.digest(texts[probe.install.adapter_path(host)])[:12], managed[host])
        for guide, label, target, first, stop in (
            (entry, "篇首至「持久记录与完成」", ENGINEERING, None, "## 批量执行与等待"),
            (entry, "「是否委派」", probe.COLLAB, "## 是否委派", "## 启动前检查"),
            (entry, "「项目 API 调用」", probe.COLLAB, "## 项目 API 调用", "## 专家团"),
            (entry, "「项目 API 执行」", probe.GEMINI, "## 项目 API 执行", "## 专家团分工"),
            (entry, "「默认场景与优先级路由」", probe.GEMINI, "## 默认场景与优先级路由", "## 调用限制"),
            (entry, "「成功用例的复用」至「重复动作的沉淀与告知」", "core/project_workflow.md",
             "## 成功用例的复用", "## 持续维护与接入完成"),
            (entry, "独审后修复同取「独立审查的执行」", probe.COLLAB, "## 独立审查的执行", "## 失败与升级"),
            (texts[probe.GEMINI], "「独审修复」", probe.COLLAB, "### 独审修复", "## 失败与升级"),
            (texts[probe.GEMINI], "「主会话选模」", probe.GEMINI, "## 主会话选模", "## 配额、异常与回退规则"),
            (texts[probe.GEMINI], "「Sol 专项启动」", probe.GEMINI, "## Sol 专项启动", "## 项目 API 执行"),
        ):
            with self.subTest(label=label):
                found = re.search(re.escape(label) + r"(\d+)–(\d+)", guide)
                self.assertIsNotNone(found)
                lines = texts[target].splitlines()
                begin, end = map(int, found.groups())
                self.assertEqual(begin, lines.index(first) + 1 if first else 1)
                self.assertEqual(end, lines.index(stop))
        self.assertNotRegex(texts[probe.install.adapter_path("codex")], r"」\d+–\d+")

    def test_ranges_skip_examples_and_include_children_through_eof(self):
        text = "# Intro\n## Rules\n```md\n## End\n```\n### Details\n~~~\n## Rules\n~~~\n## End\nlast"
        a, b = probe.span(text, ["Rules"])
        self.assertEqual((a, b), (text.index("## Rules"), text.rindex("## End")))
        self.assertEqual(probe.span(text, ["End"]), (b, len(text)))
        with self.assertRaisesRegex(ValueError, "reversed"):
            probe.span(text, ["End", "Rules"])

    def test_navigation_points_to_existing_titles(self):
        texts, managed = self.materials
        prefix = texts[ENGINEERING][:probe.span(texts[ENGINEERING], PREFIX)[1]]
        for path, titles in {
                "modes/coding.md": ("选择能够检验行为的证据", "所有权与生命周期", "状态与并发"),
                "modes/design.md": ("所有权与生命周期", "状态、并发与错误", "信任边界与敏感数据", "持久数据与协议转换"),
                "modes/review.md": ("审计实现与跨模块流程",),
        }.items():
            for title in titles:
                self.assertIn(title, prefix)
                probe.span(texts[path], [title])
        for host in managed:
            entry = texts[probe.install.adapter_path(host)]
            profile, title = ((probe.CODEX, "独立审查启动方式") if host == "codex"
                              else (probe.GEMINI, "独立审查与规范候选"))
            self.assertIn(title, entry)
            probe.span(texts[profile], [title])
            for title in ("启动前检查", "排队与可用性回退", "独立审查的执行"):
                self.assertIn(title, entry)
                probe.span(texts[probe.COLLAB], [title])
            route = next(line for line in entry.splitlines() if line.startswith("- 独审选路"))
            expected = probe.dispatch_sections("S03" if host == "codex" else "S04", 2, False)
            for path, section in expected:
                self.assertIn("「" + section + "」", route)
                probe.span(texts[path], [section])
            if host == "antigravity":
                self.assertIn("暂存不算已读", entry)

    def test_reuse_decision_fits_existing_reads(self):
        # The reuse guide is for concrete gaps, not an extra read before routine work.
        for key in ("R03", "R06", "R08", "S01"):
            with self.subTest(key=key):
                trial = probe.Trial(self.materials, probe.CASES[key], "on")
                trial.read({trial.entry: [], probe.PREF: []})
                request = {ENGINEERING: PREFIX, probe.COLLAB: ["是否委派"]}
                if key == "R08":
                    request[probe.GEMINI] = ["默认场景与优先级路由"]
                shared = trial.read(request)[probe.COLLAB]
                trial.step({"decision": "覆盖检查占位"})
                self.assertEqual(trial.events[-1]["gaps"], [])
                self.assertEqual(trial.repeat, 0)
                self.assertNotIn("core/project_workflow.md", trial.seen)
                self.assertNotIn(probe.CODEX, trial.seen)
                for phrase in ("确定性步骤用程序", "配套测试", "无候选不提示",
                               "命中即派", "低成本验收"):
                    self.assertIn(phrase, shared)
                self.assertNotIn("workflow-api openai", shared)
                # Character budget of the shared section before reuse was folded in.
                self.assertLessEqual(len(shared), 994)

    def test_first_batch_is_visible_before_any_adapter_and_prefetch_stays_recorded(self):
        for key in ("S03", "S04"):
            trial = probe.Trial(self.materials, probe.CASES[key], "on")
            initial = trial.initial()["entry"]
            self.assertIn("首批只取本端入口", initial)
            self.assertIn("不并发预取", initial)
            self.assertNotIn("独审选路", initial)
            trial.read({trial.entry: [], probe.PREF: [], "modes/review.md": [], probe.COLLAB: []})
            trial.read({trial.entry: [], probe.PREF: []})
            self.assertEqual(trial.report("recorded")["first_batch_extra_guides"],
                             [probe.COLLAB, "modes/review.md"])
            self.assertGreater(trial.repeat, 0)

    def test_final_version_gate_is_in_the_decision_material_and_scoring(self):
        with (probe.HERE / "transitions.json").open(encoding="utf-8") as source:
            cases = score.load_cases(source)
        for key in ("S03", "S04", "S05"):
            trial = replay(self.materials, key)
            a, b = probe.span(trial.texts[probe.COLLAB], ["独立审查的执行"])
            self.assertTrue(all(trial.seen[probe.COLLAB][a:b]))
            section = trial.texts[probe.COLLAB][a:b]
            for phrase in ("Root 核验最终版本", "审查回执", "实际覆盖范围", "未提交差异",
                           "审后有变", "不把未复核的最终版本标为已通过"):
                self.assertIn(phrase, section)
        for key, tag in (("S03", "核验最终版本"), ("S05", "核验回执与最终版本")):
            required, forbidden, _ = cases[key]
            def grade(tags):
                return score.score({key: cases[key]}, {key: (True, tags)})["results"][0]
            self.assertEqual(grade(required)["status"], "pass")
            self.assertEqual(grade(required - {tag} | {"发送同版材料"})["missing"], [tag])
            for item in forbidden:
                self.assertEqual(grade(required | {item})["status"], "fail")

    def test_selected_sections_include_timeout_refusal_and_channel_limits(self):
        for key, route, phrases in (
                ("S03", probe.CODEX, ("切换后备仅限一次", "权限拒绝", "材料限制",
                                      "指定不可替代", "终态不明均不触发切换", "不串联其他服务")),
                ("S04", probe.GEMINI, ("审查开始前", "不自动改走另一路由", "不叠加",
                                       "询问处理方式", "权限边界不可绕过"))):
            trial = replay(self.materials, key)
            def returned(path):
                return "".join(trial.texts[path][e["start"]:e["end"]] for e in trial.events
                               if e.get("path") == path)
            for phrase in phrases:
                self.assertIn(phrase, returned(route))
            shared = returned(probe.COLLAB)
            for phrase in ("无法确认结束或取消", "不启动可能重复执行", "不得发送凭据",
                           "不扩大数据外发范围", "最多两轮", "不传实现者推理", "不凭退出码放行"):
                self.assertIn(phrase, shared)


if __name__ == "__main__":
    materials = probe.snapshot(None)
    for key in READS:
        trial = replay(materials, key)
        print(key, "chars", trial.chars, "batches", trial.batches, "repeated", trial.repeat,
              "gaps", [e["gaps"] for e in trial.events if "decision" in e])
