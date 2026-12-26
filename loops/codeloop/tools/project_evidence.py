"""Optional task screening. Only reviewed, unchanged candidates can become misses."""

from collections import Counter, defaultdict
import hashlib
import json
import re

if __package__:
    from . import project_receipts, project_usage, task_events, workflow_audit as audit
else:
    import project_receipts, project_usage, task_events, workflow_audit as audit


def _digest(*values):
    return hashlib.sha256(json.dumps(values, ensure_ascii=False).encode()).hexdigest()


_RESTRICTION = re.compile(
    r"(?:不要|不得|禁止|不允许|不)\s*(?:外发|外传|"
    r"(?:调用|使用|交给|用)\s*(?:任何\s*)?(?P<service>OpenAI|DeepSeek|workflow-api|外部|API)(?![a-z]))",
    re.I,
)


def _screen(task):
    # A restriction on one provider does not exempt other deliverables.
    excluded = set()
    for match in _RESTRICTION.finditer(task.request):
        service = (match["service"] or "").lower()
        if service in ("openai", "deepseek"):
            excluded.add(service)
        else:
            excluded.update(("openai", "deepseek"))
    request = re.sub(r"(?:调用|使用|交给|用)\s*(?:OpenAI|DeepSeek|workflow-api)(?![a-z])",
                     "", task.request, flags=re.I)
    actor = "worker" if task.role == "worker" else "root"
    outputs = [(task.key, task.key, actor, text) for text in task.outputs]
    rows = audit._api_screen(task.key, task.key, request, [], outputs, complete=task.complete)
    found = {(r["provider"], r["kind"]): r["state"] for r in rows}
    active = set(audit._api_intents(request))
    local = "仅本地" in request
    for provider, kind, pattern in audit._API_INTENTS:
        pair = provider, kind
        if local or provider in excluded:
            if pair in found or re.search(pattern, request, re.I):
                found[pair] = "reasonable_direct" if task.complete else "unknown"
            continue
        if not re.search(pattern, request, re.I):
            continue
        exempt = (audit._api_exempt(kind, request)
                  or kind == "batch" and re.search(r"精确去重|按(?:编号|ID|主键|字节)去重|简单分类", request))
        if pair not in found and (exempt or re.search("复用已有", request)):
            found[pair] = "reasonable_direct" if task.complete else "unknown"
        elif pair in found and exempt and pair not in active:
            found[pair] = "reasonable_direct" if task.complete else "unknown"
    return tuple(sorted((p, k, state) for (p, k), state in found.items()))


class Sink(project_receipts.Sink):
    receipts_only = project_receipts.Sink.tap

    def __init__(self, side, root):
        super().__init__(side)
        self.root = root
        self.parents = {}
        self.tasks = []

    def tap(self, stream, side, uid, role, since, until, gaps, *, cwd=None):
        stream = self.receipts_only(stream, side, uid, role, since, until, gaps)
        tasks = []
        yield from task_events.tap(stream, side, uid, role, since, until, tasks, gaps, root=self.root, cwd=cwd,
                                   verified_worker=role == "worker" and uid in self.parents)
        for task in tasks:
            signals = _screen(task)
            artifacts = tuple(_digest(text) for text in (task.outputs if signals else ())
                              if audit._api_reverse(text) or any(
                                  audit._api_artifact(kind, text) for _, kind, _ in signals))
            self.tasks.append(((self.host, uid, task.key), role, task.commands, signals,
                               _digest(task.request, task.outputs), task.complete,
                               self.parents.get(uid), artifacts))


