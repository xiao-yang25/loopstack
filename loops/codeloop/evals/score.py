"""Score workflow evaluation responses against a JSON case file."""

import argparse
import json
from pathlib import Path
import sys


def record_id(record, seen, location):
    case_id = record.get("id") if isinstance(record, dict) else None
    if not isinstance(case_id, str) or not case_id.strip():
        raise ValueError(f"{location}: expected an object with a nonempty id")
    if case_id in seen:
        raise ValueError(f"{location}: duplicate id {case_id!r}")
    return case_id


def tag_set(value, location):
    if not isinstance(value, list) or any(
        not isinstance(tag, str) or not tag.strip() for tag in value
    ):
        raise ValueError(f"{location}: expected an array of nonempty strings")
    return set(value)


def load_cases(source):
    rows = json.load(source)
    if not isinstance(rows, list) or not rows:
        raise ValueError("cases: expected a nonempty JSON array")
    cases = {}
    for number, row in enumerate(rows, 1):
        case_id = record_id(row, cases, f"case {number}")
        for field in ("prompt", "root"):
            value = row.get(field)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{case_id}.{field}: expected a nonempty string")
        required = tag_set(row.get("required"), f"{case_id}.required")
        forbidden = tag_set(row.get("forbidden"), f"{case_id}.forbidden")
        groups = row.get("any_of", [])
        if not isinstance(groups, list):
            raise ValueError(f"{case_id}.any_of: expected an array of groups")
        alternatives = [tag_set(group, f"{case_id}.any_of") for group in groups]
        if required & forbidden or any(not group - forbidden for group in alternatives):
            raise ValueError(f"{case_id}: contradictory or empty tag requirements")
        cases[case_id] = (required, forbidden, alternatives)
    return cases


def load_responses(source, cases):
    responses = {}
    for number, line in enumerate(source, 1):
        location = f"responses line {number}"
        try:
            row = json.loads(line)
        except json.JSONDecodeError as error:
            raise ValueError(f"{location}: {error.msg}") from error
        case_id = record_id(row, responses, location)
        if case_id not in cases:
            raise ValueError(f"{location}: unknown id {case_id!r}")
        status, answer = row.get("status"), row.get("answer")
        if status not in ("ok", "error") or not isinstance(answer, str):
            raise ValueError(f"{location}: expected status ok/error and a string answer")
        tags = tag_set(row.get("tags"), f"{location}.tags")
        responses[case_id] = (status == "ok" and bool(answer.strip()), tags)
    return responses


def score(cases, responses):
    summary = dict.fromkeys(("pass", "fail", "invalid", "missing"), 0)
    results = []
    for case_id, (required, forbidden_tags, alternatives) in cases.items():
        missing, forbidden, unsatisfied = [], [], []
        status = "missing"
        if case_id in responses:
            valid, tags = responses[case_id]
            status = "invalid"
            if valid:
                missing = sorted(required - tags)
                forbidden = sorted(forbidden_tags & tags)
                unsatisfied = [sorted(group) for group in alternatives if group.isdisjoint(tags)]
                status = "fail" if missing or forbidden or unsatisfied else "pass"
        results.append(dict(id=case_id, status=status, missing=missing,
                            forbidden=forbidden, unsatisfied=unsatisfied))
        summary[status] += 1
    return dict(total=len(cases), summary=summary, results=results)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", type=Path)
    parser.add_argument("responses", type=Path)
    args = parser.parse_args()
    try:
        with args.cases.open(encoding="utf-8") as source:
            cases = load_cases(source)
        with args.responses.open(encoding="utf-8") as source:
            responses = load_responses(source, cases)
    except (OSError, ValueError) as error:
        print(f"score: {error}", file=sys.stderr)
        return 2
    report = score(cases, responses)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["summary"]["pass"] == report["total"] else 1


if __name__ == "__main__":
    sys.exit(main())
