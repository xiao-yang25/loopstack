"""Offline screening and before/after checks with known labels."""
from datetime import timedelta
import json
import unittest
from unittest.mock import patch

import test_project_usage as fx
from test_project_receipts import reply
from test_task_events import answer, ask, event, item, step, input_step
from tools import audit_config, project_evidence as evidence, project_usage, task_events

MATRIX = "| 场景 | 预期结果 |\n|---|---|\n|超时|重试|\n|断电|恢复|"
BATCH = "| 日志 | 分类 |\n|---|---|\n|A|网络故障|\n|B|运行异常|"
REQUEST = "按协议生成测试矩阵"
MID = fx.START + timedelta(hours=1)


def turn(n, key, request=REQUEST, result=MATRIX, *, at=fx.START, command=None):
    args = dict(owner=fx.uid(n), key=key, at=at)
    records = [event("task_started", **args), ask(request, **args)]
    if command is not None:
        code, output = command
        records.append(item("CommandExecution", id="cmd-"+key, command=["sh","-c","workflow-api openai"],
                            exit_code=code, aggregated_output=output, **args))
    records.extend([answer(result, **args), event("task_complete", **args)])
    return records


class EvidenceTest(unittest.TestCase):
    index = fx.ProjectUsageTest.index
    codex = fx.ProjectUsageTest.codex
    agy = fx.ProjectUsageTest.agy

    def setUp(self):
        fx.ProjectUsageTest.setUp(self)
        self.project = audit_config.Project(self.root, ["codex"], fx.START, "evidence", {})
        self.db, _ = self.index("codex")

    def report(self, split=None):
        report = evidence.analyze(self.project, fx.START, fx.END, split)
        output = json.dumps(report, ensure_ascii=False) + project_usage.markdown(report)
        for marker in (fx.MARKER, fx.uid(1), REQUEST, "PRIVATE", "网络故障", "resp_case"):
            self.assertNotIn(marker, output)
        return report

    def test_absolute_patch_only_decodes_scoped_additions(self):
        doc = self.sub / "cases.md"
        doc.write_text("unrelated current contents")
        (self.root / "link").symlink_to(self.external, target_is_directory=True)
        (self.sub / "alias.md").symlink_to(self.external / "absent.md")
        opaque_marker = "MUST-NOT-DECODE"
        excluded = [self.external / "outside.md", self.root / ".." / "outside.md",
                    self.root / "link" / "notes.md", self.sub / "alias.md",
                    self.sub / "AGENTS.md", self.root / ".hidden" / "notes.md",
                    self.sub / "environments_credentials.md", self.sub / "settings.json",
                    self.root.with_name(self.root.name + "-other") / "notes.md"]
        for name in ("environments_credentials.md", "api_keys.txt", "access_token.txt",
                     "id_rsa.txt", "AGENTS.md", "settings.json", "move.md"):
            (self.sub / name).touch()
            if name != "move.md":
                excluded.append(self.sub / name)
        (self.external / "outside.md").touch()
        (self.sub / "hard.md").hardlink_to(self.external / "outside.md")
        excluded.extend([self.sub / "hard.md", (self.sub / "alias.md").relative_to(self.root),
                         "link/outside.md", self.root / "link" / "outside.md"])
        changes = {str(path): dict(type="add", content=opaque_marker) for path in excluded}
        changes[str(self.sub / "move.md")] = dict(type="update", move_path="link/outside.md",
                                                  unified_diff="+" + opaque_marker)
        changes[str(doc)] = dict(type="update", unified_diff="\n".join("+"+s for s in MATRIX.splitlines()))
        rows = turn(1, "doc", "整理协议", "已完成")
        rows.insert(2, item("FileChange", key="doc", owner=fx.uid(1), at=fx.START,
                            status="completed", changes=changes))
        self.codex(self.db, 1, *rows)
        (self.root / "alias.md").touch()
        relative = turn(2, "nested", "整理协议", "已完成")
        relative.insert(2, item("FileChange", key="nested", owner=fx.uid(2), at=fx.START,
                                status="completed", changes={"alias.md": dict(type="add", content=opaque_marker),
                                                             "cases.md": dict(type="add", content=MATRIX)}))
        self.codex(self.db, 2, *relative, cwd=self.sub)
        loads = json.loads
        def checked(raw, *args, **kwargs):
            self.assertNotIn(opaque_marker, str(raw))
            return loads(raw, *args, **kwargs)
        with patch.object(json, "loads", side_effect=checked):
            self.assertEqual(self.report()["dispatch"]["totals"], {"candidate": 2})

    def test_labeled_screen(self):
        cases = [
            (REQUEST, MATRIX, "candidate"),
            ("调用 OpenAI "+REQUEST, MATRIX, "candidate"),
            ("用 DeepSeek 批量归类日志", BATCH, "candidate"),
            ("不要调用 OpenAI "+REQUEST, MATRIX, "reasonable_direct"),
            ("请整理接口验收材料", MATRIX, "candidate"),
            ("批量归类日志", BATCH, "candidate"),
            ("整理运行情况", BATCH, "candidate"),
            ("根据接口设计测试夹具", 'fixture {"id":1}', "candidate"),
            ("按协议给出边界反例", "1. 失败→恢复\n2. 超时→重试", "candidate"),
            ("仅本地，"+REQUEST, MATRIX, "reasonable_direct"),
            ("复用已有测试矩阵", MATRIX, "reasonable_direct"),
            ("批量日志按ID去重", BATCH, "reasonable_direct"),
            (REQUEST, "已完成", "unknown"),
            ("是否需要测试矩阵", "暂不需要", None),
            ("汇总进度", "测试结果归并\n- [A1] 一项", None),
            ("优化性能", "已完成", None),
        ]
        for request, result, expected in cases:
            with self.subTest(request=request):
                task = task_events.Task("uid", "root", "key", request, (result,), (), True)
                self.assertEqual([s for _,_,s in evidence._screen(task)], [expected] if expected else [])

    def test_provider_scoped_restrictions(self):
        cases = [
            ("不要调用任何 API，"+REQUEST, MATRIX, {"openai": "reasonable_direct"}),
            ("禁止使用外部 API，"+REQUEST, MATRIX, {"openai": "reasonable_direct"}),
            ("不允许调用 API，批量归类日志", BATCH, {"deepseek": "reasonable_direct"}),
            ("这次不要外发，"+REQUEST, MATRIX, {"openai": "reasonable_direct"}),
            ("禁止调用 OpenAI 生成测试矩阵；另外请用 DeepSeek 批量归类日志", BATCH,
             {"openai": "reasonable_direct", "deepseek": "candidate"}),
            ("不要调用 DeepSeek；请用 OpenAI "+REQUEST, MATRIX, {"openai": "candidate"}),
            ("直接复用已有测试矩阵；请批量归类日志", BATCH,
             {"openai": "reasonable_direct", "deepseek": "candidate"}),
            (REQUEST+"；同时批量归类日志", MATRIX+"\n"+BATCH,
             {"openai": "candidate", "deepseek": "candidate"}),
            ("不要调用 DeepSeek，整理运行情况", BATCH, {"deepseek": "reasonable_direct"}),
        ]
        for request, result, expected in cases:
            with self.subTest(request=request):
                task = task_events.Task("uid", "root", "key", request, (result,), (), True)
                self.assertEqual({p: state for p, _, state in evidence._screen(task)}, expected)

    def test_local_decisions_and_mixed_receipts(self):
        self.codex(self.db, 1, *turn(1,"a"), *turn(1,"b",command=(0,reply())),
                          *turn(1,"c",command=(1,"workflow-api: http_429")),
                          *turn(1,"d",command=(0,"PRIVATE")), *turn(1,"e")[:-1],
                          *turn(1,"f","仅本地，"+REQUEST), *turn(1,"g",result="已完成"))
        self.codex(self.db, 2, *turn(2,"a"), cwd=self.external)
        self.codex(self.db, 3, *turn(3,"a"), source="guardian_review")
        self.codex(self.db, 4, *turn(4,"a",result=MATRIX+" worker"), source="subagent", spawned=1)
        with patch.object(task_events, "tap", side_effect=AssertionError):
            for flag in (False, True):
                self.assertNotIn("dispatch", project_usage.collect(self.root, ["codex"], fx.START, fx.END, receipts=flag))
        data = self.report()["dispatch"]
        self.assertEqual(data["totals"], dict(candidate=2, dispatched=1, blocked=1, insufficient=3, reasonable_direct=1))
        for row in data["cases"]:
            self.project.reviews[row["ref"]] = ("confirmed_miss" if row["executor"] == "codex/root"
                                                 else "reasonable_direct")
        totals = self.report()["dispatch"]["totals"]
        self.assertEqual((totals["confirmed_miss"], totals["reasonable_direct"]), (1,2))
        self.codex(self.db, 1, *turn(1,"a",result=MATRIX+" changed"))
        self.assertNotIn("confirmed_miss", self.report()["dispatch"]["totals"])

    def test_mirrors_and_incomplete(self):
        self.project.hosts.append("antigravity")
        for host in ("antigravity", "antigravity-cli"):
            db, _ = self.index(host)
            self.agy(db, host, 9, input_step(0,"批量归类日志",at=fx.START),
                     step(1,"PLANNER_RESPONSE",at=fx.START,content=BATCH,**fx.AGY_TOKENS))
        data = self.report()["dispatch"]
        self.assertEqual(data["routes"], [dict(executor="agy/cli",provider="deepseek",candidate=1)])

    def test_comparison(self):
        self.codex(self.db, 1, fx.usage(1,"a"), *turn(1,"a"))
        self.codex(self.db, 2, fx.usage(2,"b",MID), *turn(2,"b",at=MID,command=(0,reply())), at=MID)
        report = self.report(MID)
        base = report["comparison"]["baseline"]
        self.assertEqual(base["until"], report["since"])
        self.assertIsNone(report["comparison"]["metrics"]["reviewed_miss_rate"]["delta_pp"])
        self.project.reviews[base["dispatch"]["cases"][0]["ref"]] = "confirmed_miss"
        metrics = self.report(MID)["comparison"]["metrics"]
        self.assertEqual(metrics["reviewed_miss_rate"], dict(before=[1,1],after=[0,1],delta_pp=-100))
        self.assertIsNone(metrics["worker_fork"]["delta_pp"])
        self.assertEqual(metrics["large_uncached_share"]["delta_pp"], 0)

    def test_attached_fork_uses_only_local_turns_and_receipts(self):
        parent = turn(1, "parent", command=(0, reply()))
        self.codex(self.db, 1, *parent)
        self.codex(self.db, 2, *parent, *turn(2, "prior", command=(0, reply("resp_precreation"))),
                   *turn(2, "local", "汇总日志", BATCH, at=MID), attached=1, fork=1, at=MID)
        self.codex(self.db, 3, *turn(3, "local", "汇总日志", BATCH, at=MID),
                   attached=1, fork=1, at=MID)
        report = self.report()
        receipts = project_usage.collect(self.root, ["codex"], fx.START, fx.END, receipts=True)
        self.assertEqual(receipts["workflow_api"], report["workflow_api"])
        self.assertEqual(report["dispatch"]["totals"], {"candidate": 2, "dispatched": 1})
        self.assertEqual(report["workflow_api"]["totals"]["success"], 1)
        self.assertEqual({r["executor"] for r in report["dispatch"]["cases"]}, {"codex/attached"})
        self.assertEqual(len({r["ref"] for r in report["dispatch"]["cases"]}), 2)

    def test_unverified_fork_and_foreign_items_stay_opaque(self):
        self.codex(self.db, 1)
        self.codex(self.db, 2)
        self.codex(self.db, 3, *turn(3, "wrong", "OPAQUE", BATCH), attached=1, fork=2)
        self.codex(self.db, 4, *turn(1, "old", "OPAQUE", BATCH), attached=1, fork=1)
        self.codex(self.db, 5, *turn(5, "unknown", "OPAQUE", BATCH), source="agent_created_thread", fork=1)
        loads = json.loads
        def checked(raw, *args, **kwargs):
            self.assertNotIn("OPAQUE", str(raw))
            return loads(raw, *args, **kwargs)
        with patch.object(json, "loads", side_effect=checked):
            report = self.report()
        self.assertEqual(report["gaps"]["task_inherited_history"], 2)
        self.assertFalse(report["dispatch"]["cases"])

    def test_agent_created_local_task_and_conflicting_steering(self):
        single = turn(1, "single", "汇总近期工作", BATCH)
        mixed = turn(1, "mixed", "整理开发进展", BATCH)
        mixed.insert(2, ask("改为检查编译", key="mixed", owner=fx.uid(1), at=fx.START))
        absent = turn(1, "absent", "汇总日志", BATCH)
        del absent[1]
        self.codex(self.db, 1, *single, *mixed, *absent, source="agent_created_thread")
        report = self.report()
        self.assertEqual(report["dispatch"]["routes"], [
            dict(executor="codex/agent_created", provider="deepseek", candidate=1, insufficient=1)])
        self.assertEqual(report["gaps"]["task_codex_incomplete"], 2)
        self.assertEqual(len(report["dispatch"]["cases"]), 1)

    def test_only_followup_matches_without_artifact(self):
        rows = turn(1, "mixed", "继续编译", "未完成")
        rows.insert(2, ask("批量归类日志", key="mixed", owner=fx.uid(1), at=fx.START))
        self.codex(self.db, 1, *rows, source="agent_created_thread")
        data = self.report()["dispatch"]
        self.assertEqual(data["routes"], [
            dict(executor="codex/agent_created", provider="deepseek", insufficient=1)])
        self.assertFalse(data["cases"])

    def test_local_receipt_not_inherited_or_shared_across_turns(self):
        self.codex(self.db, 1, *turn(1, "a", command=(0, reply("resp_parent"))))
        self.codex(self.db, 2, *turn(2, "a"), *turn(2, "b", command=(0, reply("resp_local"))),
                   attached=1, fork=1)
        self.codex(self.db, 3, *turn(3, "a", command=(1, "workflow-api: http_429")),
                   source="agent_created_thread")
        with patch.object(task_events, "tap", side_effect=AssertionError):
            for receipts in (False, True):
                report = project_usage.collect(self.root, ["codex"], fx.START, fx.END, receipts=receipts)
                self.assertNotIn("dispatch", report)
        data = self.report()["dispatch"]
        self.assertEqual(data["totals"], dict(dispatched=2, candidate=1, blocked=1))
        self.assertEqual(data["cases"][0]["executor"], "codex/attached")

    def test_inherited_history_does_not_hide_usage_effects(self):
        self.codex(self.db, 1, fx.usage(1, "r"))
        self.codex(self.db, 2, fx.usage(2, "w"), *turn(2,"a"), source="subagent", spawned=1, fork=1)
        self.codex(self.db, 3, fx.usage(3, "v", MID), source="subagent", spawned=1, at=MID)
        result = self.report(MID)
        self.assertFalse(result["comparison"]["baseline"]["dispatch"]["cases"])
        self.assertEqual(result["comparison"]["metrics"]["worker_fork"]["delta_pp"], -100)

    def test_repeated_receipt_and_ambiguous_dispatch(self):
        self.codex(self.db, 1, *turn(1,"a",command=(0,reply())), *turn(1,"b",command=(0,reply())),
                   *turn(1,"c",REQUEST+"和测试夹具",command=(0,reply("resp_other"))))
        self.assertEqual(self.report()["dispatch"]["totals"], {"insufficient":4})

    def test_scope_mismatch_fails_before_collection(self):
        with patch.object(project_usage, "_index", side_effect=AssertionError):
            with self.assertRaises(ValueError):
                project_usage.collect(self.external, ["codex"], fx.START, fx.END, receipts=True,
                                      evidence=evidence.Evidence(self.project))

    def test_agy_success_does_not_cover_later_direct_work(self):
        self.project.hosts.append("antigravity")
        db, _ = self.index("antigravity")
        self.index("antigravity-cli")
        receipt = json.dumps(dict(object="chat.completion", model="deepseek-example", id="call_example",
                                  status="completed", usage=dict(prompt_tokens=9, completion_tokens=2)))
        call = dict(name="run_command", args=dict(CommandLine="workflow-api deepseek"))
        self.agy(db, "antigravity", 8, input_step(0,"批量归类日志",at=fx.START),
                 step(1,"PLANNER_RESPONSE",at=fx.START,tool_calls=[call],**fx.AGY_TOKENS),
                 step(2,"GENERIC",at=fx.START,exit_code=0,content="Command output:\n"+receipt),
                 step(3,"PLANNER_RESPONSE",at=fx.START,content=BATCH,**fx.AGY_TOKENS),
                 input_step(4,"汇总日志",at=MID),
                 step(5,"PLANNER_RESPONSE",at=MID,content=BATCH,**fx.AGY_TOKENS))
        self.assertEqual(self.report()["dispatch"]["routes"],
                         [dict(executor="agy/root",provider="deepseek",dispatched=1,candidate=1)])

    def test_parent_echo_and_worker_retry(self):
        self.codex(self.db, 1, *turn(1,"a"))
        rows = turn(2,"b","调用 OpenAI "+REQUEST,command=(0,reply()))
        rows.insert(2, item("CommandExecution", key="b", owner=fx.uid(2), at=fx.START,
                            id="first", command=["workflow-api","openai"], exit_code=1,
                            aggregated_output="workflow-api: http_429"))
        self.codex(self.db, 2, *rows, source="subagent", spawned=1)
        data = self.report()
        self.assertEqual(data["dispatch"]["totals"], dict(dispatched=1, insufficient=1))
        self.assertEqual(data["gaps"]["task_possible_forward"], 1)
        self.assertFalse(data["dispatch"]["cases"])

    def test_mirror_missing_receipt(self):
        self.project.hosts.append("antigravity")
        for host in ("antigravity", "antigravity-cli"):
            db, _ = self.index(host)
            self.agy(db, host, 8, input_step(0,REQUEST,at=fx.START),
                     step(1,"PLANNER_RESPONSE",at=fx.START,**fx.AGY_TOKENS,tool_calls=[
                         dict(name="run_command", args=dict(CommandLine="workflow-api openai"))]),
                     step(2,"GENERIC",at=fx.START,exit_code=0,
                          content="Command output:\n"+(reply() if host == "antigravity" else "")),
                     step(3,"PLANNER_RESPONSE",at=fx.START,content=MATRIX,**fx.AGY_TOKENS))
        self.assertEqual(self.report()["dispatch"]["totals"], dict(dispatched=1))
