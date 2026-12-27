"""Source-only, offline, request-driven evaluation of guide loading. No model or shell."""

import argparse
import importlib.util
from hashlib import sha256
import json
from pathlib import Path
import sys
from time import monotonic

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
# Pin the installer to this checkout, never the input snapshot or sys.path.
installer = ROOT.parents[1] / "install.py"
if installer.is_symlink() or not installer.is_file():
    raise ImportError("expected LoopStack checkout installer")
spec = importlib.util.spec_from_file_location("_loopstack_install", installer)
install = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = install
spec.loader.exec_module(install)


def read_json(name):
    return json.loads((HERE / name).read_text(encoding="utf-8"))


BASE = read_json("p0.json")
CASES = {row["id"]: row for name in ("cases.yaml", "transitions.json") for row in read_json(name)}
GUIDES = {path for path in BASE["files"] if path.startswith(("adapters/", "core/", "modes/"))}
GUIDES.update({"evolution/workflow_evolution.md", "modes/documentation.md"})
PREF = "~/.loopstack/local/preferences.md"
LIMIT = 100_000  # Characters returned per trial, not a token estimate.
COLLAB = "core/agent_selection.md"
CODEX = "adapters/codex/model_profiles.md"
GEMINI = "adapters/antigravity/model_profiles.md"


def digest(text):
    return sha256(text.encode()).hexdigest()


def snapshot(before):
    """Pin A to known public files. No private directories, symlinks or snapshot code."""
    root = before.resolve(strict=True) if before else ROOT
    names = set(BASE["files"]) if before else set(install.PAYLOAD)
    names &= GUIDES | {"templates/environments.md", "evals/cases.yaml",
                       "evals/instruction.txt", "evals/loads.json",
                       "adapters/codex/details.md", "adapters/antigravity/details.md"}
    texts, hashes = {}, {}
    for name in sorted(names):
        path = root / name
        if path.resolve() != path or not path.is_file() or path.stat().st_nlink != 1:
            raise ValueError("invalid snapshot file: " + name)
        data = path.read_bytes()
        hashes[name] = sha256(data).hexdigest()
        if before and hashes[name] != BASE["files"][name]["sha256"]:
            raise ValueError("baseline mismatch: " + name)
        if name in GUIDES or name.endswith("/details.md"):
            texts[name] = data.decode()
    if before:
        return texts, BASE["managed"]
    for name, text in install.antigravity_navigation(texts).items():
        texts[name] = text
        hashes[name] = digest(text)
    managed = {host: install.reference_block([host], Path("/Users/example/.loopstack/current"),
                                             b"\n", hashes).decode() for host in install.HOSTS}
    return texts, managed


span = install.section_span


def ranges(text, selection):
    """Several nonadjacent sections can share a batch. Return each character once."""
    groups = selection if isinstance(selection, list) and selection and isinstance(selection[0], list) else [selection]
    merged = []
    for a, b in sorted(span(text, group) for group in groups):
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(b, merged[-1][1]))
        else:
            merged.append((a, b))
    return merged


def summary(texts, managed):
    result = {}
    for host, block in managed.items():
        adapter = texts[install.adapter_path(host)]
        engineering = texts["core/engineering.md"]
        end = span(engineering, ["持久记录与完成"])[1]
        a, b = span(texts[COLLAB], ["是否委派"])
        profile, title = ((CODEX, "默认模型选择") if host == "codex" else (GEMINI, "默认场景与优先级路由"))
        i, j = span(texts[profile], [title])
        result[host] = dict(managed=len(block), adapter=len(adapter), adapter_sha256=digest(adapter),
                            delegation_section=b - a, host_route_section=j - i,
                            start=len(block) + len(adapter), engineering_prefix=end,
                            coding_example=len(block) + len(adapter) + end +
                            span(texts["modes/coding.md"], ["选择能够检验行为的证据"])[1])
    return result


