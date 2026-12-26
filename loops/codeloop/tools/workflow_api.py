"""Small, non-persisting client for the workflow's two direct model APIs."""

import argparse
from contextlib import ExitStack, closing
import http.client
import json
import os
from pathlib import Path
import re
import stat
import sys
from urllib.parse import urlsplit
from urllib.request import getproxies_environment, proxy_bypass_environment


PROVIDERS = {
    "openai": ("api.openai.com", "/v1/responses", "OPENAI_API_KEY", "gpt-6.2-sol", "medium",
               ("low", "medium", "high", "xhigh")),
    "deepseek": ("api.deepseek.com", "/chat/completions", "DEEPSEEK_API_KEY", "deepseek-flash", "high",
                 ("low", "high", "max")),
}


class APIError(Exception):
    """An error category safe to print."""


class ArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(2, "workflow-api: invalid_arguments\n")


def read_local_keys():
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    file_flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        with ExitStack() as stack:
            parent = None
            for component in (Path.home(), ".loopstack", "local"):
                parent = os.open(component, directory_flags, dir_fd=parent)
                stack.callback(os.close, parent)
            info = os.fstat(parent)
            if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
                raise APIError("invalid_credentials_file")

            fd = os.open("api.env", file_flags, dir_fd=parent)
            stack.callback(os.close, fd)
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600):
                raise APIError("invalid_credentials_file")

            allowed = {provider[2] for provider in PROVIDERS.values()}
            entries = {}
            with open(fd, encoding="utf-8", closefd=False) as lines:
                for line in lines:
                    if not line.strip() or line.lstrip().startswith("#"):
                        continue
                    name, equals, value = line.rstrip("\r\n").partition("=")
                    if not equals or name not in allowed or name in entries:
                        raise APIError("credentials_unavailable")
                    entries[name] = value
            return entries
    except (OSError, UnicodeError, RuntimeError):
        raise APIError("credentials_unavailable") from None


def load_key(name):
    if name in os.environ:
        key = os.environ[name]
    else:
        key = read_local_keys().get(name)
        if key is None:
            raise APIError("credentials_unavailable")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", key):
        raise APIError("invalid_credentials")
    return key


def build_request(provider, model, effort, prompt, max_tokens):
    if provider == "openai":
        request = dict(model=model, input=prompt, reasoning={"effort": effort}, store=False)
        if max_tokens is not None:
            request["max_output_tokens"] = max_tokens
    else:
        request = dict(model=model, messages=[{"role": "user", "content": prompt}],
                       thinking={"type": "enabled"}, reasoning_effort=effort, stream=False)
        if max_tokens is not None:
            request["max_tokens"] = max_tokens
    return request


def proxy_for(host):
    """Use only process settings. Never fall back to direct on a proxy error."""
    proxies = getproxies_environment()
    raw = proxies.get("https")
    if not raw or proxy_bypass_environment(f"{host}:443", proxies):
        return None
    # Constrain the authority before parsing. No userinfo, paths or control characters.
    if not re.fullmatch(r"http://(?:[a-z0-9_.-]+|\[[a-f0-9:.]+\])(?::[0-9]+)?/?", raw, re.I | re.ASCII):
        raise APIError("invalid_proxy")
    try:
        proxy = urlsplit(raw)
        port = proxy.port
    except ValueError:
        raise APIError("invalid_proxy") from None
    if port == 0:
        raise APIError("invalid_proxy")
    return proxy.hostname, port or 80


def post(provider, request, key, timeout):
    host, path, *_ = PROVIDERS[provider]
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    try:
        proxy = proxy_for(host)
        endpoint = proxy or (host,)
        with closing(http.client.HTTPSConnection(*endpoint, timeout=timeout)) as connection:
            if proxy:
                connection.set_tunnel(host, 443)
            connection.request("POST", path, json.dumps(request).encode("utf-8"), headers)
            response = connection.getresponse()
            if not 200 <= response.status < 300:
                raise APIError("redirect_rejected" if 300 <= response.status < 400 else f"http_{response.status}")
            return json.loads(response.read())
    except (OSError, http.client.HTTPException, OverflowError):
        raise APIError("transport_error") from None
    except (ValueError, RecursionError):
        raise APIError("invalid_response") from None


def valid_model(provider, model):
    if not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,160}", model):
        return False
    return model.startswith(("gpt-", "o1", "o3", "o4") if provider == "openai" else "deepseek-")


def nonnegative_int(value):
    return type(value) is int and value >= 0


def valid_usage(usage, prefix_in, prefix_out):
    def valid_counts(counts, remaining=4):
        return isinstance(counts, dict) and all(
            re.fullmatch(r"[a-z][a-z0-9_]{0,63}", name)
            and (value is None or nonnegative_int(value) or (remaining and valid_counts(value, remaining - 1)))
            for name, value in counts.items()
        )

    return (valid_counts(usage) and nonnegative_int(usage.get(prefix_in + "_tokens"))
            and nonnegative_int(usage.get(prefix_out + "_tokens")))


