"""Project usage fixtures are synthetic and stay inside this checkout."""

from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools import project_usage


REPO = Path(__file__).resolve().parents[1]
START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = START + timedelta(hours=2)
TOKENS = dict(input_tokens=120_000, cached_input_tokens=6_000, output_tokens=6,
              reasoning_output_tokens=2, total_tokens=120_006)
AGY_TOKENS = dict(input_tokens=9, cache_read_tokens=13, output_tokens=2)
MARKER = "PRIVATE-FIXTURE-DATA"


def uid(number):
    return f"00000000-0000-4000-8000-{number:012d}"


def line(**fields):
    return json.dumps(fields, separators=(",", ":")).encode() + b"\n"


def event(kind, at=START, **payload):
    return line(timestamp=at.isoformat(), type=kind, payload=payload)


def usage(number, response, at=START, **extra):
    return event("token_usage_record", at, thread_id=uid(number),
                 response_id=response, usage=TOKENS, **extra)


def step(index, kind="PLANNER_RESPONSE", at=START, **fields):
    return line(step_index=index, source="SYSTEM", type=kind, status="DONE",
                created_at=at.isoformat(), **fields)


class ProjectUsageTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(prefix=".project-usage-test-", dir=REPO)
        self.addCleanup(directory.cleanup)
        self.sandbox = Path(directory.name)
        self.home = self.sandbox / "fixture ? # home"
        self.home.mkdir()
        self.root = self.sandbox / f"{MARKER} [x]*? 中文"
        self.root.mkdir()
        self.sub = self.root / "nested #"
        self.sub.mkdir()
        self.external = self.sandbox / f"{MARKER} xXYZb 中文"
        self.external.mkdir()
        home = patch.object(Path, "home", return_value=self.home)
        home.start()
        self.addCleanup(home.stop)

    def index(self, side):
        if side == "codex":
            path = self.home / ".codex/state_5.sqlite"
            sql = """
                CREATE TABLE threads(id, thread_source, attached_thread_parent_id,
                                     rollout_path, cwd, created_at, updated_at);
                CREATE TABLE thread_spawn_edges(parent_thread_id, child_thread_id);
            """
        else:
            path = self.home / ".gemini" / side / "conversation_summaries.db"
            sql = """
                CREATE TABLE conversation_summaries(conversation_id, nesting_depth, source,
                                     workspace_uris, last_modified_time, parent_conversation_id);
            """
        path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(path)
        self.addCleanup(db.close)
        db.executescript(sql)
        return db, path

    def codex(self, db, number, *rows, cwd=None, source="user", attached=None, spawned=None,
              fork=None, at=START, updated=END, path=None, log=True):
        cwd = self.root if cwd is None else cwd
        if path is None:
            path = self.home / f".codex/sessions/2026/01/01/rollout-2026-01-01T00-00-00-{uid(number)}.jsonl"
        db.execute("INSERT INTO threads VALUES (?,?,?,?,?,?,?)",
                   (uid(number), source, uid(attached) if attached is not None else None, str(path),
                    str(cwd), at.timestamp(), updated.timestamp()))
        if spawned is not None:
            db.execute("INSERT INTO thread_spawn_edges VALUES (?,?)", (uid(spawned), uid(number)))
        db.commit()
        if log:
            meta = dict(id=uid(number), cwd=str(cwd))
            if fork is not None:
                meta["forked_from_id"] = uid(fork)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(event("session_meta", at, **meta) + b"".join(rows))
        return path

    def agy(self, db, side, number, *rows, cwd=None, parent=None, depth=0, uris=None, log=True):
        cwd = self.root if cwd is None else cwd
        if uris is None:
            uris = [cwd.as_uri()]
        db.execute("INSERT INTO conversation_summaries VALUES (?,?,?,?,?,?)",
                   (uid(number), depth, "", json.dumps(uris), END.isoformat(),
                    uid(parent) if parent is not None else None))
        db.commit()
        path = self.home / ".gemini" / side / "brain" / uid(number) / ".system_generated/logs/transcript_full.jsonl"
        if log:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"".join(rows))
        return path

    def collect(self, *hosts):
        return project_usage.collect(self.root, list(hosts), START, END)

    def test_two_hosts_windows_ancestry_and_context(self):
        cdb, _ = self.index("codex")
        adb, _ = self.index("antigravity")
        cli, _ = self.index("antigravity-cli")
        self.codex(cdb, 1, usage(1, "before", START - timedelta(microseconds=1)),
                   usage(1, MARKER, extension={"command": MARKER}),
                   usage(1, MARKER), usage(1, "resume", START + timedelta(hours=1)),
                   usage(1, "exclusive-end", END),
                   event("response_item", type="function_call_output", output={MARKER: TOKENS}),
                   event("event_msg", type="item_completed", item={"command": MARKER, "usage": TOKENS}),
                   event("event_msg", type="raw_response_completed", guardian={},
                         response_id="guardian", token_usage=TOKENS))
        self.codex(cdb, 2, usage(2, "worker"), cwd=self.sub, source="subagent", spawned=1, fork=1)
        self.codex(cdb, 3, usage(3, "attached"), cwd=self.sub, attached=2)
        self.codex(cdb, 4, usage(4, "future", END), at=END)
        self.agy(adb, "antigravity", 1, step(0, "USER_INPUT", content=MARKER),
                 step(1, **AGY_TOKENS, content=MARKER, tool_calls=[{"usage": AGY_TOKENS}]),
                 step(2, "CHECKPOINT", **AGY_TOKENS),
                 step(3, at=END, **AGY_TOKENS),
                 step(4, at=START - timedelta(microseconds=1), **AGY_TOKENS))
        self.agy(adb, "antigravity", 2, step(0, **AGY_TOKENS), parent=1, depth=1, cwd=self.sub)
        self.agy(adb, "antigravity", 3, step(0, **AGY_TOKENS))
        self.agy(cli, "antigravity-cli", 3, step(0, **AGY_TOKENS))

        report = self.collect("codex", "antigravity")
        self.assertEqual(report["status"], "observed")
        self.assertEqual(report["gaps"], {})
        self.assertEqual(report["codex"]["root"]["records"], 2)
        self.assertEqual(report["codex"]["root"]["uncached"], 228_000)
        for role in ("attached", "worker", "guardian"):
            self.assertEqual(report["codex"][role]["records"], 1)
        for role in ("root", "worker", "cli", "checkpoint"):
            self.assertEqual(report["agy"][role], dict(records=1, input=9, cache_read=13, output=2))
        self.assertEqual(report["context"]["all"]["requests"], 4)
        self.assertEqual(report["context"]["worker_fork"]["large"], 1)
        self.assertEqual(report["context"]["worker_fork"]["large_uncached"], 114_000)
        self.assertEqual(report["context"]["long_gap"]["requests"], 1)
        self.assertEqual(report["coverage"]["agy_mirrors"], 1)
        self.assertEqual(report["coverage"]["codex_duplicates"], 1)
        for view in (json.dumps(report), project_usage.markdown(report)):
            for private in (str(self.home), str(self.root), self.root.as_uri(), MARKER, uid(1)):
                self.assertNotIn(private, view)
        self.assertEqual(project_usage.check_sources(["codex", "antigravity"]),
                         dict(codex="ok", antigravity="ok", **{"antigravity-cli": "ok"}))

    def test_mirror_prefix_duplicates_and_cli_worker(self):
        desktop, _ = self.index("antigravity")
        cli, _ = self.index("antigravity-cli")
        first = step(0, **AGY_TOKENS)
        self.agy(cli, "antigravity-cli", 1, first, first)
        self.agy(desktop, "antigravity", 1, first, step(1, **AGY_TOKENS))
        self.agy(cli, "antigravity-cli", 2, first, parent=1, depth=1)
        self.agy(desktop, "antigravity", 3, step(0, at=END, **AGY_TOKENS))
        self.agy(desktop, "antigravity", 4, line(created_at=(START - timedelta(days=1)).isoformat()))
        result = self.collect("antigravity")
        self.assertEqual(result["agy"]["cli"]["records"], 2)
        self.assertEqual(result["agy"]["worker"]["records"], 1)
        self.assertEqual(result["coverage"]["agy_duplicates"], 2)
        self.assertEqual(result["coverage"]["antigravity_logs"], 1)
        self.assertEqual(result["status"], "observed")

    def test_out_of_order_and_mirror_with_no_current_steps(self):
        desktop, _ = self.index("antigravity")
        cli, _ = self.index("antigravity-cli")
        self.agy(cli, "antigravity-cli", 1, step(0, at=START-timedelta(days=1), **AGY_TOKENS))
        self.agy(desktop, "antigravity", 1, step(2, at=END, **AGY_TOKENS),
                 step(1, **AGY_TOKENS), b"undated")
        result = self.collect("antigravity")
        self.assertEqual(result["agy"]["cli"]["records"], 1)
        self.assertEqual(result["coverage"]["agy_mirrors"], 1)
        self.assertEqual(result["gaps"]["agy_header"], 1)

    def test_role_conflict_excludes_whole_session_once(self):
        desktop, _ = self.index("antigravity")
        cli, _ = self.index("antigravity-cli")
        self.agy(cli, "antigravity-cli", 1, step(0, at=END, **AGY_TOKENS))
        self.agy(cli, "antigravity-cli", 2, step(1, **AGY_TOKENS), parent=1, depth=1)
        self.agy(desktop, "antigravity", 2, step(1, **AGY_TOKENS),
                 step(2, "CHECKPOINT", **AGY_TOKENS))
        result = self.collect("antigravity")
        self.assertFalse(result["agy"])
        self.assertEqual(result["gaps"], {"agy_role_conflict": 1})

    def test_mirror_conflict_excluded(self):
        desktop, _ = self.index("antigravity")
        cli, _ = self.index("antigravity-cli")
        self.agy(cli, "antigravity-cli", 1, step(0, **AGY_TOKENS))
        self.agy(desktop, "antigravity", 1, step(0, **dict(AGY_TOKENS, output_tokens=99)))
        result = self.collect("antigravity")
        self.assertEqual(result["agy"], {})
        self.assertEqual(result["gaps"]["agy_conflicts"], 1)

    def test_empty_parent_is_root_only(self):
        expected = []
        for side in ("antigravity", "antigravity-cli"):
            db, _ = self.index(side)
            expected.append(self.agy(db, side, 1, step(0, **AGY_TOKENS)))
            worker = 2 if side == "antigravity" else 6
            expected.append(self.agy(db, side, worker, step(1, **AGY_TOKENS), parent=1, depth=1))
            self.agy(db, side, 3, depth=1)
            self.agy(db, side, 4, depth=2, parent=3)
            self.agy(db, side, 5)
            db.execute("UPDATE conversation_summaries SET parent_conversation_id='' "
                       "WHERE parent_conversation_id IS NULL")
            db.execute("UPDATE conversation_summaries SET parent_conversation_id=' ' "
                       "WHERE conversation_id=?", (uid(5),))
            db.commit()
        with patch.object(project_usage, "_file", wraps=project_usage._file) as opened:
            report = self.collect("antigravity")
        logs = [args[0] for (args, _) in opened.call_args_list if args[0].suffix == ".jsonl"]
        self.assertCountEqual(logs, expected)
        self.assertEqual(report["agy"]["worker"]["records"], 2)
        self.assertEqual(report["agy"]["cli"]["records"], 1)

    def test_outside_or_unverified_sessions_never_reach_scan(self):
        cdb, _ = self.index("codex")
        adb, _ = self.index("antigravity")
        self.index("antigravity-cli")
        sibling = self.root.with_name(self.root.name + "-sibling")
        sibling.mkdir()
        link = self.root / "link"
        link.symlink_to(self.external, target_is_directory=True)
        allowed = [
            self.codex(cdb, 1, usage(1, "root")),
            self.agy(adb, "antigravity", 1, step(0, **AGY_TOKENS)),
        ]
        self.codex(cdb, 2, cwd=self.external)
        self.codex(cdb, 3, cwd=sibling)
        self.codex(cdb, 4, cwd=link)
        self.codex(cdb, 5, cwd=self.root / ".." / self.external.name)
        self.codex(cdb, 6, source="subagent", spawned=2)
        self.codex(cdb, 7, attached=6)
        self.codex(cdb, 8, attached=9)
        self.codex(cdb, 9, attached=8)
        self.codex(cdb, 10, source="subagent")
        self.agy(adb, "antigravity", 2, cwd=self.external)
        self.agy(adb, "antigravity", 3, cwd=sibling)
        self.agy(adb, "antigravity", 4, cwd=link)
        self.agy(adb, "antigravity", 5, uris=[self.root.as_uri() + "/%2E%2E"])
        self.agy(adb, "antigravity", 6, uris=[self.root.as_uri(), self.external.as_uri()])
        self.agy(adb, "antigravity", 7, parent=2, depth=1)
        self.agy(adb, "antigravity", 8, parent=7, depth=2)
        self.agy(adb, "antigravity", 9, parent=9, depth=1)
        self.agy(adb, "antigravity", 10, depth=1)
        adb.execute("INSERT INTO conversation_summaries VALUES (?,?,?,?,?,?)",
                    (uid(11), 0, "", "{broken", END.isoformat(), None))
        adb.commit()

        with patch.object(project_usage, "_file", wraps=project_usage._file) as opened:
            report = self.collect("codex", "antigravity")
        logs = [args[0] for (args, _) in opened.call_args_list if args[0].suffix == ".jsonl"]
        self.assertCountEqual(logs, allowed)
        self.assertEqual(report["status"], "partial")
        self.assertEqual(report["codex"]["root"]["records"], 1)
        self.assertEqual(report["agy"]["root"]["records"], 1)

    def test_symlinks_hardlinks_metadata_mismatch_and_archive(self):
        db, _ = self.index("codex")
        external = self.external / "raw.jsonl"
        external.write_bytes(event("session_meta", id=uid(1)) + usage(1, "symlink"))
        linked = self.codex(db, 1, log=False)
        linked.parent.mkdir(parents=True)
        linked.symlink_to(external)
        hard = self.codex(db, 2, log=False)
        os.link(external, hard)
        # Even a correctly named outside path must never be used.
        outside = self.external / self.codex(db, 3, log=False).name
        db.execute("UPDATE threads SET rollout_path=? WHERE id=?", (str(outside), uid(3)))
        db.commit()
        outside.write_bytes(event("session_meta", id=uid(3)) + usage(3, "outside"))
        self.codex(db, 4, cwd=self.external)
        self.codex(db, 5, usage(5, "outside-fork"), fork=4)
        wrong = self.codex(db, 6)
        wrong.write_bytes(event("session_meta", id=uid(7)) + usage(6, "wrong-id"))
        moved = self.codex(db, 7, usage(7, "archive"))
        archive = self.home / ".codex/archived_sessions"
        archive.mkdir()
        moved.rename(archive / moved.name)
        report = self.collect("codex")
        self.assertEqual(report["status"], "partial")
        self.assertEqual(report["codex"]["root"]["records"], 1)
        self.assertEqual(report["gaps"]["codex_log"], 5)

    def test_only_direct_typed_usage_metadata_is_decoded(self):
        cdb, _ = self.index("codex")
        adb, _ = self.index("antigravity")
        self.index("antigravity-cli")
        body = "BODY-FIXTURE-DATA"
        self.codex(cdb, 1, usage(1, "valid"),
                   event("response_item", type="function_call_output", output=body),
                   event("token_usage_record", thread_id=uid(1), response_id="nested",
                         output={"usage": TOKENS}),
                   usage(2, "wrong-thread"),
                   event("token_usage_record", thread_id=uid(1), response_id="again",
                         usage=dict(TOKENS, cached_input_tokens=999_999)),
                   usage(1, "opaque", undefined=body),
                   usage(1, "duplicate-field").replace(b'"usage":', b'"usage":null,"usage":'))
        forged = step(1, content=body, tool_calls=[AGY_TOKENS])
        invalid_body = step(2, **AGY_TOKENS, content=body).replace(body.encode(), b'\xff')
        bad_type = step(3, input_tokens=True, cache_read_tokens=13, output_tokens=2)
        truncated = step(4, **AGY_TOKENS, content="x" * 20_000)[:-3] + b"\n"
        self.agy(adb, "antigravity", 1, forged, invalid_body, bad_type, truncated)
        loads = json.loads

        def no_body(raw, *args, **kwargs):
            if isinstance(raw, bytes):
                self.assertNotIn(body.encode(), raw)
                self.assertNotIn(b'\xff', raw)
            return loads(raw, *args, **kwargs)

        with patch.object(project_usage.json, "loads", side_effect=no_body):
            report = self.collect("codex", "antigravity")
        self.assertEqual(report["codex"]["root"]["records"], 2)
        self.assertEqual(report["agy"]["root"]["records"], 1)
        self.assertEqual(report["gaps"]["codex_usage"], 4)
        self.assertEqual(report["gaps"]["agy_usage"], 3)

    def test_missing_index_and_empty_window(self):
        self.assertEqual(self.collect("codex")["status"], "partial")
        db, _ = self.index("codex")
        self.codex(db, 1, usage(1, "old", START - timedelta(seconds=1)),
                   at=START - timedelta(days=1), updated=START)
        report = self.collect("codex")
        self.assertEqual(report["status"], "empty")
        self.assertEqual(report["gaps"], {})
        with self.assertRaises(ValueError):
            project_usage.collect(self.root, ["codex"], START, END.replace(tzinfo=None))
        with self.assertRaises(ValueError):
            project_usage.collect(self.root, ["codex"], END, START)

    def test_live_wal_is_partial_and_read_only(self):
        db, path = self.index("codex")
        self.codex(db, 1, usage(1, "base"))
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA wal_autocheckpoint=0")
        self.codex(db, 2, usage(2, "wal-only"))
        siblings = list(path.parent.glob("state_5.sqlite*"))
        snapshot = {p.name: p.read_bytes() for p in siblings}
        self.assertEqual(project_usage.check_sources(["codex"]), {"codex": "partial"})
        report = self.collect("codex")
        self.assertEqual(report["status"], "partial")
        self.assertEqual(report["codex"]["root"]["records"], 1)
        self.assertEqual(report["gaps"], {"codex_uncheckpointed_index": 1})
        self.assertEqual({p.name: p.read_bytes() for p in path.parent.glob("state_5.sqlite*")}, snapshot)

    def test_index_links_and_non_tables_are_unavailable(self):
        db, path = self.index("codex")
        db.close()
        external = self.external / "database"
        path.rename(external)
        path.symlink_to(external)
        self.assertEqual(project_usage.check_sources(["codex"]), {"codex": "unavailable"})
        path.unlink()
        os.link(external, path)
        self.assertEqual(project_usage.check_sources(["codex"]), {"codex": "unavailable"})
        path.unlink()
        external.rename(path)
        wal = path.with_name(path.name + "-wal")
        wal.symlink_to(self.external / "unused")
        self.assertEqual(project_usage.check_sources(["codex"]), {"codex": "unavailable"})
        wal.unlink()
        with closing(sqlite3.connect(path)) as db:
            db.executescript("ALTER TABLE threads RENAME TO base; CREATE VIEW threads AS SELECT * FROM base;")
        self.assertEqual(project_usage.check_sources(["codex"]), {"codex": "unavailable"})

    def test_merged_receipts_survive_missing_result_and_usage(self):
        desktop, _ = self.index("antigravity")
        cli, _ = self.index("antigravity-cli")
        call = dict(name="run_command", args=dict(CommandLine="workflow-api openai"))
        first = step(1, **AGY_TOKENS, tool_calls=[call])
        out = json.dumps(dict(object="response",id="resp_synthetic",status="completed",
                              model="gpt-example",usage=dict(input_tokens=7,output_tokens=1)))
        result = step(2, "GENERIC",exit_code=0,content="Command output:\n"+out)
        self.agy(cli,"antigravity-cli",1,first)
        self.agy(desktop,"antigravity",1,first,result)
        def read():
            return project_usage.collect(self.root,["antigravity"],START,END,receipts=True)
        report=read()
        self.assertEqual(report["status"],"observed",report)
        self.assertEqual(report["workflow_api"]["totals"]["tokens"],8)
        self.assertEqual(report["workflow_api"]["routes"][0]["executor"],"agy/cli")
        missing=step(1, tool_calls=[call])
        self.agy(cli,"antigravity-cli",2,missing,result,parent=1,depth=1)
        report=read()
        self.assertEqual(report["gaps"]["agy_usage"],1)
        self.assertEqual(report["workflow_api"]["totals"]["tokens"],8)
        self.assertIn("agy/worker",[r["executor"] for r in report["workflow_api"]["routes"]])
        self.assertEqual(report["workflow_api"]["routes"][-1]["executor"],"unattributed")

    def test_receipts_use_only_authorized_execution_records(self):
        cdb, _ = self.index("codex")
        desktop, _ = self.index("antigravity")
        cli, _ = self.index("antigravity-cli")
        out = json.dumps(dict(object="response", model="gpt-example", id="resp_example", status="completed",
                              usage=dict(input_tokens=4, output_tokens=3), text=MARKER))
        def command(number, when=START):
            return event("event_msg", when, thread_id=uid(number), type="item_completed",
                         item=dict(type="CommandExecution",id="cmd",command=["sh","-c","workflow-api openai"],
                                   exit_code=0, aggregated_output=out))
        self.codex(cdb, 1, command(1,END), usage(1,"r"))
        self.codex(cdb, 2, command(2), source="subagent",spawned=1)
        self.codex(cdb, 3, command(3), source="guardian_review")
        self.codex(cdb, 4, command(4), cwd=self.external)
        result = json.dumps(dict(object="chat.completion", model="deepseek-example", id="call_example",
                                 status="completed", usage=dict(prompt_tokens=9,completion_tokens=2),text=MARKER))
        ag = [step(1,**AGY_TOKENS,tool_calls=[dict(name="run_command", args=dict(CommandLine="workflow-api deepseek"))]),
              step(2,"GENERIC",exit_code=0,content="Command output:\n"+result)]
        self.agy(cli,"antigravity-cli",5,*ag)
        self.agy(desktop,"antigravity",5,*ag)
        self.agy(desktop,"antigravity",6,step(1,**AGY_TOKENS,content=out))
        with patch("tools.receipt_events.tap",side_effect=AssertionError("no receipt permission")):
            baseline=self.collect("codex","antigravity")
            self.assertNotIn("workflow_api",baseline)
        report=project_usage.collect(self.root,["codex","antigravity"],START,END,receipts=True)
        for field in ("codex","agy","context"):
            self.assertEqual(report[field],baseline[field])
        api=report["workflow_api"]
        self.assertEqual(api["totals"]["tokens"],18,report)
        self.assertEqual(api["totals"]["commands"],2)
        self.assertEqual(api["totals"]["command_copies"],1)
        self.assertEqual({r["executor"] for r in api["routes"]},{"codex/worker","agy/cli"})
        for private in (uid(2), "resp_example","call_example",MARKER,"workflow-api deepseek"):
            self.assertNotIn(private,json.dumps(report)+project_usage.markdown(report))


if __name__ == "__main__":
    unittest.main()
