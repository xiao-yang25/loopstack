#!/usr/bin/env python3
"""Install LoopStack CodeLoop into one personal or project scope."""

from __future__ import annotations

import argparse
from contextlib import ExitStack
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import stat
import sys
import tempfile
from dataclasses import dataclass
from urllib.parse import quote


SOURCE = Path(__file__).resolve().parent
CODELOOP = SOURCE / "loops/codeloop"
HOSTS = {"codex": ".codex", "antigravity": ".gemini"}
HOST_SELECTIONS = [[host] for host in HOSTS] + [list(HOSTS)]
BEGIN = b"<!-- loopstack:begin -->"
END = b"<!-- loopstack:end -->"
NEWLINES = (b"\n", b"\r\n", b"\r")
API_CLIENT = "tools/workflow_api.py"
REVIEW_CLIENT = "tools/workflow_review.py"
COMMANDS = {
    "api": (".local/bin/workflow-api", API_CLIENT),
    "review": (".local/bin/workflow-review", REVIEW_CLIENT),
}

# Public paths reviewed for distribution. Never discover files recursively.
PAYLOAD = (
    "CHANGELOG.md",
    "CONTRIBUTING.md",
    "README.md",
    "adapters/antigravity/AGENTS.md",
    "adapters/antigravity/details.md",
    "adapters/antigravity/model_profiles.md",
    "adapters/codex/AGENTS.md",
    "adapters/codex/details.md",
    "adapters/codex/model_profiles.md",
    "adapters/qoder/worker.md",
    "core/agent_selection.md",
    "core/engineering.md",
    "core/project_iteration.md",
    "core/project_workflow.md",
    "docs/README.md",
    "docs/api.md",
    "docs/architecture.md",
    "docs/council.md",
    "docs/evolution.md",
    "docs/installation.md",
    "docs/review-cli.md",
    "docs/statistics.md",
    "evals/README.md",
    "evals/baseline.json",
    "evals/cases.yaml",
    "evals/instruction.txt",
    "evals/loads.json",
    "evals/run_codex.py",
    "evals/score.py",
    "evals/test_run_codex.py",
    "evolution/workflow_evolution.md",
    "evolution/workflow_evolution_log.md",
    "examples/README.md",
    "examples/existing-project/README.md",
    "examples/greenfield/README.md",
    "examples/multi-agent/README.md",
    "modes/coding.md",
    "modes/debugging.md",
    "modes/design.md",
    "modes/documentation.md",
    "modes/review.md",
    "skills/codeloop-council/SKILL.md",
    "skills/codeloop-council/agents/openai.yaml",
    "skills/codeloop-handoff/SKILL.md",
    "skills/codeloop-handoff/agents/openai.yaml",
    "skills/codeloop-init/SKILL.md",
    "skills/codeloop-init/agents/openai.yaml",
    "templates/api.env.example",
    "templates/audit.example.json",
    "templates/environments.md",
    "templates/handoff.md",
    "templates/preferences.md",
    "templates/project/AGENTS.md",
    "templates/project/README.md",
    "tools/audit_config.py",
    "tools/project_evidence.py",
    "tools/task_events.py",
    "tools/project_receipts.py",
    "tools/project_usage.py",
    "tools/receipt_events.py",
    API_CLIENT,
    REVIEW_CLIENT,
    "tools/workflow_audit.py",
)
PUBLIC_DIRS = {name.split("/")[0] for name in PAYLOAD if "/" in name} - {"skills", "docs"}
MODULE_SCHEMA = 4
CODE = "codeloop"
GUIDE = "modes/documentation.md"


class InstallError(Exception):
    pass


@dataclass(frozen=True)
class File:
    data: bytes
    mode: int


@dataclass(frozen=True)
class Change:
    path: Path
    before: File | None
    after: File | None


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def content_version(files: dict[str, str]) -> str:
    return "sha256:" + digest(json.dumps(files, sort_keys=True).encode())


