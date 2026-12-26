#!/usr/bin/env python3
"""Python 3.11+. --project selects an explicitly configured scope (metadata by default).
 Default scope: the workflow and its direct workers.
--gemini-session UUID reads only the registered Gemini desktop transcript,
separately from weekly reports and Codex sample replay. Pass both --since
and --as-of for a half-open window. Re-run the same bounds to replace a
partial result after backfill; no cursor is read or advanced by this mode.
--samples FILE adds only explicit root/turn pairs and their linked worker events.
Private JSON format: workflow_as_of (ISO offset time), samples (array of objects
with project alias, kind, root UUID, turn UUID, start and exclusive end).
Supply only approved completed turns. Keep this selection file local.
Use --as-of with an explicit offset for a reproducible partial week.
The week starts Monday in Shanghai. An exact Monday midnight ends the prior week.
Use --since with an explicit offset to override the start of the workflow window.
Only aggregates and pseudonymous references go to stdout. No network or writes.
"""

import argparse
import os
import hashlib
import statistics
import sys
from datetime import timedelta, timezone

from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
import json
from pathlib import Path
import re
import sqlite3


ROOT = os.environ.get("WORKFLOW_ROOT_ID", "")
_AUDIT_UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
_AUDIT_USAGE_FIELDS = {
    "input": "input_tokens",
    "cached": "cached_input_tokens",
    "output": "output_tokens",
    "reasoning": "reasoning_output_tokens",
    "total": "total_tokens",
}
_AUDIT_CHECK_FIELDS = (*_AUDIT_USAGE_FIELDS.values(), "cache_write_input_tokens")
_AUDIT_COVERAGE_FIELDS = (
    "indexed_workers",
    "worker_rollouts_read",
    "expired_workers",
    "expired_worker_rollouts_unavailable",
    "future_workers",
    "missing_worker_index",
    "missing_worker_rollouts",
    "invalid_worker_rollouts",
    "unreadable_rollout_events",
    "duplicate_usage_records",
    "malformed_usage_records",
    "model_inferred_records",
    "missing_model_records",
    "missing_effort_records",
    "unattributed_worker_records",
    "missing_root_durations",
    "root_tool_outputs",
    "unattributed_tool_outputs",
    "root_guardian_response_events",
    "guardian_requests",
    "guardian_input",
    "guardian_cached",
    "guardian_output",
    "guardian_reasoning",
    "guardian_total",
)
_AUDIT_TURN_CHECKS = (
    "{}_request_records",
    "complete_{}_turns",
    "matched_{}_turn_usage",
    "mismatched_{}_turn_usage",
    "missing_{}_turn_usage",
    "missing_{}_turn_start",
    "boundary_{}_turns",
    "aborted_{}_turns",
    "open_{}_turns",
)


