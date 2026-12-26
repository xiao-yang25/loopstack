"""Synthetic fixtures for opt-in task evidence collection."""

from collections import Counter
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import patch

from tools import task_events


START = datetime(2026, 1, 2, tzinfo=timezone.utc)
END = START + timedelta(hours=2)
BEFORE = START - timedelta(seconds=1)
UID = "example"
ROOT = Path("/project")
OPAQUE = "SKIP-THIS-FIXTURE"


def line(**fields):
    return json.dumps(fields).encode() + b"\n"


def event(kind, key="turn", *, at=START, owner=UID, **extra):
    return line(timestamp=at.isoformat(), type="event_msg",
                payload=dict(type=kind, thread_id=owner, turn_id=key, **extra))


def item(kind, key="turn", *, at=START, owner=UID, **extra):
    return event("item_completed", key, at=at, owner=owner, item=dict(type=kind, **extra))


def ask(text="Summarize the records", **extra):
    return item("UserMessage", content=[dict(type="Text", text=text)], **extra)


def answer(text="Accepted result", *, phase="final_answer", **extra):
    return item("AgentMessage", content=[dict(type="text", text=text)], phase=phase, **extra)


def step(index, kind, *, at=START, status="DONE", source="MODEL", **extra):
    return line(step_index=index, source=source, type=kind, status=status, created_at=at.isoformat(), **extra)


def input_step(index, content="Summarize the records", *, source="USER_EXPLICIT", **extra):
    return step(index, "USER_INPUT", source=source, content=content, **extra)


