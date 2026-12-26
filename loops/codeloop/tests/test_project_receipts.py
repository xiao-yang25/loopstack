"""Windowed, anonymized usage tests with no external clients or actual credentials."""
from collections import Counter
import json
import unittest

from tools import project_receipts as api


def reply(rid="resp_case", **changes):
    obj = dict(id=rid, object="response", model="gpt-example", status="completed",
               usage=dict(input_tokens=20, output_tokens=7, total_tokens=27,
                          input_tokens_details={"cached_tokens": 8},
                          output_tokens_details={"reasoning_tokens": 4}),
               text="PRIVATE", request_id="PRIVATE")
    obj.update(changes)
    return json.dumps(obj)


def run(*events):
    sink = api.Sink("codex")
    for key, code, output, batch in events:
        sink.append(("sample", "root", key, None, "openai", code, output, batch))
    gaps = Counter()
    report = api.summarize(sink.rows, {}, gaps)
    assert "PRIVATE" not in repr(sink.rows) + json.dumps(report)
    return report["totals"], gaps


class ReceiptsTest(unittest.TestCase):
    def test_mixed_batch(self):
        lines = [reply(line=1), json.dumps(dict(line=2, error="http_429")),
                 reply("resp_more", line=3, status="failed")]
        totals, gaps = run(("cmd", 1, "\n".join(lines), True))
        self.assertEqual(totals["commands"], 1)
        self.assertEqual(totals["success"], 1)
        self.assertEqual(totals["http_errors"], 1)
        self.assertEqual(totals["failed"], 2)
        self.assertEqual(totals["tokens"], 54)
        self.assertEqual(totals["cached"], 16)
        self.assertEqual(totals["reasoning"], 8)
        self.assertFalse(gaps)

    def test_known_failure_and_inconclusive(self):
        cases = ["credentials_unavailable", "transport_error", "invalid_usage", "http_503"]
        totals, gaps = run(*[(i, 1, "workflow-api: "+msg, False) for i,msg in enumerate(cases)],
                           ("unknown", 1, "PRIVATE", False), ("missing", None, "", False))
        self.assertEqual(totals["failed"], 4)
        self.assertEqual(totals["unconfirmed"], 2)
        self.assertEqual(gaps["api_unconfirmed"], 2)
        self.assertEqual(totals["tokens"], 0)

    def test_nonzero_exit_with_failed_receipt(self):
        failure = reply(status="failed")
        totals, gaps = run(("first",1,failure,False), ("repeat",1,failure,False))
        self.assertEqual((totals["failed"], totals["tokens"], totals["receipt_copies"]), (1,27,1))
        self.assertFalse(gaps)
        totals, gaps = run(("bad",1,reply(),False))
        self.assertEqual(totals["tokens"],0)
        self.assertEqual(gaps["api_unconfirmed"],1)

    def test_invalid_counts_or_provider_not_used(self):
        invalid = [reply(usage={"input_tokens":1,"output_tokens":2,"total_tokens":8}),
                   reply(usage={"input_tokens":1,"output_tokens":2,"output_tokens_details":{"reasoning_tokens":5}}),
                   reply(model="deepseek-example"), reply(status="running"), reply(id="wrong"),
                   reply(usage="bad"), reply()[:-1], reply()+"\n"+reply()]
        totals, _ = run(*[(i,0,s,False) for i,s in enumerate(invalid)])
        self.assertEqual(totals["unconfirmed"],len(invalid))
        self.assertEqual(totals["tokens"],0)

    def test_two_layers_of_deduplication(self):
        event = ("cmd",0,reply(),False)
        totals, gaps = run(event, event, ("copy",0,reply(),False))
        self.assertEqual((totals["commands"],totals["tokens"]),(2,27))
        self.assertEqual((totals["command_copies"],totals["receipt_copies"]),(1,1))
        self.assertFalse(gaps)
        totals, gaps = run(event, ("other",0,reply(model="gpt-different"),False))
        self.assertEqual(totals["tokens"],0)
        self.assertEqual(gaps["api_receipt_conflicts"],1)
        totals, gaps = run(event, ("cmd",0,reply("resp_other"),False))
        self.assertEqual(gaps["api_command_conflicts"],1)
        self.assertEqual(totals["tokens"],0)

    def test_different_executors_cannot_claim_same_receipt(self):
        a,b = api.Sink("codex"),api.Sink("antigravity")
        for sink in (a,b):
            sink.append(("sample","worker","x",None,"openai",0,reply(),False))
        for rows in (a.rows+b.rows,b.rows+a.rows):
            gaps = Counter()
            result = api.summarize(rows, {"sample":["worker"]}, gaps)
            self.assertEqual(result["totals"]["tokens"],27)
            self.assertEqual(gaps["api_ambiguous_executor"],1)
            self.assertEqual([r["executor"] for r in result["routes"] if r.get("tokens")],["unattributed"])