def _audit_index(home, root=ROOT):
    sql = "SELECT rollout_path, created_at, updated_at FROM threads WHERE id=?"
    with closing(sqlite3.connect((home / "state_5.sqlite").as_uri() + "?mode=ro",
                                uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        root_row = db.execute(sql, (root,)).fetchone()
        if root_row is None:
            raise RuntimeError("The pinned workflow is absent from the local index")
        children = db.execute(
            "SELECT child_thread_id FROM thread_spawn_edges WHERE parent_thread_id=?",
            (root,),
        )
        worker_rows = [(thread, db.execute(sql, (thread,)).fetchone())
                       for (thread,) in children if thread != root]
    return root_row, worker_rows


def _audit_rollout_path(home, indexed_path, thread):
    if not isinstance(indexed_path, str) or not isinstance(thread, str) or not re.fullmatch(_AUDIT_UUID, thread):
        raise ValueError("Invalid indexed thread ID")
    path = Path(indexed_path)
    sessions = home / "sessions"
    archived = home / "archived_sessions"
    folders = (sessions, archived)
    if not re.fullmatch(
        rf"rollout-\d{{4}}-\d{{2}}-\d{{2}}T\d{{2}}-\d{{2}}-\d{{2}}-{thread}"
        rf"(?:_{_AUDIT_UUID})?\.jsonl",
        path.name,
    ) or not any(path.is_relative_to(folder) for folder in folders):
        raise ValueError("Indexed path is outside the pinned thread scope")
    for candidate in (path, archived / path.name):
        resolved = candidate.resolve()
        if resolved.name != path.name or not any(
            resolved.is_relative_to(folder) for folder in folders
        ):
            raise ValueError("Resolved path is outside the pinned thread scope")
        if resolved.is_file():
            return resolved
    return None


def _audit_time(value):
    timestamp = datetime.fromisoformat(value)
    if timestamp.utcoffset() is None:
        raise ValueError("Rollout timestamps must include an offset")
    return timestamp


def _audit_counts(payload):
    if not isinstance(payload, dict):
        return None
    counts = {key: payload.get(key, 0 if key == "cache_write_input_tokens" else None)
              for key in _AUDIT_CHECK_FIELDS}
    if any(type(value) is not int or value < 0 for value in counts.values()):
        return None
    if (counts["cached_input_tokens"] > counts["input_tokens"]
            or counts["reasoning_output_tokens"] > counts["output_tokens"]
            or counts["input_tokens"] + counts["output_tokens"] != counts["total_tokens"]):
        return None
    return counts


def _audit_scan(path, thread, start, end, on_output, records, durations, coverage,
                root_turns, audit=None, *, root=ROOT, focus=None, ledger=None):
    role = "root" if thread == root else "worker"
    seen = set()
    guardian_seen = set()
    guardian_usage = {}
    sums = defaultdict(Counter)
    last_usage = {}
    contexts = {}
    started = {}
    completed = {}
    aborted = set()
    current_turn = None
    with path.open("rb") as stream:
        try:
            meta = json.loads(stream.readline())
            meta_payload = meta["payload"]
            owned = (meta["type"] == "session_meta" and meta_payload["id"] == thread
                     and (not meta_payload.get("parent_thread_id") if role == "root"
                          else meta_payload.get("parent_thread_id") == root))
        except (KeyError, TypeError, ValueError, UnicodeError):
            owned = False
        if not owned:
            return False
        # A worker can be reused by several Root turns. Link its own turn IDs
        # before processing tool outputs. Never infer parentage from time alone.
        parents = {}
        if role == "worker" and ledger is not None:
            bookmark = stream.tell()
            for line in stream:
                if b'token_usage_record' not in line[:512]:
                    continue
                try:
                    entry = json.loads(line)
                    body = entry["payload"]
                    if (entry["type"] == "token_usage_record" and body.get("thread_id") == thread
                            and start <= _audit_time(entry["timestamp"]) < end):
                        own, parent = body["turn_id"], body.get("root_turn_id")
                        if isinstance(own, str) and isinstance(parent, str):
                            parents[own] = parent if parents.get(own, parent) == parent else None
                except (KeyError, ValueError, TypeError, AttributeError):
                    continue
            stream.seek(bookmark)
        for line in stream:
            try:
                if focus is not None:
                    # Avoid decoding historical message bodies outside a selected interval.
                    head = re.match(rb'\s*\{\s*"timestamp"\s*:\s*"([^"]+)"',line[:128])
                    if head and not start <= _audit_time(head[1].decode()) < end:
                        continue
                event = json.loads(line)
                timestamp = _audit_time(event["timestamp"])
                kind = event["type"]
                payload = event["payload"]
                if not isinstance(payload, dict):
                    raise ValueError("Invalid rollout event payload")
            except (KeyError, TypeError, ValueError, UnicodeError):
                coverage["unreadable_rollout_events"] += 1
                continue
            if timestamp >= end or (focus is not None and timestamp < start):
                continue
            in_window = timestamp >= start
            subtype = payload.get("type")
            turn_id = payload.get("turn_id")
            if kind == "turn_context" or (kind == "event_msg" and subtype == "task_started"):
                if isinstance(turn_id, str) and turn_id:
                    current_turn = turn_id
                    if focus is not None and (turn_id if role == "root" else parents.get(turn_id)) != focus:
                        continue
                    if role == "root":
                        root_turns.add(turn_id)
                    if kind == "turn_context":
                        contexts[turn_id] = (payload.get("model"), payload.get("effort"))
                    else:
                        started.setdefault(turn_id, timestamp)
                continue
            parent = current_turn if role == "root" else parents.get(current_turn)
            if focus is not None:
                if kind == "token_usage_record":
                    parent = turn_id if role == "root" else payload.get("root_turn_id")
                elif kind == "event_msg" and isinstance(payload.get("guardian"),dict):
                    own = payload["guardian"].get("parent_turn_id")
                    parent = own if role == "root" else parents.get(own)
                elif kind == "event_msg" and turn_id:
                    parent = turn_id if role == "root" else parents.get(turn_id)
                if parent != focus:
                    continue
            if (in_window and ledger is not None and parent in root_turns
                    and kind == "response_item" and subtype in ("function_call_output", "custom_tool_call_output")):
                scope = turn_ref(parent) + ("/R" if role == "root" else "/W-" + turn_ref(thread))
                ledger.observe(scope, timestamp, payload)
            if audit is not None and in_window:
                audit["activity"].observe(current_turn, timestamp, kind, payload)
                if kind == "response_item":
                    audit["processes"].observe(current_turn, payload)
                elif kind == "compacted":
                    audit["cuts"].append((len(records), timestamp))
            if kind == "event_msg":
                if subtype == "task_complete" and turn_id:
                    completed[turn_id] = (timestamp, payload.get("duration_ms"))
                elif subtype == "turn_aborted" and turn_id:
                    aborted.add(turn_id)
                    if in_window:
                        coverage[f"aborted_{role}_turns"] += 1
                elif (subtype == "raw_response_completed"
                      and isinstance(payload.get("guardian"), dict)):
                    if role == "root" and in_window:
                        coverage["root_guardian_response_events"] += 1
                    response_id = payload.get("response_id")
                    usage = _audit_counts(payload.get("token_usage"))
                    if (isinstance(response_id, str) and response_id
                            and usage is not None and response_id not in guardian_seen):
                        guardian_seen.add(response_id)
                        if in_window:
                            guardian_usage[response_id] = usage
                continue
            if (role == "root" and in_window and kind == "response_item"
                    and subtype in ("function_call_output", "custom_tool_call_output")):
                coverage["root_tool_outputs"] += 1
                if current_turn is None:
                    coverage["unattributed_tool_outputs"] += 1
                on_output(current_turn, timestamp, payload)
                continue
            if kind != "token_usage_record":
                continue
            response_id = payload.get("response_id")
            usage = _audit_counts(payload.get("usage"))
            if (payload.get("thread_id") != thread
                    or not isinstance(response_id, str) or not response_id
                    or not isinstance(turn_id, str) or not turn_id or usage is None):
                if in_window:
                    coverage["malformed_usage_records"] += 1
                continue
            if response_id in seen:
                if in_window:
                    coverage["duplicate_usage_records"] += 1
                continue
            seen.add(response_id)
            if not in_window:
                continue
            root_turn_id = turn_id if role == "root" else payload.get("root_turn_id")
            if role == "worker" and not (
                isinstance(root_turn_id, str) and root_turn_id in root_turns
            ):
                coverage["unattributed_worker_records"] += 1
            context_model, effort = contexts.get(turn_id, (None, None))
            recorded_model = payload.get("model")
            model = recorded_model or context_model or None
            inferred = bool(model and not recorded_model)
            coverage["model_inferred_records"] += inferred
            coverage["missing_model_records"] += model is None
            coverage["missing_effort_records"] += not effort
            records.append({
                "role": role,
                "thread": thread,
                "turn": turn_id,
                "root_turn": root_turn_id,
                "time": timestamp,
                "model": model,
                "effort": effort or None,
                **{field: usage[key] for field, key in _AUDIT_USAGE_FIELDS.items()},
                "model_inferred": inferred,
            })
            coverage[f"{role}_request_records"] += 1
            sums[turn_id].update(usage)
            last_usage[turn_id] = _audit_counts(payload.get("turn_token_usage"))

    if audit is not None:
        audit["summary"] = audit["activity"].summary(
            {key: value for key, value in guardian_usage.items() if key not in seen})
    for response_id, usage in guardian_usage.items():
        if response_id not in seen:
            coverage["guardian_requests"] += 1
            for field, key in _AUDIT_USAGE_FIELDS.items():
                coverage[f"guardian_{field}"] += usage[key]

    for turn_id, (finish, duration_ms) in completed.items():
        if finish < start:
            continue
        begin = started.get(turn_id)
        if begin is None or begin > finish:
            coverage[f"missing_{role}_turn_start"] += 1
            continue
        if begin < start:
            coverage[f"boundary_{role}_turns"] += 1
            continue
        coverage[f"complete_{role}_turns"] += 1
        expected = last_usage.get(turn_id)
        if expected is None:
            coverage[f"missing_{role}_turn_usage"] += 1
        elif sums[turn_id] == expected:
            coverage[f"matched_{role}_turn_usage"] += 1
        else:
            coverage[f"mismatched_{role}_turn_usage"] += 1
        if role == "root":
            if type(duration_ms) is int and duration_ms >= 0:
                durations[turn_id] = duration_ms / 1000
            else:
                coverage["missing_root_durations"] += 1
    coverage[f"open_{role}_turns"] += sum(
        begin >= start and turn_id not in completed and turn_id not in aborted
        for turn_id, begin in started.items()
    )
    return True


def collect(start, end, on_output, *, root=ROOT, focus=None, ledger=None):
    """Return half-open window usage, complete Root durations, and numeric coverage."""
    if start.utcoffset() is None or end.utcoffset() is None or start >= end:
        raise ValueError("The audit requires an increasing offset-aware window")
    home = Path.home() / ".codex"
    if root != ROOT and (focus is None or ledger is None):
        raise ValueError("A non-workflow root requires a specific turn")
    root_row, worker_rows = _audit_index(home, root)
    records, durations, root_turns = [], {}, set()
    coverage = Counter(dict.fromkeys(_AUDIT_COVERAGE_FIELDS, 0))
    coverage.update({key.format(role): 0 for key in _AUDIT_TURN_CHECKS
                     for role in ("root", "worker")})
    coverage["indexed_workers"] = len(worker_rows)
    audit = dict(activity=Activity(), processes=Processes(), cuts=[])
    root_path = _audit_rollout_path(home, root_row[0], root)
    if root_path is None or not _audit_scan(
        root_path, root, start, end, on_output, records, durations, coverage, root_turns, audit,
        root=root, focus=focus, ledger=ledger
    ):
        raise RuntimeError("The pinned workflow rollout is unavailable or has invalid ownership")
    for thread, row in worker_rows:
        if row is None:
            coverage["missing_worker_index"] += 1
            continue
        indexed_path, created, updated = row
        if created >= end.timestamp():
            coverage["future_workers"] += 1
            continue
        # Whole-second SQLite timestamps mark the containing second.
        expired = updated + 1 <= start.timestamp()
        if expired:
            coverage["expired_workers"] += 1
            if focus is not None:
                continue
        try:
            path = _audit_rollout_path(home, indexed_path, thread)
        except (OSError, RuntimeError, ValueError):
            if expired:
                coverage["expired_worker_rollouts_unavailable"] += 1
            else:
                coverage["invalid_worker_rollouts"] += 1
            continue
        if expired:
            coverage["expired_worker_rollouts_unavailable"] += path is None
        elif path is None:
            coverage["missing_worker_rollouts"] += 1
        elif _audit_scan(path, thread, start, end, on_output, records, durations,
                         coverage, root_turns, root=root, focus=focus, ledger=ledger):
            coverage["worker_rollouts_read"] += 1
        else:
            coverage["invalid_worker_rollouts"] += 1
    return dict(records=records, durations=durations, coverage=dict(coverage),
                cuts=audit["cuts"], activity=audit["summary"], processes=audit["processes"])

# Only structured receipts in this Root's tool returns are eligible.
SH = timezone(timedelta(hours=8))
AGY = "Antigravity CLI"
QODER = "Qoder CLI"
CHANNELS = (AGY, QODER, "OpenAI API", "DeepSeek API")
FIELDS = tuple(_AUDIT_USAGE_FIELDS)


def envelopes(x, depth=0):
    """Unwrap tool transport, never recurse through response bodies or arguments."""
    if depth > 6:
        return
    if isinstance(x, list):
        for item in x:
            yield from envelopes(item, depth+1)
    elif isinstance(x, dict):
        if isinstance(x.get("usage"), dict):
            yield x
        elif x.get("type") in ("input_text", "output_text", "text"):
            yield from envelopes(x.get("text"), depth+1)
        elif "chunk_id" in x or "exit_code" in x:
            yield from envelopes(x.get("output"), depth+1)
    elif isinstance(x, str) and ("usage" in x or "conversation_id" in x):
        try:
            decoded = json.loads(x)
        except (ValueError, RecursionError):
            for line in x.splitlines():
                line = line.strip()
                if line.startswith("{") and line.endswith("}"):
                    try:
                        value = json.loads(line)
                    except (ValueError, RecursionError):
                        continue
                    yield from envelopes(value, depth+1)
                elif (line.startswith('{"conversation_id":') or
                      ('"thinking_tokens"' in line and line.endswith("}}"))):
                    yield line
        else:
            if isinstance(decoded, (list, dict)):
                yield from envelopes(decoded, depth+1)


def agy_fields(data):
    """Read only protobuf wire types used by the local generation metadata."""
    pos = 0
    def integer():
        nonlocal pos
        value = 0
        for shift in range(0, 70, 7):
            b = data[pos]
            pos += 1
            value |= (b & 127) << shift
            if b < 128:
                return value
        raise ValueError
    fields = {}
    while pos < len(data):
        tag = integer()
        kind = tag & 7
        if tag < 8 or kind not in (0, 1, 2, 5):
            raise ValueError
        if kind == 0:
            value = integer()
        else:
            size = integer() if kind == 2 else (8 if kind == 1 else 4)
            if pos + size > len(data):
                raise ValueError
            value = data[pos:pos+size]
            pos += size
        fields[tag >> 3] = value
    return fields


def verify_agy(uid, values):
    """Only check an exact CLI receipt ID. No desktop or directory discovery."""
    base = Path.home() / ".gemini/antigravity-cli/conversations"
    path = base / (uid + ".db")
    try:
        if (path.resolve() != path or not path.is_file() or
                any(Path(str(path)+suffix).exists() for suffix in ("-wal", "-journal"))):
            return "unavailable", None
        sums, models = Counter(), set()
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro&immutable=1", uri=True)) as db:
            db.execute("PRAGMA query_only=ON")
            for (raw,) in db.execute("SELECT data FROM gen_metadata"):
                row = agy_fields(agy_fields(agy_fields(raw)[1])[4])
                if type(row[1]) is not int or not (2 in row or 3 in row):
                    raise ValueError
                models.add(row[1])
                for k in (2, 3, 5, 9):
                    sums[k] += row.get(k, 0)
        if [sums[k] for k in (2, 3, 5, 9)] != list(values):
            return "mismatch", None
        return "verified", next(iter(models)) if len(models) == 1 else None
    except (sqlite3.Error, OSError, ValueError, TypeError, IndexError, KeyError, RuntimeError):
        return "unavailable", None


def parse_receipt(d):
    u = d["usage"]
    model = d.get("model")
    if d.get("status") in ("SUCCESS", "ERROR") and "duration_seconds" in d:
        channel, uid = AGY, d.get("conversation_id")
        success = d["status"] == "SUCCESS"
        dur = d["duration_seconds"]
        nums = (u.get("input_tokens"), u.get("output_tokens"),
                u.get("cache_read_tokens"), u.get("thinking_tokens"))
    elif d.get("type") == "result" and "is_error" in d and "modelUsage" in d:
        channel, uid = QODER, d.get("session_id")
        success = d["is_error"] is False and d.get("subtype") == "success"
        dur = d.get("duration_ms")
        if type(dur) in (int, float):
            dur /= 1000
        nums = (u.get("input_tokens"), u.get("output_tokens"),
                u.get("cache_read_input_tokens"), None)
    elif (isinstance(model, str) and d.get("object") in ("response", "chat.completion")
          and isinstance(d.get("id"), str)):
        uid = d["id"]
        if model.startswith("deepseek-"):
            channel = "DeepSeek API"
        elif model.startswith(("gpt-", "o1", "o3", "o4")) and uid.startswith(("resp_", "chatcmpl-")):
            channel = "OpenAI API"
        else:
            return
        success = d.get("status", "completed") == "completed"
        dur = None
        a, b = ("input", "output") if d["object"] == "response" else ("prompt", "completion")
        inp, out = u.get(a+"_tokens_details"), u.get(b+"_tokens_details")
        nums = (u.get(a+"_tokens"), u.get(b+"_tokens"),
                inp.get("cached_tokens") if isinstance(inp, dict) else u.get("prompt_cache_hit_tokens"),
                out.get("reasoning_tokens") if isinstance(out, dict) else None)
    else:
        return
    if not isinstance(uid, str) or not uid or len(uid) > 160:
        return
    if channel in (AGY, QODER) and not re.fullmatch(_AUDIT_UUID, uid):
        return
    if any(type(n) is not int or n < 0 for n in nums[:2]) or any(
            n is not None and (type(n) is not int or n < 0) for n in nums[2:]):
        return
    if channel == AGY and (None in nums or sum(nums[:2]) != u.get("total_tokens")):
        return
    if type(dur) not in (int, float) or not 0 <= dur < 1e8:
        dur = None
    return channel, uid, success, nums, dur


class Receipts:
    def __init__(self):
        self.rows = {}
        self.conflicts = set()
        self.evidence = []
        self.checks = Counter()
        self.fragments = defaultdict(list)

    def receive(self, turn, stamp, payload):
        if not turn:
            return
        for item in envelopes(payload.get("output")):
            if isinstance(item, str):
                # A tool sometimes returned the head and tail separately.
                # Accept a unique, exact overlap + a full, valid JSON object.
                parts = self.fragments[turn]
                joined = []
                for earlier in parts:
                    head, tail = (item, earlier) if item.startswith('{"conversation_id":') else (earlier, item)
                    if not head.startswith('{"conversation_id":') or not tail.endswith("}}"):
                        continue
                    for i in range(min(len(head), len(tail), 4096), 31, -1):
                        if head.endswith(tail[:i]):
                            try:
                                obj = json.loads(head+tail[i:])
                                if isinstance(obj, dict) and isinstance(obj.get("usage"), dict) and parse_receipt(obj):
                                    joined.append(obj)
                            except (ValueError, RecursionError):
                                pass
                            break
                if len(joined) != 1:
                    if len(item) <= 65536 and len(parts) < 10:
                        parts.append(item)
                    continue
                item = joined[0]
                parts.clear()
                self.checks["reassembled"] += 1
            if item.get("type") == "turn.completed":
                self.checks["unidentified_cli_outputs"] += 1
                continue
            parsed = parse_receipt(item)
            if not parsed:
                continue
            channel, uid, success, nums, dur = parsed
            key = (channel, uid, success)
            if key in self.rows:
                self.checks["repeated_ids"] += 1
                if self.rows[key][1] != nums and key not in self.conflicts:
                    self.conflicts.add(key)
                    self.checks["conflicting_ids"] += 1
                continue
            self.rows[key] = (turn, nums, dur, stamp)

    def summary(self):
        stats = []
        links = defaultdict(set)
        for ch in CHANNELS:
            rows = []
            failures = conflicts = 0
            models = Counter()
            for (source, uid, ok), (turn, nums, dur, stamp) in self.rows.items():
                if source != ch:
                    continue
                code = None
                conflict = (source, uid, ok) in self.conflicts
                if conflict:
                    nums, dur = (None,) * 4, None
                if ch == AGY and ok and not conflict:
                    state, code = verify_agy(uid, nums)
                    self.checks["agy_"+state] += 1
                    if code:
                        models[str(code)] += 1
                self.evidence.append(dict(channel=ch, success=ok, conflict=conflict, ref=turn_ref(turn),
                                          received=stamp.astimezone(SH).isoformat(timespec="seconds"),
                                          seconds=dur, model_code=code,
                                          input=nums[0], output=nums[1], cache_read=nums[2], reasoning=nums[3]))
                if not ok:
                    failures += 1
                    continue
                links[turn].add(ch)
                if conflict:
                    conflicts += 1
                else:
                    rows.append((*nums, dur))
            keys = ("input", "output", "cache_read", "reasoning", "seconds")
            values = {key: round(sum(col), 3) if col and None not in col else None
                      for key, col in zip(keys, zip(*rows))}
            stats.append(dict(channel=ch, success=len(rows)+conflicts, errors=failures,
                              usage_covered=len(rows), conflicts=conflicts,
                              turns=sum(ch in s for s in links.values()),
                              model_codes=dict(models), **values))
        return stats, links

def totals(group):
    usage = {f: sum(x[f] for x in group) for f in FIELDS}
    return dict(requests=len(group), **usage, uncached=usage["input"]-usage["cached"])


def model_name(x):
    m, e = x["model"], x["effort"]
    if not isinstance(m, str) or not re.fullmatch(r"gpt-\d{1,2}(?:\.\d{1,2})?(?:-(?:sol|astra|luna|codex|mini))?", m):
        m = "未识别"
    if e not in ("minimal", "low", "medium", "high", "xhigh", "max", "ultra"):
        e = "未知档位"
    return m+" / "+e


def turn_ref(turn):
    return hashlib.sha256(turn.encode()).hexdigest()[:10]


class Activity:
    def __init__(self):
        self.pending = defaultdict(dict)
        self.approvals = {}
        self.command_turns = defaultdict(Counter)
        self.compactions = Counter()
        self.failures = set()
        self.successes = {}

    def observe(self, turn, timestamp, kind, payload):
        subtype = payload.get("type")
        if kind == "response_item" and turn is not None:
            call_id = payload.get("call_id")
            if not isinstance(call_id, str) or not call_id:
                return
            pending = self.pending[turn]
            if subtype in ("function_call", "custom_tool_call"):
                name = payload.get("name")
                tool = "other"
                if name in ("exec", "functions.exec", "functions__exec", "exec_command"):
                    tool = "exec"
                elif name in ("js", "node_repl.js", "mcp__node_repl.js", "mcp__node_repl__js"):
                    tool = "js"
                pending.setdefault((call_id, subtype), []).append([tool, timestamp, None])
            elif subtype in ("function_call_output", "custom_tool_call_output"):
                calls = pending.pop((call_id, subtype.removesuffix("_output")), [])
                if len(calls) == 1:
                    calls[0][2] = timestamp
        elif kind == "event_msg" and subtype == "raw_response_completed":
            guardian, response_id = payload.get("guardian"), payload.get("response_id")
            if isinstance(guardian, dict) and isinstance(response_id, str) and response_id:
                parent = guardian.get("parent_turn_id")
                parent = parent if isinstance(parent, str) and parent else None
                candidates = tuple(call for calls in self.pending.get(parent, {}).values()
                                   for call in calls if call[1] <= timestamp)
                self.approvals.setdefault(response_id, (parent, timestamp, candidates))
        elif kind == "compacted" and turn is not None:
            self.compactions[turn] += 1
        elif kind == "event_msg" and subtype == "item_completed":
            item = payload.get("item")
            if isinstance(item, dict) and item.get("type") == "CommandExecution":
                self._command(turn, item)

    def _command(self, turn, item):
        counts = self.command_turns[turn]
        counts["completed"] += 1
        code = item.get("exit_code")
        if type(code) is not int:
            return
        counts["failed"] += code != 0
        command, cwd = item.get("command"), item.get("cwd")
        valid_command = isinstance(command, str) or (
            isinstance(command, list) and all(isinstance(arg, str) for arg in command)
        )
        if turn is None or not valid_command or not isinstance(cwd, str) or not cwd:
            return
        digest = hashlib.sha256(json.dumps((command, cwd)).encode()).digest()
        key = (turn, digest)
        if code != 0:
            self.failures.add(key)
            return
        if key in self.failures:
            counts["retries_to_success"] += 1
            self.failures.remove(key)
        output = item.get("aggregated_output")
        if not isinstance(output, str) or not output:
            return
        key = (*key, hashlib.sha256(output.encode(errors="surrogatepass")).digest())
        current = self.compactions[turn]
        if key in self.successes:
            counts["repeated_successes"] += 1
            counts["repeats_after_compaction"] += current > self.successes[key]
        self.successes[key] = current

    def summary(self, guardian_usage):
        totals = Counter(dict(requests=0, uncached=0, first_requests=0, first_uncached=0,
                              zero_cache_requests=0, zero_cache_uncached=0,
                              unattributed_requests=0, unattributed_uncached=0))
        association = Counter(dict(temporal_exec=0, temporal_js=0, temporal_other=0,
                                   multiple_candidates=0, no_complete_pair=0))
        by_tool = Counter(dict.fromkeys(association, 0))
        turns = defaultdict(Counter)
        first = {}
        for response_id, counts in guardian_usage.items():
            parent, timestamp, candidates = self.approvals.get(response_id, (None, None, ()))
            cached = counts["cached_input_tokens"]
            uncached = counts["input_tokens"] - cached
            totals.update(dict(requests=1, uncached=uncached))
            if cached == 0:
                totals.update(dict(zero_cache_requests=1, zero_cache_uncached=uncached))
            if parent is None:
                totals.update(dict(unattributed_requests=1, unattributed_uncached=uncached))
            else:
                turns[parent].update(dict(requests=1, uncached=uncached))
                if parent not in first or timestamp < first[parent][0]:
                    first[parent] = (timestamp, uncached)
            if len(candidates) > 1:
                category = "multiple_candidates"
            elif candidates and candidates[0][2] is not None and candidates[0][2] >= timestamp:
                category = f"temporal_{candidates[0][0]}"
            else:
                category = "no_complete_pair"
            association[category] += 1
            by_tool[category] += uncached
        totals.update(dict(first_requests=len(first), first_uncached=sum(v[1] for v in first.values())))
        by_turn = sorted((dict(ref=turn_ref(turn), **counts) for turn, counts in turns.items()),
                         key=lambda row: row["ref"])
        command_fields = ("failed", "repeated_successes", "repeats_after_compaction", "retries_to_success")
        commands = Counter(dict.fromkeys(("completed", *command_fields), 0))
        command_rows = []
        for turn, counts in self.command_turns.items():
            commands.update(counts)
            if turn is not None and any(counts[field] for field in command_fields):
                command_rows.append(dict(ref=turn_ref(turn), **{field: counts[field] for field in command_fields}))
        command_rows.sort(key=lambda row: row["ref"])
        return dict(guardian=dict(totals, by_turn=by_turn, association=dict(association),
                                  tool_uncached=dict(by_tool)),
                    commands=dict(commands, by_turn=command_rows))


def context_stats(root, cuts):
    """Use the first observed request per turn. Never impute a pre-window gap."""
    first, later, intervals = {}, [], defaultdict(list)
    for index, row in enumerate(root):
        uncached = row["input"] - row["cached"]
        key = turn_ref(row["turn"])
        if key in first:
            later.append(uncached)
            continue
        gap = (row["time"]-root[index-1]["time"]).total_seconds() if index else None
        if gap is None or gap < 0:
            bucket = "unknown"
            gap = None
        else:
            bucket = next((label for limit, label in ((60,"lt1m"), (600,"lt10m"), (3600,"lt1h"))
                           if gap < limit), "ge1h")
        intervals[bucket].append(uncached)
        first[key] = dict(uncached=uncached, gap_seconds=gap, input=row["input"], cached=row["cached"])

    def aggregate(values):
        return dict(requests=len(values), uncached=sum(values),
                    median=statistics.median(values) if values else None)

    pairs = []
    for pos, ts in cuts:
        before = root[pos-1] if pos else None
        after = root[pos] if pos < len(root) else None
        pairs.append(dict(time=ts.astimezone(SH).isoformat(timespec="seconds"),
                          before_input=before["input"] if before else None,
                          after_input=after["input"] if after else None,
                          after_uncached=after["input"]-after["cached"] if after else None,
                          ref=turn_ref(after["turn"]) if after else None))
    return dict(first=aggregate([x["uncached"] for x in first.values()]),
                later=aggregate(later), by_turn=first, compactions=pairs,
                gaps={k:aggregate(intervals[k]) for k in ("lt1m","lt10m","lt1h","ge1h","unknown")})


class Processes:
    """Conservative evidence of CLI processes, independent of provider usage."""
    # Only a real execution envelope and a returned session ID count.
    cli = re.compile(r'(?:^|&&|[;(\x60]|\bsandbox-exec[^\n]*?")\s*'
                     r'(?:[\w~./-]+/)?(agy|qoder)\s+'
                     r'(?:(?:--conversation|--resume|-w)\s+\S+\s+)?--model\b', re.M)

    def __init__(self):
        self.calls = {}
        self.sessions = {}
        self.blocked = Counter()
        self.polls = {}
        self.exits = {}

    def observe(self, turn, payload):
        call_id, kind = payload.get("call_id"), payload.get("type")
        if not turn or not isinstance(call_id, str) or not call_id:
            return
        key = (turn, call_id)
        if kind in ("function_call", "custom_tool_call"):
            if payload.get("name") not in ("exec", "functions.exec", "functions__exec", "exec_command"):
                return
            src = payload.get("input", payload.get("arguments", ""))
            if not isinstance(src, str):
                return
            poll = re.match(r'^\s*text\(await tools\.write_stdin\(\{\s*session_id:\s*(\d{1,12})\b', src)
            if poll and (turn, int(poll[1])) in self.sessions:
                self.polls[key] = (turn, int(poll[1]))
                return
            # Embedded examples in documentation and search strings are not launches.
            if "tools.exec_command(" not in src and payload.get("name") != "exec_command":
                return
            if payload.get("name") == "exec_command":
                try:
                    src = json.loads(src)["cmd"]
                except (TypeError, ValueError, KeyError):
                    return
                if not isinstance(src, str):
                    return
            # Some exec calls carry the shell program as a JSON string literal.
            # Decode literal strings only. Do not evaluate tool input.
            def shell_literal(match):
                try:
                    return "\n" + json.loads(match[1]) + "\n"
                except ValueError:
                    return match[0]
            src = re.sub(r'\bcmd\s*:\s*("(?:[^"\\]|\\.)*")', shell_literal, src)
            hits = self.cli.findall(src)
            if len(hits) == 1 and not re.search(r'(?m)^\s*(?:\\?\x60){3}', src):
                self.calls[key] = AGY if hits[0] == "agy" else QODER
            return
        if kind not in ("function_call_output", "custom_tool_call_output"):
            return
        channel = self.calls.pop(key, None)
        poll = self.polls.pop(key, None)
        if not channel and not poll:
            return
        parts = payload.get("output")
        for part in parts if isinstance(parts, list) else [parts]:
            text = part.get("text") if isinstance(part, dict) else part
            if not isinstance(text, str):
                continue
            if channel and "CreateProcess" in text and "Rejected(" in text and "approval" in text:
                self.blocked[channel, turn] += 1
                continue
            try:
                data = json.loads(text)
            except (ValueError, RecursionError):
                continue
            if isinstance(data, dict) and "chunk_id" in data:
                if poll:
                    if type(data.get("exit_code")) is int:
                        self.exits[poll] = data["exit_code"]
                    return
                sid = data.get("session_id")
            elif (isinstance(data, list) and len(data) == 3 and channel == AGY
                  and isinstance(data[0], str) and data[0].startswith(("gemini-", "claude-"))):
                sid = data[1]
            else:
                continue
            if type(sid) is int and sid > 0:
                self.sessions.setdefault((turn, sid), channel)

    def summary(self, receipts):
        counts = Counter((channel, turn) for (turn, _), channel in self.sessions.items())
        ended = Counter((self.sessions[key], key[0]) for key in self.exits)
        complete = Counter((key[0], row[0]) for key, row in receipts.rows.items())
        rows = []
        for channel, turn in sorted(set(counts) | set(complete) | set(self.blocked)):
            rows.append(dict(channel=channel, ref=turn_ref(turn), process_ids=counts[channel, turn],
                             exits=ended[channel, turn], blocked=self.blocked[channel, turn], usage_receipts=complete[channel, turn]))
        return rows


def weekly(end, *, ledger=None, since=None):
    if since is not None and (since.utcoffset() is None or end.utcoffset() is None):
        raise ValueError("The audit requires an offset-aware window")
    end = end.astimezone(SH)
    if since is None:
        start = end.replace(hour=0, minute=0, second=0, microsecond=0)-timedelta(days=end.weekday())
        if start == end:
            start -= timedelta(days=7)
    else:
        start = since.astimezone(SH)
        if start >= end:
            raise ValueError("The audit requires an increasing window")
    receipts = Receipts()
    own = ledger is None
    if own:
        ledger = Ledger()
    data = collect(start, end, receipts.receive, ledger=ledger)
    external, links = receipts.summary()
    checks, durations = data["coverage"], data["durations"]
    by_role, models, days, turns = (defaultdict(list) for _ in range(4))
    for x in data["records"]:
        role = x["role"]
        by_role[role].append(x)
        models[(role, model_name(x))].append(x)
        days[(x["time"].astimezone(SH).date().isoformat(), role)].append(x)
        if x["root_turn"]:
            turns[x["root_turn"]].append(x)
    roles = {key: totals(by_role[key]) for key in ("root", "worker")}
    roles["guardian"] = {name: checks["guardian_"+name] for name in (*FIELDS, "requests")}
    roles["guardian"]["uncached"] = roles["guardian"]["input"]-roles["guardian"]["cached"]
    detail = []
    for turn, group in turns.items():
        root = [x for x in group if x["role"] == "root"]
        workers = [x for x in group if x["role"] == "worker"]
        stamp = min(x["time"] for x in group).astimezone(SH)
        detail.append(dict(ref=turn_ref(turn),
                           first_usage=stamp.isoformat(timespec="seconds"),
                           seconds=durations.get(turn), root=totals(root), worker=totals(workers),
                           workers=len({x["thread"] for x in workers}), external=sorted(links[turn])))
    checks.update(receipts.checks)
    return dict(start=start.isoformat(), end=end.isoformat(), scope="workflow-root+direct-workers",
                roles=roles, receipts=receipts.evidence, root_turns=len({x["turn"] for x in by_role["root"]}),
                workers=len({x["thread"] for x in by_role["worker"]}),
                median_seconds=round(statistics.median(durations.values()), 3) if durations else None,
                timed_turns=len(durations), external=external, coverage=checks,
                models=[dict(role=k[0], model=k[1], **totals(v)) for k,v in sorted(models.items())],
                daily=[dict(date=k[0], role=k[1], **totals(v)) for k,v in sorted(days.items())],
                turns=detail, schema_version=3, **({"ledger":ledger.summary()} if own else {}), diagnostics=dict(
                    **data["activity"], context=context_stats(by_role["root"], data["cuts"]),
                    channels=data["processes"].summary(receipts)))


def fmt(n):
    return "—" if n is None else f"{n:,}"


def ratio(n, d):
    return f"{n/d:.2%}" if d else "—"


def markdown(report):
    start, end = (_audit_time(report[k]) for k in ("start", "end"))
    last = end - timedelta(microseconds=1)
    crosses_week = start.isocalendar()[:2] != last.isocalendar()[:2]
    period = f"{start:%Y-%m-%d} 至 {end:%Y-%m-%d}" if crosses_week else f"{start:%G-W%V}"
    start_precision = "auto" if start.second or start.microsecond else "minutes"
    start_text = start.replace(tzinfo=None).isoformat(sep=" ", timespec=start_precision)
    end_text = end.replace(tzinfo=None).isoformat(sep=" ")
    c = Counter(report["coverage"])
    roles = report["roles"]
    root, worker, guardian = (roles[k] for k in ("root", "worker", "guardian"))
    titles = {"root":"主会话", "worker":"原生子 Agent", "guardian":"自动审批"}
    linked = [t for t in report["turns"] if t["external"] or t["workers"]]
    top = sorted(report["turns"], key=lambda t:t["root"]["uncached"], reverse=True)[:5]
    concentration = sum(t["root"]["uncached"] for t in top)
    d = report["diagnostics"]
    context, g, commands = d["context"], d["guardian"], d["commands"]
    first, later = context["first"], context["later"]
    first_top = sum(context["by_turn"][t["ref"]]["uncached"] for t in top if t["ref"] in context["by_turn"])
    out = [
        f"# 工作流周报 · {period} · 第三版",
        f"上海时间 {start_text} 至 {end_text} 前。仅统计当前工作流会话、直属子 Agent 和主会话工具回执。",
        "## 窗口观察" if crosses_week else "## 本周观察",
        f"主会话有 {report['root_turns']} 个回合产生用量，共 {fmt(root['requests'])} 次请求。"
        f"输入中 {ratio(root['cached'], root['input'])} 命中缓存，未缓存输入为 **{fmt(root['uncached'])}**，输出为 **{fmt(root['output'])}**。",
        f"未缓存输入最多的 {len(top)} 个回合占主会话未缓存输入的 **{ratio(concentration, root['uncached'])}**。"
        f"其中 **{ratio(first_top, concentration)}** 发生在各回合的窗口内首条请求。",
        f"{report['workers']} 个直属子 Agent 和成功的外部回执合计关联 {len(linked)} 个主回合，重叠只计一次。"
        f"完整主回合耗时中位数为 {fmt(report['median_seconds'])} 秒（{report['timed_turns']} 个样本）。",
        f"自动审批未缓存输入相当于主会话的 **{ratio(guardian['uncached'], root['uncached'])}**。"
        "评估上下文负担时，建议分开看缓存、未缓存输入和输出。各渠道计量口径不同，本报告不换算费用或订阅额度。",
        "## 1 · 上下文开销",
    ]
    def table(headers, rows):
        out.append("\n".join(["| "+" | ".join(headers)+" |",
                              "| "+" | ".join(["---"]*len(headers))+" |"]+
                             ["| "+" | ".join(row)+" |" for row in rows]))
    def token_table(items):
        cols = ("requests","input","cached","uncached","output","reasoning","total")
        table(["来源","请求","输入","其中缓存","未缓存输入","输出","其中推理","总 Token"],
              [[name]+[fmt(x[k]) for k in cols] for name,x in items])
    table(["请求位置","次数","未缓存输入","占主会话比例","单次中位数"],
          [[label,fmt(x["requests"]),fmt(x["uncached"]),ratio(x["uncached"],root["uncached"]),fmt(x["median"])]
           for label,x in (("每回合窗口内首条",first),("同回合后续",later))])
    gaps = context["gaps"]
    table(["首条请求与上一条主请求的间隔","回合数","未缓存输入","单次中位数"],
          [[label,fmt(gaps[key]["requests"]),fmt(gaps[key]["uncached"]),fmt(gaps[key]["median"])]
           for key,label in (("lt1m","不足 1 分钟"),("lt10m","1 至不足 10 分钟"),
                             ("lt1h","10 至不足 60 分钟"),("ge1h","至少 1 小时"),("unknown","间隔未知"))])
    if gaps["ge1h"]["requests"]:
        out.append(f"间隔至少一小时的首条请求占主会话未缓存输入的 **{ratio(gaps['ge1h']['uncached'], root['uncached'])}**。"
                   "复盘时先确认这些任务是否仍需完整历史。")
    out.append("间隔按用量事件时间计算。跨周回合取窗口内第一条。间隔和缓存的相关性可用于筛选复盘样本，缓存失效原因仍待验证。")
    if context["compactions"]:
        out.append("### 上下文压缩前后的相邻请求")
        table(["压缩时间","后续回合编号","压缩前输入","压缩后输入","压缩后未缓存输入"],
              [[_audit_time(x["time"]).strftime("%m-%d %H:%M:%S"),x["ref"] or "—",
                fmt(x["before_input"]),fmt(x["after_input"]),fmt(x["after_uncached"])]
               for x in context["compactions"]])
        out.append("相邻请求已包含在主会话用量中。表内数字表示请求输入，压缩操作本身的费用未知。")
    assoc = g["association"]
    matched = sum(assoc[k] for k in ("temporal_exec","temporal_js","temporal_other"))
    out.extend(["## 2 · 自动审批和重复执行",
                f"主会话的 {g['requests']} 条审批用量中，{matched} 条落在唯一一对工具请求与返回之间。"
                "按父回合统计，工具时间重叠仅供定位。"])
    table(["审批期间的工具","条数","审批未缓存输入","占比"],
          [[label, fmt(assoc[k]), fmt(g["tool_uncached"][k]),ratio(g["tool_uncached"][k],g["uncached"])]
           for k,label in (("temporal_exec","执行工具"),("temporal_js","JS 工具"),("temporal_other","其他"),
                           ("multiple_candidates","多个候选"),("no_complete_pair","缺少配对")) if assoc[k]])
    table(["审批观察项（可重叠）","条数","未缓存输入","占审批未缓存输入"],
          [[label,fmt(g[key+"_requests"]),fmt(g[key+"_uncached"]),ratio(g[key+"_uncached"],g["uncached"])]
           for label,key in (("各回合首次","first"),("缓存读取为零","zero_cache"),("父回合未知","unattributed"))])
    times = {t["ref"]:_audit_time(t["first_usage"]).strftime("%m-%d %H:%M:%S") for t in report["turns"]}
    if g["by_turn"]:
        table(["回合首条记录时间","审批开销前五的回合","审批条数","审批未缓存输入"],
              [[times.get(x["ref"],"—"), x["ref"],fmt(x["requests"]),fmt(x["uncached"])]
               for x in sorted(g["by_turn"],key=lambda x:-x["uncached"])[:5]])
    out.append(f"已结束命令 {commands['completed']} 条，非零退出 {commands['failed']} 条。"
               f"同回合、同目录、相同命令失败后成功 {commands['retries_to_success']} 次。"
               f"成功命令及非空输出完全重复 {commands['repeated_successes']} 次，"
               f"其中跨压缩 {commands['repeats_after_compaction']} 次。"
               "搜索未命中也可能非零退出，调整参数后的重试不计入完全相同命令。")
    repeats = [x for x in commands["by_turn"] if x["repeated_successes"] or x["retries_to_success"]]
    if repeats:
        table(["回合编号","相同命令失败后成功","成功且输出相同","其中跨压缩"],
              [[x["ref"],fmt(x["retries_to_success"]),fmt(x["repeated_successes"]),
                fmt(x["repeats_after_compaction"])] for x in repeats])
    out.append("## 3 · 委派执行证据")
    rows = []
    for ch in (AGY,QODER):
        seq = [x for x in d["channels"] if x["channel"] == ch]
        rows.append([ch]+[fmt(sum(x[key] for x in seq)) for key in
                           ("process_ids","exits","blocked","usage_receipts")])
    table(["渠道","可直接识别的启动进程","可直接配对的退出码","明确审批拒绝","完整回执（含错误）"],rows)
    out.append("各列是独立证据。启动需要工具返回进程标识，退出码仅识别直接轮询。"
               "封装调用和并行轮询可能只保留最终回执。进程结束、用量完整、产出采用分别判断。")
    gaps = [x for x in d["channels"] if x["blocked"] or
            (x["channel"] in (AGY,QODER) and x["process_ids"] != x["usage_receipts"])]
    if gaps:
        table(["回合编号","渠道","进程","退出码记录","审批拒绝","完整回执"],
              [[x["ref"],x["channel"],fmt(x["process_ids"]),fmt(x["exits"]),
                fmt(x["blocked"]),fmt(x["usage_receipts"])] for x in gaps])
    out.append("## Codex 用量明细")
    token_table([(titles[k], v) for k,v in roles.items()])
    out.append("### 按模型和推理档位")
    token_table([(titles[x["role"]]+" · "+x["model"], x) for x in report["models"]])
    out.append("### 按用量记录日期")
    token_table([(x["date"][5:]+" · "+titles[x["role"]], x) for x in report["daily"]])
    out.append("## 外部回执")
    table(["渠道","成功回执","可计用量","错误回执","成功关联回合","输入","输出","缓存读取","累计秒数"],
          [[x["channel"], str(x["success"]) if x["success"] else "未见完整成功回执", str(x["usage_covered"]),
            str(x["errors"]) if x["success"] or x["errors"] else "—",
            str(x["turns"]) if x["success"] else "—"]+
           [fmt(x.get(k)) for k in ("input","output","cache_read","seconds")] for x in report["external"]])
    out.extend([
        "用量和耗时仅汇总无用量冲突的成功回执。同一标识的错误与成功分别计数，重试可出现两种状态。"
        "CLI 缓存读取按原字段单列，耗时可能并行。未见回执时，实际调用量未知。",
        f"Antigravity CLI 有 {c['agy_verified']} 条成功回执与同标识的本地生成记录逐字段一致，"
        f"{c['agy_mismatch']} 条不一致，{c['agy_unavailable']} 条无法核对。"
        "生成记录只用于交叉核对。独立桌面会话不在本次范围内。",
    ])
    if report["receipts"]:
        out.append("### 回执明细")
        table(["收到时间","主回合编号","渠道","状态","本地模型编号","输入","输出","秒数"],
              [[_audit_time(r["received"]).strftime("%m-%d %H:%M:%S"),r["ref"],r["channel"],
                "成功" if r["success"] else "错误",str(r["model_code"] or "—"),
                fmt(r["input"]),fmt(r["output"]),fmt(round(r["seconds"],2) if r["seconds"] is not None else None)]
               for r in sorted(report["receipts"],key=lambda r:r["received"])])
        out.append("模型编号来自核对成功的 CLI 生成记录，保留原编号以免误判实际型号。")
    out.extend([
        "## 可回看的回合",
        "按主会话未缓存输入选取前五个回合。时间为窗口内首次用量记录时间，短编号为回合标识的摘要。",
    ])
    def turn_table(rows):
        table(["上海时间","编号","主请求","首条未缓存","主未缓存输入","主输出","主耗时（秒）","子 Agent 总 Token","成功回执渠道"],
              [[_audit_time(t["first_usage"]).strftime("%m-%d %H:%M:%S"),t["ref"],
                fmt(t["root"]["requests"]),fmt(context["by_turn"].get(t["ref"],{}).get("uncached")),fmt(t["root"]["uncached"]),fmt(t["root"]["output"]),
                fmt(t["seconds"]),fmt(t["worker"]["total"]) if t["workers"] else "—",
                "、".join(t["external"]) or "—"] for t in rows])
    turn_table(top)
    if linked:
        out.append("### 有直属子 Agent 用量或成功外部回执的回合")
        turn_table(linked)
    out.extend([
        "## 数据核对与缺口",
        f"- 主会话 {c['matched_root_turn_usage']}/{c['complete_root_turns']}、"
        f"子 Agent {c['matched_worker_turn_usage']}/{c['complete_worker_turns']} 个完整回合逐项对账一致。"
        f"主会话另有 {c['boundary_root_turns']} 个跨周起点完成、{c['aborted_root_turns']} 个取消、"
        f"{c['open_root_turns']} 个未结束。只计窗口内请求，耗时限完整回合。\n"
        f"- 已读 {c['worker_rollouts_read']} 个窗口内直属子会话。缺失或归属无效 {c['missing_worker_rollouts']+c['invalid_worker_rollouts']+c['missing_worker_index']} 个，"
        f"未关联主回合的子请求 {c['unattributed_worker_records']} 条。另有 {c['expired_workers']} 个周前结束的子会话已排除。\n"
        f"- Codex 用量按会话与响应 ID 去重，重复 {c['duplicate_usage_records']} 条，异常用量 {c['malformed_usage_records']} 条，"
        f"不可解析事件 {c['unreadable_rollout_events']} 条，模型从回合上下文补齐 {c['model_inferred_records']} 条。\n"
        f"- 检查 {c['root_tool_outputs']} 条工具输出。精确拼合 {c['reassembled']} 条回执，"
        f"重复标识 {c['repeated_ids']} 条，其中用量冲突 {c['conflicting_ids']} 条，冲突标识按状态计次，用量与耗时不计入合计。"
        f"另有 {c['unidentified_cli_outputs']} 条缺少可去重标识的 turn.completed 输出未计入。\n"
        "- 回合按用户交互划分，一个开发任务可跨多个回合。仅凭这些数据无法判定应派未派、交付质量或节省额度。",
    ])
    if "ledger" in report:
        out.append(ledger_md(report["ledger"]))
    return "\n\n".join(out)


_LEDGER_AGY_JSON = re.compile(
    rf'^\{{\s*"conversation_id"\s*:\s*"({_AUDIT_UUID})"\s*,'
    r'\s*"status"\s*:\s*"SUCCESS"\s*,'
    r'(?:\s*"duration_seconds"\s*:\s*(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?\s*,)?'
    r'\s*"response"\s*:\s*'
    r'(?=$|["{\[0-9-]|true\b|false\b|null\b)'
)
_LEDGER_AGY_LINE = re.compile(rf"SUCCESS[ \t]+({_AUDIT_UUID})(?:[ \t]+.*)?")
_LEDGER_FENCE = re.compile(r"(`{3,}|~{3,})")


def _ledger_outputs(value, depth=0):
    """Unwrap output transport and exclude fenced examples before parsing lines."""
    if depth > 6:
        return
    if isinstance(value, list):
        for item in value:
            yield from _ledger_outputs(item, depth+1)
    elif isinstance(value, dict):
        if isinstance(value.get("usage"), dict):
            yield value
        elif value.get("type") in ("input_text", "output_text", "text"):
            yield from _ledger_outputs(value.get("text"), depth+1)
        elif "chunk_id" in value or "exit_code" in value:
            yield from _ledger_outputs(value.get("output"), depth+1)
        elif "conversation_id" in value:
            yield value
    elif isinstance(value, str):
        try:
            decoded = json.loads(value)
        except (ValueError, RecursionError):
            fence = None
            for raw_line in value.splitlines():
                line = raw_line.strip()
                marker = _LEDGER_FENCE.match(line)
                if marker:
                    run = marker[0]
                    if fence is None:
                        fence = run
                    elif run.startswith(fence) and not line[len(run):]:
                        fence = None
                    continue
                if fence is not None or raw_line.startswith(("    ", "\t")) or not line:
                    continue
                if line.startswith("{") and line.endswith("}"):
                    try:
                        decoded_line = json.loads(line)
                    except (ValueError, RecursionError):
                        pass
                    else:
                        yield from _ledger_outputs(decoded_line, depth+1)
                        continue
                yield line
        else:
            if isinstance(decoded, (list, dict)):
                yield from _ledger_outputs(decoded, depth+1)


def _ledger_short_agy(item):
    if isinstance(item, dict):
        uid = item.get("conversation_id")
        if (isinstance(uid, str) and re.fullmatch(_AUDIT_UUID, uid)
                and item.get("status") == "SUCCESS" and "response" in item):
            return uid
    else:
        match = _LEDGER_AGY_LINE.fullmatch(item) or _LEDGER_AGY_JSON.match(item)
        if match:
            return match[1]
    return None


class Ledger:
    """Aggregate receipt evidence from authorized tool outputs without external lookups."""

    def __init__(self):
        self._collector = Receipts()
        self._entries = {}

    def observe(self, scope, timestamp, payload):
        if not scope:
            return
        observed = set()
        for item in _ledger_outputs(payload.get("output")):
            self._collector.receive(scope, timestamp, {"output": item})
            if not self._collector.rows:
                uid = _ledger_short_agy(item)
                if uid:
                    key = (AGY, uid)
                    observed.add(key)
                    self._entry(key)["success"] = True
                continue
            for (channel, uid, success), (_, usage, _, _) in self._collector.rows.items():
                key = (channel, uid)
                observed.add(key)
                entry = self._entry(key)
                entry["full"] = True
                if success:
                    entry["success"] = True
                    entry["usage"].add(usage)
                else:
                    entry["error"] = True
            self._collector.rows.clear()
            self._collector.conflicts.clear()

        for key in observed:
            entry = self._entries[key]
            seen = entry["scopes"]
            seen[scope] = min(seen.get(scope,timestamp), timestamp)
            entry["observations"] += 1

    def _entry(self, key):
        return self._entries.setdefault(key, dict(
            full=False, success=False, error=False, usage=set(), scopes={}, observations=0,
        ))

    def summary(self):
        channels, shared, sources = [], [], Counter()
        for channel in CHANNELS:
            entries = []
            for (source, uid), entry in self._entries.items():
                if source != channel:
                    continue
                entries.append(entry)
                for sc in entry["scopes"]:
                    sources[(sc,channel)] += 1
                if len(entry["scopes"]) > 1:
                    ref = hashlib.sha256(f"{channel}\0{uid}".encode()).hexdigest()[:12]
                    shared.append(dict(channel=channel, ref=ref, scopes=sorted(entry["scopes"],
                                       key=lambda sc:(entry["scopes"][sc],sc))))

            usage = [next(iter(row["usage"])) for row in entries if len(row["usage"]) == 1]
            full = sum(row["full"] for row in entries)
            channels.append(dict(
                channel=channel, unique=len(entries), success=sum(row["success"] for row in entries),
                errors=sum(row["error"] for row in entries), full=full, short_only=len(entries)-full,
                conflicts=sum(len(row["usage"]) > 1 for row in entries), usage_covered=len(usage),
                input=sum(row[0] for row in usage) if usage else None,
                output=sum(row[1] for row in usage) if usage else None,
                cross_scope=sum(len(row["scopes"]) > 1 for row in entries),
                repeated=sum(row["observations"] > 1 for row in entries),
            ))
        shared.sort(key=lambda row: (row["channel"], row["ref"]))
        return dict(channels=channels, shared=shared, sources=[
            dict(scope=sc,channel=ch,ids=num) for (sc,ch),num in sorted(sources.items())])


KINDS = dict(build="构建", review="审查", development="开发", verification="验证",
             fix="修复", migration="迁移", design="设计", research="调研", goal="长任务收尾")


def load_samples(path):
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or set(manifest) != {"workflow_as_of","samples"}:
        raise ValueError("Missing explicit scope")
    end = _audit_time(manifest["workflow_as_of"])
    if not isinstance(manifest["samples"], list) or not manifest["samples"]:
        raise ValueError("No selected turns")
    seen = set()
    for task in manifest["samples"]:
        if (not isinstance(task, dict) or set(task) != {"project","root","turn","kind","start","end"}
                or not all(isinstance(v,str) for v in task.values())
                or not re.fullmatch("[A-Za-z][A-Za-z0-9_-]{0,18}",task["project"])
                or task["kind"] not in KINDS or task["root"] == ROOT
                or not all(re.fullmatch(_AUDIT_UUID,task[k]) for k in ("root","turn"))
                or task["turn"] in seen):
            raise ValueError("Invalid or duplicate sample")
        seen.add(task["turn"])
        task["start"],task["end"] = (_audit_time(task[k]) for k in ("start","end"))
        if not timedelta(0) < task["end"] - task["start"] <= timedelta(days=7):
            raise ValueError("Invalid turn bounds")
    return end, manifest["samples"]


def sample_metrics(task, ledger):
    root, turn = task["root"], task["turn"]
    rc = Receipts()
    data = collect(task["start"],task["end"],rc.receive,root=root,focus=turn,ledger=ledger)
    c = data["coverage"]
    if c["complete_root_turns"] != 1 or c["matched_root_turn_usage"] != 1:
        raise ValueError("Selected turn did not reconcile")
    main = [x for x in data["records"] if x["role"]=="root"]
    agents = [x for x in data["records"] if x["role"]=="worker"]
    cuts = sorted({i for i,_ in data["cuts"] if i < len(main)})
    procs = data["processes"].summary(rc)
    return dict(project=task["project"],thread_ref=turn_ref(root),kind=task["kind"],ref=turn_ref(turn),
                start=task["start"].astimezone(SH).isoformat(timespec="seconds"),
                end=task["end"].astimezone(SH).isoformat(timespec="seconds"),
                seconds=data["durations"].get(turn),root=totals(main),worker=totals(agents),
                workers=len({x["thread"] for x in agents}),
                worker_models=dict(Counter(model_name(x) for x in agents)),
                root_models=dict(Counter(model_name(x) for x in main)),
                first=main[0]["input"]-main[0]["cached"],
                post=sum(main[i]["input"]-main[i]["cached"] for i in cuts),
                cuts=len(data["cuts"]),guardian=data["activity"]["guardian"],
                commands=data["activity"]["commands"],processes=procs,
                coverage={key:c[key] for key in ("matched_root_turn_usage","missing_worker_index",
                          "invalid_worker_rollouts","missing_worker_rollouts","unreadable_rollout_events",
                          "malformed_usage_records","unattributed_worker_records","duplicate_usage_records")})


def group_metrics(group):
    return dict(count=len(group), root=sum(x["root"]["uncached"] for x in group),
                worker=sum(x["worker"]["uncached"] for x in group),
                guardian=sum(x["guardian"]["uncached"] for x in group),
                first=sum(x["first"] for x in group),post=sum(x["post"] for x in group),
                workers=sum(x["workers"] for x in group), cuts=sum(x["cuts"] for x in group))


def watchlist(rows):
    picks = []
    for key,metric in [("首条请求",lambda x:x["first"]),("压缩后首条请求",lambda x:x["post"]),
                       ("主回合审批",lambda x:x["guardian"]["uncached"]),
                       ("重复命令",lambda x:x["commands"]["repeated_successes"])]:
        winner = max(rows,key=metric)
        if metric(winner) and (key!="首条请求" or metric(winner) > winner["post"]):
            picks.append(dict(signal=key,ref=winner["ref"],value=metric(winner)))
    for x in rows:
        if any(x["coverage"][k] for k in x["coverage"] if k not in
               ("matched_root_turn_usage","duplicate_usage_records","missing_worker_index")):
            picks.append(dict(signal="用量覆盖缺口",ref=x["ref"],value=None))
        for ch in x["processes"]:
            if ch["blocked"] or ch["process_ids"] > ch.get("observed_ids",0):
                picks.append(dict(signal=ch["channel"]+" 启动与回执待查",ref=x["ref"],value=None))
    return picks


def replay(path):
    end, samples = load_samples(path)
    ledger = Ledger()
    workflow = weekly(end,ledger=ledger)
    rows = [sample_metrics(task,ledger) for task in samples]
    book = ledger.summary()
    for task in rows:
        by_channel = {x["channel"]:x for x in task["processes"]}
        for observed in book["sources"]:
            if observed["scope"] == task["ref"]+"/R":
                ch = observed["channel"]
                row = by_channel.setdefault(ch,dict(channel=ch,ref=task["ref"],process_ids=0,
                                                     exits=0,blocked=0,usage_receipts=0))
                row["observed_ids"] = observed["ids"]
        task["processes"] = list(by_channel.values())
    groups = []
    flags = []
    for project in sorted({x["project"] for x in rows}):
        project_rows = [x for x in rows if x["project"]==project]
        for label,block in (("常规样本",[x for x in project_rows if x["kind"]!="goal"]),
                            ("长任务收尾",[x for x in project_rows if x["kind"]=="goal"])):
            if block:
                groups.append(dict(project=project,label=label,**group_metrics(block)))
                flags.extend(dict(project=project,group=label,**x) for x in watchlist(block))
        for kind in sorted({x["kind"] for x in project_rows} - {"goal"}):
            groups.append(dict(project=project,label=KINDS[kind],**group_metrics(
                [x for x in project_rows if x["kind"]==kind])))
    missing = {x["thread_ref"]:x["coverage"]["missing_worker_index"] for x in rows
               if x["coverage"]["missing_worker_index"]}
    return dict(schema_version=3,scope="explicit-samples",workflow=workflow,missing_index_by_thread=missing,
                samples=rows,groups=groups,watchlist=flags,ledger=book)


def _table(head,rows):
    return "\n".join("| "+" | ".join(row)+" |" for row in [head,["---"]*len(head),*rows])


def ledger_md(result):
    out = ["## 外部回执去重",
           "按渠道和原始标识去重。首次出现只说明看到了回执。重复出现按引用线索处理，无法用回执数量直接推算新调用次数。"]
    out.append(_table(["渠道","唯一标识","成功","错误","仅简化","可计用量","跨来源","冲突","输入","输出"],
        [[r["channel"]]+[fmt(r[k]) for k in ("unique","success","errors","short_only","usage_covered",
         "cross_scope","conflicts","input","output")] for r in result["channels"]]))
    out.append("成功与错误状态可共享标识。用量只计无冲突的完整成功回执，缺证显示为 —。未见回执的渠道实际使用量未知。")
    if result["shared"]:
        out.append(_table(["渠道","回执摘要","见于以下回合和执行者"],
                   [[x["channel"],x["ref"],"、".join(x["scopes"])] for x in result["shared"]]))
        out.append("R 表示主会话，W 表示直属子 Agent。相同标识只计一次，来源按首次观测时间排列。")
    return "\n\n".join(out)


def model_groups(rows):
    for project in sorted({x["project"] for x in rows}):
        for large in (False,True):
            group = [x for x in rows if x["project"]==project and (x["kind"]=="goal")==large]
            if not group:
                continue
            def names(key):
                counts = Counter()
                for row in group:
                    counts.update(row[key])
                return "、".join(f"{k} × {v}" for k,v in counts.most_common()) or "未见"
            yield dict(project=project,label="长任务收尾" if large else "常规样本",
                       main=names("root_models"),worker=names("worker_models"))


def replay_markdown(r):
    rows, w = r["samples"],r["workflow"]
    ctx = w["diagnostics"]["context"]
    cuts = {x["time"]:x for x in ctx["compactions"]}
    wr = w["roles"]["root"]["uncached"]
    start = min(_audit_time(x["start"]) for x in rows)
    end = max(_audit_time(x["end"]) for x in rows)
    out = [f"# 工作流与工程样本回放 · {end:%Y-%m-%d} · 第三版",
           f"上海时间。工作流窗口 {_audit_time(w['start']):%m-%d %H:%M} 至 {_audit_time(w['end']):%m-%d %H:%M:%S} 前。"
           f"工程样本分布在 {start:%m-%d %H:%M} 至 {end:%m-%d %H:%M}，"
           f"共 {len(rows)} 个已完成回合。每个主回合都已用末次用量汇总对账。",
           "## 开销集中在哪里",
           "下表统计未缓存输入 Token。首条及压缩后首条的占比以各组主会话为分母。"
           "常规样本包含下方各类明细，长任务收尾单列。"]
    def line(label,n,total,first,post,worker,guard):
        return [label,fmt(n),fmt(total),ratio(first,total),ratio(post,total),fmt(worker),fmt(guard)]
    out.append(_table(["分组","回合","主会话","首条占比","压缩后占比","直属子 Agent","主回合审批"],
        [line("工作流维护",w["root_turns"],wr,ctx["first"]["uncached"],
              sum(x["after_uncached"] or 0 for x in cuts.values()),w["roles"]["worker"]["uncached"],
              w["diagnostics"]["guardian"]["uncached"])]
        +[line(x["project"]+" · "+x["label"],x["count"],x["root"],x["first"],x["post"],
               x["worker"],x["guardian"]) for x in r["groups"]]))
    out.append("压缩后统计相邻请求的输入，未估算压缩本身的费用。不同项目、任务类型与阶段分开比较。")
    out.extend(["## 工程回合明细",
        _table(["开始","项目与类型","回合摘要","耗时（分）","主会话","子 Agent 数","子 Agent","审批","压缩次数"],
        [[_audit_time(x["start"]).strftime("%m-%d %H:%M"),x["project"]+" · "+KINDS[x["kind"]],x["ref"],
          fmt(round(x["seconds"]/60,1)) if x["seconds"] is not None else "—",fmt(x["root"]["uncached"]),
          fmt(x["workers"]),fmt(x["worker"]["uncached"]),fmt(x["guardian"]["uncached"]),fmt(x["cuts"])] for x in rows]),
        "审批为日志可见数。时间重叠的任务不累加耗时。样本类型来自授权清单，统计只覆盖选定回合及能直接关联的子任务。",
        "## 工程样本中的模型分工",
        _table(["项目","类型","主模型及请求数","子模型及请求数"],
           [[x["project"], x["label"], x["main"], x["worker"]] for x in model_groups(rows)]),
        "## 优先回看",
        "优先列出每组开销峰值、重复命令和进程多于可见回执标识的回合。首条开销低于该回合压缩后开销时省略。排名仅用于抽样。",
        _table(["组别","回合摘要","观察项","未缓存输入或重复次数"],
          [[x["project"]+" · "+x["group"],x["ref"],x["signal"],fmt(x["value"])] for x in r["watchlist"]]),
        "## 从启动到结果",
        "启动进程按工具返回的进程标识确认。下表只列主回合直接证据，回执标识含简化记录，可能来自历史材料。"
        "封装命令可能缺少直接启动记录。交付物采用情况需单独核对。",
        _table(["回合摘要","渠道","可识别进程","配对退出码","审批拒绝","可见标识","完整回执"],
         [[x["ref"],v["channel"],fmt(v["process_ids"]),fmt(v["exits"]),fmt(v["blocked"]),fmt(v.get("observed_ids",0)),fmt(v["usage_receipts"])]
          for x in rows for v in x["processes"]]), ledger_md(r["ledger"])])
    if r["missing_index_by_thread"]:
        out.extend(["## 覆盖缺口","、".join(f"主会话 {k} 有 {v} 条子会话关系缺少索引" for k,v in
                   r["missing_index_by_thread"].items())+"。无法确认它们是否落在选定回合内，未计入用量。每个主会话仅列一次。"])
    return "\n\n".join(out)


_GEMINI_USAGE_FIELDS = ("input_tokens", "cache_read_tokens", "output_tokens")
_GEMINI_SOURCES = ("user", "scheduled", "recovery", "unknown")
_GEMINI_SYSTEM_WRAPPER = (
    "The following is a <SYSTEM_MESSAGE> not actually sent by the user. "
    "It is provided by the system as important information to pay attention to.\n\n<SYSTEM_MESSAGE>\n"
)
_GEMINI_TASK_ID = rf"{_AUDIT_UUID}/task-[0-9]+"
_GEMINI_MESSAGE_HEADER = re.compile(
    rf"\[Message\] timestamp=\S+ sender=(system|{_GEMINI_TASK_ID}) "
    r"priority=MESSAGE(?:_PRIORITY_(?:HIGH|NORMAL|LOW))? content="
)
_GEMINI_TASK_RECEIPT = re.compile(
    rf"Created At: [^\r\n]+\nTool is running as a background task with task id: ({_GEMINI_TASK_ID})(?:\n|$)"
)
_GEMINI_ORCHESTRATION_TOOLS = {
    "enter_plan_mode", "exit_plan_mode", "invoke_subagent", "send_message", "manage_task",
}
_GEMINI_TOOLS = {
    "read_file", "run_command", "edit_file", "update_steps", "update_focus",
    "write_file", "schedule",
} | _GEMINI_ORCHESTRATION_TOOLS
_GEMINI_MODEL = re.compile(
    r"claude-(?:opus|sonnet|haiku)-[0-9]{1,2}(?:[.-][0-9]{1,2})?"
    r"(?:-[0-9]{8})?(?:-(?:low|medium|high|max|thinking))?"
    r"|gemini-[0-9]{1,2}(?:\.[0-9]{1,2})?-(?:pro|flash(?:-lite)?|carbon|neon|helium|hydrogen)"
    r"(?:-(?:low|medium|high|xhigh|thinking|preview|latest))?(?:-[0-9]{2}-[0-9]{2})?"
    r"|gemini-helium-(?:low|medium|high|xhigh)"
)


def _gemini_system_signal(step):
    content = step.get("content")
    if step.get("source") != "SYSTEM" or not isinstance(content, str):
        return "unknown"
    content = content.removeprefix(_GEMINI_SYSTEM_WRAPPER)
    if content.startswith(("Reminder: work efficiently.", "Plan mode is off:", "[plan review] Plan mode is on:")):
        return "current"
    message = _GEMINI_MESSAGE_HEADER.match(content)
    if message is None:
        return "unknown"
    sender = message[1]
    if sender == "system" and content.startswith((
        "[Notice] All your background tasks have been stopped due to server restart.",
        "[Notice] All your subagents and background tasks have been stopped due to server restart.",
    ), message.end()):
        return "recovery"
    return sender if sender != "system" else "unknown"


def _gemini_background_task(step):
    content = step.get("content")
    truncated_fields = step.get("truncated_fields", [])
    if (step.get("status") == "RUNNING" and step.get("source") == "MODEL"
            and isinstance(content, str) and isinstance(truncated_fields, list)
            and "content" not in truncated_fields):
        receipt = _GEMINI_TASK_RECEIPT.match(content)
        if receipt is not None:
            return receipt[1]
    return None


def _gemini_task_source(call):
    if call["name"] == "run_command":
        return "current"
    args = call.get("args")
    if call["name"] == "schedule" and isinstance(args, dict):
        cron, duration = args.get("CronExpression"), args.get("DurationSeconds")
        if isinstance(cron, str) and cron.strip() and duration is None:
            return "scheduled"
        if cron is None and duration is not None:
            return "current"
    return "unknown"


def _gemini_read_range(args):
    """Normalize optional decimal bounds. Return None for an invalid range."""
    bounds = []
    for name in ("StartLine", "EndLine"):
        bound = args.get(name)
        if type(bound) is int and bound >= 0:
            bound = str(bound)
        elif bound is not None:
            if not isinstance(bound, str) or not re.fullmatch(r"[0-9]+", bound):
                return None
            bound = bound.lstrip("0") or "0"
        bounds.append(bound)
    start, end = bounds
    # Normalized decimal strings sort numerically by length first.
    if start is not None and end is not None and (len(start), start) > (len(end), end):
        return None
    return start, end


@dataclass
class _GeminiEvent:
    created_at: datetime
    index: int
    turn: int
    kind: str
    status: str
    skipped: int
    restarted: bool
    details: dict
    launches_tasks: bool = False
    registrations: tuple = ()


def _gemini_event_batches(lines, confirmed_restart, windowed):
    """Validate physical order and retain only the fields required by the audit."""
    previous_index = -1
    restarted = False
    turn = 0
    batch = []

    def ready_batch():
        if not batch or batch[0].kind != "PLANNER_RESPONSE":
            return batch
        launch, *receipts = batch
        calls = launch.details["calls"]
        if (launch.details["calls_truncated"] or not calls or len(calls) != len(receipts)
                or any(receipt.skipped for receipt in receipts)):
            return batch
        pairs = [(receipt.details["task_id"], origin)
                 for (_, origin, _), receipt in zip(calls, receipts) if receipt.details["task_id"] is not None]
        if pairs:
            # A timestamp anomaly must not make a registration visible before its launch or batch.
            effective = max(batch, key=lambda event: (event.created_at, event.index)) if windowed else batch[-1]
            launch.launches_tasks = True
            effective.registrations = (launch.index, pairs)
        return batch

    for index, line in enumerate(lines):
        try:
            step = json.loads(line)
        except (TypeError, ValueError, RecursionError):
            raise ValueError(f"Invalid Gemini JSONL at line {index + 1}") from None
        if not isinstance(step, dict):
            raise ValueError(f"Invalid Gemini step at line {index + 1}")
        kind, status = step.get("type"), step.get("status")
        step_index, raw_timestamp = step.get("step_index"), step.get("created_at")
        try:
            created_at = _audit_time(raw_timestamp)
        except (TypeError, ValueError):
            raise ValueError(f"Invalid Gemini timestamp at line {index + 1}") from None
        if (type(step_index) is not int or step_index < 0
                or (not windowed and created_at.utcoffset() != timedelta(0))
                or status not in ("DONE", "ERROR", "RUNNING")
                or kind not in ("USER_INPUT", "PLANNER_RESPONSE", "GENERIC", "SYSTEM_MESSAGE", "CHECKPOINT")
                or (index == 0 and kind != "USER_INPUT")):
            raise ValueError(f"Invalid Gemini step at line {index + 1}")

        skipped_here, restart_here = 0, False
        if step_index > previous_index:
            skipped_here = step_index - previous_index - 1
        elif (step_index < previous_index and kind == "USER_INPUT" and not restarted
              and confirmed_restart == (previous_index, step_index, raw_timestamp)):
            restarted = restart_here = True
        else:
            raise ValueError(f"Out-of-order Gemini step at line {index + 1}")
        previous_index = step_index
        if kind != "GENERIC":
            yield from ready_batch()
            batch = []

        details = {}
        if kind == "USER_INPUT":
            turn += 1
            details["source"] = "user" if step.get("source") == "USER_EXPLICIT" else "unknown"
        elif kind == "GENERIC":
            code = step.get("exit_code")
            details["exit_code"] = code if status != "RUNNING" and type(code) is int else None
            details["task_id"] = _gemini_background_task(step)
        elif kind == "SYSTEM_MESSAGE":
            details["signal"] = _gemini_system_signal(step)
        else:
            usage = {field: step.get(field) for field in _GEMINI_USAGE_FIELDS}
            details["usage"] = usage if all(type(count) is int and count >= 0 for count in usage.values()) else None
            if kind == "PLANNER_RESPONSE":
                model = step.get("model")
                details["model"] = model if isinstance(model, str) and _GEMINI_MODEL.fullmatch(model) else "other"
                details["calls"], details["calls_truncated"] = _gemini_call_details(step, index)
        batch.append(_GeminiEvent(created_at, index, turn, kind, status, skipped_here, restart_here, details))

    if not batch:
        raise ValueError("Empty Gemini JSONL")
    yield from ready_batch()


def _gemini_call_details(step, index):
    truncated_fields = step.get("truncated_fields", [])
    if not isinstance(truncated_fields, list):
        raise ValueError(f"Invalid Gemini truncation metadata at line {index + 1}")
    calls_truncated = "tool_calls" in truncated_fields
    calls = step.get("tool_calls", [])
    if not isinstance(calls, list):
        if calls_truncated:
            return [], calls_truncated
        raise ValueError(f"Invalid Gemini tool calls at line {index + 1}")
    details = []
    for call in calls:
        name = call.get("name") if isinstance(call, dict) else None
        if not isinstance(name, str) or not name:
            if calls_truncated:
                continue
            raise ValueError(f"Invalid Gemini tool call at line {index + 1}")
        read = None
        args = call.get("args")
        if name == "read_file" and isinstance(args, dict):
            path = args.get("Path")
            if isinstance(path, str) and path:
                read = path, _gemini_read_range(args)
        details.append((name if name in _GEMINI_TOOLS else "other", _gemini_task_source(call), read))
    return details, calls_truncated


def gemini_stats(lines, *, confirmed_restart=None, since=None, until=None):
    """Aggregate visible events and raw token counts, optionally within [since, until)."""
    windowed = since is not None or until is not None
    if windowed and (not isinstance(since, datetime) or not isinstance(until, datetime)
                     or since.utcoffset() is None or until.utcoffset() is None or since >= until):
        raise ValueError("Gemini window requires an increasing pair of timezone-aware timestamps")

    def new_sources():
        return {key: (Counter(), Counter()) for key in _GEMINI_SOURCES}

    def add_usage(counts, usage):
        if usage is not None:
            counts["usage_records"] += 1
            counts.update(usage)

    events = _gemini_event_batches(lines, confirmed_restart, windowed)
    if windowed:
        # Physical turns and receipt batches are already fixed. Use time order for
        # causal context so a future notification cannot change an earlier response.
        events = sorted(events, key=lambda event: event.created_at)
        first_seen, last_seen = events[0].created_at, events[-1].created_at

    models, tools, exit_codes = Counter(), Counter(), Counter()
    step_statuses, result_statuses = Counter(), Counter()
    reads, read_paths = {}, set()
    turns = defaultdict(new_sources)
    turn_sources, task_sources, launch_sources = {}, {}, {}
    skipped_indices = index_restarts = truncated_tool_steps = checkpoint_records = 0
    repeated_same_turn = repeated_cross_turn = repeated_cross_checkpoint = 0
    last_checkpoint = None

    for event in events:
        if windowed and event.created_at >= until:
            continue
        counted = not windowed or since <= event.created_at
        if counted:
            sources = turns[event.turn]
            step_statuses[event.status] += 1
            skipped_indices += event.skipped
            index_restarts += event.restarted

        details = event.details
        source = turn_sources.get(event.turn, "unknown")
        if event.launches_tasks:
            launch_sources[event.index] = source
        if event.registrations:
            launch_index, pairs = event.registrations
            launch_source = launch_sources.pop(launch_index)
            for task_id, origin in pairs:
                origin = launch_source if origin == "current" else origin
                task_sources[task_id] = origin if task_sources.get(task_id, origin) == origin else "unknown"

        if event.kind == "USER_INPUT":
            turn_sources[event.turn] = details["source"]
            continue
        if event.kind == "GENERIC":
            if counted:
                result_statuses[event.status] += 1
                if details["exit_code"] is not None:
                    exit_codes[str(details["exit_code"])] += 1
            continue
        if event.kind == "SYSTEM_MESSAGE":
            signal = details["signal"]
            if signal != "current":
                source = signal if signal in ("unknown", "recovery") else task_sources.get(signal, "unknown")
                turn_sources[event.turn] = source
            if counted:
                sources[source][0]["system_messages"] += 1
            continue
        if event.kind == "CHECKPOINT":
            done = event.status == "DONE"
            if done:
                last_checkpoint = event.index
            if counted:
                checkpoint_records += 1
                turn, checkpoint_usage = sources[source]
                turn["checkpoints"] += done
                add_usage(checkpoint_usage, details["usage"])
            continue

        if counted:
            turn, _ = sources[source]
            turn["responses"] += 1
            models[details["model"]] += 1
            add_usage(turn, details["usage"])
            truncated_tool_steps += details["calls_truncated"]
        for name, _, read in details["calls"]:
            if counted:
                turn["tool_calls"] += 1
                turn["orchestration_calls"] += name in _GEMINI_ORCHESTRATION_TOOLS
                tools[name] += 1
            if read is None:
                continue
            path, line_range = read
            if counted:
                read_paths.add(path)
            if line_range is None:
                continue
            previous_read = reads.get(read)
            if counted and previous_read is not None:
                previous_turn, previous_checkpoint = previous_read
                repeated_same_turn += previous_turn == event.turn
                repeated_cross_turn += previous_turn != event.turn
                repeated_cross_checkpoint += previous_checkpoint != last_checkpoint
            reads[read] = event.turn, last_checkpoint

    def usage_summary(counts):
        return {
            "usage_records": counts["usage_records"],
            **{field: counts[field] if counts["usage_records"] else None
               for field in _GEMINI_USAGE_FIELDS},
        }

    def activity_summary(counts):
        return dict(usage_summary(counts), responses=counts["responses"],
                    tool_calls=counts["tool_calls"], checkpoints=counts["checkpoints"],
                    orchestration_calls=counts["orchestration_calls"],
                    system_messages=counts["system_messages"])

    def partition_summary(sources):
        activity = Counter()
        by_source = {}
        for key, (counts, cp_usage) in sources.items():
            activity.update(counts)
            by_source[key] = dict(activity_summary(counts), checkpoint_usage=usage_summary(cp_usage))
        return dict(activity_summary(activity), by_source=by_source)

    total = new_sources()
    for sources in turns.values():
        for key, (counts, cp_usage) in sources.items():
            total[key][0].update(counts)
            total[key][1].update(cp_usage)
    checkpoint_usage = Counter()
    for _, cp_usage in total.values():
        checkpoint_usage.update(cp_usage)
    report = dict(partition_summary(total), turns=len(turns), models=dict(models),
                tools=dict(tools), results=sum(result_statuses.values()), exit_codes=dict(exit_codes),
                read_files=len(read_paths), repeated_reads=repeated_same_turn + repeated_cross_turn,
                repeated_reads_same_turn=repeated_same_turn,
                repeated_reads_cross_turn=repeated_cross_turn,
                repeated_reads_cross_checkpoint=repeated_cross_checkpoint,
                truncated_tool_steps=truncated_tool_steps,
                step_statuses=dict(step_statuses), result_statuses=dict(result_statuses),
                skipped_indices=skipped_indices, index_restarts=index_restarts,
                checkpoint_usage=usage_summary(checkpoint_usage),
                per_turn=[partition_summary(turns[turn]) for turn in sorted(turns)])
    if windowed:
        report["window"] = dict(events=sum(step_statuses.values()), checkpoint_records=checkpoint_records,
                                first_seen=first_seen.astimezone(timezone.utc).isoformat(),
                                last_seen=last_seen.astimezone(timezone.utc).isoformat())
    return report


def gemini_session(session, sessions, *, since=None, until=None):
    digest = hashlib.sha256(session.encode()).hexdigest()
    if not re.fullmatch(_AUDIT_UUID, session) or digest not in sessions:
        raise ValueError("Unregistered desktop sample")

    # Walk only this session. Never follow links or enumerate sibling sessions.
    import os
    import stat
    from contextlib import ExitStack

    with ExitStack() as stack:
        parent = None
        for component in (Path.home(), ".gemini", "antigravity", "brain", session,
                          ".system_generated", "logs"):
            parent = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                             dir_fd=parent)
            stack.callback(os.close, parent)
        fd = os.open("transcript.jsonl", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                     dir_fd=parent)
        stack.callback(os.close, fd)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Expected a regular desktop transcript")
        with open(fd, encoding="utf-8", closefd=False) as lines:
            stats = gemini_stats(lines, confirmed_restart=sessions[digest],
                                 since=since, until=until)
    if since is not None:
        w = stats["window"]
        bounds = dict(since=since.astimezone(SH).isoformat(), until=until.astimezone(SH).isoformat())
        gaps = []
        if stats["responses"] != stats["usage_records"]:
            gaps.append("response_usage")
        if w["checkpoint_records"] != stats["checkpoint_usage"]["usage_records"]:
            gaps.append("checkpoint_usage")
        if stats["skipped_indices"]:
            gaps.append("step_indices")
        # Silence after the last visible event cannot prove a logging outage.
        w.update(bounds, coverage="partial" if gaps else ("observed" if w["events"] else "empty"),
                 gaps=gaps, tail_unconfirmed=_audit_time(w["last_seen"]) < until,
                 backfill=bounds if gaps else None)
    return dict(scope="gemini-desktop", session_ref=turn_ref(session), **stats)


def gemini_markdown(r):
    def counts(field):
        return "、".join(f"{k} × {n}" for k, n in sorted(r[field].items())) or "—"

    def usage(label, row):
        return [label, fmt(row["responses"]), fmt(row["usage_records"]),
                fmt(row["input_tokens"]), fmt(row["cache_read_tokens"]),
                fmt(row["output_tokens"]), fmt(row["tool_calls"]),
                fmt(row["orchestration_calls"]), fmt(row["checkpoints"]), fmt(row["system_messages"])]

    cp = r["checkpoint_usage"]
    window_note = []
    if "window" in r:
        w = r["window"]
        note = f'上海时间 [{w["since"]}, {w["until"]})，窗口内可见 {w["events"]} 条记录。'
        if w["gaps"]:
            labels = {"response_usage": "响应用量", "checkpoint_usage": "压缩用量",
                      "step_indices": "步骤编号"}
            note += "覆盖不足（" + "、".join(labels[k] for k in w["gaps"]) + "），补齐后重跑此窗口并替换旧结果。"
        if w["tail_unconfirmed"]:
            note += f'日志末条时间 {w["last_seen"]} 早于截止，尾段是否有迟到记录待确认。'
        window_note.append(note)
    source_labels = ("用户输入", "周期调度", "重启恢复", "未知")
    source_fields = ("responses", "usage_records", *_GEMINI_USAGE_FIELDS, "tool_calls", "checkpoints")
    return "\n\n".join([
        f'# Gemini 桌面会话 {r["session_ref"]} · {r["turns"]} 轮',
        *window_note,
        "响应模型 " + counts("models"),
        "按用户输入分轮，系统唤醒不另起一轮。编排是工具调用的子集，含进入与退出规划、调用子代理、发送消息和管理任务。",
        _table(["轮次", "响应", "用量齐全", "输入", "缓存读取", "输出", "工具调用", "其中编排", "完成压缩", "系统消息"],
               [usage(str(i), row) for i, row in enumerate(r["per_turn"], 1)]
               + [usage("合计", r)]),
        "表中只汇总用量齐全的模型响应，按原字段分列，不折算额度。",
        "下表按任务来源拆分同一批记录。后台命令和一次性定时器沿用发起来源，无法关联的通知归入未知。",
        _table(["任务来源", "响应", "用量齐全", "输入", "缓存读取", "输出", "工具调用", "完成压缩"],
               [[label, *[fmt(r["by_source"][key][field]) for field in source_fields]]
                for label, key in zip(source_labels, _GEMINI_SOURCES)]),
        f'压缩用量另计，{cp["usage_records"]} 条记录齐全。输入 {fmt(cp["input_tokens"])}，'
        f'缓存读取 {fmt(cp["cache_read_tokens"])}，输出 {fmt(cp["output_tokens"])}。',
        f'步骤状态 {counts("step_statuses")}。跳过步号 {r["skipped_indices"]} 个，'
        f'已核实的步号回退 {r["index_restarts"]} 处。',
        "可见工具 " + counts("tools"),
        f'工具记录 {r["results"]} 条（{counts("result_statuses")}），命令退出码 {counts("exit_codes")}。'
        f'工具字段截断 {r["truncated_tool_steps"]} 步。',
        f'读取 {r["read_files"]} 个不同路径，同路径同范围重复 {r["repeated_reads"]} 次，'
        f'同轮 {r["repeated_reads_same_turn"]} 次，跨轮 {r["repeated_reads_cross_turn"]} 次。'
        f'跨压缩 {r["repeated_reads_cross_checkpoint"]} 次已包含在总数中。',
    ])


def _api_provider(command):
    header = command.split("\n", 1)[0]
    match = re.match(r"(?:\S*/)?workflow-api\s+(openai|deepseek)\b", header)
    if match and not re.search(r"(?:^|\s)(?:--help|-h)(?:\s|$)", header):
        return match[1]


def _api_cli_steps(uid, expected, probes):
    import os
    import stat
    from contextlib import ExitStack

    if (not isinstance(uid, str) or not re.fullmatch(_AUDIT_UUID, uid)
            or hashlib.sha256(uid.encode()).hexdigest() != expected or expected not in probes.values()):
        raise ValueError("Unregistered CLI link")
    with ExitStack() as stack:
        parent = None
        for part in (Path.home(), ".gemini", "antigravity-cli", "brain", uid, ".system_generated", "logs"):
            parent = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            stack.callback(os.close, parent)
        fd = os.open("transcript_full.jsonl", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        stack.callback(os.close, fd)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Invalid CLI log")
        with open(fd, encoding="utf-8", closefd=False) as lines:
            yield from map(json.loads, lines)


def _api_cli_attempts(steps):
    # Never associate a missing tool result with the next command's output.
    pending = {}
    for step in steps:
        index = step["step_index"]
        if step["type"] == "PLANNER_RESPONSE":
            for offset, call in enumerate(step.get("tool_calls") or [], 1):
                if call["name"] == "run_command":
                    provider = _api_provider(call["args"].get("CommandLine", ""))
                    if provider:
                        pending[index + offset] = provider
        elif step["type"] == "GENERIC" and index in pending:
            output = step.get("content", "").partition("Command output:\n")[2]
            yield pending.pop(index), step.get("exit_code"), output.strip()
    for provider in pending.values():
        yield provider, None, ""


def _api_totals(attempts):
    provider_map = {"openai": "OpenAI API", "deepseek": "DeepSeek API"}
    rows, seen, conflicts = defaultdict(Counter), {}, set()
    for executor, provider, code, output in attempts:
        route = (executor, provider)
        row = rows[route]
        row["attempts"] += 1
        if code != 0:
            if output == "workflow-api: credentials_unavailable":
                row["credentials_unavailable"] += 1
            elif re.fullmatch(r"workflow-api: http_[0-9]{3}", output):
                row["http_errors"] += 1
            else:
                row["unconfirmed"] += 1
            continue
        try:
            obj = json.loads(output)
            parsed = parse_receipt(obj) if isinstance(obj, dict) and isinstance(obj.get("usage"), dict) else None
        except (ValueError, RecursionError):
            parsed = None
        if (not parsed or parsed[0] != provider_map[provider]
                or obj["usage"].get("total_tokens", sum(parsed[3][:2])) != sum(parsed[3][:2])):
            row["unconfirmed"] += 1
            continue
        channel, uid, ok, counts, _ = parsed
        key = (channel, uid)
        evidence = (route, ok, counts, obj["model"])
        if key in seen:
            if seen[key][1:] != evidence[1:]:
                conflicts.add(key)
            else:
                # The originating execution owns the usage, not a later forwarded copy.
                row["duplicates"] += 1
        else:
            seen[key] = evidence

    for key, (route, ok, counts, _) in seen.items():
        if key in conflicts:
            continue
        row = rows[route]
        row["success" if ok else "failed_receipts"] += 1
        for name, count in zip(("input", "output", "cached", "reasoning"), counts):
            if count is not None:
                row[name] += count
            else:
                row[name + "_missing"] += 1
        row["tokens"] += sum(counts[:2])
    totals = Counter()
    routes = []
    for (executor, provider), row in sorted(rows.items()):
        totals.update(row)
        routes.append(dict(executor=executor, provider=provider, **row))
    return dict(root="codex", routes=routes, totals=dict(totals), conflicts=len(conflicts))


# Screen individual deliverables, never infer an omission from a missing receipt alone.
# Evidence categories describe only the extractable part, never the final verdict.
_DS_OPERATION = r"归类|分类|按语义分成|归为|聚类|去重|语义提取|提取.{0,8}(?:原因|故障类别)|归并|关联|整理.{0,8}(?:冲突|缺口)|标记冲突|按.{0,6}分组|提取.{0,8}(?:进度|变更|要点|结论)"
_DS_SOURCES = r"批量|成批|多条|大批|[1-9]\d+\s*(?:条|份|行)|跨(?:来源|仓|模块|版本|节点)|(?:多|两|[2-9])\s*(?:个)?(?:份|仓|轮|组|节点|批|来源|系统)|\b01\b.*\b02\b.*\b03\b"
_DS_HEADERS = {
    "changes": r"(?:仓库|模块|提交|变更).*(?:修改内容|改动内容|本轮(?:修改|改动)|改动摘要|修改摘要|变更摘要|主要收敛内容|核心内容|新增或优化|完成内容|影响范围)",
    "test_evidence": r"(?:测试结果|可复核结果|已有证据|交付和证据|验收记录).*(?:未覆盖|缺口|剩余条件|复验|冲突|关联|失败原因)",
    "development": r"(?:功能模块|开发记录|工作项|进展记录).*(?:能力.*缺口|遗留问题|待办|冲突|阻塞原因|决策)|会话.*状态.*当前工作|已落地能力.*架构缺口",
    "findings": r"(?:审查发现|发现摘要|问题摘要|评审意见).*(?:冲突|重复|归并|关联|来源)|(?:来源|原编号).*(?:发现摘要|冲突项)",
    "logs": r"(?:异常|告警|故障|日志).*(?:聚类|归类|分类|关联事件|相似现象)",
}


def _ds_evidence(text):
    """Require traceable rows with semantic values, not mere source counts or a table header."""
    labels = set()
    lines = text.splitlines()
    for i, line in enumerate(lines[:-2]):
        if not line.lstrip().startswith("|") or not re.match(r"^\s*\|\s*:?-{2,}", lines[i+1]):
            continue
        headers = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if re.search(r"工作量判断|预计工作量|计划安排|拟修改|实现方案|Root.*裁决", line, re.I):
            continue
        if re.search(r"建议的?改造|重构路线|第一批改动范围|计划改动|拟议变更|需要修改哪些", "\n".join(lines[max(0,i-3):i])):
            continue
        for label, pattern in _DS_HEADERS.items():
            if not re.search(pattern, line):
                continue
            # Read the semantic column, not a long branch name or an adjacent SHA.
            idx = next((j for j in range(1, len(headers)) if re.search(pattern, "|".join(headers[:j+1]))), None)
            if idx is None:
                continue
            sources = set()
            source_idx = next((n for n, col in enumerate(headers[:idx])
                               if re.fullmatch(r"仓库|功能模块|原编号|来源|模块|会话", col)), 0)
            for j in range(i+2, len(lines)):
                if not lines[j].lstrip().startswith("|"):
                    break
                cells = [c.strip(" *\x60") for c in lines[j].strip().strip("|").split("|")]
                if len(cells) != len(headers) or cells[source_idx] in ("", "—", "-"):
                    continue
                value = re.sub(r"\]\([^)]*\)", "]", cells[idx])
                if re.search(r"[\u4e00-\u9fff]{3,}|[a-zA-Z]{3,}\s+[a-zA-Z]{3,}", value):
                    sources.add(cells[source_idx])
            if len(sources) >= 2:
                labels.add(label)
    groups = re.findall(r"(?m)^\s*[-*]?\s*([A-Z]+\d+(?:[、,，]\s*[A-Z]+\d+)+)\s*[:：].*(?:重复|同一|冲突|矛盾)", text)
    if len(set(groups)) >= 2:
        labels.add("findings")
    for heading, label in (("变更归并|改动摘要", "changes"), ("测试结果归并|验证缺口", "test_evidence"),
                           ("开发记录汇总|待办归并", "development"), ("异常归类|告警关联", "logs"),
                           ("审查发现归并|审查意见冲突", "findings")):
        for block in re.finditer(r"(?m)^(?:#+\s*)?(?:" + heading + r")[：: ]*\n((?:[ \t]*[-*] .+(?:\n|$))+)", text):
            refs = re.findall(r"(?m)^[ \t]*[-*]\s*\[([A-Za-z_-]+\d+)\]\s*[^:\n]*[:：]\s*\S+", block[1])
            if len(set(refs)) >= 2:
                labels.add(label)
    return labels


def _ds_special(request):
    return bool(re.search(r"设计后续|工作量估算|仅做规划|(?:给|请|用).{0,48}(?:review|独审|审查)(?:\s*下|一下|方案|代码|$)", request, re.I))


_API_INTENTS = (
    ("openai", "matrix", r"测试矩阵|测试用例表|test matrix"),
    ("openai", "fixture", r"(?<![a-z])fixtures?(?![a-z])|测试夹具"),
    ("openai", "counterexamples", r"边界反例|异常输入样例|边界用例"),
    ("openai", "comparison", r"(?:协议|版本|兼容性).{0,20}(?:差异表|对照表|对比表)"),
    ("deepseek", "batch", _DS_OPERATION),
)


def _api_clauses(request):
    # External transfer restrictions apply to the assignment. Local exceptions only
    # exempt their own deliverable, e.g. "reuse the matrix; classify the logs".
    if not request:
        return []
    request = re.sub(r"已(?:经)?完成的独立审查(?=发现|结果|意见)", "既有评审", request)
    if not request or re.search(r"禁止外发|不得外传|不允许外发|仅本地|(?:不要|不得|禁止)调用外部|"
                                r"连通性测试|模型评测|独立审查", request):
        return []
    clauses = re.split(r"[；;](?!\s*\d)|[，,。]\s*(?=同时|另外|另请|并且|再把|再将)", request)
    return [c for c in clauses if not re.search(
        r"复用已有|无需生成|仅讨论|是否需要|指定由|仅需执行|不(?:用|要)生成|"
        r"(?:调用|使用|交给|用)\s*(?:OpenAI|DeepSeek|workflow-api)(?![a-z])", c, re.I)]


def _api_exempt(kind, text):
    if kind == "batch":
        return re.search(r"跨路径去重|消息去重|去重登记|[一二三]级分类|分类字段|分类基础|按(?:时间戳|消息\s*ID)去重", text, re.I)
    if kind == "fixture":
        return re.search(r"(?:已有|现有|复用).{0,12}(?:fixture|夹具)|fixture\s*(?:目标|路径|目录)", text, re.I)
    if kind == "comparison":
        return re.search(r"分支对照|目标分支|现场版本差异|分支\s*\|.*SHA", text, re.I)
    return False


def _api_intents(request):
    active = _api_clauses(request)
    for provider, kind, pattern in _API_INTENTS:
        for clause in active:
            if not re.search(pattern, clause, re.I) or _api_exempt(kind, clause):
                continue
            if provider == "openai":
                if not re.search(r"协议|契约|规范|版本|接口|schema|contract", clause, re.I):
                    continue
                if not re.search(r"给出|生成|整理|编写|设计|构造|列出|制作|补充|输出|产出|create|generate", clause, re.I):
                    continue
            else:
                if re.search(r"精确去重|按(?:编号|ID|主键|字节)去重|简单分类|少量", clause, re.I):
                    continue
                if _ds_special(clause) or not re.search(_DS_SOURCES, clause, re.S):
                    continue
                if not re.search(r"归类|分类|按语义分成|归为|聚类|去重|语义提取", clause) and not re.search(
                        r"变更|改动|日志|记录|结果|报告|审查|评审|告警|故障|反馈|问题|材料|文档", clause):
                    continue
            yield provider, kind
            break


def _api_reverse(text):
    """Only affirmative, structured artifacts. Never infer from a mention of a test."""
    if not isinstance(text, str) or re.search(r"引用的?已有|转述已有|直接复用|原样转发", text):
        return set()
    found = set()
    rows = text.splitlines()
    for i, line in enumerate(rows):
        if not line.lstrip().startswith("|") or i + 2 >= len(rows):
            continue
        if not re.match(r"^\s*\|\s*:?-{2,}", rows[i+1]) or rows[i+2].count("|") < 3:
            continue
        if re.search(r"通过条件.*(?:反例|恢复)|场景.*(?:必须观察|预期结果|期望结果)|(?:测试用例|测试输入).*(?:预期|期望)", line):
            found.add(("openai", "matrix"))
        if re.search(r"(?:协议|接口|字段).*(?:旧版|原版本).*(?:新版|目标版本)", line):
            found.add(("openai", "comparison"))
    if _ds_evidence(text) or (re.search(r"(?:故障|异常|告警|问题|日志).{0,10}(?:归类|语义分类|分类结果|语义聚类)", text) and _api_artifact("batch", text)):
        found.add(("deepseek", "batch"))
    return found


def _api_artifact(kind, text):
    # Require concrete rows/data, not a claim like "I finished the matrix".
    if not isinstance(text, str) or re.search(r"引用的?已有|转述已有|直接复用|原样转发", text):
        return False
    if kind == "batch":
        # Require repeated labelled groups or actual ID -> label rows, not a timestamp or totals.
        groups = re.findall(r'(?:^|[,{，])\s*"?[^\W\d_][\w -]*"?\s*[:：]\s*\[?\s*"?\d+"?', text, re.M)
        mapped = re.findall(r'"\d+"\s*:\s*"[^"\n]+"|^\s*\d+\s*[:：,]\s*[^\d\s]', text, re.M)
        table = re.search(r"(?:编号|ID).*(?:类别|分类|原因)", text, re.I)
        return (len(groups) >= 2 and len(set(re.findall(r"\d+", text))) >= 3
                or len(mapped) >= 3 or bool(table and len(re.findall(r"^\s*\|?\s*\d+\s*[,|]", text, re.M)) >= 2))
    if kind == "fixture":
        return bool(re.search(r'fixture|夹具', text, re.I) and re.search(r'\{[^{}]*:|INSERT INTO|@pytest\.fixture', text))
    if kind == "comparison":
        return bool(re.search(r"版本|协议|兼容|v\d", text, re.I) and text.count("|") >= 9)
    header = re.search(r"(?:输入|用例|条件|场景|input|case).*(?:期望|预期|expected|断言)", text, re.I)
    return bool((header and (text.count("|") >= 8 or len(re.findall(r"^.+[,，].+$", text, re.M)) >= 3))
                or len(re.findall(r"^\s*\d+[.、)].*(?:预期|期望|→|=>)", text, re.M)) >= 2
                or len(re.findall(r'"-?\d+(?:\.\d+)?"\s*:\s*"[^"]+"', text)) >= 3)


def _api_screen(turn, item, request, attempts, outputs, *, excluded=None, complete=True):
    """One bounded assignment. Worker evidence must carry the same parent turn and item."""
    report = []
    outputs = tuple(outputs)
    if not turn or not item:
        complete, attempts = False, []
    forward = list(_api_intents(request))
    intents = list(forward)
    reverse = defaultdict(set)
    scenarios = set()
    clauses = _api_clauses(request)
    if any(c.strip() for c in clauses) or (not request and not complete):
        for parent, target, role, text in outputs:
            if (parent, target) != (turn, item) or role not in ("root", "worker"):
                continue
            for pair in sorted(_api_reverse(text)):
                if pair[0] == "deepseek" and _ds_special(request):
                    continue
                pattern = next(rx for channel, name, rx in _API_INTENTS if (channel, name) == pair)
                if re.search(pattern, request, re.I) and not any(re.search(pattern, c, re.I) for c in clauses):
                    continue
                if _api_exempt(pair[1], request) or _api_exempt(pair[1], text):
                    continue
                reverse[pair].add(role)
                if pair[0] == "deepseek":
                    scenarios.update(_ds_evidence(text))
                if pair not in intents:
                    intents.append(pair)
    for provider, kind in intents:
        related = [a for a in attempts if a[1] == provider]
        stats = _api_totals(related)
        counts = stats["totals"]
        actors = sorted({role for parent, target, role, text in outputs
                         if (parent, target) == (turn, item) and role in ("root", "worker")
                         and not _api_exempt(kind, text) and _api_artifact(kind, text)}
                        | reverse[provider, kind])
        if not complete or stats["conflicts"] or counts.get("unconfirmed"):
            state = "unknown"
        elif related and sum(p == provider for p, _ in intents) > 1:
            state = "ambiguous"
        elif counts.get("success"):
            state = "dispatched"
        elif related:
            state = "blocked"
        elif excluded:
            state = "excluded"
        elif len(actors) > 1:
            state = "ambiguous"
        elif actors:
            state = "candidate"
        else:
            state = "unknown"
        basis = "request" if (provider, kind) in forward else "artifact"
        if basis == "request" and reverse[provider, kind]:
            basis = "request+artifact"
        report.append(dict(turn=turn_ref(turn) if turn else None, item=turn_ref(item) if item else None, basis=basis,
                           provider=provider, kind=kind,
                           state=state, excluded=excluded, candidate_roles=actors if state == "candidate" else [],
                           attempts=len(related), successes=counts.get("success", 0)))
        if provider == "deepseek":
            report[-1]["scenarios"] = sorted(scenarios)
    return report


def _api_assignments(tasks, calls, outputs):
    """Join only scoped task evidence; never match by timestamp, model or session alone."""
    by_item = defaultdict(list)
    for parent, target, attempt in calls:
        by_item[parent, target].append(attempt)
    artifacts = defaultdict(list)
    for evidence in outputs:
        artifacts[evidence[0], evidence[1]].append(evidence)
    rows = []
    for turn, item, request, excluded, complete in tasks:
        rows.extend(_api_screen(turn, item, request, by_item[turn, item], artifacts[turn, item],
                                excluded=excluded, complete=complete))
    return rows


def _api_cli_screen(turn, item, steps, *, excluded=None):
    # Use only the actual request and terminal response, never tool output as local work.
    requests = [s.get("content", "") for s in steps if s["type"] == "USER_INPUT"]
    request = requests[0].split("</USER_REQUEST>", 1)[0] if len(requests) == 1 else ""
    final = steps[-1] if steps else {}
    outputs = []
    if final.get("type") == "PLANNER_RESPONSE" and not final.get("tool_calls") and final.get("status") == "DONE":
        outputs.append((turn, item, "root", final.get("content", "")))
    attempts = [("agy-cli", *a) for a in _api_cli_attempts(steps)]
    complete = bool(outputs) and all(not s.get("truncated_fields") and s["step_index"] == i
                                     for i, s in enumerate(steps))
    return attempts, _api_assignments([(turn, item, request, excluded, complete)],
                                      [(turn, item, a) for a in attempts], outputs)


def _api_replay(lines, probes):
    meta = json.loads(next(lines, b"{}"))
    if meta.get("type") != "session_meta" or meta.get("payload", {}).get("id") != ROOT:
        raise ValueError("Unexpected root")
    found = set()
    attempts = []
    tasks = []
    for line in lines:
        if b'"item_completed"' not in line[:512] or b'CommandExecution' not in line[:1024]:
            continue
        event = json.loads(line)
        payload = event["payload"]
        item = payload.get("item", {})
        if (event["type"] != "event_msg" or payload.get("thread_id") != ROOT
                or payload.get("type") != "item_completed" or item.get("type") != "CommandExecution"):
            continue
        digest = hashlib.sha256(item["id"].encode()).hexdigest()
        if digest not in probes or digest in found:
            continue
        found.add(digest)
        command = item["command"][-1]
        output = item["aggregated_output"].strip()
        expected = probes[digest]
        turn = payload.get("turn_id") or item["id"]
        # All pinned calls were explicitly requested probes, not organic routing decisions.
        if expected is None:
            provider = _api_provider(command)
            if not provider:
                raise ValueError("Unexpected API command")
            direct = ("codex", provider, item["exit_code"], output)
            attempts.append(direct)
            tasks.extend(_api_screen(turn, item["id"], command.partition("\n")[2], [direct], [],
                                     excluded="explicit_probe"))
        else:
            if not command.startswith("agy ") or item["exit_code"] != 0:
                raise ValueError("Missing CLI result")
            last = json.loads(output.splitlines()[-1])
            uid = last.get("result", last).get("conversation_id")
            nested, screened = _api_cli_screen(turn, item["id"], list(_api_cli_steps(uid, expected, probes)),
                                               excluded="explicit_probe")
            if not nested:
                raise ValueError("Missing nested command")
            attempts.extend(nested)
            tasks.extend(screened)
        if len(found) == len(probes):
            break
    if found != probes.keys():
        raise ValueError("Incomplete replay")
    return dict(_api_totals(attempts), dispatch=tasks)


def api_replay(probes):
    if not probes:
        raise ValueError("No authorized API replay samples")
    home = Path.home() / ".codex"
    with closing(sqlite3.connect((home / "state_5.sqlite").as_uri() + "?mode=ro", uri=True)) as db:
        row = db.execute("SELECT rollout_path FROM threads WHERE id=?", (ROOT,)).fetchone()
    path = row and _audit_rollout_path(home, row[0], ROOT)
    if not path:
        raise ValueError("Missing root")
    with path.open("rb") as lines:
        return _api_replay(lines, probes)


def project_command(args, projects):
    if __package__:
        from . import project_usage
    else:
        import project_usage
    project = projects.get(args.project) if args.project else None
    if args.project is not None:
        if not project or project.root.resolve(strict=True) != project.root or not project.root.is_dir():
            raise ValueError("unknown or unavailable project")
    if args.check:
        sources = project_usage.check_sources(project.hosts) if project else {}
        ok = all(state == "ok" for state in sources.values())
        if args.format == "json":
            print(json.dumps(dict(status="ok" if ok else "partial", sources=sources)))
        else:
            print("配置格式有效" + "".join(f"  {k}={v}" for k, v in sources.items()))
        if not ok:
            raise SystemExit(1)
        return
    now = datetime.now(SH)
    end = (args.as_of or now).astimezone(SH)
    start = args.since or end - timedelta(days=args.days if args.days is not None else 7)
    if args.compare_at and args.since and start < project.authorized_since:
        raise ValueError("Explicit baseline precedes authorization")
    start = max(start, project.authorized_since).astimezone(SH)
    if end > now or start >= end or (args.days is not None and args.days < 1):
        raise ValueError("invalid window")
    if args.evidence:
        if __package__:
            from . import project_evidence
        else:
            import project_evidence
        result = project_evidence.analyze(project, start, end, args.compare_at)
    else:
        result = project_usage.collect(project.root, project.hosts, start, end, receipts=args.receipts)
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)
          if args.format == "json" else project_usage.markdown(result))


