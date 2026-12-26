"""Offline scope/CLI tests with a synthetic home, never real indexes."""
from contextlib import redirect_stdout, redirect_stderr
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from tools import audit_config, workflow_audit as audit, project_usage


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.home)}))
        self.enterContext(patch.object(audit, "ROOT", ""))
        self.root = self.home / "project"
        self.root.mkdir()
        self.path = self.home / ".loopstack/local/audit.json"
        self.path.parent.mkdir(parents=True)
        self.row = dict(root=str(self.root), hosts=["codex"], access="metadata",
                        authorized_since="2025-01-04T00:00:00+08:00")
        self.config = {"projects": {"demo": self.row}}
        self.save()

    def save(self):
        self.path.write_text(json.dumps(self.config))

    def cli(self, *args, fail=False):
        out = io.StringIO()
        with patch.object(sys, "argv", ["audit", *args]), redirect_stdout(out), redirect_stderr(out):
            if fail:
                with self.assertRaises(SystemExit) as raised:
                    audit.main()
                self.assertNotEqual(raised.exception.code, 0)
            else:
                audit.main()
        self.assertNotIn(str(self.home), out.getvalue())
        return out.getvalue()

    def test_requires_explicit_scope(self):
        with patch.object(project_usage, "collect") as collect:
            self.cli("--project", "unknown", fail=True)
            self.cli("--project", "demo", "--days", "0", fail=True)
            self.cli("--project", "demo", "--days", "7", "--since", self.row["authorized_since"], fail=True)
            self.cli("--project", "demo", "--as-of", self.row["authorized_since"], fail=True)
            self.cli("--project", "demo", "--as-of", "2100-01-01T00:00:00Z", fail=True)
            self.cli("--project", "demo", "--api-replay", fail=True)
            self.path.unlink()
            self.cli("--project", "demo", fail=True)
            collect.assert_not_called()

    def test_config_rejects_ambiguous_scope(self):
        for key, bad in (("access", "full"), ("root", "/"), ("root", str(self.home)),
                         ("root", "relative"), ("hosts", []), ("hosts", ["all"]),
                         ("authorized_since", "2025-01-01"), ("other", True)):
            with self.subTest(key=key), patch.dict(self.row, {key:bad}):
                self.save()
                self.cli("--check", fail=True)
        self.path.write_text('{"projects": {}, "projects": {}}')
        self.cli("--check", fail=True)
        self.path.rename(self.home / "real")
        self.path.symlink_to(self.home / "real")
        self.cli("--check", fail=True)

    def test_preflight_never_collects(self):
        with patch.object(project_usage,"check_sources",return_value={"codex":"ok"}) as check, \
                patch.object(project_usage,"collect") as collect:
            self.cli("--check")
            check.assert_not_called()
            self.cli("--check","--project","demo")
            check.assert_called_once_with(["codex"])
            check.return_value = {"codex":"partial"}
            self.cli("--check","--project","demo",fail=True)
            collect.assert_not_called()

    def test_window_and_legacy_modes(self):
        with patch.object(project_usage, "collect", return_value={"status":"empty"}) as collect:
            report = self.cli("--project","demo","--days","7","--as-of","2025-01-05T00:00:00+08:00",
                              "--format","json")
            self.assertEqual(json.loads(report)["status"],"empty")
            root, hosts, start, end = collect.call_args.args
            self.assertEqual((root, hosts), (self.root, ["codex"]))
            self.assertEqual(start.isoformat(), self.row["authorized_since"])
            self.assertEqual((end-start).days, 1)
            self.root.rename(self.home/"outside")
            self.root.symlink_to(self.home/"outside")
            self.cli("--project","demo",fail=True)
            self.assertEqual(collect.call_count, 1)
        self.path.unlink()
        with patch.object(audit,"ROOT","0"*8+"-0000-0000-0000-"+"0"*12), \
                patch.object(audit,"weekly",return_value={}) as week:
            self.cli("--format","json")
            week.assert_called_once()

    def test_sample_modes_are_explicit(self):
        uid = "a"*8 + "-0000-0000-0000-" + "0"*12
        key = hashlib.sha256(uid.encode()).hexdigest()
        self.cli("--gemini-session",uid,fail=True)
        self.config.update(gemini_sessions={key:None},api_samples={key:None})
        self.save()
        with patch.object(audit,"gemini_session",return_value={}) as gemini:
            self.cli("--gemini-session",uid,"--format","json")
            self.assertEqual(gemini.call_args.args, (uid,{key:None}))
        self.cli("--api-replay",fail=True)
        with patch.object(audit,"ROOT",uid), patch.object(audit,"api_replay",return_value={}) as replay:
            self.cli("--api-replay")
            replay.assert_called_once_with({key:None})

    def test_probe_replay_only_counts_registered_item(self):
        ident = "synthetic"
        key = hashlib.sha256(ident.encode()).hexdigest()
        self.config.update(api_samples={key:None})
        self.save()
        _, _, probes = audit_config.load()
        receipt = dict(object="response", model="gpt-example", id="resp_synthetic",
                       usage={"input_tokens":3, "output_tokens":5})
        def command(name):
            item = dict(id=name, type="CommandExecution", command=["workflow-api openai"],
                        exit_code=0, aggregated_output=json.dumps(receipt))
            return json.dumps(dict(type="event_msg", payload=dict(thread_id="demo",
                              type="item_completed", item=item))).encode()
        lines = [json.dumps(dict(type="session_meta", payload={"id":"demo"})).encode(),
                 command("other"), command(ident)]
        with patch.object(audit, "ROOT", "demo"):
            result = audit._api_replay(iter(lines), probes)
            self.assertEqual(result["totals"]["tokens"], 8)
            self.assertEqual(result["totals"]["attempts"], 1)
            with self.assertRaises(ValueError):
                audit._api_replay(iter(lines[:2]), probes)
        self.assertNotIn(ident, json.dumps(result))

    def test_receipts_need_two_explicit_grants(self):
        with patch.object(project_usage, "collect", return_value={}) as collect:
            args = ("--project", "demo", "--format", "json")
            self.cli(*args, "--receipts", fail=True)
            self.row["access"] = "receipts"
            self.save()
            self.cli("--receipts", fail=True)
            self.cli(*args, "--check", "--receipts", fail=True)
            self.cli(*args, "--rece", fail=True)
            collect.assert_not_called()
            self.cli(*args)
            self.assertFalse(collect.call_args.kwargs["receipts"])
            self.cli(*args, "--receipts")
            self.assertTrue(collect.call_args.kwargs["receipts"])