def status(path: Path, scope: Path, *, directory: bool = False) -> os.stat_result | None:
    """Inspect an in-scope path without following symlinks."""
    relative = path.relative_to(scope)
    for parent in reversed(relative.parents):
        try:
            info = (scope / parent).lstat()
        except FileNotFoundError:
            return None
        if not stat.S_ISDIR(info.st_mode):
            raise InstallError(f"路径须为普通目录或尚不存在 {scope / parent}")
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    expected_type = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected_type(info.st_mode):
        kind = "目录" if directory else "文件"
        raise InstallError(f"路径须为普通{kind}，且不可使用符号链接 {path}")
    return info


def read_file(path: Path, scope: Path) -> File | None:
    info = status(path, scope)
    if info is None:
        return None
    return File(path.read_bytes(), stat.S_IMODE(info.st_mode))


def entry_names(hosts: list[str], project: bool) -> dict[str, list[str]]:
    if not hosts:
        return {}
    if project:
        return {"AGENTS.md": hosts}
    return {f"{HOSTS[host]}/AGENTS.md": [host] for host in hosts}


def adapter_path(host: str) -> str:
    return f"adapters/{host}/AGENTS.md"


def guide_headings(text: str):
    """LoopStack guides use ATX headings. Ignore examples inside fenced code."""
    fence = None
    for match in re.finditer(r"^(?:(#{1,3})[ \t]+(.+)| {0,3}(`{3,}|~{3,})(.*))$", text, re.M):
        marker = match[3]
        if fence:
            if marker and marker.startswith(fence) and not match[4].strip():
                fence = None
        elif marker:
            fence = marker
        else:
            yield match


def section_span(text: str, titles: list[str | None]) -> tuple[int, int]:
    """Character offsets of inclusive H2/H3 sections. A leading None includes the preamble."""
    if titles == []:
        return 0, len(text)
    if not isinstance(titles, list) or not 1 <= len(titles) <= 2:
        raise ValueError("expected [] or one or two section titles")
    headings = list(guide_headings(text))
    names = [m[2].strip() if len(m[1]) > 1 else None for m in headings]
    prefix = len(titles) == 2 and titles[0] is None
    if any(not isinstance(title, str) or names.count(title) != 1 for title in titles[int(prefix):]):
        raise ValueError(f"missing or ambiguous section: {titles}")
    i, j = 0 if prefix else names.index(titles[0]), names.index(titles[-1])
    if j < i:
        raise ValueError("reversed sections")
    start = 0 if prefix else headings[i].start()
    end = next((m.start() for m in headings[j + 1:] if len(m[1]) <= len(headings[j][1])), len(text))
    return start, end


AGY_ENTRY = adapter_path("antigravity")
AGY_MODELS = "adapters/antigravity/model_profiles.md"
# Resolve only the titles used in the adapter. Never scan private or project files.
AGY_GUIDES = ("core/engineering.md", "core/agent_selection.md", "core/project_workflow.md", AGY_MODELS)
AGY_REFERENCE = re.compile(r"((篇首至)?「([^」\n]+)」(?:至「([^」\n]+)」)?)(?:[0-9]+–[0-9]+)?")


def antigravity_navigation(texts: dict[str, str]) -> dict[str, str]:
    """Add 1-based inclusive ranges without moving any lines, even on reinstallation."""
    sources = {}
    for path in AGY_GUIDES:
        for heading in guide_headings(texts[path]):
            if len(heading[1]) > 1:
                sources.setdefault(heading[2].strip(), []).append(path)

    def locate(match):
        label, prefix, first, last = match.groups()
        targets = sources.get(first, [])
        if len(targets) != 1 or (prefix and last):
            raise InstallError(f"Antigravity 章节无法唯一定位 {match[0]}")
        text = texts[targets[0]]
        titles = [None, first] if prefix else [first, last] if last else [first]
        start, end = section_span(text, titles)
        begin = text.count("\n", 0, start) + 1
        finish = text.count("\n", 0, end - 1) + 1
        return f"{label}{begin}–{finish}"

    return {name: AGY_REFERENCE.sub(locate, texts[name]) for name in (AGY_ENTRY, AGY_MODELS)}


