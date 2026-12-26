"""Reduce verified command results to anonymous per-executor counters."""

from collections import Counter, defaultdict
from dataclasses import dataclass
import re

if __package__:
    from . import project_usage as usage, receipt_events, workflow_audit as audit
else:
    import project_usage as usage
    import receipt_events
    import workflow_audit as audit


@dataclass(frozen=True)
class Outcome:
    state: str
    category: str = ""
    identity: str = ""
    model: str = ""
    counts: tuple = ()


UNKNOWN = Outcome("unconfirmed")
ERRORS = {
    "credentials_unavailable": "credentials", "invalid_credentials": "credentials",
    "invalid_credentials_file": "credentials", "invalid_arguments": "input_error",
    "invalid_prompt": "input_error", "invalid_batch_record": "input_error",
    "unsafe_batch_id": "input_error", "empty_batch": "input_error",
    "io_error": "io_error", "transport_error": "transport_error",
    "redirect_rejected": "redirect_rejected", "invalid_response": "response_error",
    "incomplete_output": "response_error", "unsafe_response": "response_error",
    "invalid_usage": "response_error",
}


def _failure(reason):
    if not isinstance(reason, str):
        return UNKNOWN
    kind = "http_errors" if re.fullmatch(r"http_[45][0-9]{2}", reason) else ERRORS.get(reason)
    return Outcome("failed", kind) if kind else UNKNOWN


def _row(provider, line, batch_index):
    # Ignore answer text and batch labels, including user-provided request IDs.
    raw = line.encode()
    fields = usage._object(raw, 0, {"line", "model", "object", "id", "status", "error", "usage"})
    def get(name):
        return usage._scalar(raw, fields, name)

    if get("line") != batch_index or ("line" in fields and type(get("line")) is not int):
        return UNKNOWN
    if get("error") is not None and "usage" not in fields:
        return _failure(get("error")) if batch_index else UNKNOWN
    expected = "response" if provider == "openai" else "chat.completion"
    if (get("object") != expected or get("error") is not None
            or not re.fullmatch(r"[A-Za-z0-9_.-]{1,160}", get("model") or "")):
        return UNKNOWN
    keys = ("input" if provider == "openai" else "prompt",
            "output" if provider == "openai" else "completion")
    counts = {}
    names = {"total_tokens", "prompt_cache_hit_tokens"}
    for prefix in keys:
        names.update((prefix + "_tokens", prefix + "_tokens_details"))
    spans, _ = usage._fields(raw, fields["usage"][0], names)
    for name, (start, _) in spans.items():
        if name.endswith("_details"):
            if raw[start:start+4] == b"null":
                continue
            details, _ = usage._fields(raw, start, {"cached_tokens", "reasoning_tokens"})
            counts[name] = {k: usage._scalar(raw, details, k) for k in details}
        else:
            counts[name] = usage._scalar(raw, spans, name)
    status = get("status")
    if status not in ("completed", "failed", "incomplete", "cancelled"):
        return UNKNOWN
    obj = dict(object=expected, id=get("id"), model=get("model"), status=status, usage=counts)
    parsed = audit.parse_receipt(obj)
    if not parsed or parsed[0] != {"openai":"OpenAI API", "deepseek":"DeepSeek API"}[provider]:
        return UNKNOWN
    _, identity, ok, values, _ = parsed
    inp, out, cached, reasoning = values
    total = counts.get("total_tokens", inp + out)
    if (type(total) is not int or total != inp + out or (cached or 0) > inp
            or (reasoning or 0) > out or not re.fullmatch(r"[A-Za-z0-9_.:-]+", identity)):
        return UNKNOWN
    return Outcome("success" if ok else "failed", "" if ok else "failed_receipts",
                   identity, obj["model"], values)


def _results(provider, code, output, batch):
    if type(code) is not int or not output:
        return (UNKNOWN,)
    if code and output.startswith("workflow-api: "):
        return (_failure(output.removeprefix("workflow-api: ")),)
    results = []
    for i, line in enumerate(output.split("\n") if batch else [output], 1):
        try:
            results.append(_row(provider, line, i if batch else None))
        except (KeyError, ValueError, TypeError, RecursionError, OverflowError):
            results.append(UNKNOWN)
    if not batch and code and results[0].state != "failed":
        return (UNKNOWN,)
    if batch and code and all(row.state == "success" for row in results):
        # No failed row explains the non-zero exit. Batch output may be incomplete.
        results.append(UNKNOWN)
    return tuple(results)


class Sink:
    """Keep only bounded receipt evidence; never retain raw command output."""

    def __init__(self, side):
        self.host = "codex" if side == "codex" else "agy"
        self.rows = []

    def tap(self, stream, side, uid, role, since, until, gaps):
        return receipt_events.tap(stream, side, uid, role, since, until, self, gaps)

    def append(self, event):
        uid, role, key, _, provider, code, output, batch = event
        self.rows.append(((self.host, uid, key), role, provider, _results(provider, code, output, batch)))


def summarize(events, origins, gaps):
    # Merge log copies by execution identity before deduplicating provider receipts.
    commands = defaultdict(set)
    for key, role, provider, outcomes in events:
        host, uid, _ = key
        if host == "agy":
            roles = set(origins[uid])
            if "worker" in roles and len(roles) > 1:
                role = "unknown"
            elif "cli" in roles:
                role = "cli"
        commands[key].add((host + "/" + role, provider, outcomes))
    routes = defaultdict(Counter)
    receipts = defaultdict(list)
    duplicates = len(events) - len(commands)
    for copies in commands.values():
        if len(copies) > 1 and len({c[:2] for c in copies}) == 1:
            copies = {c for c in copies if c[2] != (UNKNOWN,)} or copies
        if len(copies) != 1:
            gaps["api_command_conflicts"] += 1
            continue
        executor, provider, outcomes = next(iter(copies))
        route = (executor, provider)
        routes[route]["commands"] += 1
        if executor.endswith("/unknown"):
            gaps["api_unknown_executor"] += 1
        for outcome in outcomes:
            if outcome.identity:
                receipts[provider, outcome.identity].append((route, outcome))
            else:
                routes[route][outcome.state] += 1
                if outcome.category:
                    routes[route][outcome.category] += 1

    conflicts = repeated = 0
    for (provider, _), copies in receipts.items():
        evidence = {outcome for _, outcome in copies}
        if len(evidence) != 1:
            conflicts += 1
            continue
        repeated += len(copies) - 1
        owners = {route for route, _ in copies}
        if len(owners) > 1:
            gaps["api_ambiguous_executor"] += 1
        row = routes[next(iter(owners)) if len(owners) == 1 else ("unattributed", provider)]
        result = next(iter(evidence))
        row[result.state] += 1
        if result.category:
            row[result.category] += 1
        for label, count in zip(("input", "output", "cached", "reasoning"), result.counts):
            if count is not None:
                row[label] += count
            else:
                row[label + "_missing"] += 1
        row["tokens"] += sum(result.counts[:2])

    totals = Counter(commands=0, success=0, failed=0, unconfirmed=0, tokens=0)
    rows = []
    for (executor, provider), counts in sorted(routes.items()):
        totals.update(counts)
        rows.append(dict(executor=executor, provider=provider, **counts))
    if conflicts:
        gaps["api_receipt_conflicts"] += conflicts
    if totals["unconfirmed"]:
        gaps["api_unconfirmed"] += totals["unconfirmed"]
    totals.update(command_copies=duplicates, receipt_copies=repeated, conflicts=conflicts)
    return dict(routes=rows, totals=dict(totals))
