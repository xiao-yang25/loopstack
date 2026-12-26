"""Offline usage metadata for one explicitly selected local workspace."""

from collections import Counter, defaultdict
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
from urllib.parse import unquote

if __package__:
    from . import workflow_audit as audit
else:
    import workflow_audit as audit


_SOURCES = {
    "codex": (".codex/state_5.sqlite", {
        "threads": "id, thread_source, attached_thread_parent_id, rollout_path, cwd, created_at, updated_at",
        "thread_spawn_edges": "parent_thread_id, child_thread_id",
    }),
    **{side: (f".gemini/{side}/conversation_summaries.db", {
        "conversation_summaries": (
            "conversation_id, nesting_depth, source, workspace_uris, last_modified_time, parent_conversation_id"
        ),
    }) for side in ("antigravity-cli", "antigravity")},
}
_UUID = re.compile(audit._AUDIT_UUID)
_CODEX_HEADER = re.compile(
    rb'^\s*{\s*"timestamp"\s*:\s*"([^"\\]{1,100})"\s*,\s*'
    rb'(?:"ordinal"\s*:\s*\d+\s*,\s*)?"type"\s*:\s*"([^"\\]{1,80})"\s*,\s*"payload"\s*:\s*'
)
_GUARDIAN_HEADER = re.compile(rb'{\s*"type"\s*:\s*"raw_response_completed"\s*[,}]')
_AGY_HEADER = re.compile(
    rb'^\s*{\s*"step_index"\s*:\s*\d+\s*,\s*"source"\s*:\s*"[^"\\]{0,80}"\s*,\s*"type"\s*:\s*"([^"\\]{1,80})"'
)
_LEXEME = re.compile(rb'\s*("[^"\\]*(?:\\.[^"\\]*)*"|[{}\[\],:]|[^\s"{}\[\],:]+)')
_LARGE_CONTEXT = 100_000


def _sources(hosts):
    if not hosts or any(host not in ("codex", "antigravity") for host in hosts):
        raise ValueError("Select codex and/or antigravity")
    return [side for side in _SOURCES if ("codex" if side == "codex" else "antigravity") in hosts]