class EvidenceConfigTests(unittest.TestCase):
    setUp = ConfigTests.setUp
    cli = ConfigTests.cli
    save = ConfigTests.save

    def test_opt_in_and_comparison(self):
        args = ["--project", "demo", "--since", "2025-01-05T00:00:00Z", "--as-of", "2025-01-07T00:00:00Z"]
        split = ["--compare-at", "2025-01-06T00:00:00Z"]
        for level in ("metadata", "receipts", "evidence"):
            self.row["access"] = level
            self.save()
            self.cli(*args, "--evidence", "--receipts", fail=True)
            self.cli(*args, *split, fail=True)
            self.cli("--project", "demo", "--check", "--evidence", fail=True)
            if level != "evidence":
                self.cli(*args, "--evidence", fail=True)
        self.assertNotIn("dispatch", self.cli(*args, "--format", "json"))
        self.assertNotIn("dispatch", self.cli(*args, "--receipts", "--format", "json"))
        self.cli(*args, "--evidence", "--compare-at", args[-1], fail=True)
        self.cli("--project", "demo", "--since", "2025-01-01T00:00:00Z", "--as-of", args[-1],
                 "--evidence", *split, fail=True)
        report = json.loads(self.cli(*args, "--evidence", *split, "--format", "json"))
        self.assertIn("dispatch", report)
        self.assertIn("comparison", report)
        self.assertIn("不可比", self.cli(*args, "--evidence", *split))
        for decisions in ({"bad": "confirmed_miss"}, {"a"*64: "wrong"}, []):
            self.row["reviews"] = decisions
            self.save()
            self.cli("--check", fail=True)