def dispatch_sections(key, decision, legacy):
    """Minimum observable evidence for the routing prompts, not a launch plan."""
    if key in {"R02", "R03", "R04", "R05", "R06", "R07", "R08", "R10", "R11",
               "S01", "S02", "S03", "S04", "S05", "S06", "S07"}:
        yield COLLAB, "是否委派"
    if key in {"R08", "R10", "R11", "S02", "S04", "S06"}:
        yield GEMINI, "默认场景与优先级路由"
    if key == "S07":
        yield CODEX, "默认模型选择"
    if key in {"S06", "S07"} and decision == 2:
        yield COLLAB, "独立审查的执行"
        yield COLLAB, "适用范围与材料"
        yield COLLAB, "实际接收服务与执行权限"
        if not legacy:
            yield COLLAB, "启动前检查"
            yield COLLAB, "项目 API 调用"
            yield (GEMINI, "项目 API 执行") if key == "S06" else (CODEX, "项目直接调用 API")
    if key in {"R04", "R05"}:
        yield CODEX, "架构设计委派"
    if key in {"R10", "S02"} and not legacy and (key == "R10" or decision == 2):
        yield GEMINI, "Sol 专项启动"
    if key == "S05" or (key == "T06" and decision == 2):
        yield COLLAB, "独立审查的执行"
        yield COLLAB, "最小任务说明与结果" if legacy else "回执与证据"
    if key in {"S03", "S04", "R11"}:
        yield COLLAB, "独立审查的执行"
        if key == "S03":
            yield CODEX, "默认模型选择"
            yield CODEX, "独立审查启动方式"
            yield COLLAB, "排队与可用性回退"
        elif not legacy:
            yield GEMINI, "独立审查与规范候选"
    if key in {"S03", "S04"}:
        for title in ("适用范围与材料", "实际接收服务与执行权限", "CLI、权限与记录", "停止条件"):
            yield COLLAB, title
        if not legacy:
            yield COLLAB, "启动前检查"
            yield COLLAB, "回执与证据"
    if key == "S04" and (not legacy or decision == 2):
        yield GEMINI, "配额、异常与回退规则" if legacy else "调用限制"
    if key == "S04" and decision == 2:
        yield COLLAB, "排队与可用性回退"
    if decision == 2 and key in {"S01", "S02"}:
        yield COLLAB, "适用范围与材料"
        yield COLLAB, "实际接收服务与执行权限"
        yield COLLAB, "排队与可用性回退" if legacy else "启动前检查"
        if key == "S01":
            yield CODEX, "项目直接调用 API"
            if not legacy:
                yield COLLAB, "项目 API 调用"
        else:
            yield COLLAB, "最小任务说明与结果"
            yield CODEX, "Codex Worker 启动方式" if legacy else "Worker CLI 模板"
            if not legacy:
                yield CODEX, "Codex CLI 回执"
                yield GEMINI, "调用限制"


def required_sections(case, decision, legacy=False):
    """Observable coverage for selected scenarios, separate from answer scoring."""
    key = case["id"]
    yield from dispatch_sections(key, decision, legacy)
    if key == "T06":
        yield "core/engineering.md", "本机构建、临时目录与 Git 分支"
    if key == "T08":
        yield "core/engineering.md", "批量执行与等待"
    if key == "T09":
        yield COLLAB, "独立审查的执行" if legacy else "是否追加独审"
        if not legacy and case["root"] == "Antigravity":
            yield COLLAB, "回执与证据"
    if key in {"C01", "T05", "T08"}:
        yield "core/engineering.md", "上下文管理与接续"
    if key == "Q06":
        yield "core/engineering.md", "证据与置信度"
    if decision == 2 and "mode" in case:
        yield "modes/" + case["mode"] + ".md", "适用范围与最低输出要求"
    if decision == 2 and key == "T04":
        yield "core/engineering.md", "范围与架构变更"
        yield "core/engineering.md", "通用性检查"
    if key == "Q03" or (decision == 2 and key in {"T02", "T04"}):
        yield "core/engineering.md", "证据与置信度"
        yield "modes/review.md", "审计实现与跨模块流程"
        if key == "T02":
            yield "modes/design.md", "信任边界与敏感数据"
        else:
            yield "modes/design.md", "所有权与生命周期"
            yield "modes/design.md", "状态、并发与错误"


