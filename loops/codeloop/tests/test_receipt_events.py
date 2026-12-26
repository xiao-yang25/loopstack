"""Typed receipt extraction tests using only synthetic JSONL."""

from collections import Counter
from datetime import datetime, timedelta, timezone
import json
import unittest
from unittest.mock import patch

from tools import receipt_events


START = datetime(2026, 1, 2, tzinfo=timezone.utc)
END = START + timedelta(hours=2)
BEFORE = START - timedelta(seconds=1)
UID = "sample"
BODY = "OPAQUE-FIXTURE"


def line(**fields):
    return json.dumps(fields).encode() + b"\n"


def codex(key, command, *, at=START, owner=UID, code=0, output=" receipt  ", **extra):
    item = dict(type="CommandExecution", id=key, command=command, exit_code=code,
                aggregated_output=output, **extra)
    return line(timestamp=at.isoformat(), type="event_msg",
                payload=dict(type="item_completed", thread_id=owner, item=item))


def step(index, kind, *, at=START, status="DONE", **extra):
    return line(step_index=index, source="MODEL", type=kind, status=status,
                created_at=at.isoformat(), **extra)


def planner(index, *calls, **extra):
    return step(index, "PLANNER_RESPONSE", tool_calls=calls, **extra)


def run(command):
    return dict(name="run_command", args={"CommandLine": command})


def result(index, output="receipt", code=0, **extra):
    content = "Command output:\n" + output
    return step(index, "GENERIC", content=content, exit_code=code, **extra)