def revisions(files: dict[str, str], prefix: str) -> str:
    """Short change hints only. Installation integrity still uses full SHA-256."""
    return " ".join(
        f"{name.removeprefix(prefix).removesuffix('.md')}={sha[:12]}"
        for name, sha in sorted(files.items())
        if name.startswith(prefix) and name.endswith(".md")
    )


def reference_block(hosts: list[str], base: Path, newline: bytes, files: dict[str, str],
                    *, review: bool = False) -> bytes:
    labels = {"codex": "Codex", "antigravity": "Antigravity"}
    # Only personal installations use an absolute base. Never inspect private preferences.
    hint = ("仅本全局入口管理段外明确启用了个人偏好时，同轮读 ~/.loopstack/local/preferences.md "
            "共用和本端项，缺失不另寻。" if base.is_absolute() else "")
    lines = [
        BEGIN,
        ("保留项目约束，刷新不扩权。首次或本端 AGENTS 指纹变化时，首批只取本端入口。"
         + hint + "读完入口再按需分段取其他指南，不并发预取。暂存不算已读，指纹未变复用已读完整段落。").encode(),
        b"",
    ]
    if review:
        lines.insert(-1, "本机已启用 `workflow-review`。CLI 独立审查必须使用该入口，受阻时不得直调底层 CLI。".encode())
    for host in hosts:
        url = quote((base / adapter_path(host)).as_posix())
        stamps = revisions(files, f"adapters/{host}/")
        if host == "codex":
            stamps += " qoder/worker=" + files["adapters/qoder/worker.md"][:12]
        lines.append(f"- [{labels[host]}]({url}) {stamps}".encode())
    for group in ("core", "modes"):
        lines.append(f"- {group}/ {revisions(files, group + '/')}".encode())
    for path in ("evolution/workflow_evolution.md", "templates/environments.md"):
        lines.append(f"- {path}={files[path][:12]}".encode())
    return newline.join([*lines, END, b""])


def append_entry(path: Path, original: File | None, hosts: list[str], base: Path,
                 files: dict[str, str], *, review: bool) -> tuple[Change, dict]:
    data = original.data if original else b""
    if BEGIN in data or END in data:
        raise InstallError(f"发现未登记的 LoopStack 管理标记 {path}")
    ending = re.search(rb"\r\n|\r|\n", data)
    newline = ending[0] if ending else b"\n"
    separator = newline if data and not data.endswith(NEWLINES) else b""
    block = reference_block(hosts, base, newline, files, review=review)
    updated = File(data + separator + block, original.mode if original else 0o644)
    return Change(path, original, updated), {
        "created": original is None,
        "separator": separator.decode(),
        "sha256": digest(block),
    }


def managed_entry(path: Path, file: File | None, entry: dict) -> Change:
    data = file.data if file else b""
    if file is not None and data.count(BEGIN) == data.count(END) == 1:
        begin = data.index(BEGIN)
        end = data.index(END) + len(END)
        # The adjacent lines may have been edited since installation.
        newline = re.search(rb"\r\n|\r|\n", data[begin:end])
        if (newline and (begin == 0 or data[:begin].endswith(NEWLINES))
                and (end == len(data) or data[end:].startswith(NEWLINES))
                and digest(data[begin:end] + newline[0]) == entry["sha256"]):
            # Consume one complete boundary, even when an editor changed
            # the adjacent line's ending independently of the block.
            tail = re.sub(rb"^(?:\r\n|\r|\n)", b"", data[end:], count=1)
            prefix = data[:begin]
            if not tail and entry["separator"]:
                prefix = re.sub(rb"(?:\r\n|\r|\n)\Z", b"", prefix, count=1)
            remaining = prefix + tail
            after = None if entry["created"] and not remaining else File(remaining, file.mode)
            return Change(path, file, after)
    raise InstallError(f"LoopStack 管理块缺失或已修改 {path}")