class Evidence:
    def __init__(self, project):
        self.project = project
        self.tasks = []

    def sink(self, side):
        return Sink(side, self.project.root)

    def summary(self, events, origins, gaps):
        commands, owners, copies = defaultdict(set), defaultdict(set), defaultdict(set)
        receipt_keys = defaultdict(set)
        for key, _, provider, outcomes in events:
            for row in outcomes:
                if row.identity:
                    receipt_keys[provider, row.identity].add(key)
            commands[key].add((provider, outcomes))
        forwarded = set()
        for key, role, keys, signals, digest, complete, parent, artifacts in self.tasks:
            host, uid, _ = key
            if host == "agy":
                roles = set(origins[uid])
                if "worker" in roles and len(roles) > 1:
                    complete = False
                elif "cli" in roles:
                    role = "cli"
            if parent and role == "worker" and complete:
                for provider, kind, state in signals:
                    if state == "candidate":
                        forwarded.update((host, parent, provider, kind, artifact) for artifact in artifacts)
            copies[key].add((role, keys, signals, digest, complete, artifacts))
            for cmd in keys:
                owners[host, uid, cmd].add(key)
        routes, refs = defaultdict(Counter), []
        for key, variants in copies.items():
            if len(variants) != 1:
                gaps["task_conflicts"] += 1
                continue
            host, uid, _ = key
            role, keys, signals, digest, complete, artifacts = next(iter(variants))
            matched = defaultdict(set)
            for cmd in keys:
                identity = host, uid, cmd
                results = commands.get(identity, ())
                if len(results) > 1 and len({p for p, _ in results}) == 1:
                    results = {r for r in results if r[1] != (project_receipts.UNKNOWN,)} or results
                if len(results) > 1 or len(owners[identity]) > 1:
                    complete = False
                for provider, outcomes in results:
                    if any(row.identity and len(receipt_keys[provider, row.identity]) > 1 for row in outcomes):
                        matched[provider].add("unconfirmed")
                    batch_states = {row.state for row in outcomes}
                    matched[provider].update(batch_states if len(batch_states) == 1 else {"unconfirmed"})
            counts = Counter(p for p, _, _ in signals)
            for provider, kind, state in signals:
                states = matched[provider]
                executor = host + "/" + role
                if (not states and state == "candidate" and any(
                        (host, uid, provider, kind, artifact) in forwarded for artifact in artifacts)):
                    gaps["task_possible_forward"] += 1
                    state = "insufficient"
                if (not complete or "unconfirmed" in states
                        or states and (counts[provider] > 1 or state == "reasonable_direct")):
                    state = "insufficient"
                elif states:
                    state = "dispatched" if "success" in states else "blocked"
                elif state == "candidate" and any(gaps[name] for name in (
                        "api_" + host + ("_command" if host == "codex" else "_calls"),
                        "task_" + host + "_event")):
                    state = "insufficient"
                elif state == "candidate":
                    ref = _digest(str(self.project.root), key, role, provider, kind, digest, list(map(str, keys)))
                    state = self.project.reviews.get(ref, state)
                    refs.append(dict(ref=ref, executor=executor, provider=provider, kind=kind, state=state))
                elif state != "reasonable_direct":
                    state = "insufficient"
                routes[executor, provider][state] += 1
        totals = sum(routes.values(), Counter())
        return dict(routes=[dict(executor=e, provider=p, **row) for (e,p), row in sorted(routes.items())],
                    totals=dict(totals), cases=sorted(refs, key=lambda x: x["ref"]))


def _metrics(report):
    ctx = report["context"]
    counts = report["dispatch"]["totals"]
    def get(group, field="requests"):
        return ctx.get(group, {}).get(field, 0)
    return {
        "attached_large": (get("attached_first", "large"), get("attached_first")),
        "worker_fork": (get("worker_fork"), get("worker_first")),
        "long_gap_large": (get("long_gap", "large"), get("long_gap")),
        "large_uncached_share": (get("all", "large_uncached"), get("all", "uncached")),
        "reviewed_miss_rate": (counts.get("confirmed_miss", 0),
                               counts.get("confirmed_miss", 0) + counts.get("dispatched", 0)),
    }


def analyze(project, start, end, split=None):
    if project.access != "evidence" or start < project.authorized_since:
        raise ValueError("Task evidence not authorized")
    def window(a, b):
        return project_usage.collect(project.root, project.hosts, a, b, receipts=True, evidence=Evidence(project))
    if split is None:
        return window(start, end)
    if not start < split < end:
        raise ValueError("Boundary outside authorized window")
    before, after = window(start, split), window(split, end)
    metrics = {}
    base = _metrics(before)
    for name, (n, d) in _metrics(after).items():
        a, b = base[name]
        # Task coverage can be partial even when both Codex usage windows are complete.
        comparable = b and d and not any(
            key.startswith("codex_") for r in (before, after) for key in r["gaps"])
        if name == "reviewed_miss_rate":
            comparable = b and d and not before["gaps"] and not after["gaps"] and not any(
                r["dispatch"]["totals"].get(k) for r in (before, after) for k in ("candidate", "insufficient"))
        metrics[name] = dict(before=[a,b], after=[n,d], delta_pp=round(100*(n/d-a/b), 3) if comparable else None)
    after["comparison"] = dict(baseline=before, metrics=metrics)
    return after


def markdown(report):
    lines = ["", "## API 分派", ""]
    for row in report["dispatch"]["routes"]:
        counts = "，".join(f"{k} {v}" for k, v in row.items() if type(v) is int)
        lines.append(f"- {row['executor']} / {row['provider']} — {counts}")
    for row in report["dispatch"]["cases"]:
        lines.append(f"- {row['executor']} / {row['provider']} / {row['kind']} — {row['state']} {row['ref']}")
    if not report["dispatch"]["routes"]:
        lines.append("未观察到可分类的交付物。")
    if "comparison" in report:
        data = report["comparison"]
        baseline = data["baseline"]
        lines += ["", "## 分窗观察", "", f"基线 [{baseline['since']}, {baseline['until']}) {baseline['status']}",
                  "变化按百分点列出。样本不足或覆盖不完整时不计算差值。"]
        for name, row in data["metrics"].items():
            a, b = row["before"]
            n, d = row["after"]
            delta = row["delta_pp"]
            lines.append(f"- {name} — {a}/{b} → {n}/{d}，{delta if delta is not None else '不可比'}")
        lines.extend(["", "### 基线分派", *markdown(baseline)[3:]])
    return lines