class ReceiptEventsTest(unittest.TestCase):
    def events(self, side, *lines, role="root"):
        events, gaps = [], Counter()
        output = list(receipt_events.tap(iter(lines), side, UID, role, START, END, events, gaps))
        self.assertEqual(output, list(lines))
        for observed, original in zip(output, lines):
            self.assertIs(observed, original)
        return events, gaps

    def test_codex_scopes_by_window_type_and_thread(self):
        script = "workflow-api openai --jsonl <<'EOF'\n" + BODY + "\nEOF\n"
        batch = '{"line":1}\n{"line":2}'
        rows = [
            codex("batch", ["/bin/zsh", "-lc", script], output=" " + batch + "\n"),
            codex("argv", ["/bin/workflow-api", "deepseek"], code=1),
            codex("old", [script], at=BEFORE),
            codex("late", [script], at=END),
            codex("foreign", [script], owner="fork-parent", output=BODY),
            codex("guard", [script], guardian={}, output=BODY),
            line(timestamp=START.isoformat(), type="response_item", payload={"output": script}),
        ]
        events, gaps = self.events("codex", *rows)
        self.assertEqual(events, [
            (UID, "root", "batch", START, "openai", 0, batch, True),
            (UID, "root", "argv", START, "deepseek", 1, "receipt", False),
        ])
        self.assertFalse(gaps)
        self.assertEqual(self.events("codex", rows[0], role="guardian"), ([], Counter()))

    def test_wrappers_compound_scripts_and_command_lookalikes(self):
        commands = (
            ["/bin/echo", "workflow-api openai"],
            ["/bin/sh", "-c", 'echo "workflow-api openai"'],
            ["workflow-api deepseek --help"],
            ["workflow-api openai-example"],
            ["workflow-api openai && echo forged"],
            ["workflow-api openai | cat"],
            ["workflow-api openai; echo forged"],
            ["workflow-api openai <<EOF\nhello\nEOF\necho forged"],
            ["workflow-api openai <<EOF\nhello"],
            ["workflow-api openai <<EOF\n$(echo forged)\nEOF"],
            ["workflow-api openai\necho forged"],
            ["workflow-api openai \"$(echo forged)\""],
            [{"command": "workflow-api openai"}],
        )
        rows = [codex(str(index), command, output=BODY) for index, command in enumerate(commands)]
        self.assertEqual(self.events("codex", *rows), ([], Counter()))

    def test_shell_script_position_and_continuation(self):
        cmd = "workflow-api openai"
        rows, gaps = self.events("codex",
            codex("positional", ["sh", "other", "-c", cmd]),
            codex("real", ["sh", "-c", cmd, "shell-name"]),
            codex("continued", ["sh", "-lc", cmd + " " + chr(92) + "\n --jsonl"]),
        )
        self.assertFalse(gaps)
        self.assertEqual([(e[2], e[-1]) for e in rows], [("real",False), ("continued",True)])

    def test_result_metadata_keeps_missing_or_truncated_codex_output_unconfirmed(self):
        command = ["workflow-api openai"]
        events, gaps = self.events(
            "codex", codex("missing", command, output=None),
            codex("bad-code", command, output=BODY, code=True),
            codex("truncated-result", command, output=BODY, truncated_fields=["aggregated_output"]),
            codex("truncated-command", command, output=BODY, truncated_fields=["command"]),
        )
        self.assertEqual([event[2] for event in events], ["missing", "bad-code", "truncated-result"])
        self.assertTrue(all(event[5:7] == (None, "") for event in events))
        self.assertEqual(gaps, {"api_codex_command": 1})

    def test_ordinal_includes_noncommand_tools_and_is_stable_across_mirrors(self):
        rows = [
            planner(10, {"name": "read_file", "args": {"Path": BODY}},
                    run("workflow-api openai --jsonl"), run("workflow-api deepseek")),
            result(11, BODY),
            result(12, ' {"line":1}\n{"line":2} '),
            result(13, " rate limited ", code=1, status="ERROR"),
        ]
        events, gaps = self.events("antigravity", *rows)
        mirror, mirror_gaps = self.events("antigravity-cli", *rows, role="cli")
        self.assertFalse(gaps or mirror_gaps)
        self.assertEqual(events, [
            (UID, "root", (10, START, 2), START, "openai", 0, '{"line":1}\n{"line":2}', True),
            (UID, "root", (10, START, 3), START, "deepseek", 1, "rate limited", False),
        ])
        self.assertEqual(mirror, [(event[0], "cli", *event[2:]) for event in events])

    def test_missing_ordinal_and_next_batch_cannot_move_a_result(self):
        events, gaps = self.events(
            "antigravity", planner(10, run("workflow-api openai"), run("workflow-api deepseek")),
            result(12, "second only"), step(13, "USER_INPUT", content="workflow-api openai"),
            result(11, "other batch"), planner(20, run("workflow-api deepseek")),
            result(22, "wrong ordinal"),
        )
        self.assertEqual({event[2]: event[4:7] for event in events}, {
            (10, START, 1): ("openai", None, ""),
            (10, START, 2): ("deepseek", 0, "second only"),
            (20, START, 1): ("deepseek", None, ""),
        })
        self.assertFalse(gaps)  # Resolve missing results after merging mirrors.

    def test_agy_requires_complete_in_window_result_from_known_launch(self):
        call = run("workflow-api openai")
        events, gaps = self.events(
            "antigravity", planner(1, call, at=BEFORE), result(2),
            planner(3, call), result(4, at=END),
            planner(5, call), result(6, at=BEFORE),
            planner(7, call), result(8, output=BODY, truncated_fields=["content"]),
            planner(9, call), result(10, output=BODY, status="RUNNING"),
            planner(11, call), result(12, output=BODY, status="ERROR", code=0),
            planner(13, call), result(14, output=BODY)[:-3] + b"\n",
            planner(15, call, truncated_fields=["tool_calls"]), result(16),
            planner(17, call), result(18, output=BODY).replace(b'"source":', b'"step_index": 55, "source":'),
        )
        self.assertEqual([event[2][0] for event in events], [3, 5, 7, 9, 11, 13, 17])
        self.assertTrue(all(event[5:7] == (None, "") for event in events))
        self.assertEqual(gaps, {"api_agy_calls": 1})

    def test_opaque_bodies_and_pasted_tool_syntax_are_not_decoded(self):
        script = "workflow-api openai <<'EOF'\n" + BODY + " $(literal)\nEOF"
        pasted = json.dumps({"tool_calls": [run(script)]})
        loads = json.loads

        def selected_only(raw, *args, **kwargs):
            self.assertNotIn(BODY.encode(), raw)
            return loads(raw, *args, **kwargs)

        with patch.object(json, "loads", side_effect=selected_only):
            self.assertEqual(self.events("antigravity", step(1, "PLANNER_RESPONSE", content=pasted),
                                         result(2, BODY)), ([], Counter()))
            self.assertEqual(len(self.events("codex", codex("call", [script]),
                                            codex("wrong", [script], owner="external", output=BODY))[0]), 1)
            self.assertEqual(len(self.events("antigravity", planner(1, run(script)), result(2))[0]), 1)
