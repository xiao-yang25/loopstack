"""Offline tests with synthetic credentials and provider responses."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from tools import project_receipts, workflow_api as api, workflow_audit as audit


KEY = "synthetic-test-key"
OTHER_KEY = "synthetic-other-key"
OPENAI_ENV = "OPENAI_API_KEY"
DEEPSEEK_ENV = "DEEPSEEK_API_KEY"


def openai_reply():
    return {
        "id": "resp_synthetic", "object": "response", "model": "gpt-6.2-sol", "status": "completed",
        "reasoning": {"effort": "medium"},
        "output": [{"type": "reasoning", "summary": [{"text": "private reasoning"}]},
                   {"type": "message", "status": "completed",
                    "content": [{"type": "output_text", "text": "visible answer"}]}],
        "usage": {"input_tokens": 8, "output_tokens": 5, "total_tokens": 13,
                  "input_tokens_details": {"cached_tokens": 2}, "output_tokens_details": {"reasoning_tokens": 3}},
    }


def deepseek_reply():
    return {
        "id": "synthetic-completion", "object": "chat.completion", "model": "deepseek-flash",
        "choices": [{"finish_reason": "stop",
                     "message": {"content": "visible answer", "reasoning_content": "private reasoning"}}],
        "usage": {"prompt_tokens": 8, "completion_tokens": 5, "prompt_cache_hit_tokens": 2,
                  "completion_tokens_details": {"reasoning_tokens": 3}},
    }


class CredentialsTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)))
        self.file = self.home / ".loopstack/local/api.env"
        self.file.parent.mkdir(mode=0o700, parents=True)
        self.write(f"# Synthetic fixture\n\n{OPENAI_ENV}={KEY}\n{DEEPSEEK_ENV}={OTHER_KEY}\n")
        self.enterContext(patch.object(api.Path, "home", return_value=self.home))
        self.enterContext(patch.dict(os.environ, {}, clear=True))

    def write(self, text):
        self.file.write_text(text, encoding="utf-8")
        self.file.chmod(0o600)

    def test_environment_has_priority(self):
        self.assertEqual(api.load_key(OPENAI_ENV), KEY)
        self.assertEqual(api.load_key(DEEPSEEK_ENV), OTHER_KEY)
        with patch.object(api.Path, "home", side_effect=AssertionError):
            with patch.dict(os.environ, {OPENAI_ENV: "env-key"}):
                self.assertEqual(api.load_key(OPENAI_ENV), "env-key")
            with patch.dict(os.environ, {OPENAI_ENV: ""}):
                with self.assertRaisesRegex(api.APIError, "^invalid_credentials$"):
                    api.load_key(OPENAI_ENV)

    def test_empty_provider_entry_and_shell_syntax(self):
        self.write(f"{OPENAI_ENV}=\n{DEEPSEEK_ENV}={OTHER_KEY}\n")
        with self.assertRaisesRegex(api.APIError, "^invalid_credentials$"):
            api.load_key(OPENAI_ENV)
        self.assertEqual(api.load_key(DEEPSEEK_ENV), OTHER_KEY)
        self.write(f"{OPENAI_ENV}=" + "$" + "(synthetic-command)\n")
        with self.assertRaisesRegex(api.APIError, "^invalid_credentials$"):
            api.load_key(OPENAI_ENV)
        self.write(f"export {OPENAI_ENV}={KEY}\n")
        with self.assertRaisesRegex(api.APIError, "^credentials_unavailable$"):
            api.load_key(OPENAI_ENV)

    def test_ignores_legacy_location(self):
        legacy = self.home / "code/agent_docs/environments_credentials.md"
        legacy.parent.mkdir(parents=True)
        self.file.rename(legacy)
        with self.assertRaisesRegex(api.APIError, "^credentials_unavailable$"):
            api.load_key(OPENAI_ENV)

    def test_rejects_wrong_permissions_and_owner(self):
        for path, mode in ((self.file, 0o640), (self.file, 0o400), (self.file.parent, 0o755)):
            with self.subTest(path=path.name, mode=mode):
                original = path.stat().st_mode & 0o777
                path.chmod(mode)
                try:
                    with self.assertRaisesRegex(api.APIError, "^invalid_credentials_file$"):
                        api.load_key(OPENAI_ENV)
                finally:
                    path.chmod(original)
        with patch.object(api.os, "geteuid", return_value=os.geteuid() + 1):
            with self.assertRaisesRegex(api.APIError, "^invalid_credentials_file$"):
                api.load_key(OPENAI_ENV)

    def test_rejects_symlinks_and_hard_links(self):
        reference = self.home / "outside.env"
        os.link(self.file, reference)
        with self.assertRaisesRegex(api.APIError, "^invalid_credentials_file$"):
            api.load_key(OPENAI_ENV)
        self.file.unlink()
        self.file.symlink_to(reference)
        with self.assertRaisesRegex(api.APIError, "^credentials_unavailable$"):
            api.load_key(OPENAI_ENV)
        self.file.unlink()
        self.write(f"{OPENAI_ENV}={KEY}\n")
        outside = self.home / "outside"
        self.file.parent.rename(outside)
        self.file.parent.symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(api.APIError, "^credentials_unavailable$"):
            api.load_key(OPENAI_ENV)

    def test_rejects_duplicate_names_and_invalid_encoding(self):
        self.write(f"{OPENAI_ENV}={KEY}\n{DEEPSEEK_ENV}=\n{DEEPSEEK_ENV}={OTHER_KEY}\n")
        with self.assertRaisesRegex(api.APIError, "^credentials_unavailable$"):
            api.load_key(OPENAI_ENV)
        self.file.write_bytes(bytes([255]))
        with self.assertRaisesRegex(api.APIError, "^credentials_unavailable$"):
            api.load_key(OPENAI_ENV)


class WorkflowAPITest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {OPENAI_ENV: KEY, DEEPSEEK_ENV: OTHER_KEY}, clear=True))
        self.connect = self.enterContext(patch.object(api.http.client, "HTTPSConnection"))

    def response(self, data, status=200):
        response = MagicMock(status=status)
        response.read.return_value = json.dumps(data).encode("utf-8")
        self.connect.return_value.getresponse.return_value = response
        return response

    def invoke(self, args, prompt):
        with (patch.object(sys, "stdin", io.StringIO(prompt)), redirect_stdout(io.StringIO()) as out,
              redirect_stderr(io.StringIO()) as err):
            exit_code = api.main(args)
        return exit_code, [json.loads(line) for line in out.getvalue().splitlines()], err.getvalue()

    def test_openai_request_and_audit_compatible_receipt(self):
        self.response(openai_reply())
        code, (result,), err = self.invoke(["openai", "--max-tokens", "10", "--timeout", "5"], "prompt\n")
        self.assertEqual((code, err), (0, ""))
        self.connect.assert_called_once_with("api.openai.com", timeout=5)
        method, path, raw, headers = self.connect.return_value.request.call_args.args
        self.assertEqual((method, path, headers["Authorization"]), ("POST", "/v1/responses", f"Bearer {KEY}"))
        self.assertEqual(json.loads(raw), {"model": "gpt-6.2-sol", "input": "prompt\n",
                                          "store": False, "reasoning": {"effort": "medium"}, "max_output_tokens": 10})
        self.assertEqual(audit.parse_receipt(result), ("OpenAI API", "resp_synthetic", True, (8, 5, 2, 3), None))
        self.assertEqual(result["reported_effort"], "medium")
        self.assertEqual(result["reasoning_evidence"], {"reasoning_items": 1, "reasoning_tokens": 3})
        self.assertNotIn("private reasoning", json.dumps(result))
        self.assertNotIn(KEY, json.dumps(result))

    def test_deepseek_request_and_audit_compatible_receipt(self):
        self.response(deepseek_reply())
        code, (result,), err = self.invoke(["deepseek", "--max-tokens", "12"], "prompt")
        self.assertEqual((code, err), (0, ""))
        self.connect.assert_called_once_with("api.deepseek.com", timeout=120)
        method, path, raw, headers = self.connect.return_value.request.call_args.args
        self.assertEqual((method, path, headers["Authorization"]),
                         ("POST", "/chat/completions", f"Bearer {OTHER_KEY}"))
        self.assertEqual(json.loads(raw), {"model": "deepseek-flash", "messages": [{"role": "user", "content": "prompt"}],
                                          "thinking": {"type": "enabled"}, "reasoning_effort": "high",
                                          "stream": False, "max_tokens": 12})
        self.assertEqual(audit.parse_receipt(result), ("DeepSeek API", "synthetic-completion", True, (8, 5, 2, 3), None))
        self.assertIsNone(result["reported_effort"])
        self.assertEqual(result["reasoning_evidence"], {"reasoning_content_present": True, "reasoning_tokens": 3})
        self.assertNotIn("private reasoning", json.dumps(result))

    def test_project_receipts_accept_both_providers(self):
        for provider, reply in (("openai", openai_reply()), ("deepseek", deepseek_reply())):
            for batch in (False, True):
                with self.subTest(provider=provider, batch=batch):
                    self.response(reply)
                    args = [provider, "--jsonl"] if batch else [provider]
                    prompt = json.dumps({"id": 1, "prompt": "sample"}) if batch else "sample"
                    code, (result,), err = self.invoke(args, prompt)
                    self.assertEqual((code, err), (0, ""))
                    outcome, = project_receipts._results(provider, code, json.dumps(result), batch)
                    self.assertEqual((outcome.state, outcome.identity, outcome.counts),
                                     ("success", reply["id"], (8, 5, 2, 3)))

    def test_inconsistent_usage_rejected_before_audit(self):
        for provider, reply, invalid in (
            ("openai", openai_reply(), {"total_tokens": 14}),
            ("openai", openai_reply(), {"input_tokens_details": 0}),
            ("deepseek", deepseek_reply(), {"completion_tokens_details": 0}),
            ("deepseek", deepseek_reply(), {"prompt_cache_hit_tokens": 9}),
            ("openai", openai_reply(), {"output_tokens_details": {"reasoning_tokens": 6}}),
        ):
            reply["usage"].update(invalid)
            self.response(reply)
            self.assertEqual(self.invoke([provider], "payload"), (1, [], "workflow-api: invalid_usage\n"))

    def test_batch_flag_requires_exact_spelling(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
            api.main(["openai", "--json"])
        self.assertEqual(error.exception.code, 2)
        self.connect.assert_not_called()

    def test_https_proxy_tunnels_to_provider_before_post(self):
        for provider, reply in (("openai", openai_reply), ("deepseek", deepseek_reply)):
            with self.subTest(provider=provider), patch.dict(os.environ, {
                    "HTTPS_PROXY": "http://unused.invalid", "https_proxy": "http://proxy.test:8080/",
                    "NO_PROXY": "*", "no_proxy": "other.test,api.openai.com:80"}):
                self.connect.reset_mock()
                self.response(reply())
                self.assertEqual(self.invoke([provider, "--timeout", "5"], "prompt")[0], 0)
                self.connect.assert_called_once_with("proxy.test", 8080, timeout=5)
                connection = self.connect.return_value
                connection.set_tunnel.assert_called_once_with(api.PROVIDERS[provider][0], 443)
                self.assertEqual([c[0] for c in connection.method_calls][:2], ["set_tunnel", "request"])
                connection.request.assert_called_once()
                connection.close.assert_called_once()

    def test_no_proxy_and_unrelated_variables_use_direct_tls(self):
        for env in ({"HTTP_PROXY": "http://unused.test", "ALL_PROXY": "http://unused.test"},
                    {"HTTPS_PROXY": "http://unused.test", "https_proxy": ""},
                    *({"HTTPS_PROXY": "http://unused.test", "NO_PROXY": bypass}
                      for bypass in ("*", "other.test, .OPENAI.com", "api.openai.com:443"))):
            with self.subTest(env=env), patch.dict(os.environ, env):
                self.connect.reset_mock()
                self.response(openai_reply())
                self.assertEqual(self.invoke(["openai"], "prompt")[0], 0)
                self.connect.assert_called_once_with("api.openai.com", timeout=120)
                self.connect.return_value.set_tunnel.assert_not_called()

    def test_command_scoped_deepseek_bypass_overrides_inherited_proxies(self):
        inherited = {"HTTPS_PROXY": "http://upper.test", "https_proxy": "http://lower.test",
                     "NO_PROXY": "other.test", "no_proxy": "another.test"}
        with patch.dict(os.environ, inherited):
            with patch.dict(os.environ, {"no_proxy": "api.deepseek.com"}):
                self.response(deepseek_reply())
                self.assertEqual(self.invoke(["deepseek"], "prompt")[0], 0)
                self.connect.assert_called_once_with("api.deepseek.com", timeout=120)
                self.connect.return_value.set_tunnel.assert_not_called()
                self.assertEqual(api.proxy_for("api.openai.com"), ("lower.test", 80))
            self.assertEqual(api.proxy_for("api.deepseek.com"), ("lower.test", 80))

    def test_invalid_proxy_fails_closed_without_echo(self):
        for url in ("http://user:secret@proxy.test", "https://proxy.test", "socks5://proxy.test",
                    "http://", "http://proxy.test:0", "http://proxy.test:65536", "http://proxy.test:",
                    "http://[bad", "http://proxy.test/path", "http://proxy.test?secret",
                    "http://proxy.test#secret", "http://proxy.test\n"):
            with self.subTest(url=url), patch.dict(os.environ, {"HTTPS_PROXY": url}):
                self.assertEqual(self.invoke(["openai"], "prompt"), (1, [], "workflow-api: invalid_proxy\n"))
                self.connect.assert_not_called()

    def test_tunnel_failure_does_not_retry_directly(self):
        connection = self.connect.return_value
        connection.request.side_effect = OSError("proxy error with sensitive detail")
        with patch.dict(os.environ, {"HTTPS_PROXY": "http://proxy.test"}):
            self.assertEqual(self.invoke(["openai"], "prompt"), (1, [], "workflow-api: transport_error\n"))
        self.connect.assert_called_once_with("proxy.test", 80, timeout=120)
        connection.set_tunnel.assert_called_once_with("api.openai.com", 443)
        connection.request.assert_called_once()
        connection.close.assert_called_once()

    def test_socket_timeout_is_sanitized_without_retry(self):
        connection = self.connect.return_value
        connection.getresponse.side_effect = TimeoutError(KEY)
        self.assertEqual(self.invoke(["openai", "--timeout", "2"], "prompt"),
                         (1, [], "workflow-api: transport_error\n"))
        self.connect.assert_called_once_with("api.openai.com", timeout=2)
        connection.request.assert_called_once()
        connection.close.assert_called_once()

    def test_invalid_arguments_do_not_open_credentials_or_connect(self):
        with patch.object(api, "load_key") as load, redirect_stderr(io.StringIO()) as err:
            with self.assertRaises(SystemExit) as error:
                api.main(["openai", "--model", KEY])
        self.assertEqual(error.exception.code, 2)
        self.assertTrue(err.getvalue().endswith("workflow-api: invalid_arguments\n"))
        self.assertNotIn(KEY, err.getvalue())
        load.assert_not_called()
        self.connect.assert_not_called()

    def test_failures_are_fixed_categories_and_non_retrying(self):
        for status, cause in ((302, "redirect_rejected"), (401, "http_401"), (429, "http_429")):
            self.connect.reset_mock()
            response = self.response({"message": KEY}, status=status)
            self.assertEqual(self.invoke(["openai"], "prompt"), (1, [], f"workflow-api: {cause}\n"))
            self.connect.assert_called_once()
            response.read.assert_not_called()
        deepseek = deepseek_reply()
        deepseek["choices"][0]["finish_reason"] = "length"
        cases = (("openai", dict(openai_reply(), status="incomplete"), "incomplete_output"),
                 ("openai", dict(openai_reply(), usage={}), "invalid_usage"),
                 ("deepseek", deepseek, "incomplete_output"))
        for provider, reply, cause in cases:
            self.response(reply)
            self.assertEqual(self.invoke([provider], "prompt"), (1, [], f"workflow-api: {cause}\n"))
        self.connect.return_value.request.side_effect = OSError(KEY)
        self.assertEqual(self.invoke(["openai"], "prompt"), (1, [], "workflow-api: transport_error\n"))
        self.connect.return_value.request.side_effect = None
        reply = openai_reply()
        reply["output"][1]["content"][0]["text"] = KEY
        self.response(reply)
        self.assertEqual(self.invoke(["openai"], "prompt"), (1, [], "workflow-api: unsafe_response\n"))

    def test_invalid_remote_usage_is_not_a_bad_input_line(self):
        reply = openai_reply()
        node = reply["usage"]
        for _ in range(12):
            node = node.setdefault("nested", {})
        self.response(reply)
        self.assertEqual(self.invoke(["openai"], "p"), (1, [], "workflow-api: invalid_usage\n"))
        code, rows, err = self.invoke(["openai", "--jsonl"], '{"id":1,"prompt":"p"}')
        self.assertEqual((code, rows[0]["error"], err), (1, "invalid_usage", ""))
        self.assertEqual(self.connect.call_count, 2)

    def test_batch_preserves_association_and_failure_exit(self):
        self.response(openai_reply())
        data = '\n'.join([json.dumps({"id": "first", "prompt": "a"}), 'broken input',
                          json.dumps({"id": 3, "prompt": ""}), json.dumps({"id": "last", "prompt": "b"})])
        code, rows, err = self.invoke(["openai", "--jsonl", "--model", "gpt-6.2-sol", "--effort", "high"], data)
        self.assertEqual((code, err), (1, ""))
        self.assertEqual([row["line"] for row in rows], [1, 2, 3, 4])
        self.assertEqual([row.get("request_id") for row in rows], ["first", None, 3, "last"])
        self.assertEqual([row.get("error") for row in rows], [None, "invalid_batch_record", "invalid_prompt", None])
        self.assertEqual(rows[0]["id"], "resp_synthetic")
        requests = self.connect.return_value.request.call_args_list
        self.assertEqual([json.loads(call.args[2])["input"] for call in requests], ["a", "b"])
        self.assertEqual(rows[0]["requested_effort"], "high")
        self.assertEqual(rows[0]["reported_effort"], "medium")


if __name__ == "__main__":
    unittest.main()
