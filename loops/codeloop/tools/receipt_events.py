"""Read typed workflow-api events from an explicitly consented usage scan."""

import json
from pathlib import PurePosixPath
import re
import shlex


_SCRIPT_LINE = re.compile(rb'[^"\\]*(?:\\[^nr][^"\\]*)*')
_METADATA_ERRORS = (KeyError, TypeError, ValueError)
_SHELLS = {"bash", "dash", "sh", "zsh"}
_SHELL_OPERATORS = frozenset("();<>|&")


def _array(raw, span, spans):
    start, end = span
    if raw[start] != ord("["):
        raise ValueError("Expected receipt array")
    at, stop = spans._token(raw, start + 1)
    if raw[at] == ord("]"):
        return
    while True:
        item = spans._skip(raw, at)
        yield item
        at, stop = spans._token(raw, item[1])
        if raw[at] == ord("]") and stop == end:
            return
        if raw[at] != ord(","):
            raise ValueError("Invalid receipt array")
        at, stop = spans._token(raw, stop)


def _text(raw, span):
    if span is not None and raw[span[0]] == ord('"'):
        return json.loads(raw[span[0]:span[1]])


def _argv(raw, command, spans):
    """Select the shell script or the arguments of a direct invocation."""
    args = list(_array(raw, command, spans))
    if not args:
        return None, ()
    if len(args) == 1:
        return args[0], ()
    executable = PurePosixPath(_text(raw, args[0]) or "").name
    if executable == "workflow-api":
        return None, args[1:]
    if executable in _SHELLS and len(args) >= 3:
        # Only accept shell options before the script. Positional arguments
        # after the script (including $0) never identify the executable.
        for i in range(1, len(args)-1):
            flags = _text(raw, args[i]) or ""
            if not re.fullmatch(r"-[lixuefc]+", flags):
                break
            if "c" in flags:
                return args[i+1], ()
    return None, ()


def _ends_with_heredoc(raw, at, end, delimiter, header):
    marker = json.dumps(delimiter).encode()[1:-1]
    quoted = any(header.rstrip().endswith(quote + delimiter + quote) for quote in ("'", '"'))
    while at < end and raw[at:at + 2] == rb"\n":
        start = at + 2
        at = _SCRIPT_LINE.match(raw, start, end).end()
        if at - start == len(marker) and raw.startswith(marker, start, at):
            while at < end and raw[at:at + 2] == rb"\n":
                at += 2
            return at == end
        if not quoted and (raw.find(b"$(", start, at) != -1 or raw.find(b"`", start, at) != -1):
            return False
    return False