@contextmanager
def _directory(path):
    if not path.is_absolute() or path.anchor != "/" or ".." in path.parts:
        raise ValueError("Expected an absolute local directory")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        for component in path.parts[1:]:
            child = os.open(component, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _regular(info):
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1


@contextmanager
def _file(path, directory):
    fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    try:
        if not _regular(os.fstat(fd)):
            raise ValueError("Expected a regular single-link file")
        yield fd
    finally:
        os.close(fd)


def _file_state(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _pending_writes(path, directory):
    pending = False
    for suffix in ("-wal", "-journal", "-shm"):
        try:
            info = os.stat(path.name + suffix, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            continue
        if not _regular(info):
            raise ValueError("Invalid SQLite sidecar")
        if suffix != "-shm" and info.st_size:
            pending = True
    return pending


@contextmanager
def _index(home, side):
    relative, required = _SOURCES[side]
    path = home / relative
    with _directory(path.parent) as directory, _file(path, directory) as fd:
        initial = _file_state(os.fstat(fd))
        partial = _pending_writes(path, directory)
        # Immutable opening avoids WAL shared-memory creation and journal recovery.
        # Darwin's /dev/fd opens the same file even if the original name is replaced.
        uri = f"file:/dev/fd/{fd}" if sys.platform == "darwin" else path.as_uri()
        with closing(sqlite3.connect(uri + "?mode=ro&immutable=1", uri=True)) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            tables = {name for schema, name, kind, *_ in db.execute("PRAGMA table_list")
                      if schema == "main" and kind == "table"}
            for table, columns in required.items():
                if table not in tables:
                    raise ValueError("Missing local index table")
                db.execute(f"SELECT {columns} FROM {table} LIMIT 0")
            yield db, partial
        if (_file_state(os.fstat(fd)) != initial
                or _file_state(path.lstat()) != initial
                or _pending_writes(path, directory) != partial):
            raise ValueError("Local index changed while reading")


def check_sources(hosts):
    """Inspect the selected local index schemas without querying session rows."""
    result = {}
    for side in _sources(hosts):
        try:
            with _index(Path.home(), side) as (_, partial):
                result[side] = "partial" if partial else "ok"
        except (OSError, ValueError, sqlite3.Error):
            result[side] = "unavailable"
    return result


def _inside(root, value):
    if not isinstance(value, str):
        return False
    path = Path(value)
    if not path.is_relative_to(root) or str(path) != value:
        return False
    try:
        with _directory(path):
            return path.resolve(strict=True) == path
    except (OSError, ValueError, RuntimeError):
        return False


def _local_uri(root, uri):
    if not isinstance(uri, str) or not uri.startswith("file:///"):
        return False
    path = unquote(uri.removeprefix("file://"), errors="strict")
    return Path(path).as_uri() == uri and _inside(root, path)


def _valid_chain(refs, parents, verified):
    """Verify the complete indexed ancestry without opening ancestor logs."""
    active = set()
    stack = [(ref, False) for ref in refs if ref is not None]
    while stack:
        ref, leaving = stack.pop()
        if not isinstance(ref, str) or not _UUID.fullmatch(ref):
            return False
        if leaving:
            active.remove(ref)
            verified.add(ref)
        elif ref not in verified:
            if ref in active:
                return False
            next_refs = parents(ref)
            if next_refs is None:
                return False
            active.add(ref)
            stack.append((ref, True))
            stack.extend((parent, False) for parent in next_refs if parent is not None)
    return True


def _codex_parents(db, root, ref):
    rows = db.execute(
        "SELECT cwd, attached_thread_parent_id, thread_source FROM threads WHERE id=?", (ref,)
    ).fetchmany(2)
    if len(rows) != 1 or not _inside(root, rows[0][0]):
        return None
    _, attached, source = rows[0]
    linked = [parent for parent, in db.execute(
        "SELECT parent_thread_id FROM thread_spawn_edges WHERE child_thread_id=?", (ref,)
    )]
    refs = [parent for parent in (attached, *linked) if parent is not None]
    return refs if refs or source != "subagent" else None


def _codex_entries(db, root, since, until):
    directory = str(root)
    prefix = directory + "/"
    return db.execute("""
        SELECT id, thread_source, attached_thread_parent_id, rollout_path
        FROM threads
        WHERE (cwd COLLATE BINARY = :root OR substr(cwd, 1, length(:prefix)) COLLATE BINARY = :prefix)
          AND updated_at >= :since AND created_at < :until
    """, {"root": directory, "prefix": prefix,
          "since": int(since.timestamp() // 1), "until": until.timestamp()})


def _rollout_paths(base, reported, uid):
    if not isinstance(reported, str) or "\x00" in reported:
        return ()
    path = Path(reported)
    roots = (base / "sessions", base / "archived_sessions")
    if (str(path) != reported or ".." in path.parts
            or not any(path.is_relative_to(root) for root in roots)
            or not re.fullmatch(
                rf"rollout-\d{{4}}-\d{{2}}-\d{{2}}T\d{{2}}-\d{{2}}-\d{{2}}-{uid}"
                rf"(?:_{audit._AUDIT_UUID})?\.jsonl", path.name
            )):
        return ()
    archived = roots[1] / path.name
    return (path,) if path == archived else (path, archived)


def _agy_parents(db, root, ref):
    rows = db.execute("""
        SELECT workspace_uris, nesting_depth, parent_conversation_id
        FROM conversation_summaries WHERE conversation_id=?
    """, (ref,)).fetchmany(2)
    if len(rows) != 1:
        return None
    raw, depth, parent = rows[0]
    workspaces = json.loads(raw)
    if (not isinstance(workspaces, list) or len(workspaces) != 1
            or not _local_uri(root, workspaces[0])
            or type(depth) is not int or depth < 0 or (depth and parent is None)):
        return None
    # Desktop and CLI also encode a top-level missing parent as an empty string.
    return [None if depth == 0 and parent == "" else parent]


def _agy_entries(db, root, since):
    uri = root.as_uri()
    return db.execute("""
        SELECT conversation_id, nesting_depth, source
        FROM (SELECT conversation_id, nesting_depth, source, last_modified_time,
            CASE WHEN json_valid(workspace_uris) THEN
            CASE WHEN json_type(workspace_uris) = 'array' AND json_array_length(workspace_uris) = 1
                THEN json_extract(workspace_uris, '$[0]') END
            END AS workspace FROM conversation_summaries)
        WHERE (workspace COLLATE BINARY = :root
            OR substr(workspace, 1, length(:prefix)) COLLATE BINARY = :prefix)
          AND julianday(last_modified_time) >= julianday(:since)
    """, {"root": uri, "prefix": uri + "/", "since": since.replace(microsecond=0).isoformat()})


def _token(raw, pos):
    match = _LEXEME.match(raw, pos)
    if not match:
        raise ValueError("Incomplete metadata")
    return match.span(1)


def _skip(raw, pos):
    """Skip opaque values lexically without copying or decoding their bytes."""
    start, end = _token(raw, pos)
    symbol = raw[start:start + 1]
    closing_tokens = {b"{": b"}", b"[": b"]"}
    if symbol in (b"}", b"]", b",", b":"):
        raise ValueError("Missing field value")
    stack = [closing_tokens[symbol]] if symbol in closing_tokens else []
    while stack:
        at, end = _token(raw, end)
        symbol = raw[at:at + 1]
        if symbol in closing_tokens:
            stack.append(closing_tokens[symbol])
        elif symbol in (b"}", b"]"):
            if stack.pop() != symbol:
                raise ValueError("Unbalanced metadata")
    return start, end


def _fields(raw, pos, wanted, *, first_only=False):
    """Return only spans for selected direct fields of a JSON object."""
    at, pos = _token(raw, pos)
    if raw[at] != ord("{"):
        raise ValueError("Expected metadata object")
    result = {}
    at, pos = _token(raw, pos)
    if raw[at] == ord("}"):
        return result, pos
    while True:
        if raw[at] != ord('"') or pos - at > 1024:
            raise ValueError("Invalid metadata key")
        field = json.loads(raw[at:pos])
        at, pos = _token(raw, pos)
        if raw[at] != ord(":"):
            raise ValueError("Invalid metadata field")
        start, pos = _skip(raw, pos)
        if field in wanted:
            if field in result:
                raise ValueError("Duplicate metadata field")
            result[field] = start, pos
            if first_only:
                return result, pos
        at, pos = _token(raw, pos)
        if raw[at] == ord("}"):
            return result, pos
        if raw[at] != ord(","):
            raise ValueError("Invalid metadata separator")
        at, pos = _token(raw, pos)


def _scalar(raw, fields, name):
    span = fields.get(name)
    if span is None:
        return None
    start, end = span
    if end - start > 1024 or raw[start] in b"{[":
        raise ValueError("Invalid scalar metadata")
    return json.loads(raw[start:end])


def _object(raw, pos, wanted, *, envelope=False):
    fields, end = _fields(raw, pos, wanted)
    tail = raw[end:].strip()
    if tail != (b"}" if envelope else b""):
        raise ValueError("Invalid metadata envelope")
    return fields


def _outside_window(raw, key, since, until):
    # A schema variant with an identifiable timestamp should not mark another
    # window incomplete. Undated damage still requires a coverage warning.
    try:
        fields, _ = _fields(raw, 0, {key}, first_only=True)
        return not since <= audit._audit_time(_scalar(raw, fields, key)) < until
    except (TypeError, ValueError):
        return False


def _codex_log(stream, uid, role, root, verify, since, until, gaps, sink=None):
    first = stream.readline()
    header = _CODEX_HEADER.match(first[:350])
    if not header or header[2] != b"session_meta":
        raise ValueError("Missing session metadata")
    meta = _object(first, header.end(), {"id", "cwd", "parent_thread_id", "forked_from_id"}, envelope=True)
    cwd = _scalar(first, meta, "cwd")
    parent = _scalar(first, meta, "parent_thread_id")
    fork = _scalar(first, meta, "forked_from_id")
    if (_scalar(first, meta, "id") != uid or (cwd is not None and not _inside(root, cwd))
            or uid in (parent, fork) or not verify([parent, fork])):
        raise ValueError("Unverified rollout ancestry")
    created = audit._audit_time(header[1].decode("ascii"))
    if sink is not None and role != "guardian":
        evidence = hasattr(sink, "tasks")
        # Use the same lower bound for local tasks and their command receipts.
        local_since = max(since, created) if role in ("attached", "agent_created") else since
        # Only a verified attachment can separate its own work from a fork.
        attached = (evidence and role == "attached" and fork is not None
                    and sink.parents.get(uid) == fork and parent in (None, fork))
        if fork and evidence and not attached:
            gaps["task_inherited_history"] += 1
            stream = sink.receipts_only(stream, "codex", uid, role, local_since, until, gaps)
        else:
            options = {"cwd": Path(cwd) if cwd else None} if evidence else {}
            stream = sink.tap(stream, "codex", uid, role, local_since, until, gaps, **options)
    new_thread = since <= created < until
    for raw in stream:
        header = _CODEX_HEADER.match(raw[:350])
        if not header:
            if not _outside_window(raw, "timestamp", since, until):
                gaps["codex_header"] += 1
            continue
        kind = header[2]
        guardian = kind == b"event_msg" and _GUARDIAN_HEADER.match(raw, header.end())
        if kind != b"token_usage_record" and not guardian:
            continue
        try:
            stamp = audit._audit_time(header[1].decode("ascii"))
            if not since <= stamp < until:
                continue
            names = {"thread_id", "response_id"}
            names.update(("guardian", "token_usage") if guardian else ("usage",))
            fields = _object(raw, header.end(), names, envelope=True)
            if guardian:
                marker = fields.get("guardian")
                if marker is None or raw[marker[0]] != ord("{"):
                    continue
            owner = _scalar(raw, fields, "thread_id")
            if owner != uid and (not guardian or owner is not None):
                if fork and owner == fork:
                    continue
                raise ValueError("Mismatched usage record")
            response = _scalar(raw, fields, "response_id")
            start, _ = fields["token_usage" if guardian else "usage"]
            tokens, _ = _fields(raw, start, audit._AUDIT_CHECK_FIELDS)
            counts = audit._audit_counts({name: _scalar(raw, tokens, name) for name in tokens})
            if not isinstance(response, str) or not response or counts is None:
                raise ValueError("Invalid usage metadata")
        except (KeyError, UnicodeError, ValueError):
            gaps["codex_usage"] += 1
            continue
        yield response, ("guardian" if guardian else role), counts, stamp, uid, bool(fork), new_thread


def _agy_log(stream, role, since, until, gaps):
    names = {"created_at", "step_index", *audit._GEMINI_USAGE_FIELDS}
    # Exports may be reordered, so an out-of-window first step is not a cutoff.
    for raw in stream:
        header = _AGY_HEADER.match(raw[:350])
        if not header:
            if not _outside_window(raw, "created_at", since, until):
                gaps["agy_header"] += 1
            continue
        kind = header[1]
        if kind not in (b"PLANNER_RESPONSE", b"CHECKPOINT"):
            continue
        try:
            fields = _object(raw, 0, names)
            stamp = audit._audit_time(_scalar(raw, fields, "created_at"))
            if not since <= stamp < until:
                continue
            index = _scalar(raw, fields, "step_index")
            if type(index) is not int or index < 0:
                raise ValueError("Invalid step index")
            counts = [_scalar(raw, fields, name) for name in audit._GEMINI_USAGE_FIELDS]
            if any(type(count) is not int or count < 0 for count in counts):
                raise ValueError("Invalid usage metadata")
        except (TypeError, ValueError):
            gaps["agy_usage"] += 1
            continue
        yield index, stamp, ("checkpoint" if kind == b"CHECKPOINT" else role), dict(
            records=1, input=counts[0], cache_read=counts[1], output=counts[2]
        )


def _scan(paths, read):
    for path in paths:
        try:
            with _directory(path.parent) as directory, _file(path, directory) as fd:
                with open(fd, "rb", closefd=False) as stream:
                    return list(read(stream))
        except FileNotFoundError:
            continue
    raise ValueError("Missing indexed log")


def _collect_source(side, db, home, root, since, until, mirrors, coverage, gaps, sink=None):
    codex = side == "codex"

    def parents(ref):
        return _codex_parents(db, root, ref) if codex else _agy_parents(db, root, ref)

    verified = set()

    def verify(refs):
        return _valid_chain(refs, parents, verified)

    entries = _codex_entries(db, root, since, until) if codex else _agy_entries(db, root, since)
    base = (home / _SOURCES[side][0]).parent
    for uid, *detail in entries:
        try:
            if not isinstance(uid, str) or not _UUID.fullmatch(uid) or not verify([uid]):
                raise ValueError("Unverified indexed workspace or ancestry")
        except (TypeError, ValueError):
            gaps[side + "_scope"] += 1
            continue
        if hasattr(sink, "parents"):
            linked = set(parents(uid)) - {None}
            if len(linked) == 1:
                sink.parents[uid] = linked.pop()
        if codex:
            source, attached, reported = detail
            role = {"user": "attached" if attached else "root", "subagent": "worker",
                    "guardian_review": "guardian", "agent_created_thread": "agent_created"}.get(source, "unknown")
            paths = _rollout_paths(base, reported, uid)

            def read(stream):
                return _codex_log(stream, uid, role, root, verify, since, until, gaps, sink)
        else:
            depth, source = detail
            role = ("worker" if depth else "cli" if side == "antigravity-cli"
                    or source == "CORTEX_TRAJECTORY_SOURCE_CLI" else "root")
            mirrors[uid] = role
            paths = [base / "brain" / uid / ".system_generated/logs/transcript_full.jsonl"]

            def read(stream):
                if sink is not None:
                    stream = sink.tap(stream, side, uid, role, since, until, gaps)
                return _agy_log(stream, role, since, until, gaps)
        tasks = getattr(sink, "tasks", [])
        task_offset = len(tasks)
        offset = len(sink.rows) if sink is not None else 0
        try:
            records = _scan(paths, read)
        except (OSError, TypeError, ValueError):
            if sink is not None:
                del tasks[task_offset:]
                del sink.rows[offset:]
            gaps[side + "_log"] += 1
            continue
        if not records:
            continue
        coverage[side + "_logs"] += 1
        if codex:
            yield from records
        else:
            for index, stamp, role, counts in records:
                yield (uid, index, stamp), role, counts


def _agy_aggregate(records, origins, coverage, gaps):
    # Preserve the indexed origin even if only one mirror has in-window steps.
    seen, conflicts, ambiguous, active = {}, set(), set(), set()
    for key, role, counts in records:
        uid = key[0]
        active.add(uid)
        roles = origins[uid]
        if "worker" in roles and len(roles) > 1:
            ambiguous.add(uid)
            continue
        if role != "checkpoint" and "cli" in roles:
            role = "cli"
        if key not in seen:
            seen[key] = role, counts
        elif seen[key] == (role, counts):
            coverage["agy_duplicates"] += 1
        else:
            conflicts.add(key)
    totals = defaultdict(Counter)
    for key, (role, counts) in seen.items():
        if key not in conflicts:
            totals[role].update(counts)
    if active:
        coverage["agy_mirrors"] = sum(len(origins[uid]) > 1 for uid in active)
    if ambiguous:
        gaps["agy_role_conflict"] = len(ambiguous)
    if conflicts:
        gaps["agy_conflicts"] = len(conflicts)
    return dict(totals)


def _codex_aggregate(records, coverage, gaps):
    seen = {}
    conflicts = set()
    for response, role, counts, stamp, uid, fork, new_thread in records:
        previous = seen.get(response)
        if previous is None:
            seen[response] = role, counts, stamp, uid, fork, new_thread
        elif previous[:2] == (role, counts) and (role == "guardian" or previous[3] == uid):
            coverage["codex_duplicates"] += 1
        else:
            conflicts.add(response)
    if conflicts:
        gaps["codex_conflicts"] = len(conflicts)
    totals, by_thread, context = defaultdict(Counter), defaultdict(list), defaultdict(Counter)
    for response, (role, counts, stamp, uid, fork, new_thread) in seen.items():
        if response in conflicts:
            continue
        uncached = counts["input_tokens"] - counts["cached_input_tokens"]
        totals[role].update(records=1, uncached=uncached,
                            **{name: counts[key] for name, key in audit._AUDIT_USAGE_FIELDS.items()})
        if role != "guardian":
            by_thread[uid].append((stamp, role, counts["input_tokens"], uncached, fork, new_thread))
    for events in by_thread.values():
        previous = None
        for stamp, role, input_tokens, uncached, fork, new_thread in sorted(events):
            labels = ["all"]
            if previous is None and new_thread and role in ("attached", "worker"):
                labels.append(role + "_first")
                if fork:
                    labels.append(role + "_fork")
            if previous and stamp - previous[0] >= timedelta(hours=1) and previous[1] >= _LARGE_CONTEXT:
                labels.append("long_gap")
            for label in labels:
                large = uncached >= _LARGE_CONTEXT
                context[label].update(requests=1, uncached=uncached, large=int(large),
                                      large_uncached=uncached if large else 0)
            previous = stamp, input_tokens
    return dict(totals), dict(context)


def collect(root: Path, hosts: list[str], since: datetime, until: datetime, *, receipts=False, evidence=None) -> dict:
    """Return aggregate metadata observations for [since, until)."""
    if since.utcoffset() is None or until.utcoffset() is None or since >= until:
        raise ValueError("Select a nonempty time window with explicit offsets")
    if evidence is not None:
        project = evidence.project
        if (not receipts or project.access != "evidence" or project.root != root
                or project.hosts != hosts or since < project.authorized_since):
            raise ValueError("Evidence outside authorized scope")
    if root == Path("/") or not _inside(root, str(root)):
        raise ValueError("Select an existing canonical project directory")
    home = Path.home()
    coverage, gaps, agy_records = Counter(), Counter(), []
    codex, context, origins = {}, {}, defaultdict(list)
    if receipts:
        if __package__:
            from . import project_receipts
        else:
            import project_receipts
    events = []
    for side in _sources(hosts):
        sink = (evidence.sink(side) if evidence is not None else
                project_receipts.Sink(side) if receipts else None)
        observed, missing, indexed = Counter(), Counter(), {}
        try:
            with _index(home, side) as (db, partial):
                records = list(_collect_source(side, db, home, root, since, until, indexed, observed, missing, sink))
        except (OSError, ValueError, sqlite3.Error):
            gaps[side + "_index"] += 1
            continue
        if receipts:
            events.extend(sink.rows)
            if evidence is not None:
                evidence.tasks.extend(sink.tasks)
        if partial:
            missing[side + "_uncheckpointed_index"] += 1
        if side == "codex":
            codex, context = _codex_aggregate(records, observed, missing)
        else:
            for uid, role in indexed.items():
                origins[uid].append(role)
            agy_records.extend(records)
        coverage.update(observed)
        gaps.update(missing)
    agy = _agy_aggregate(agy_records, origins, coverage, gaps)
    extra = {}
    if receipts:
        extra["workflow_api"] = project_receipts.summarize(events, origins, gaps)
    if evidence is not None:
        extra["dispatch"] = evidence.summary(events, origins, gaps)
    return dict(since=since.isoformat(), until=until.isoformat(),
                status="partial" if gaps else "observed" if codex or agy or events or extra.get("dispatch", {}).get("routes") else "empty",
                codex=codex, agy=dict(agy), coverage=dict(coverage), gaps=dict(gaps), context=context, **extra)


def markdown(report: dict) -> str:
    lines = ["# 项目用量", "", f"时间窗 [{report['since']}, {report['until']})",
             "", f"状态 **{report['status']}**"]
    for label, key in (("Codex", "codex"), ("Antigravity", "agy"),
                       ("上下文", "context"), ("覆盖情况", "coverage"), ("缺口", "gaps")):
        lines += ["", f"## {label}", ""]
        group = report[key]
        if not group:
            lines.append("无观测记录。")
        for name, values in sorted(group.items()):
            if isinstance(values, dict):
                fields = ", ".join(f"{field} {count:,}" for field, count in values.items())
            else:
                fields = f"{values:,}"
            lines.append(f"- {name} — {fields}")
    if "workflow_api" in report:
        lines += ["", "## API 回执", ""]
        api = report["workflow_api"]
        for row in api["routes"]:
            counts = "，".join(f"{k} {v:,}" for k, v in row.items() if type(v) is int)
            lines.append(f"- {row['executor']} / {row['provider']} — {counts}")
        if not api["routes"]:
            lines.append("未观察到可归属的 API 回执。")
        lines.append("合计 " + "，".join(f"{k} {v:,}" for k, v in api["totals"].items()))
    if "dispatch" in report:
        if __package__:
            from . import project_evidence
        else:
            import project_evidence
        lines.extend(project_evidence.markdown(report))
    return "\n".join(lines) + "\n"