def valid_payload_path(name: str) -> bool:
    path = PurePosixPath(name)
    return (
        path.as_posix() == name
        and bool(path.parts)
        and all(re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", part) for part in path.parts)
        and (name in PAYLOAD or (len(path.parts) > 1 and path.parts[0] in PUBLIC_DIRS))
    )


def valid_digest(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def manifest_file(record, mode):
    record["integrity"] = content_version({k: v for k, v in record.items() if k != "integrity"})
    data = json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    return File(data.encode(), mode)


def validate_modules(record):
    files = record["files"]
    if (record["modules"] != [CODE] or not isinstance(files, dict) or GUIDE not in files
            or not all(valid_payload_path(name) for name in files)
            or record["owners"] != {name: [CODE] for name in files}
            or not re.fullmatch("sha256:[0-9a-f]{64}", record["release"])
            or record["integrity"] != content_version({k: v for k, v in record.items() if k != "integrity"})):
        raise ValueError


def load_manifest(file: File, path: Path, project: bool) -> dict:
    try:
        manifest = json.loads(file.data)
        hosts = manifest["hosts"]
        files = manifest["files"]
        entries = manifest["entries"]
        if type(manifest["schema"]) is not int or manifest["schema"] != MODULE_SCHEMA:
            raise ValueError
        validate_modules(manifest)
        for name, (_, script) in COMMANDS.items():
            key = f"{name}_python"
            if key in manifest:
                interpreter = manifest[key]
                if (project or not isinstance(interpreter, str) or not Path(interpreter).is_absolute()
                        or script not in files):
                    raise InstallError(f"无效的个人命令登记 {path}")
        if (
            manifest["scope"] != ("project" if project else "global")
            or hosts not in HOST_SELECTIONS
            or not isinstance(files, dict)
            or not all(valid_digest(sha) for sha in files.values())
            or not all(adapter_path(host) in files for host in hosts)
            or manifest["version"] != content_version(files)
            or not isinstance(entries, dict)
            or entries.keys() != entry_names(hosts, project).keys()
        ):
            raise ValueError
        for entry in entries.values():
            if (
                type(entry["created"]) is not bool
                or entry["separator"] not in ("", "\n", "\r\n", "\r")
                or not valid_digest(entry["sha256"])
            ):
                raise ValueError
    except (ValueError, KeyError, TypeError, AttributeError):
        raise InstallError(f"安装清单无效或格式不受支持 {path}") from None
    return manifest


def source_files() -> dict[str, File]:
    files = {}
    for name in PAYLOAD:
        path = CODELOOP / name
        file = read_file(path, SOURCE)
        if file is None or not file.data.strip():
            raise InstallError(f"发行文件缺失或为空 {path}")
        if name == "templates/api.env.example" and file.data.splitlines() != [
            b"OPENAI_API_KEY" + b"=", b"DEEPSEEK_API_KEY" + b"="
        ]:
            raise InstallError("API 凭据模板必须只包含两个空值")
        files[name] = File(file.data, 0o644)
    return files


def launcher(scope: Path, path: Path, script: str, interpreter: str) -> File:
    client = scope / ".loopstack/current" / script
    command = shlex.join([interpreter, "-I", "-B", str(client)])
    body = f'#!/bin/sh\n# LoopStack {path.name}\nexport HOME={shlex.quote(str(scope))}\nexec {command} "$@"\n'
    return File(body.encode(), 0o700)


def available(interpreter: str) -> bool:
    return Path(interpreter).is_file() and os.access(interpreter, os.X_OK)


def installed_state(scope, record, allow_missing):
    """Verify the complete old scope even for a partial uninstall."""
    installed, launchers = {}, {}
    for name, sha in record["files"].items():
        path = scope / ".loopstack/current" / name
        file = read_file(path, scope)
        if file is None or digest(file.data) != sha or path.lstat().st_nlink != 1:
            raise InstallError(f"发行文件缺失或已修改 {path}")
        installed[name] = file
    removals = [
        managed_entry(scope / name, read_file(scope / name, scope), entry)
        for name, entry in record["entries"].items()
    ]
    for name, (relative, script) in COMMANDS.items():
        interpreter = record.get(f"{name}_python")
        if interpreter is None:
            continue
        path = scope / relative
        info = status(path, scope)
        if info is None and name in allow_missing:
            continue
        expected = launcher(scope, path, script, interpreter)
        if (info is None or info.st_nlink != 1 or info.st_uid != os.geteuid()
                or read_file(path, scope) != expected):
            raise InstallError(f"命令缺失或已修改，保留现状 {path}")
        launchers[name] = expected
    return installed, launchers, removals


def distribution_for(hosts):
    distribution = source_files()
    hashes = {name: digest(file.data) for name, file in distribution.items()}
    hashes["install.py"] = digest(Path(__file__).read_bytes())
    release = content_version(hashes)
    owners = {name: [CODE] for name in distribution}
    if "antigravity" in hosts:
        guides = {name: distribution[name].data.decode() for name in (*AGY_GUIDES, AGY_ENTRY)}
        for name, text in antigravity_navigation(guides).items():
            distribution[name] = File(text.encode(), distribution[name].mode)
    return release, owners, distribution


def refresh_entries(scope, project, hosts, entries, removals, files, review):
    if not hosts:
        return {}, removals
    base = Path(".loopstack/current") if project else scope / ".loopstack/current"
    originals = {c.path: c.before for c in removals}
    changes = []
    for name, entry_hosts in entry_names(hosts, project).items():
        path = scope / name
        if path not in originals:
            change, entries[name] = append_entry(path, read_file(path, scope), entry_hosts, base, files,
                                                 review=review)
        else:
            original = originals[path]
            data = original.data
            start, stop = data.index(BEGIN), data.index(END) + len(END)
            newline = re.search(rb"\r\n|\r|\n", data[start:stop])[0]
            block = reference_block(entry_hosts, base, newline, files, review=review)
            entries[name]["sha256"] = digest(block)
            updated = data[:start] + block.removesuffix(newline) + data[stop:]
            change = Change(path, original, File(updated, original.mode))
        changes.append(change)
    return entries, changes


def plan(args: argparse.Namespace, scope: Path) -> tuple[str, str, list[Change]]:
    project = args.project is not None
    current = scope / ".loopstack/current"
    path = current.parent / "install.json"
    original = read_file(path, scope)
    action = args.action
    if original is None:
        if action != "安装":
            raise InstallError(f"当前范围没有 LoopStack 安装 {current.parent}")
        if status(current, scope, directory=True) is not None:
            raise InstallError(f"目标已有未登记的发行目录 {current}")
        record = {"hosts": [], "entries": {}, "files": {}, "modules": []}
    else:
        record = load_manifest(original, path, project)
    hosts = [] if action == "卸载" else record["hosts"]
    if action == "安装":
        requested = list(HOSTS) if args.host == "all" else [args.host]
        if hosts and requested != hosts:
            raise InstallError("该范围已登记其他宿主，请先卸载再切换宿主")
        hosts = requested
    options = {k: getattr(args, k) for k in COMMANDS}
    disabled = {name for name, flag in options.items() if flag is False or not hosts}
    installed, prior, removals = installed_state(scope, record, disabled)
    invalid = [name for name in prior if name not in disabled and not available(record[name + "_python"])]
    changes = []
    if action == "修复":
        if not invalid:
            raise InstallError("没有失效的解释器绑定")
        python = args.repair_python
        if (not Path(python).is_absolute() or not available(python) or sys.version_info < (3, 11)
                or not os.path.samefile(python, sys.executable)):
            raise InstallError("请用指定的新 Python 3.11+ 解释器运行安装器，并传入其绝对路径")
        for name in invalid:
            relative, script = COMMANDS[name]
            record[name + "_python"] = python
            changes.append(Change(scope / relative, prior[name], launcher(scope, scope / relative, script, python)))
        changes.append(Change(path, original, manifest_file(record, original.mode)))
        return "解释器修复完成", record["version"], changes
    if invalid and action != "卸载":
        raise InstallError("解释器失效，请恢复或使用 --repair-python：" +
                           "、".join("workflow-" + name for name in invalid))
    if action == "检查":
        return "检查通过", record["version"], []
    if action == "卸载":
        changes.extend(removals)
        changes.extend(Change(scope / COMMANDS[k][0], file, None) for k, file in prior.items())
        changes.extend(Change(current / name, file, None) for name, file in installed.items())
        changes.append(Change(path, original, None))
        return "卸载完成", record["version"], changes

    release, owners, distribution = distribution_for(hosts)
    if original and action == "安装" and record["release"] != release:
        raise InstallError("发行基线不同，请先使用 --upgrade")
    files = {name: digest(file.data) for name, file in distribution.items()}
    version = content_version(files)
    if action == "安装" and any(files[n] != record["files"][n] for n in installed if n in files):
        raise InstallError("已有文件版本不同，请先使用 --upgrade")
    for name, file in distribution.items():
        target = current / name
        before = installed.get(name)
        if before is None and read_file(target, scope) is not None:
            raise InstallError(f"发行文件路径已有未登记的文件 {target}")
        changes.append(Change(target, before, File(file.data, before.mode if before else file.mode)))
    changes.extend(Change(current / name, file, None) for name, file in installed.items()
                   if name not in distribution)

    result = {"schema": MODULE_SCHEMA, "modules": [CODE], "owners": owners,
              "release": release, "version": version, "files": files, "hosts": hosts,
              "scope": "project" if project else "global"}
    for name, (relative, script) in COMMANDS.items():
        command = scope / relative
        before = prior.get(name)
        if hosts and (options[name] or (before and name not in disabled)):
            if before is None and status(command, scope) is not None:
                raise InstallError(f"已有同名命令，未覆盖 {command}")
            python = record.get(name + "_python", sys.executable)
            result[name + "_python"] = python
            changes.append(Change(command, before, launcher(scope, command, script, python)))
        elif before:
            changes.append(Change(command, before, None))
    result["entries"], edits = refresh_entries(scope, project, hosts, record["entries"], removals,
                                               files, "review_python" in result)
    changes.extend(edits)
    changes.append(Change(path, original, manifest_file(result, original.mode if original else 0o644)))
    return f"{action}完成", version, [change for change in changes if change.before != change.after]


def verify_target(change: Change, scope: Path) -> None:
    if read_file(change.path, scope) != change.before:
        raise InstallError(f"文件在操作中发生变化 {change.path}")
    if change.before is not None:
        info = change.path.lstat()
        if info.st_nlink != 1 or not info.st_mode & 0o222 or not os.access(change.path, os.W_OK):
            raise InstallError(f"拒绝替换硬链接或只读文件 {change.path}")


def stage(stack: ExitStack, path: Path, file: File | None) -> Path | None:
    if file is None:
        return None
    fd, name = tempfile.mkstemp(prefix=".loopstack-write-", dir=path.parent)
    temp = Path(name)
    stack.callback(temp.unlink, missing_ok=True)
    with os.fdopen(fd, "wb") as output:
        output.write(file.data)
        output.flush()
        os.fchmod(output.fileno(), file.mode)
    return temp


def replace(path: Path, prepared: Path | None) -> None:
    """Publish only into an empty slot. An old entry has already been claimed."""
    if prepared is not None:
        os.link(prepared, path, follow_symlinks=False)


def update_file(change: Change, prepared: Path | None) -> None:
    """Claim the existing entry before removing it. Never replace a concurrent entry."""
    path = change.path
    if change.before is None:
        replace(path, prepared)
        return
    directory = Path(tempfile.mkdtemp(prefix=".loopstack-claim-", dir=path.parent))
    claimed = directory / path.name
    try:
        os.rename(path, claimed)
        try:
            info = claimed.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid()
                    or read_file(claimed, directory) != change.before):
                raise InstallError(f"文件在操作中发生变化 {path}")
            replace(path, prepared)
        except (OSError, InstallError, KeyboardInterrupt):
            try:
                os.link(claimed, path, follow_symlinks=False)
            except OSError as error:
                raise InstallError(f"路径冲突，保留移出的文件 {claimed}") from error
            claimed.unlink()
            raise
        claimed.unlink()
    finally:
        if not os.path.lexists(claimed):
            directory.rmdir()


def apply_changes(scope: Path, changes: list[Change]) -> None:
    created_dirs = []
    prepared = []
    applied = []
    failures = []
    try:
        with ExitStack() as stack:
            # Allocate both versions before replacing anything. Recovery needs
            # no new file data even when a later rename fails for lack of space.
            for change in changes:
                path = change.path
                for relative in reversed(path.relative_to(scope).parents):
                    parent = scope / relative
                    if status(parent, scope, directory=True) is None:
                        parent.mkdir()
                        created_dirs.append(parent)
                prepared.append((change, stage(stack, path, change.before),
                                 stage(stack, path, change.after)))
            try:
                for change, backup, updated in prepared:
                    verify_target(change, scope)
                    update_file(change, updated)
                    applied.append((change, backup))
                    if updated is not None:
                        updated.unlink()  # Drop the staging link before any subsequent rollback.
            except (OSError, InstallError, KeyboardInterrupt):
                for change, backup in reversed(applied):
                    try:
                        if read_file(change.path, scope) != change.after:
                            raise InstallError(f"文件在回滚前发生变化 {change.path}")
                        update_file(Change(change.path, change.after, change.before), backup)
                    except (OSError, InstallError) as rollback_error:
                        failures.append(str(rollback_error))
                raise
    except (OSError, InstallError, KeyboardInterrupt) as error:
        for parent in reversed(created_dirs):
            try:
                parent.rmdir()
            except OSError as cleanup_error:
                failures.append(str(cleanup_error))
        if failures:
            raise InstallError(f"{error or '操作中断'}\n回滚未完成\n" + "\n".join(failures)) from error
        raise


def cleanup_payload(scope: Path, changes: list[Change]) -> None:
    store = scope / ".loopstack"
    dirs = {
        parent
        for change in changes
        if change.after is None
        for parent in change.path.parents
        if parent.is_relative_to(store)
    }
    for directory in sorted(dirs, key=lambda path: (-len(path.parts), path)):
        try:
            directory.rmdir()
        except OSError as error:
            if error.errno not in (errno.ENOENT, errno.ENOTEMPTY, errno.EEXIST):
                print(f"未清理目录 {directory}（{error.strerror}）", file=sys.stderr)


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(allow_abbrev=False, description="将 LoopStack 安装到个人环境或已有项目。")
    parser.add_argument("--loop", choices=(CODE, "all"), help="当前仅发布 codeloop，all 等同于 codeloop")
    parser.add_argument("--host", choices=[*HOSTS, "all"], help="首次安装的宿主")
    parser.add_argument("--project", type=Path, metavar="DIR", help="已有项目目录，省略时操作个人环境")
    parser.add_argument("--dry-run", action="store_true", help="仅预检并列出拟变更文件")
    for name in COMMANDS:
        command = parser.add_mutually_exclusive_group()
        command.add_argument(f"--with-{name}", dest=name, action="store_true",
                             help=f"为个人安装启用 workflow-{name}")
        command.add_argument(f"--without-{name}", dest=name, action="store_false",
                             help=f"升级时移除已登记的 workflow-{name} 命令入口")
        parser.set_defaults(**{name: None})
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--repair-python", metavar="PATH", help="仅修复失效的个人命令解释器绑定")
    action.add_argument("--check", dest="action", action="store_const", const="检查", help="检查已安装文件")
    action.add_argument("--upgrade", dest="action", action="store_const", const="升级", help="从当前检出更新发行文件")
    action.add_argument("--uninstall", dest="action", action="store_const", const="卸载", help="移除已登记的安装")
    parser.set_defaults(action="安装")
    args = parser.parse_args(argv)
    if args.repair_python is not None:
        if args.project is not None:
            parser.error("个人命令不适用于项目安装")
        args.action = "修复"
    if args.loop is not None and args.action not in ("安装", "卸载"):
        parser.error("检查、升级和解释器修复面向整个范围，请省略 --loop")
    for name in COMMANDS:
        enabled = getattr(args, name)
        if enabled is not None and (args.project is not None or args.action not in ("安装", "升级")
                                    or (not enabled and args.action != "升级")):
            parser.error(f"--with-{name} 仅用于个人安装或升级，--without-{name} 仅用于个人升级")
    if args.action == "安装" and args.host is None:
        parser.error("安装时须指定 --host")
    if args.action != "安装" and args.host is not None:
        parser.error("检查、升级和卸载沿用已登记宿主，请省略 --host")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        target = args.project.expanduser() if args.project is not None else Path.home()
        scope = Path(os.path.abspath(target))
        if not scope.is_dir() or target.resolve() != scope:
            raise InstallError(f"目标须为已存在的目录，且不可使用符号链接 {scope}")
        store = scope / ".loopstack"
        entry_dirs = (scope,) if args.project is not None else tuple(scope / name for name in HOSTS.values())
        source_entry_dirs = {SOURCE, CODELOOP, SOURCE / "loops/workloop", SOURCE / "loops/writeloop"} | {
            (CODELOOP / name).parent for name in PAYLOAD if name.endswith("/AGENTS.md")
        }
        if SOURCE.is_relative_to(store) or any(
            target_dir.is_dir() and source_dir.is_dir() and target_dir.samefile(source_dir)
            for target_dir in entry_dirs
            for source_dir in source_entry_dirs
        ):
            raise InstallError(f"目标不能覆盖 LoopStack 源目录 {scope}")
        # A directory lock serializes installer operations without a lock file.
        fd = os.open(scope, os.O_RDONLY | os.O_DIRECTORY)
        try:
            lock = fcntl.LOCK_SH if args.dry_run or args.action == "检查" else fcntl.LOCK_EX
            try:
                fcntl.flock(fd, lock | fcntl.LOCK_NB)
            except BlockingIOError:
                raise InstallError(f"该范围正在执行 LoopStack 操作 {scope}") from None
            result, version, changes = plan(args, scope)
            for change in changes:
                verify_target(change, scope)
            if args.dry_run:
                print(f"预演通过 {scope} {version}")
                for change in changes:
                    operation = "删除" if change.after is None else ("创建" if change.before is None else "更新")
                    print(f"  {operation} {change.path}")
                return 0
            apply_changes(scope, changes)
            if args.action == "卸载":
                cleanup_payload(scope, changes)
            print(f"{result} {scope} {version}")
        finally:
            os.close(fd)
    except (InstallError, OSError, RuntimeError, ValueError, KeyboardInterrupt) as error:
        print(f"LoopStack 操作失败，{error or '已中断'}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