def _command(raw, script, argv, provider_for):
    if argv:
        service = _text(raw, argv[0])
        provider = provider_for(f"workflow-api {service}")
        flags = {raw[at:end] for at, end in argv[1:] if end - at <= len(b'"--jsonl"')}
        if provider and service == provider and not flags & {b'"-h"', b'"--help"'}:
            return provider, b'"--jsonl"' in flags
    if script is None:
        return None
    start, end = script
    if raw[start] != ord('"'):
        return None
    if raw.find(b"workflow-api", start, end) < 0:
        return None
    end -= 1  # Closing JSON quote, outside the shell script.
    first = _SCRIPT_LINE.match(raw, start + 1, end).end()
    header = json.loads(raw[start:first] + b'"')
    while header.endswith("\\") and first < end and raw[first:first+2] == rb"\n":
        if header.endswith("\\\\") or "<<" in header or "'" in header or '"' in header:
            return None
        at = first + 2
        first = _SCRIPT_LINE.match(raw, at, end).end()
        header = header[:-1] + json.loads(b'"' + raw[at:first] + b'"')
    if "$(" in header or "`" in header or "\n" in header or "\r" in header:
        return None
    lexer = shlex.shlex(header, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    executable = PurePosixPath(next(lexer, "")).name
    if executable != "workflow-api":
        return None
    service = next(lexer, "")
    if service not in ("openai", "deepseek"):
        return None
    args = list(lexer)
    for index, arg in enumerate(args):
        if not arg or not _SHELL_OPERATORS.issuperset(arg):
            continue
        if index != len(args) - 2 or not args[-1] or _SHELL_OPERATORS.issuperset(args[-1]):
            return None
        if arg == "<<" and _ends_with_heredoc(raw, first, end, args[-1], header):
            break
        if arg in ("<", "<<<") and first == end:
            break
        return None
    else:
        if first != end:
            return None
        index = len(args)
    flags = set(args[:index])
    if not flags & {"-h", "--help"}:
        return provider_for(f"{executable} {service}"), "--jsonl" in flags


def _truncated(raw, fields, names, spans):
    if "truncated_fields" not in fields:
        return False
    values = _array(raw, fields["truncated_fields"], spans)
    return any(_text(raw, span) in names for span in values)


def _codex(raw, uid, role, since, until, events, gaps, spans):
    header = spans._CODEX_HEADER.match(raw[:350])
    if not header or header[2] != b"event_msg" or b"workflow-api" not in raw:
        return
    try:
        stamp = spans.audit._audit_time(header[1].decode("ascii"))
        if not since <= stamp < until:
            return
        fields = spans._object(raw, header.end(), {"type", "thread_id", "item", "guardian"}, envelope=True)
        if (spans._scalar(raw, fields, "type") != "item_completed"
                or spans._scalar(raw, fields, "thread_id") != uid or "guardian" in fields):
            return
        item, _ = spans._fields(raw, fields["item"][0], {
            "type", "id", "command", "exit_code", "aggregated_output", "truncated_fields", "guardian",
        })
        if spans._scalar(raw, item, "type") != "CommandExecution" or "guardian" in item:
            return
        script, argv = _argv(raw, item["command"], spans)
        command = _command(raw, script, argv, spans.audit._api_provider)
        if not command:
            return
        key = spans._scalar(raw, item, "id")
        if not isinstance(key, str) or not key or _truncated(raw, item, {"command", "id", "type"}, spans):
            raise ValueError("Missing command identifier")
    except _METADATA_ERRORS:
        gaps["api_codex_command"] += 1
        return
    code, output = None, ""
    try:
        if not _truncated(raw, item, {"aggregated_output", "exit_code"}, spans):
            exit_code = spans._scalar(raw, item, "exit_code")
            if type(exit_code) is int:
                body = _text(raw, item.get("aggregated_output"))
                if body is not None:
                    code, output = exit_code, body.strip()
    except _METADATA_ERRORS:
        pass
    provider, jsonl = command
    events.append((uid, role, key, stamp, provider, code, output, jsonl))


def _agy_calls(raw, since, until, spans, pending, gaps):
    if b"workflow-api" not in raw:
        return
    try:
        timing, _ = spans._fields(raw, 0, {"created_at"}, first_only=True)
        stamp = spans.audit._audit_time(spans._scalar(raw, timing, "created_at"))
        if not since <= stamp < until:
            return
        fields = spans._object(raw, 0, {"step_index", "created_at", "type", "tool_calls", "truncated_fields"})
        if "tool_calls" not in fields:
            return
        index = spans._scalar(raw, fields, "step_index")
        if _truncated(raw, fields, {"tool_calls"}, spans):
            gaps["api_agy_calls"] += 1
            return
        calls = list(_array(raw, fields["tool_calls"], spans))
    except _METADATA_ERRORS:
        gaps["api_agy_calls"] += 1
        return
    invalid = False
    for position, (start, _) in enumerate(calls, 1):
        try:
            call, _ = spans._fields(raw, start, {"name", "args", "truncated_fields"})
            if spans._scalar(raw, call, "name") != "run_command":
                continue
            if _truncated(raw, call, {"name", "args"}, spans):
                invalid = True
                continue
            args, _ = spans._fields(raw, call["args"][0], {"CommandLine", "truncated_fields"})
            if _truncated(raw, args, {"CommandLine"}, spans):
                invalid = True
                continue
            command = _command(raw, args.get("CommandLine"), (), spans.audit._api_provider)
            if command:
                pending[index + position] = ((index, stamp, position), stamp, *command)
        except _METADATA_ERRORS:
            invalid = True
    if invalid:
        gaps["api_agy_calls"] += 1


def _agy_result(raw, launch, since, until, spans):
    names = {"step_index", "type", "created_at", "status", "content", "exit_code", "truncated_fields"}
    fields = spans._object(raw, 0, names)
    stamp = spans.audit._audit_time(spans._scalar(raw, fields, "created_at"))
    status = spans._scalar(raw, fields, "status")
    if (not since <= stamp < until or stamp < launch
            or status not in ("DONE", "ERROR")
            or _truncated(raw, fields, {"content", "exit_code", "status"}, spans)):
        return None, ""
    code = spans._scalar(raw, fields, "exit_code")
    if type(code) is not int or (status == "ERROR" and code == 0):
        return None, ""
    content = _text(raw, fields.get("content")) or ""
    return code, content.partition("Command output:\n")[2].strip()


def tap(stream, side, uid, role, since, until, events, gaps):
    """Yield input lines unchanged and append scoped command observations."""
    if __package__:
        from . import project_usage as spans
    else:
        import project_usage as spans

    if side == "codex":
        for raw in stream:
            if role != "guardian":
                _codex(raw, uid, role, since, until, events, gaps, spans)
            yield raw
        return

    pending = {}

    def emit(call, code=None, output=""):
        key, stamp, provider, jsonl = call
        events.append((uid, role, key, stamp, provider, code, output, jsonl))

    for raw in stream:
        header = spans._AGY_HEADER.match(raw[:350])
        kind = header[1] if header else None
        if kind != b"GENERIC":
            # Exact offsets belong to one planner's contiguous result block.
            for call in pending.values():
                emit(call)
            pending.clear()
            if kind == b"PLANNER_RESPONSE":
                _agy_calls(raw, since, until, spans, pending, gaps)
        elif pending:
            try:
                fields, _ = spans._fields(raw, 0, {"step_index"}, first_only=True)
                index = spans._scalar(raw, fields, "step_index")
            except _METADATA_ERRORS:
                index = None
            call = pending.pop(index, None)
            if call:
                code, output = None, ""
                try:
                    code, output = _agy_result(raw, call[1], since, until, spans)
                except _METADATA_ERRORS:
                    pass
                emit(call, code, output)
        yield raw
    for call in pending.values():
        emit(call)