def receipt(provider, result, model, effort):
    openai = provider == "openai"
    expected_object = "response" if openai else "chat.completion"
    if not isinstance(result, dict) or result.get("object") != expected_object:
        raise APIError("invalid_response")
    response_id, response_model = result.get("id"), result.get("model")
    if (not isinstance(response_id, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}", response_id)
            or (openai and not response_id.startswith("resp_")) or not valid_model(provider, response_model)):
        raise APIError("invalid_response")
    status = result.get("status") if openai else result.get("status", "completed")
    if status != "completed" or result.get("error") is not None or result.get("incomplete_details") is not None:
        raise APIError("incomplete_output")

    reported = None
    if openai:
        reasoning = result.get("reasoning")
        reported = reasoning.get("effort") if isinstance(reasoning, dict) else None
        output = result.get("output")
        if not isinstance(output, list) or any(not isinstance(item, dict) for item in output):
            raise APIError("invalid_response")
        parts = []
        evidence = {"reasoning_items": sum(item.get("type") == "reasoning" for item in output)}
        for item in output:
            if item.get("type") != "message":
                continue
            content = item.get("content")
            if item.get("status", "completed") != "completed" or not isinstance(content, list):
                raise APIError("incomplete_output")
            for part in content:
                if (not isinstance(part, dict) or part.get("type") != "output_text"
                        or not isinstance(part.get("text"), str)):
                    raise APIError("incomplete_output")
                parts.append(part["text"])
        text = "".join(parts)
    else:
        reported = result.get("reasoning_effort")
        choices = result.get("choices")
        if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
            raise APIError("invalid_response")
        choice = choices[0]
        message = choice.get("message")
        if choice.get("finish_reason") != "stop" or not isinstance(message, dict):
            raise APIError("incomplete_output")
        text = message.get("content")
        reasoning = message.get("reasoning_content")
        evidence = {"reasoning_content_present": isinstance(reasoning, str) and bool(reasoning)}

    if not isinstance(text, str) or not text.strip():
        raise APIError("incomplete_output")
    usage = result.get("usage")
    prompt, output = ("input", "output") if openai else ("prompt", "completion")
    if not valid_usage(usage, prompt, output):
        raise APIError("invalid_usage")
    input_usage = usage.get(prompt + "_tokens_details")
    output_usage = usage.get(output + "_tokens_details")
    if any(part is not None and not isinstance(part, dict) for part in (input_usage, output_usage)):
        raise APIError("invalid_usage")
    cached = input_usage.get("cached_tokens") if isinstance(input_usage, dict) else usage.get("prompt_cache_hit_tokens")
    reasoning_tokens = output_usage.get("reasoning_tokens") if isinstance(output_usage, dict) else None
    if any(value is not None and not nonnegative_int(value) for value in (cached, reasoning_tokens)):
        raise APIError("invalid_usage")
    input_count, output_count = usage[prompt + "_tokens"], usage[output + "_tokens"]
    if (usage.get("total_tokens", input_count + output_count) != input_count + output_count
            or (cached or 0) > input_count or (reasoning_tokens or 0) > output_count):
        raise APIError("invalid_usage")
    evidence["reasoning_tokens"] = reasoning_tokens
    return dict(id=response_id, object=expected_object, model=response_model, status=status, usage=usage,
                text=text, requested_model=model, requested_effort=effort,
                reported_effort=reported if reported in PROVIDERS[provider][-1] else None,
                reasoning_evidence=evidence)


def run(args, key, stdin, stdout):
    def invoke(prompt):
        if not isinstance(prompt, str) or not prompt.strip():
            raise APIError("invalid_prompt")
        request = build_request(args.provider, args.model, args.effort, prompt, args.max_tokens)
        reply = receipt(args.provider, post(args.provider, request, key, args.timeout), args.model, args.effort)
        if key in json.dumps(reply):
            raise APIError("unsafe_response")
        return reply

    if not args.jsonl:
        print(json.dumps(invoke(stdin.read())), file=stdout)
        return 0

    failed, number = False, 0
    for number, line in enumerate(stdin, 1):
        row = {"line": number}
        try:
            try:
                item = json.loads(line)
            except (ValueError, RecursionError):
                raise APIError("invalid_batch_record") from None
            if (not isinstance(item, dict) or set(item) != {"id", "prompt"}
                    or not (type(item["id"]) is int or isinstance(item["id"], str) and item["id"])):
                raise APIError("invalid_batch_record")
            if key in json.dumps(item["id"]):
                raise APIError("unsafe_batch_id")
            row["request_id"] = item["id"]
            row.update(invoke(item["prompt"]))
        except APIError as error:
            row["error"] = str(error)
            failed = True
        print(json.dumps(row), file=stdout)
    if not number:
        raise APIError("empty_batch")
    return int(failed)


def main(argv=None):
    cli = ArgumentParser(prog="workflow-api", allow_abbrev=False, description="Read a prompt from stdin and print a model API receipt.")
    cli.add_argument("provider", choices=PROVIDERS)
    cli.add_argument("--model")
    cli.add_argument("--effort")
    cli.add_argument("--max-tokens", type=int)
    cli.add_argument("--timeout", type=int, default=120, help="Socket timeout in seconds (default: 120)")
    cli.add_argument("--jsonl", action="store_true", help="Read serial {id,prompt} requests and emit one row each")
    args = cli.parse_args(argv)
    _, _, env_name, default_model, default_effort, efforts = PROVIDERS[args.provider]
    args.model = default_model if args.model is None else args.model
    args.effort = default_effort if args.effort is None else args.effort
    if (not valid_model(args.provider, args.model) or args.effort not in efforts
            or args.timeout <= 0 or (args.max_tokens is not None and args.max_tokens <= 0)):
        cli.error(None)
    try:
        return run(args, load_key(env_name), sys.stdin, sys.stdout)
    except APIError as error:
        print(f"workflow-api: {error}", file=sys.stderr)
    except (OSError, UnicodeError, RecursionError):
        print("workflow-api: io_error", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
