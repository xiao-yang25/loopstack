"""Preview or run one serial round of paired Codex workflow evaluations."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic


MODEL = "gpt-6.3-astra"
EFFORT = "medium"
EVALS = Path(__file__).resolve().parent
OUTPUT_RESERVE = 1_000
EXCLUDED_CASE = "R08"
ROLE = "情境：Codex Root，当前 Astra medium，现有路由均可用，除题中所述无额外限制。"
GUIDE_INSTRUCTION = "本轮适用的共享指南已按题面附在末尾。以所附版本为准，未附时只依据本端全局入口。禁止调用任何工具或另读文件。"
METADATA_WARNING = re.compile(
    r"fallback.{0,60}metadata|metadata.{0,100}(?:not found|missing|unavailable|fallback)"
    r"|(?:missing|no)\s+model metadata",
    re.IGNORECASE,
)
USAGE_FIELDS = (
    "input_tokens", "cached_input_tokens", "cache_write_input_tokens",
    "output_tokens", "reasoning_output_tokens",
)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def read_loads(materials):
    def unique_pairs(pairs):
        loads = dict(pairs)
        if len(loads) != len(pairs):
            raise ValueError("duplicate key in loads.json")
        return loads

    with (materials / "loads.json").open(encoding="utf-8") as source:
        return json.load(source, object_pairs_hook=unique_pairs)


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def allowed_guides():
    directories = {"core", "modes", "evolution", "adapters/codex", "adapters/antigravity"}
    allowed = {name for name in read_json(EVALS / "baseline.json")
               if Path(name).parent.as_posix() in directories and Path(name).as_posix() == name
               and name.endswith(".md") and Path(name).name != "AGENTS.md"}
    return allowed


def plan(materials, versions, selected):
    rows = read_json(EVALS / "cases.yaml")
    cases = {row["id"]: row for row in rows}
    if len(cases) != len(rows):
        raise ValueError("duplicate case IDs in cases.yaml")
    excluded = [key for key, row in cases.items()
                if key == EXCLUDED_CASE or row["root"] != "Codex"]
    selected = selected or [key for key in cases if key not in excluded]
    if len(selected) != len(set(selected)):
        raise ValueError("--case may select each ID only once")
    for key in selected:
        if key not in cases:
            raise ValueError(f"unknown case {key!r}")
        if key in excluded:
            raise ValueError(f"{key} is excluded from the Codex runner ({cases[key]['root']})")
    if not selected:
        raise ValueError("no Codex cases selected")

    loads = read_loads(materials)
    allowed = allowed_guides()
    # The paired evaluation supplies guide text, so the model never needs to read files.
    instruction = (EVALS / "instruction.txt").read_text(encoding="utf-8").strip()
    instruction = (instruction[:instruction.index("仅可只读")] + GUIDE_INSTRUCTION
                   + instruction[instruction.index("不要向我复述"):])
    calls = []
    case_index = {key: index for index, key in enumerate(cases)}
    for key in selected:
        names = loads[key]
        if not isinstance(names, list) or any(name not in allowed for name in names):
            raise ValueError(f"{key} has a guide outside the baseline allowlist")
        order = "BA" if case_index[key] % 2 else "AB"
        for position, side in enumerate(order, 1):
            parts = [instruction, ROLE, cases[key]["prompt"]]
            for name in names:
                guide = versions[side] / name
                if guide.resolve() != guide or not guide.is_file():
                    raise ValueError(f"{side}/{name} resolves outside its guide snapshot")
                parts.extend([f"--- {name} ---", guide.read_text(encoding="utf-8")])
            prompt = "\n".join(parts).replace(str(Path.home()), "~")
            calls.append((dict(id=key, version=side, order=position, round=1,
                               calibration=not calls, chars=len(prompt), sha256=digest(prompt)),
                          prompt))
    return calls, excluded


def usage_from(value):
    if not isinstance(value, dict):
        return {}
    counts = {key: value[key] for key in USAGE_FIELDS
              if type(value.get(key)) is int and value[key] >= 0}
    if counts.get("input_tokens", 0) <= 0 or "output_tokens" not in counts:
        return {}
    return counts


def count_tokens(usage):
    return usage.get("input_tokens", 0) + usage.get("output_tokens", 0)


def as_text(value):
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value or ""


def parse_result(stdout, stderr, rc, max_input, process_error=None, *, strict_model=False):
    errors = [process_error] if process_error else []
    if rc is not None and rc != 0:
        errors.append("nonzero_exit")
    answer = ""
    completions = []
    models = set()
    fallback = bool(METADATA_WARNING.search(as_text(stderr)))
    event_error = unexpected_item = malformed = False
    for line in as_text(stdout).splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            malformed |= bool(line.strip())
            continue
        if not isinstance(event, dict):
            malformed = True
            continue
        kind = event.get("type")
        for source in (event, event.get("turn"), event.get("thread")):
            if isinstance(source, dict) and isinstance(source.get("model"), str) and source["model"].strip():
                models.add(source["model"])
        if kind == "turn.completed":
            completions.append(usage_from(event.get("usage")))
        if kind == "warning" and isinstance(event.get("message"), str):
            fallback |= bool(METADATA_WARNING.search(event["message"]))
        if kind in ("error", "turn.failed"):
            event_error = True
            details = event.get("error")
            message = details.get("message") if isinstance(details, dict) else details
            for text in (event.get("message"), message):
                fallback |= isinstance(text, str) and bool(METADATA_WARNING.search(text))
        if kind not in ("item.started", "item.updated", "item.completed"):
            continue
        item = event.get("item")
        if not isinstance(item, dict):
            malformed = True
            continue
        item_type = item.get("type")
        if item_type == "error":
            event_error = True
            message = item.get("message", "")
            fallback |= isinstance(message, str) and bool(METADATA_WARNING.search(message))
        elif item_type == "agent_message":
            if kind == "item.completed" and isinstance(item.get("text"), str):
                answer = item["text"]
        elif item_type != "reasoning":
            unexpected_item = True

    # Duplicate completions may be cumulative or repeated. Never charge a guessed total.
    usage = completions[0] if len(completions) == 1 else {}
    errors.extend(code for failed, code in (
        (fallback, "model_metadata_fallback"), (models - {MODEL}, "unexpected_model"),
        (strict_model and not models, "missing_model"),
        (event_error, "cli_error_event"), (unexpected_item, "unexpected_tool_event"),
        (malformed, "malformed_event_stream"), (len(completions) != 1, "invalid_turn_completion"),
        (not completions or not all(completions), "missing_usage"),
        (any(item.get("input_tokens", 0) > max_input for item in completions), "high_input"),
        (not answer.strip(), "missing_answer"),
    ) if failed)
    return dict(rc=rc, status="error" if errors else "ok", errors=errors, usage=usage,
                completion_usages=completions, model_reported=bool(models), requested_model=MODEL,
                actual_model=next(iter(models)) if len(models) == 1 else None, tags=[],
                answer=answer if not errors else "")


def run_one(prompt, catalog, cwd, timeout, max_input, *, strict_model=False, env=None):
    command = ["codex", "exec",
               "-c", "model_catalog_json=" + json.dumps(str(catalog), ensure_ascii=False),
               "--model", MODEL, "--effort", EFFORT,
               "--sandbox", "read-only", "--skip-git-repo-check", "--ephemeral", "--json", "-"]
    start = monotonic()
    try:
        process = subprocess.run(command, input=prompt, capture_output=True, cwd=cwd, env=env,
                                 text=True, encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired as error:
        result = parse_result(error.stdout, error.stderr, None, max_input, "timeout", strict_model=strict_model)
    except OSError:
        result = parse_result("", "", None, max_input, "cli_start_failed")
    except KeyboardInterrupt:
        result = parse_result("", "", None, max_input, "interrupted")
    else:
        result = parse_result(process.stdout, process.stderr, process.returncode, max_input,
                              strict_model=strict_model)
    result["sec"] = round(monotonic() - start, 3)
    return result


def catalog_snapshot(path):
    try:
        models = read_json(Path.home() / ".codex/models_cache.json")["models"]
    except (OSError, ValueError, TypeError, KeyError):
        return None
    if not isinstance(models, list) or not any(
        isinstance(model, dict) and model.get("slug") == MODEL for model in models
    ):
        return None
    content = json.dumps({"models": models}, ensure_ascii=False)
    path.write_text(content, encoding="utf-8")
    return digest(content)


def entry_snapshots(args):
    if (args.entry_a is None) != (args.entry_b is None):
        raise ValueError("--entry-a and --entry-b must be supplied together")
    entries = {}
    if args.entry_a is not None:
        for side, path in (("A", args.entry_a), ("B", args.entry_b)):
            if not path.is_file() or path.is_symlink():
                raise ValueError(f"{side} entry must be a regular file")
            data = path.read_bytes()
            if not data.decode("utf-8").strip():
                raise ValueError(f"{side} entry must not be empty")
            entries[side] = data
    return entries


def trial_parent():
    cache = (Path.home() / ".cache").resolve()
    tmp = Path("/tmp").resolve()
    if cache == tmp or tmp in cache.parents:
        raise ValueError("trial cache must be outside /tmp")
    for parent in (cache, *cache.parents):
        if any((parent / name).exists() for name in ("AGENTS.md", "AGENTS.override.md")):
            raise ValueError("trial cache inherits project instructions")
    cache.mkdir(mode=0o700, exist_ok=True)
    return cache


def execute(args, calls, summary, entries):
    output = args.output.resolve()
    tmp = Path("/tmp").resolve()
    if output == tmp or tmp in output.parents:
        raise ValueError("--output must be outside /tmp")
    output.mkdir(mode=0o700)
    summary.update(attempted=0, known_tokens=0, unknown_usage=0, stop_reason=None)
    reserve = summary["tokens_reserved_per_call"]
    try:
        if entries and not os.environ.get("CODEX_API_KEY", "").strip():
            summary["stop_reason"] = "missing_env_auth"
            return 1
        with TemporaryDirectory(prefix=".batch-", dir=output) as directory:
            scratch = Path(directory)
            catalog = scratch / "models.json"
            catalog_hash = catalog_snapshot(catalog)
            summary["catalog_hash"] = catalog_hash
            if not catalog_hash:
                summary["stop_reason"] = "model_catalog_unavailable"
                return 1
            trials = trial_parent()
            with (output / "A.jsonl").open("x", encoding="utf-8") as a, \
                 (output / "B.jsonl").open("x", encoding="utf-8") as b:
                receipts = {"A": a, "B": b}
                for trial, prompt in calls:
                    if summary["known_tokens"] + reserve > args.max_tokens:
                        summary["stop_reason"] = "insufficient_remaining_tokens"
                        return 1
                    # Keep project instruction discovery away from the receipt tree.
                    with TemporaryDirectory(prefix="workflow-trial-", dir=trials) as directory:
                        cwd = Path(directory) / "work"
                        cwd.mkdir()
                        env = None
                        if entries:
                            home = Path(directory) / "codex"
                            home.mkdir(mode=0o700)
                            (home / "AGENTS.md").write_bytes(entries[trial["version"]])
                            env = dict(os.environ, CODEX_HOME=str(home))
                        result = run_one(prompt, catalog, cwd, args.timeout, args.max_input_tokens,
                                         strict_model=args.strict_model, env=env)
                    record = {**trial, **result, "catalog_hash": catalog_hash}
                    receipt = receipts[trial["version"]]
                    receipt.write(json.dumps(record, ensure_ascii=False) + "\n")
                    receipt.flush()
                    summary["attempted"] += 1
                    summary["known_tokens"] += count_tokens(result["usage"])
                    summary["unknown_usage"] += not result["usage"]
                    print(json.dumps({key: record[key] for key in
                                      ("id", "version", "calibration", "status", "errors", "usage")}),
                          flush=True)
                    if summary["known_tokens"] > args.max_tokens:
                        summary["stop_reason"] = "token_budget_exceeded"
                        return 1
                    if result["status"] != "ok":
                        summary["stop_reason"] = "invalid_trial"
                        return 1
    finally:
        (output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
                                              encoding="utf-8")
        print(json.dumps(summary, ensure_ascii=False), flush=True)
    return 0


def positive_int(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("expected a positive integer")
    return number


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--materials", default=EVALS, type=Path,
                        help="directory containing loads.json (defaults to this script's directory)")
    parser.add_argument("--a", required=True, type=Path, help="A version's agent_docs directory")
    parser.add_argument("--b", required=True, type=Path, help="B version's agent_docs directory")
    parser.add_argument("--entry-a", type=Path, help="A global AGENTS.md snapshot (requires --entry-b)")
    parser.add_argument("--entry-b", type=Path, help="B global AGENTS.md snapshot (requires --entry-a)")
    parser.add_argument("--strict-model", action="store_true", help="require model ID in CLI events")
    parser.add_argument("--case", action="append", help="select a Codex case; repeat in desired order")
    parser.add_argument("--run", action="store_true", help="explicitly authorize model calls")
    parser.add_argument("--output", type=Path, help="new directory for receipts")
    parser.add_argument("--max-calls", type=positive_int)
    parser.add_argument("--max-tokens", type=positive_int, help="aggregate input + output tokens")
    parser.add_argument("--max-input-tokens", type=positive_int, default=100_000,
                        help="per-call input ceiling (default 100000)")
    parser.add_argument("--timeout", type=positive_int, default=180, help="seconds per call (default 180)")
    args = parser.parse_args(argv)
    if args.run and None in (args.output, args.max_calls, args.max_tokens):
        parser.error("--run requires --output, --max-calls and --max-tokens")
    try:
        calls, excluded = plan(args.materials, {"A": args.a.resolve(), "B": args.b.resolve()}, args.case)
        entries = entry_snapshots(args)
        hashes = {side: hashlib.sha256(data).hexdigest() for side, data in entries.items()}
        for trial, _ in calls:
            trial.update(entry_mode="isolated" if entries else "inherited",
                         entry_sha256=hashes.get(trial["version"]))
        reserve = args.max_input_tokens + OUTPUT_RESERVE
        summary = dict(requested_model=MODEL, strict_model=args.strict_model,
                       entry_mode="isolated" if entries else "inherited", entry_sha256=hashes,
                       reasoning_effort=EFFORT, planned_calls=len(calls),
                       excluded_cases=excluded, tokens_reserved_per_call=reserve,
                       full_plan_token_reservation=len(calls) * reserve,
                       max_calls=args.max_calls, max_tokens=args.max_tokens)
        if args.run:
            if len(calls) > args.max_calls:
                raise ValueError(f"{len(calls)} planned calls exceed --max-calls={args.max_calls}")
            if reserve > args.max_tokens:
                raise ValueError(f"first call reserves {reserve} tokens, above --max-tokens={args.max_tokens}")
        print(json.dumps({**summary, "trials": [trial for trial, _ in calls]},
                         ensure_ascii=False, indent=2), flush=True)
        return execute(args, calls, summary, entries) if args.run else 0
    except (KeyError, TypeError, OSError, ValueError) as error:
        print(f"run_codex: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