class TaskEventsTest(unittest.TestCase):
    def collect(self, side, *lines, role="root", verified_worker=False):
        tasks, gaps = [], Counter()
        output = list(task_events.tap(iter(lines), side, UID, role, START, END, tasks, gaps,
                                      root=getattr(self, "root", ROOT), cwd=getattr(self, "root", ROOT),
                                      verified_worker=verified_worker))
        self.assertEqual(output, list(lines))
        self.assertTrue(all(seen is sent for seen, sent in zip(output, lines)))
        return tasks, gaps

    def selected(self):
        loads = json.loads

        def selected_only(raw, *args, **kwargs):
            self.assertNotIn(OPAQUE.encode(), raw)
            return loads(raw, *args, **kwargs)

        return patch.object(json, "loads", side_effect=selected_only)

    def test_codex_typed_evidence_uses_turn_and_safe_document_paths(self):
        self.root = Path(self.enterContext(TemporaryDirectory(dir=Path(__file__).resolve().parent)))
        (self.root / "docs").mkdir()
        for name in ("matrix.md", "table.csv", "renamed.txt"):
            (self.root / "docs" / name).touch()
        skipped = dict(type="add", content=OPAQUE)
        changes = {"docs/matrix.md": dict(type="add", content="| Result |"),
                   "docs/table.csv": dict(type="update", unified_diff=(
                       "--- a/table.csv\n+++ b/table.csv\n@@ -1 +1,2 @@\n"
                       "-old,cell\n+old,cell\n+new,cell\n " + OPAQUE + "\n-" + OPAQUE
                   )),
                   "docs/source.py": skipped, "docs/../../outer.md": skipped,
                   "/project/absolute.md": skipped, "/outside/outer.md": skipped,
                   ".git/notes.txt": skipped, "AGENTS.md": skipped,
                   "docs/renamed.txt": dict(type="update", move_path="../other.md", unified_diff="+" + OPAQUE)}
        with self.selected():
            tasks, gaps = self.collect("codex", event("task_started"), ask(),
                                       item("CommandExecution", id="call-1", aggregated_output=OPAQUE),
                                       item("FileChange", status="completed", changes=changes),
                                       answer(), event("task_complete", last_agent_message=OPAQUE))
        self.assertFalse(gaps)
        self.assertEqual(tasks, [task_events.Task(
            UID, "root", "turn", "Summarize the records", ("| Result |", "new,cell", "Accepted result"),
            ("call-1",), True,
        )])

    def test_codex_filters_foreign_items_history_and_injected_context(self):
        with self.selected():
            tasks, gaps = self.collect("codex",
                event("task_started"),
                item("UserMessage", content=[
                    dict(type="Text", text="# AGENTS.md instructions\n" + OPAQUE),
                    dict(type="Text", text="Bounded request\n<environment_context>" + OPAQUE),
                    dict(type="Image", text=OPAQUE),
                ]),
                answer(OPAQUE, owner="other-thread"),
                answer(OPAQUE, at=BEFORE, key="old"),
                answer(OPAQUE, phase="commentary"),
                item("AgentMessage", guardian={}, phase="final_answer", content=OPAQUE),
                line(timestamp=START.isoformat(), type="response_item", payload={"output": OPAQUE}),
                event("raw_response_completed", guardian={}, content=OPAQUE),
                answer(), event("task_complete"),
            )
        self.assertFalse(gaps)
        self.assertEqual([(task.request, task.outputs) for task in tasks], [("Bounded request", ("Accepted result",))])

    def test_codex_aborted_cross_window_lifecycle_and_truncated_are_incomplete(self):
        tasks, gaps = self.collect("codex",
            event("task_started", "old", at=BEFORE), ask(OPAQUE, key="old", at=BEFORE),
            answer(OPAQUE, key="old"), event("task_complete", "old"),
            event("task_started", "later"), ask(key="later"), answer(key="later"),
            event("task_complete", "later", at=END),
            event("task_started", "aborted"), ask(key="aborted"), answer(key="aborted"),
            event("turn_aborted", "aborted"), event("task_complete", "aborted"),
            event("task_started"), ask(truncated_fields=["content"]), answer(), event("task_complete"),
        )
        self.assertEqual(gaps, {"task_codex_incomplete": 4, "task_codex_event": 1})
        self.assertTrue(all(not task.complete for task in tasks))
        self.assertEqual(tasks[0].request, "")
        self.assertEqual(tasks[0].outputs, ())

    def test_worker_and_guardian_text_stays_opaque(self):
        lines = (event("task_started"), ask(OPAQUE),
                 item("CommandExecution", id="worker-call"),
                 answer(OPAQUE), event("task_complete"))
        with self.selected():
            self.assertEqual(self.collect("codex", *lines, role="guardian"), ([], Counter()))
            tasks, gaps = self.collect("codex", *lines, role="worker")
            agy_tasks, _ = self.collect("antigravity", input_step(0, OPAQUE),
                                        step(1, "PLANNER_RESPONSE", content=OPAQUE), role="worker")
        self.assertEqual(gaps, {"task_codex_incomplete": 1})
        self.assertEqual(tasks, [task_events.Task(UID, "worker", "turn", "", (), ("worker-call",), False)])
        self.assertEqual([(task.request, task.outputs, task.complete) for task in agy_tasks], [("", (), False)])

    def test_verified_worker_requires_explicit_readable_request(self):
        with self.selected():
            tasks, gaps = self.collect(
                "codex", event("task_started"), ask("Summarize the assigned rows"), answer(), event("task_complete"),
                event("task_started", "opaque"), ask("gAAAAA" + OPAQUE, key="opaque"),
                answer(OPAQUE, key="opaque"), event("task_complete", "opaque"),
                role="worker", verified_worker=True,
            )
        self.assertEqual(gaps, {"task_codex_incomplete": 1})
        self.assertEqual([(task.request, task.complete) for task in tasks], [
            ("Summarize the assigned rows", True), ("", False),
        ])

    def test_agy_uses_explicit_request_final_and_actual_call_positions(self):
        lines = (
            input_step(12, "<USER_REQUEST>\nBuild a matrix\n</USER_REQUEST>\n" + OPAQUE),
            step(13, "PLANNER_RESPONSE", content=OPAQUE, tool_calls=[
                dict(name="read_file", args={"Path": OPAQUE}),
                dict(name="run_command", args={"CommandLine": OPAQUE}),
            ]),
            step(14, "GENERIC", content=OPAQUE), step(15, "GENERIC", content=OPAQUE),
            step(16, "PLANNER_RESPONSE", content="Matrix ready"),
            step(17, "CHECKPOINT", content=OPAQUE),
        )
        with self.selected():
            tasks, gaps = self.collect("antigravity", *lines)
            mirror, mirror_gaps = self.collect("antigravity-cli", *lines, role="cli")
        self.assertFalse(gaps or mirror_gaps)
        self.assertEqual(tasks, [task_events.Task(
            UID, "root", "12@" + START.isoformat(), "Build a matrix", ("Matrix ready",), ((13, START, 2),), True,
        )])
        self.assertEqual(mirror[0].key, tasks[0].key)
        self.assertEqual(mirror[0].commands, tasks[0].commands)

    def test_agy_nonexplicit_and_out_of_window_requests_are_opaque(self):
        with self.selected():
            tasks, gaps = self.collect("antigravity",
                input_step(0, OPAQUE, at=BEFORE), step(1, "PLANNER_RESPONSE", content=OPAQUE),
                input_step(2, OPAQUE, source="SYSTEM"), step(3, "PLANNER_RESPONSE", content=OPAQUE),
                input_step(4), step(5, "PLANNER_RESPONSE", content=OPAQUE, at=END),
            )
        self.assertEqual(gaps, {"task_agy_incomplete": 3})
        self.assertTrue(all(not task.complete and not task.outputs for task in tasks))
        self.assertEqual([task.request for task in tasks], ["", "", "Summarize the records"])

    def test_agy_gaps_truncation_and_nonterminal_steps_block_completion(self):
        tasks, gaps = self.collect("antigravity",
            input_step(0), step(2, "PLANNER_RESPONSE", content="response with a preceding gap"),
            input_step(3), step(4, "PLANNER_RESPONSE", content=OPAQUE, truncated_fields=["content"]),
            input_step(5), step(6, "PLANNER_RESPONSE", content="not terminal", status="RUNNING"),
        )
        self.assertEqual(gaps, {"task_agy_incomplete": 3, "task_agy_event": 1})
        self.assertTrue(all(not task.complete for task in tasks))


    def test_opaque_wrapped_input_and_system_wakeup(self):
        with self.selected():
            tasks, gaps = self.collect("antigravity",
                input_step(0, "<USER_REQUEST>\ngAAAAA" + OPAQUE + "</USER_REQUEST>"),
                step(1, "PLANNER_RESPONSE", content=OPAQUE),
                input_step(2, "Build a matrix"),
                input_step(3, OPAQUE, source="SYSTEM"),
                step(4, "PLANNER_RESPONSE", content="Ready"))
        self.assertEqual(gaps, {"task_agy_incomplete": 1})
        self.assertFalse(tasks[0].request)
        self.assertEqual(tasks[1].outputs, ("Ready",))
        self.assertTrue(tasks[1].complete)


if __name__ == "__main__":
    unittest.main()
