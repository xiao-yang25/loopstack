"""Local-only audit scope. No discovery, credentials, defaults or writes."""

from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import re
import stat


@dataclass(frozen=True)
class Project:
    root: Path
    hosts: list[str]
    authorized_since: datetime
    access: str
    reviews: dict


def _pairs(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("duplicate key")
    return result


def _digest(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value)


def _time(value):
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError("offset required")
    return stamp


def _project(name, row):
    if not re.fullmatch("[A-Za-z0-9_-]{1,64}", name) or not isinstance(row, dict):
        raise ValueError("invalid project")
    if set(row) - {"reviews"} != {"root", "hosts", "access", "authorized_since"} or row["access"] not in ("metadata", "receipts", "evidence"):
        raise ValueError("unknown project access")
    hosts = row["hosts"]
    if (not isinstance(hosts, list) or not hosts or len(set(hosts)) != len(hosts)
            or not set(hosts) <= {"codex", "antigravity"}):
        raise ValueError("invalid hosts")
    path = Path(row["root"])
    home = Path.home()
    if (not path.is_absolute() or path.anchor != "/" or ".." in path.parts
            or len(path.parts) < 3 or home.is_relative_to(path)
            or any(path.is_relative_to(home / folder) for folder in (".codex", ".gemini", ".loopstack"))):
        raise ValueError("expected project root")
    reviews = row.get("reviews", {})
    if (not isinstance(reviews, dict) or ("reviews" in row and row["access"] != "evidence")
            or any(not _digest(ref) or state not in ("confirmed_miss", "reasonable_direct")
                   for ref, state in reviews.items())):
        raise ValueError("invalid review")
    return Project(path, hosts, _time(row["authorized_since"]), row["access"], reviews)


def load():
    """Never use configuration from the current project or installer payload."""
    path = Path.home() / ".loopstack/local/audit.json"
    if path.resolve(strict=True) != path:
        raise ValueError("linked configuration")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, encoding="utf-8") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("expected a private regular file")
        data = json.load(stream, object_pairs_hook=_pairs)
    if not isinstance(data, dict) or data.keys() - {"projects", "gemini_sessions", "api_samples"}:
        raise ValueError("unknown configuration")
    projects, sessions, probes = (data.get(k, {}) for k in ("projects", "gemini_sessions", "api_samples"))
    if not all(isinstance(m, dict) for m in (projects, sessions, probes)):
        raise ValueError("invalid configuration")
    for key, marker in sessions.items():
        if not _digest(key):
            raise ValueError("invalid session digest")
        if marker is not None:
            if (not isinstance(marker, list) or len(marker) != 3
                    or any(type(v) is not int or v < 0 for v in marker[:2])):
                raise ValueError("invalid restart")
            _time(marker[2])
            sessions[key] = tuple(marker)
    for key, value in probes.items():
        if not _digest(key) or (value is not None and not _digest(value)):
            raise ValueError("invalid probe mapping")
    return {k: _project(k, v) for k, v in projects.items()}, sessions, probes