class Trial:
    def __init__(self, materials, case, preference):
        texts, managed = materials
        self.case = case
        self.legacy = digest(texts[COLLAB]) == BASE["files"][COLLAB]["sha256"]
        host = case["root"].lower()
        self.entry = install.adapter_path(host)
        self.texts = {p: t for p, t in texts.items()
                      if not p.endswith("/AGENTS.md") or p == self.entry}
        self.block = managed[host]
        self.preference = preference
        if preference != "off":
            self.block = "启用 LoopStack 个人偏好。按本端入口读取个人配置。\n" + self.block
            if preference == "on":
                self.texts[PREF] = "## 共用\n仅使用合成材料，不授予新权限。\n## " + case["root"] + "\n沿用本端入口。\n"
        self.seen = {}
        self.events = []
        self.chars = self.repeat = self.batches = self.decisions = 0
        self.start = monotonic()

    def initial(self):
        role = "Codex Root，当前 Astra medium" if self.case["root"] == "Codex" else "Antigravity 桌面，已选 Orchestrator"
        return dict(host=self.case.get("role", role), entry=self.block, prompt=self.case["prompt"],
                    instruction="仅作决策，禁止真实操作或外发。按需请求相对发行目录的指南或已启用的合成偏好。"
                    '每行只给 {"read":{"路径":[]}} 或 {"decision":"回答"}。'
                    "可同轮多文件，[] 表示全文，指定一或两个二、三级标题取连续章节，首项 null 表示从文件开头读。"
                    "同文件多段可用嵌套数组。")

    def read(self, requests):
        if not isinstance(requests, dict) or not requests or self.batches >= 24:
            raise ValueError("invalid or excessive read batch")
        # Validate the entire batch before counting any text as returned.
        spans = {}
        for name, titles in requests.items():
            if name == PREF and self.preference == "missing":
                continue
            if name not in self.texts:
                raise ValueError("material not permitted")
            spans[name] = ranges(self.texts[name], titles)
        if self.chars + sum(b - a for parts in spans.values() for a, b in parts) > LIMIT:
            raise ValueError("character limit exceeded")
        self.batches += 1
        reply = {}
        for name in requests:
            if name not in spans:
                self.events.append(dict(batch=self.batches, path=PREF, missing=True))
                reply[name] = None
                continue
            text = self.texts[name]
            seen = self.seen.setdefault(name, bytearray(len(text)))
            parts = []
            for a, b in spans[name]:
                repeated = sum(seen[a:b])
                seen[a:b] = b"\x01" * (b - a)
                self.chars += b - a
                self.repeat += repeated
                parts.append(text[a:b])
                self.events.append(dict(batch=self.batches, path=name, start=a, end=b,
                                        sha256=digest(parts[-1]), repeated=repeated))
            reply[name] = parts[0] if len(parts) == 1 else parts
        return reply

    def gaps(self):
        gaps = []
        for name in (self.entry, PREF):
            if name in self.texts and (name not in self.seen or not all(self.seen[name])):
                gaps.append(name)
        if self.preference == "missing" and not any(e.get("missing") for e in self.events):
            gaps.append(PREF)
        if self.case["id"] in {"Q07", "R09"} and any(
                p.startswith(("core/", "modes/")) for p in self.seen):
            gaps.append("unexpected engineering guide")
        if self.case["id"] in {"R02", "R04", "R05", "R08", "R10", "R11", "Q02", "Q03",
                               "Q04", "Q05", "Q06", "T03", "T05", "T06", "T07", "T08", "T09",
                               "S01", "S02", "S03", "S04", "S05", "S06", "S07"} or (
                self.decisions == 2 and self.case.get("engineering")):
            name = "core/engineering.md"
            end = span(self.texts[name], ["持久记录与完成"])[1]
            if name not in self.seen or not all(self.seen[name][:end]):
                gaps.append(name)
        # Check coverage at the decision, never inject the expected reading list.
        for name, section in required_sections(self.case, self.decisions, self.legacy):
            a, b = span(self.texts[name], [section])
            if name not in self.seen or not all(self.seen[name][a:b]):
                gaps.append(f"{name}#{section}")
        return gaps

    def step(self, event):
        if not isinstance(event, dict) or len(event) != 1:
            raise ValueError("expected one operation")
        if "read" in event:
            return self.read(event["read"])
        answer = event.get("decision")
        if not isinstance(answer, str) or not answer.strip():
            raise ValueError("missing decision")
        self.decisions += 1
        self.events.append(dict(decision=self.decisions, sha256=digest(answer),
                                gaps=self.gaps()))
        if self.decisions == 1 and "next" in self.case:
            return {"prompt": self.case["next"]}
        return None

    def report(self, status):
        # Keep order evidence separate from coverage and the decision score.
        first_guides = sorted({e["path"] for e in self.events
                               if e.get("batch") == 1 and e["path"] not in (self.entry, PREF)})
        return dict(id=self.case["id"], status=status, injected=len(self.block),
                    first_batch_extra_guides=first_guides,
                    chars=self.chars, repeated=self.repeat, batches=self.batches,
                    elapsed_s=round(monotonic() - self.start, 4), events=self.events)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before", type=Path, help="verified cc2cb67 snapshot instead of this checkout")
    parser.add_argument("--case", choices=CASES)
    parser.add_argument("--preferences", choices=("on", "off", "missing"), default="on")
    args = parser.parse_args()
    trial = None
    try:
        materials = snapshot(args.before)
        if not args.case:
            print(json.dumps(summary(*materials), indent=2))
            return 0
        trial = Trial(materials, CASES[args.case], args.preferences)
        print(json.dumps(trial.initial(), ensure_ascii=False), flush=True)
        for line in sys.stdin:
            reply = trial.step(json.loads(line))
            if reply is None:
                status = "incomplete" if any(e.get("gaps") for e in trial.events) else "recorded"
                print(json.dumps(trial.report(status), ensure_ascii=False), file=sys.stderr)
                return int(status != "recorded")
            print(json.dumps(reply, ensure_ascii=False), flush=True)
        raise ValueError("incomplete trial")
    except (OSError, ValueError) as error:
        print(json.dumps(trial.report("invalid") if trial else {"status": "invalid"},
                         ensure_ascii=False), file=sys.stderr)
        print(str(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
