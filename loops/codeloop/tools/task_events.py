"""Collect typed task evidence from logs already verified by project_usage."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
import json
import os
import re

if __package__:
    from . import project_usage as spans
    from .receipt_events import _array, _text, _truncated
else:
    import project_usage as spans
    from receipt_events import _array, _text, _truncated


_ERRORS = (KeyError, TypeError, ValueError)
_TASK_ROLES = {"root", "cli", "attached"}
_CONTEXT = re.compile(
    rb"(?:^|(?<!\\)\\n)[ \t]*(?:# AGENTS\.md\b|<(?:(?:environment_context|INSTRUCTIONS|"
    rb"developer_instructions|system_message|codex_delegation|send_user_message_question_reply|"
    rb"conversation_history|USER_CONTEXT|SYSTEM_PROMPT)\b))", re.IGNORECASE,
)
_DIFF_LINE = re.compile(rb'[^"\\]*(?:\\[^nr][^"\\]*)*')
_OPAQUE_PREFIXES = (b"gAAAAA", b"<encrypted")
_DOC_SUFFIXES = {".md", ".rst", ".txt", ".csv", ".tsv"}


@dataclass(frozen=True)
class Task:
    uid: str
    role: str
    key: str
    request: str
    outputs: tuple[str, ...]
    commands: tuple[str | tuple[int, datetime, int], ...]
    complete: bool


@dataclass
class _Draft:
    request: str = ""
    answer: str = ""
    documents: list = field(default_factory=list)
    commands: list = field(default_factory=list)
    relevant: bool = False
    reliable: bool = True
    started: bool = False
    finished: bool = False

    def emit(self, uid, role, key, tasks, gaps, incomplete):
        if self.relevant:
            outputs = (*self.documents, self.answer) if self.answer else tuple(self.documents)
            complete = bool(self.reliable and self.started and self.finished and self.request and outputs)
            if not complete:
                gaps[incomplete] += 1
            tasks.append(Task(uid, role, key, self.request, outputs, tuple(dict.fromkeys(self.commands)), complete))


def _request(raw, value, *, agy=False):
    if value is None or raw[value[0]] != ord('"'):
        return ""
    start, end = value
    body = raw[start + 1:end - 1]
    if agy and b"</USER_REQUEST>" in body:
        body = body.split(b"</USER_REQUEST>", 1)[0]
    context = _CONTEXT.search(body)
    if context:
        body = body[:context.start()]
    body = body.strip().removeprefix(b"<USER_REQUEST>")
    if re.sub(rb"^(?:\s|\\[nrt])*", b"", body).startswith(_OPAQUE_PREFIXES):
        return ""
    return json.loads(b'"' + body + b'"').strip()


def _message(raw, values, *, request):
    text = []
    for span in _array(raw, values, spans):
        content, _ = spans._fields(raw, span[0], {"type", "text"})
        if spans._scalar(raw, content, "type") not in ("text", "Text"):
            continue
        value = _request(raw, content.get("text")) if request else _text(raw, content.get("text"))
        if value and value.strip():
            text.append(value.strip())
    return "\n".join(text)


_SENSITIVE = re.compile(
    r"credential|secret|password|(?:private|api|access)[_-]?keys?|(?:access|auth|refresh)[_-]?token"
    r"|id_(?:rsa|dsa|ed25519|ecdsa)|(?:^|/)(?:keys?|tokens?|passwd|auth|凭据|密码|密钥)(?:[./_-]|$)", re.I,
)


def _doc_path(name, root, cwd):
    path = PurePosixPath(name)
    if root is None or not root.is_absolute() or path.as_posix() != name:
        return False
    if not path.is_absolute():
        if cwd is None:
            return False
        path = cwd / path
    if not path.is_relative_to(root):
        return False
    relative = path.relative_to(root)
    if (any(part.startswith((".", "~")) for part in relative.parts)
            or any(ch in name for ch in "\\:\0\n\r")
            or path.suffix.lower() not in _DOC_SUFFIXES
            or path.name.lower() in {"agents.md", "claude.md", "gemini.md", "cmakelists.txt"}
            or _SENSITIVE.search(relative.as_posix())):
        return False
    # Only inspect metadata. Never follow a link or open the current document.
    try:
        with spans._directory(path.parent) as fd:
            return spans._regular(os.stat(path.name, dir_fd=fd, follow_symlinks=False))
    except (OSError, ValueError):
        return False


def _added(raw, span):
    """Decode added lines only, excluding diff headers and unchanged rows."""
    if span is None or raw[span[0]] != ord('"'):
        return ""
    pos, end = span[0] + 1, span[1] - 1
    added, removed = [], set()
    while pos < end:
        stop = _DIFF_LINE.match(raw, pos, end).end()
        if raw[pos:pos + 1] == b"-" and not raw.startswith(b"--- ", pos):
            removed.add(raw[pos + 1:stop].strip())
        elif raw[pos:pos + 1] == b"+" and not raw.startswith(b"+++ ", pos):
            added.append(raw[pos + 1:stop])
        pos = stop + 2
    return "\n".join(json.loads(b'"' + line + b'"') for line in added if line.strip() not in removed)


def _documents(raw, value, scope):
    start, end = value
    if raw[start] != ord("{"):
        raise ValueError("Expected file change map")
    at, stop = spans._token(raw, start + 1)
    while raw[at] != ord("}"):
        name = _text(raw, (at, stop))
        at, stop = spans._token(raw, stop)
        if name is None or raw[at] != ord(":"):
            raise ValueError("Invalid file change path")
        value = spans._skip(raw, stop)
        if _doc_path(name, *scope):
            edit, _ = spans._fields(raw, value[0], {"type", "content", "unified_diff", "move_path", "truncated_fields"})
            kind = spans._scalar(raw, edit, "type")
            move = spans._scalar(raw, edit, "move_path")
            if move is None or isinstance(move, str) and _doc_path(move, *scope):
                if _truncated(raw, edit, {"content", "unified_diff", "type", "move_path"}, spans):
                    raise ValueError("Truncated document change")
                if kind == "add":
                    yield _text(raw, edit.get("content")) or ""
                elif kind == "update":
                    yield _added(raw, edit.get("unified_diff"))
        at, stop = spans._token(raw, value[1])
        if raw[at] == ord("}"):
            break
        if raw[at] != ord(","):
            raise ValueError("Invalid file change separator")
        at, stop = spans._token(raw, stop)
    if stop != end:
        raise ValueError("Invalid file change map")


def _codex_item(raw, item, draft, readable, scope, role):
    kind = spans._scalar(raw, item, "type")
    if "guardian" in item or kind not in {"UserMessage", "AgentMessage", "CommandExecution", "FileChange"}:
        return
    if kind == "AgentMessage" and spans._scalar(raw, item, "phase") != "final_answer":
        return
    if kind == "FileChange" and spans._scalar(raw, item, "status") != "completed":
        return
    draft.relevant = True
    if kind == "CommandExecution":
        key = spans._scalar(raw, item, "id")
        if not isinstance(key, str) or not key or _truncated(raw, item, {"id", "type"}, spans):
            raise ValueError("Missing command identifier")
        draft.commands.append(key)
    elif not readable or not draft.started or draft.finished:
        draft.reliable = False
    elif kind == "UserMessage":
        if _truncated(raw, item, {"content", "type"}, spans):
            raise ValueError("Truncated request")
        request = _message(raw, item["content"], request=True)
        if draft.request and request and request != draft.request:
            draft.reliable = False
            if role in ("attached", "agent_created"):
                # Preserve later routing hints only for the insufficient-evidence bucket.
                draft.request += "；" + request
        elif request:
            draft.request = request
    elif draft.request:
        if _truncated(raw, item, {"content", "type", "phase", "changes", "status"}, spans):
            raise ValueError("Truncated output")
        if kind == "AgentMessage":
            draft.answer = _message(raw, item["content"], request=False)
        elif scope[0] is not None:
            draft.documents.extend(text for text in _documents(raw, item["changes"], scope) if text.strip())


def _codex(stream, uid, role, since, until, tasks, gaps, scope, readable):
    drafts = {}
    for raw in stream:
        header = spans._CODEX_HEADER.match(raw[:350])
        if header and header[2] == b"event_msg":
            draft = None
            try:
                stamp = spans.audit._audit_time(header[1].decode("ascii"))
                head, _ = spans._fields(raw, header.end(), {"type"}, first_only=True)
                kind = spans._scalar(raw, head, "type")
                if kind not in {"task_started", "task_complete", "turn_aborted", "item_completed"}:
                    yield raw
                    continue
                envelope = spans._object(raw, header.end(), {
                    "type", "thread_id", "turn_id", "item", "guardian", "truncated_fields",
                }, envelope=True)
                if "guardian" in envelope:
                    yield raw
                    continue
                owner = spans._scalar(raw, envelope, "thread_id")
                if owner != uid and (owner is not None or kind == "item_completed"):
                    yield raw
                    continue
                key = spans._scalar(raw, envelope, "turn_id")
                if not isinstance(key, str) or not key:
                    raise ValueError("Missing turn identifier")
                if since <= stamp < until:
                    draft = drafts.setdefault(key, _Draft())
                    if _truncated(raw, envelope, {"type", "thread_id", "turn_id", "item"}, spans):
                        raise ValueError("Truncated turn event")
                    if kind == "task_started":
                        draft.reliable &= not draft.started and not draft.finished
                        draft.started = True
                    elif kind == "task_complete":
                        draft.finished = True
                    elif kind == "turn_aborted":
                        draft.reliable = False
                    else:
                        item, _ = spans._fields(raw, envelope["item"][0], {
                            "type", "id", "phase", "status", "content", "changes", "guardian", "truncated_fields",
                        })
                        if draft.finished and "guardian" not in item:
                            draft.reliable = False
                        _codex_item(raw, item, draft, readable, scope, role)
                else:
                    drafts.setdefault(key, _Draft()).reliable = False
            except _ERRORS:
                if not spans._outside_window(raw, "timestamp", since, until):
                    gaps["task_codex_event"] += 1
                    if draft is not None:
                        draft.reliable = False
                    else:
                        for active in drafts.values():
                            if not active.finished:
                                active.reliable = False
        elif not header and not spans._outside_window(raw, "timestamp", since, until):
            gaps["task_codex_event"] += 1
            for active in drafts.values():
                if not active.finished:
                    active.reliable = False
        yield raw
    for key, draft in drafts.items():
        draft.emit(uid, role, key, tasks, gaps, "task_codex_incomplete")


def _agy_planner(raw, fields, index, stamp, draft):
    if _truncated(raw, fields, {"step_index", "tool_calls", "status"}, spans):
        raise ValueError("Truncated planner step")
    calls = list(_array(raw, fields["tool_calls"], spans)) if "tool_calls" in fields else []
    draft.finished = not calls and spans._scalar(raw, fields, "status") == "DONE"
    draft.answer = ""
    for position, call in enumerate(calls, 1):
        entry, _ = spans._fields(raw, call[0], {"name", "truncated_fields"})
        if _truncated(raw, entry, {"name"}, spans):
            raise ValueError("Truncated tool name")
        if spans._scalar(raw, entry, "name") == "run_command":
            draft.commands.append((index, stamp, position))
    if draft.finished and draft.request:
        if _truncated(raw, fields, {"content"}, spans):
            raise ValueError("Truncated final answer")
        draft.answer = (_text(raw, fields.get("content")) or "").strip()


def _agy(stream, uid, role, since, until, tasks, gaps, readable):
    key = draft = previous = None
    for raw in stream:
        try:
            header = spans._AGY_HEADER.match(raw[:350])
            if not header:
                raise ValueError("Missing step metadata")
            kind = header[1]
            fields = spans._object(raw, 0, {
                "source", "step_index", "created_at", "status", "content", "tool_calls", "truncated_fields",
            })
            stamp = spans.audit._audit_time(spans._scalar(raw, fields, "created_at"))
            index = spans._scalar(raw, fields, "step_index")
            if type(index) is not int or index < 0:
                raise ValueError("Invalid step index")
            window = since <= stamp < until
            if (kind == b"USER_INPUT" and spans._scalar(raw, fields, "source") == "SYSTEM"
                    and draft is not None and draft.request and not draft.finished):
                draft.reliable &= previous is not None and index == previous[0] + 1 and stamp >= previous[1]
            elif kind == b"USER_INPUT":
                ordered = previous is None or (index > previous[0] and stamp >= previous[1])
                if draft is not None:
                    draft.reliable &= ordered
                    draft.emit(uid, role, key, tasks, gaps, "task_agy_incomplete")
                key = str(index) + "@" + stamp.astimezone(timezone.utc).isoformat()
                draft = _Draft(started=window, reliable=ordered)
                if window:
                    draft.relevant = True
                    explicit = readable and spans._scalar(raw, fields, "source") == "USER_EXPLICIT"
                    if explicit and spans._scalar(raw, fields, "status") == "DONE":
                        if _truncated(raw, fields, {"type", "source", "status", "content", "created_at", "step_index"}, spans):
                            raise ValueError("Truncated request")
                        draft.request = _request(raw, fields.get("content"), agy=True)
            elif draft is not None:
                if window or not draft.finished:
                    draft.reliable &= previous is not None and index == previous[0] + 1 and stamp >= previous[1]
                if kind == b"PLANNER_RESPONSE":
                    if window:
                        draft.relevant = True
                        _agy_planner(raw, fields, index, stamp, draft)
                    else:
                        draft.reliable = False
                elif kind == b"GENERIC" and draft.finished:
                    draft.finished = False
                    draft.answer = ""
            elif window and kind == b"PLANNER_RESPONSE":
                gaps["task_agy_incomplete"] += 1
            previous = (index, stamp)
        except _ERRORS:
            if not spans._outside_window(raw, "created_at", since, until):
                gaps["task_agy_event"] += 1
                if draft is not None:
                    draft.reliable = False
        yield raw
    if draft is not None:
        draft.emit(uid, role, key, tasks, gaps, "task_agy_incomplete")


def tap(stream, side, uid, role, since, until, tasks, gaps, *, root: Path | None = None, cwd: Path | None = None, verified_worker=False):
    """Pass through lines unchanged. The caller must verify worker assignment linkage."""
    readable = role in _TASK_ROLES or role == "worker" and verified_worker
    if role == "guardian":
        yield from stream
    elif side == "codex":
        # Attribute explicit local requests to this executor, never an inferred parent.
        readable = readable or role == "agent_created"
        yield from _codex(stream, uid, role, since, until, tasks, gaps, (root, cwd), readable)
    else:
        yield from _agy(stream, uid, role, since, until, tasks, gaps, readable)