def main():
    cli = argparse.ArgumentParser(allow_abbrev=False, description="只读统计已授权工作流或项目，输出到标准输出")
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument("--project", metavar="NAME", help="统计本机已授权项目，默认仅用量元数据")
    cli.add_argument("--evidence", action="store_true", help="统计已授权的任务证据和回执")
    cli.add_argument("--compare-at", type=_audit_time, help="按含时区的生效时刻分窗对照，需 --evidence")
    cli.add_argument("--receipts", action="store_true", help="同时统计该项目已获准的 workflow-api 回执")
    cli.add_argument("--check", action="store_true", help="检查本机配置，指定项目时另查索引结构")
    cli.add_argument("--days", type=int, help="项目窗口天数，默认 7，与 --since 互斥")
    mode.add_argument("--api-replay", action="store_true", help="仅离线回放固定的双端 API 样本，输出 JSON")
    mode.add_argument("--gemini-session", metavar="UUID",
                      help="单独统计已登记的 Gemini 会话，默认全量，按窗口需同时给出 --since 和 --as-of")
    mode.add_argument("--samples", type=Path, help="显式指定已授权的本机样本清单，按清单截止时间回放")
    cli.add_argument("--as-of", type=_audit_time, help="含时区的截止时间，左闭右开，Codex 周报默认此刻")
    cli.add_argument("--since", type=_audit_time, help="含时区的起始时间，须早于截止时间，不与 --samples 同用")
    cli.add_argument("--format", choices=("markdown","json"), default="markdown")
    args = cli.parse_args()
    if args.compare_at and not args.evidence:
        cli.error("--compare-at 需要 --evidence")
    if args.evidence and (not args.project or args.check or args.receipts):
        cli.error("--evidence 仅搭配 --project 单独统计，已包含回执")
    if args.receipts and (args.project is None or args.check):
        cli.error("--receipts 仅搭配 --project 统计使用，不用于 --check")
    if args.api_replay and (args.since or args.as_of):
        cli.error("固定 API 样本不接受时间窗口")
    if sys.version_info < (3, 11):
        cli.error("Python 3.11+ is required for ISO timestamps")
    if args.days is not None and (args.project is None or args.since or args.check):
        cli.error("--days 仅用于项目统计，不与 --since 或 --check 同用")
    if args.check and (args.api_replay or args.gemini_session is not None or args.samples or args.since or args.as_of):
        cli.error("--check 仅可搭配 --project 和 --format")
    if args.check or args.project is not None or args.api_replay or args.gemini_session is not None:
        if __package__:
            from . import audit_config
        else:
            import audit_config
        try:
            projects, sessions, probes = audit_config.load()
            if args.evidence and (args.project not in projects or projects[args.project].access != "evidence"):
                cli.error("项目未明确授权任务证据统计")
            if args.receipts and (args.project not in projects or projects[args.project].access not in ("receipts", "evidence")):
                cli.error("项目未明确授权回执统计，请核对本地项目配置")
            if args.check or args.project is not None:
                return project_command(args, projects)
        except (OSError, ValueError, RuntimeError, TypeError, OverflowError, sqlite3.Error) as exc:
            cli.exit(1, f"请核对 ~/.loopstack/local/audit.json、项目范围与统计窗口（{type(exc).__name__}）。\n")
    if args.gemini_session is None and not re.fullmatch(_AUDIT_UUID, ROOT):
        cli.error("Set WORKFLOW_ROOT_ID to the authorized workflow thread UUID")
    if args.samples is not None and (args.since is not None or args.as_of is not None):
        cli.error("--samples 不能与 --since 或 --as-of 同用")
    if args.gemini_session is not None and (args.since is None) != (args.as_of is None):
        cli.error("Gemini 时间窗口需同时指定 --since 和 --as-of")
    end = args.as_of or datetime.now(SH)
    if args.since is not None and args.since >= end:
        cli.error("--since 必须早于截止时间")
    try:
        if args.api_replay:
            try:
                report = api_replay(probes)
            except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, IndexError, AttributeError) as exc:
                cli.exit(1, f"固定 API 样本缺失或记录异常（{type(exc).__name__}），未生成完整回放。\n")
            print(json.dumps(report, indent=2))
            return
        if args.gemini_session is not None:
            report = gemini_session(args.gemini_session, sessions, since=args.since, until=args.as_of)
            render = gemini_markdown
        else:
            report = replay(args.samples) if args.samples else weekly(end, since=args.since)
            render = replay_markdown if args.samples else markdown
        print(render(report) if args.format == "markdown" else
              json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
    except (OSError, sqlite3.Error, ValueError, RuntimeError, TypeError) as exc:
        if args.gemini_session is not None:
            if args.since is not None:
                start, stop = (t.astimezone(SH).isoformat() for t in (args.since, args.as_of))
                cli.exit(1, f"Gemini 覆盖不足（{type(exc).__name__}），核对准入与日志后回补 [{start}, {stop})。\n")
            cli.exit(1, f"无法生成 Gemini 统计，请核对登记范围和日志完整性（{type(exc).__name__}）。\n")
        cli.exit(1, f"无法生成周报，请检查本地索引、归属和统计时间（{type(exc).__name__}）。\n")


if __name__ == "__main__":
    main()
