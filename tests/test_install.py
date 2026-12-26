"""Offline installer tests. Temporary targets stay in this checkout."""

import contextlib
import fcntl
import hashlib
import importlib.util
import io
import json
import os
import re
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


REPO = Path(__file__).resolve().parents[1]
MODULE = REPO / "loops/codeloop"
SCRIPT = REPO / "install.py"
BEGIN = b"<!-- loopstack:begin -->"
END = b"<!-- loopstack:end -->"
CODEX = ".codex"
ANTIGRAVITY = ".gemini"


def snapshot(root):
    state = {}
    for path in root.rglob("*"):
        if path.is_symlink():
            contents = os.readlink(path)
        elif path.is_file():
            contents = path.read_bytes()
        else:
            contents = None
        state[path.relative_to(root)] = (stat.S_IMODE(path.lstat().st_mode), contents)
    return state


class InstallerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix=".installer-test-", dir=REPO)
        self.addCleanup(temporary.cleanup)
        self.sandbox = Path(temporary.name)
        self.home = self.sandbox / "home"
        self.home.mkdir()
        self.store = self.home / ".loopstack"
        self.manifest = self.store / "install.json"
        self.env = {**os.environ, "HOME": str(self.home), "USERPROFILE": str(self.home)}

    def run_cli(self, *args, script=SCRIPT, success=True):
        run = subprocess.run(
            [sys.executable, "-B", str(script), *map(str, args)],
            cwd=self.sandbox,
            env=self.env,
            text=True,
            capture_output=True,
            check=False,
        )
        if success:
            self.assertEqual(run.returncode, 0, run.stderr)
        else:
            self.assertNotEqual(run.returncode, 0, run.stdout)
        return run

    def test_all_hosts_dry_run_install_repeat_and_uninstall(self):
        codex = self.home / CODEX / "AGENTS.md"
        codex.parent.mkdir()
        original = b"\xef\xbb\xbf# Rules\r\n\r\nkeep trailing spaces  "
        codex.write_bytes(original)
        codex.chmod(0o640)
        antigravity = self.home / ANTIGRAVITY / "AGENTS.md"
        antigravity.parent.mkdir()
        unrelated = antigravity.parent / "settings.json"
        unrelated.write_bytes(b"keep")
        before = snapshot(self.home)
        preview = self.run_cli("--host", "all", "--dry-run")
        self.assertIn("预演", preview.stdout)
        self.assertEqual(snapshot(self.home), before)
        self.run_cli("--host", "all")
        self.assertIn(b"/current/adapters/codex/AGENTS.md", codex.read_bytes())
        self.assertIn(b"/current/adapters/antigravity/AGENTS.md", antigravity.read_bytes())
        self.assertTrue(codex.read_bytes().startswith(original + b"\r\n" + BEGIN))
        self.assertEqual(stat.S_IMODE(codex.stat().st_mode), 0o640)
        self.assertEqual(codex.read_bytes().count(BEGIN), 1)
        self.assertEqual(antigravity.read_bytes().count(END), 1)
        self.assertEqual(unrelated.read_bytes(), b"keep")
        installed = json.loads(self.manifest.read_text())
        self.assertEqual(installed["hosts"], ["codex", "antigravity"])
        payload = self.store / "current"
        actual = {
            path.relative_to(payload).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in payload.rglob("*")
            if path.is_file()
        }
        self.assertEqual(installed["files"], actual)
        self.assertNotIn("AGENTS.md", actual)
        self.assertNotIn("install.py", actual)
        self.assertTrue((payload / "README.md").is_file())
        before = snapshot(self.home)
        manifest_mtime = self.manifest.stat().st_mtime_ns
        self.run_cli("--host", "all")
        self.run_cli("--check")
        self.run_cli("--uninstall", "--dry-run")
        self.assertEqual(snapshot(self.home), before)
        self.assertEqual(self.manifest.stat().st_mtime_ns, manifest_mtime)
        self.run_cli("--host", "codex", success=False)
        self.assertEqual(snapshot(self.home), before)
        self.run_cli("--uninstall")
        self.assertEqual(codex.read_bytes(), original)
        self.assertEqual(stat.S_IMODE(codex.stat().st_mode), 0o640)
        self.assertFalse(antigravity.exists())
        self.assertFalse(self.store.exists())
        self.assertEqual(unrelated.read_bytes(), b"keep")

    def test_appended_rule_does_not_join_original_last_line(self):
        entry = self.home / CODEX / "AGENTS.md"
        entry.parent.mkdir()
        entry.write_bytes(b"# Header\r\nOld rule")
        self.run_cli("--host", "codex")
        with entry.open("ab") as stream:
            stream.write(b"New rule\r\n")
        self.run_cli("--uninstall")
        self.assertEqual(entry.read_bytes(), b"# Header\r\nOld rule\r\nNew rule\r\n")

    def test_mixed_newlines_around_block(self):
        entry = self.home / CODEX / "AGENTS.md"
        entry.parent.mkdir()
        for original, suffix, expected in [
            (b"old", b"", b"old"),
            (b"one\rtwo\r", b"more", b"one\rtwo\rmore"),
            (None, b"", None),
        ]:
            with self.subTest(original=original):
                if original is None:
                    entry.unlink()
                else:
                    entry.write_bytes(original)
                self.run_cli("--host", "codex")
                body = entry.read_bytes()
                if original == b"old":
                    body = body.replace(b"old\n", b"old\r\n")
                entry.write_bytes(body.rstrip(b"\r\n") + b"\r\n" + suffix)
                self.run_cli("--uninstall")
                self.assertEqual(entry.read_bytes() if entry.exists() else None, expected)

    def test_project_scope_keeps_outside_user_edits_and_relative_links(self):
        project = self.sandbox / "example project"
        project.mkdir()
        entry = project / "AGENTS.md"
        entry.write_bytes(b"")
        self.run_cli("--host", "all", "--project", project)
        managed = entry.read_bytes()
        self.assertEqual(managed.count(BEGIN), 1)
        self.assertIn(b"](.loopstack/current/adapters/codex/AGENTS.md)", managed)
        self.assertIn(b"](.loopstack/current/adapters/antigravity/AGENTS.md)", managed)
        self.assertNotIn(os.fsencode(project), managed)
        self.assertEqual(snapshot(self.home), {})
        prefix = b"User rule\n"
        suffix = b"\nOther user rule"
        entry.write_bytes(prefix + managed + suffix)
        self.run_cli("--check", "--project", project)
        self.run_cli("--uninstall", "--project", project)
        self.assertEqual(entry.read_bytes(), prefix + suffix)
        self.assertFalse((project / ".loopstack").exists())

    def test_audit_config_stays_outside_payload(self):
        config = self.store / "local/audit.json"
        config.parent.mkdir(parents=True)
        project = self.sandbox / "demo"
        project.mkdir()
        config.write_text(json.dumps({"projects": {"demo": {
            "root": str(project), "access": "metadata", "hosts": ["codex"],
            "authorized_since": "2025-01-01T00:00:00Z",
        }}}))
        before = config.read_bytes()
        self.run_cli("--host", "all")
        self.run_cli("--upgrade")
        audit = self.store / "current/tools/workflow_audit.py"
        self.run_cli("--check", script=audit)
        result = self.run_cli("--project", "demo", "--format", "json",
                              "--as-of", "2025-01-08T00:00:00Z", script=audit)
        self.assertEqual(json.loads(result.stdout)["status"], "partial")
        self.assertNotIn(str(project), result.stdout)
        self.run_cli("--uninstall")
        self.assertEqual(config.read_bytes(), before)

    def test_personal_preferences_and_private_state_survive_lifecycle(self):
        local = self.store / "local"
        local.mkdir(parents=True)
        marker = "PRIVATE-SYNTHETIC"
        for name in ("preferences.md", "environments.md", "environments_credentials.md",
                     "workflow_evolution_log.md", "audit.json"):
            path = local / name
            path.write_text(marker + name)
            path.chmod(0o600)
        codex = self.home / CODEX / "AGENTS.md"
        codex.parent.mkdir()
        gemini = self.home / ANTIGRAVITY / "AGENTS.md"
        gemini.parent.mkdir()
        gemini.write_text("# Existing settings\n")
        codex.write_text("启用 LoopStack 个人偏好。按本端入口读取个人配置。\n")
        original = snapshot(self.home)
        before = snapshot(local)
        self.run_cli("--host", "all")
        self.assertNotIn("启用 LoopStack 个人偏好", gemini.read_text())
        self.assertEqual(codex.read_text().count("启用 LoopStack 个人偏好"), 1)
        current = self.store / "current"
        for host in ("codex", "antigravity"):
            entry = (current / "adapters" / host / "AGENTS.md").read_text()
            self.assertIn("~/.loopstack/local/preferences.md", entry)
            self.assertIn("全局入口明确启用", entry)
            ref = (codex if host == "codex" else gemini).read_text().split(BEGIN.decode())[1]
            self.assertIn("首批只取本端入口", ref)
            self.assertIn("读完入口再按需分段取其他指南，不并发预取", ref)
            self.assertIn("暂存不算已读", ref)
            self.assertIn("仅本全局入口管理段外明确启用了个人偏好时，同轮读", ref)
            self.assertIn("共用和本端项，缺失不另寻", ref)
            self.assertNotIn(marker, ref)
            detail = current / "adapters" / host / "details.md"
            self.assertIn("details=" + hashlib.sha256(detail.read_bytes()).hexdigest()[:12], ref)
            self.assertNotIn("管理段外", entry)
        self.assertEqual((current / "templates/preferences.md").read_bytes(),
                         (MODULE / "templates/preferences.md").read_bytes())
        self.assertFalse(any(name.startswith("local/") for name in json.loads(self.manifest.read_text())["files"]))
        for action in ("--check", "--upgrade", "--uninstall"):
            self.assertEqual(snapshot(local), before)
            result = self.run_cli(action)
            self.assertNotIn(marker, result.stdout + result.stderr)
        self.assertEqual(snapshot(self.home), original)

    def test_legacy_log_migration_preserves_cursor_and_manifest_checks(self):
        self.run_cli("--host", "all")
        name = "evolution/workflow_evolution_log.md"
        log = self.store / "current" / name
        original = log.read_bytes()
        log.write_bytes(b"synthetic cursor and pending window")
        before = snapshot(self.home)
        for action in ("--check", "--upgrade", "--uninstall"):
            self.run_cli(action, success=False)
            self.assertEqual(snapshot(self.home), before)
        saved = self.store / "local" / log.name
        saved.parent.mkdir()
        saved.write_bytes(log.read_bytes())
        self.assertEqual(hashlib.sha256(original).hexdigest(), json.loads(self.manifest.read_text())["files"][name])
        log.write_bytes(original)
        for action in ("--check", "--upgrade", "--uninstall"):
            self.run_cli(action)
            self.assertEqual(saved.read_bytes(), b"synthetic cursor and pending window")

    def test_project_install_does_not_enable_personal_preferences(self):
        project = self.sandbox / "project"
        project.mkdir()
        self.run_cli("--host", "all", "--project", project)
        entry = (project / "AGENTS.md").read_text()
        self.assertEqual(entry.count("首批只取本端入口"), 1)
        self.assertIn("读完入口再按需分段取其他指南，不并发预取", entry)
        self.assertNotIn("preferences.md", entry)
        self.assertNotIn("启用 LoopStack 个人偏好", entry)
        self.assertNotIn("个人偏好", entry)
        self.run_cli("--upgrade", "--project", project)
        self.assertEqual((project / "AGENTS.md").read_text(), entry)
        self.assertFalse((project / ".loopstack/local").exists())
        self.assertFalse(self.store.exists())

    def test_skills_are_portable_without_host_registration(self):
        project = self.sandbox / "existing"
        project.mkdir()
        entry = project / "AGENTS.md"
        entry.write_text("Existing project rules\n")
        self.run_cli("--host", "all", "--project", project)
        current = project / ".loopstack/current"
        dependencies = {
            "codeloop-init": ("core/project_workflow.md", "templates/project/AGENTS.md",
                               "templates/project/README.md"),
            "codeloop-handoff": ("core/engineering.md", "core/project_workflow.md",
                                  "core/agent_selection.md", "templates/handoff.md"),
            "codeloop-council": ("core/agent_selection.md", "adapters/codex/model_profiles.md",
                                  "adapters/antigravity/model_profiles.md"),
        }
        for name, required in dependencies.items():
            with self.subTest(skill=name):
                skill = current / "skills" / name
                for relative in ("SKILL.md", "agents/openai.yaml"):
                    self.assertEqual((skill / relative).read_bytes(),
                                     (MODULE / "skills" / name / relative).read_bytes())
                links = re.findall(r"\]\(([^)#]+)", (skill / "SKILL.md").read_text())
                targets = {(skill / link).resolve(strict=True) for link in links}
                for relative in required:
                    self.assertIn(current / relative, targets)
                self.assertNotIn(name, entry.read_text())
        self.assertFalse((project / ".agents").exists())
        self.assertEqual(snapshot(self.home), {})
        self.run_cli("--uninstall", "--project", project)
        self.assertFalse((current / "skills").exists())
        self.assertEqual(entry.read_text(), "Existing project rules\n")

    def release_fixture(self, name):
        root = self.sandbox / name
        source = root / "loops/codeloop"
        shutil.copytree(self.store / "current", source)
        script = root / SCRIPT.name
        shutil.copyfile(SCRIPT, script)
        return source, script

    def test_module_link_and_unlisted_root_files(self):
        self.run_cli("--host", "codex")
        source, script = self.release_fixture("linked")
        saved = source.rename(script.parent / "other")
        source.symlink_to(saved)
        before = snapshot(self.home)
        self.run_cli("--upgrade", script=script, success=False)
        self.assertEqual(snapshot(self.home), before)
        self.assertFalse((self.store / "current/loops").exists())
        self.assertEqual((self.store / "current/README.md").read_bytes(),
                         (MODULE / "README.md").read_bytes())

    def test_upgrade_and_downgrade_from_local_allowlisted_files(self):
        self.run_cli("--host", "antigravity")
        old_manifest = json.loads(self.manifest.read_text())
        self.assertFalse((self.home / CODEX).exists())
        newer, script = self.release_fixture("source")
        additions = "core/extra.md"
        (newer / additions).write_bytes(b"new public guide")
        script.write_text(
            script.read_text().replace('    "core/engineering.md",', f'    "core/engineering.md",\n    "{additions}",')
        )
        private = newer / "core" / "private.md"
        private.write_bytes(b"untracked")
        new_readme = (newer / "README.md").read_bytes() + b"\nNew release.\n"
        (newer / "README.md").write_bytes(new_readme)
        self.run_cli("--upgrade", script=script, success=True)
        self.assertEqual((self.store / "current" / "README.md").read_bytes(), new_readme)
        self.assertFalse((self.store / "current" / "core" / private.name).exists())
        self.assertTrue((self.store / "current" / additions).is_file())
        new_manifest = json.loads(self.manifest.read_text())
        self.assertNotEqual(new_manifest["version"], old_manifest["version"])
        self.assertEqual(new_manifest["hosts"], old_manifest["hosts"])
        self.assertNotEqual(new_manifest["entries"], old_manifest["entries"])  # core/extra.md
        self.run_cli("--check", script=script)
        self.run_cli("--upgrade")
        self.assertFalse((self.store / "current" / additions).exists())
        self.assertEqual(json.loads(self.manifest.read_text()), old_manifest)
        self.run_cli("--check")

    def test_antigravity_ranges_follow_shared_edits_without_touching_codex_guides(self):
        self.run_cli("--host", "all")
        current = self.store / "current"
        adapter = "adapters/antigravity/AGENTS.md"
        shared = "core/agent_selection.md"
        codex = "adapters/codex/AGENTS.md"
        gemini = self.home / ANTIGRAVITY / "AGENTS.md"
        source, script = self.release_fixture("upgrade")
        # Use raw sources here, not ranges rendered during the first installation.
        for name in (adapter, "adapters/antigravity/model_profiles.md"):
            shutil.copyfile(MODULE / name, source / name)
        original = (source / shared).read_bytes()
        (source / shared).write_bytes(b"New preamble.\r\n" + original.replace(b"\n", b"\r\n"))
        start = original.splitlines().index("## 是否委派".encode()) + 2
        end = original.splitlines().index("## 启动前检查".encode()) + 1
        self.run_cli("--upgrade", script=script)
        delivered = (current / adapter).read_bytes()
        self.assertIn(f"「是否委派」{start}–{end}", delivered.decode())
        self.assertIn(hashlib.sha256(delivered).hexdigest()[:12], gemini.read_text())
        self.assertEqual((current / codex).read_bytes(), (MODULE / codex).read_bytes())
        self.assertEqual((current / shared).read_bytes(), (source / shared).read_bytes())
        self.run_cli("--check")
        before = snapshot(self.home)
        for invalid in (original.replace("## 是否委派".encode(), b"## Other"),
                        original + "\n## 是否委派\n".encode()):
            (source / shared).write_bytes(invalid)
            self.run_cli("--upgrade", script=script, success=False)
            self.assertEqual(snapshot(self.home), before)

    def test_codex_only_does_not_render_antigravity(self):
        self.run_cli("--host", "codex")
        for name in ("adapters/antigravity/AGENTS.md", "adapters/antigravity/model_profiles.md"):
            self.assertEqual((self.store / "current" / name).read_bytes(), (MODULE / name).read_bytes())

    def test_refresh_scopes_and_quiet_noop(self):
        for name in (".codex/hooks.json", ".gemini/config/hooks.json"):
            hook = self.home / name
            hook.parent.mkdir(parents=True, exist_ok=True)
            hook.write_bytes(b"existing user hooks")
            hook.chmod(0o600)
        codex = self.home / CODEX / "AGENTS.md"
        gemini = self.home / ANTIGRAVITY / "AGENTS.md"
        codex.write_bytes(b"private\r\n")
        codex.chmod(0o640)
        self.run_cli("--host", "all")
        with codex.open("ab") as stream:
            stream.write(b"after\r\n")
        source, script = self.release_fixture("new")

        def entries():
            return [(p.read_bytes(), p.stat().st_mtime_ns) for p in (codex, gemini)]

        for name, expected in (
            ("adapters/codex/model_profiles.md", [True, False]),
            ("adapters/codex/details.md", [True, False]),
            ("adapters/antigravity/AGENTS.md", [False, True]),
            ("adapters/antigravity/details.md", [False, True]),
            ("docs/architecture.md", [False, False]),
            ("examples/README.md", [False, False]),
            ("CHANGELOG.md", [False, False]),
            ("core/engineering.md", [True, True]),
            ("modes/design.md", [True, True]),
        ):
            with self.subTest(name=name):
                old = entries()
                with (source / name).open("ab") as f:
                    f.write(b"\nnew revision\n")
                self.run_cli("--upgrade", "--dry-run", script=script)
                self.assertEqual(entries(), old)
                self.run_cli("--upgrade", script=script)
                new = entries()
                self.assertEqual([a != b for a, b in zip(old, new)], expected)
                delivered = self.store / "current" / name
                self.assertEqual(delivered.read_bytes(), (source / name).read_bytes())
                token = hashlib.sha256(delivered.read_bytes()).hexdigest()[:12].encode()
                self.assertEqual([token in data for data, _ in new], expected)
                self.run_cli("--upgrade", script=script)
                self.assertEqual(entries(), new)
        self.assertEqual(stat.S_IMODE(codex.stat().st_mode), 0o640)
        self.assertNotIn(b"\n", codex.read_bytes().replace(b"\r\n", b""))
        self.run_cli("--check", script=script)
        self.run_cli("--uninstall", script=script)
        self.assertEqual(codex.read_bytes(), b"private\r\nafter\r\n")
        for name in (".codex/hooks.json", ".gemini/config/hooks.json"):
            self.assertEqual((self.home / name).read_bytes(), b"existing user hooks")
            self.assertEqual(stat.S_IMODE((self.home / name).stat().st_mode), 0o600)

    def test_project_refresh_and_rollback(self):
        root = self.sandbox / "project"
        root.mkdir()
        entry = root / "AGENTS.md"
        entry.write_bytes(b"user constraints")
        args = ("--project", root)
        self.run_cli("--host", "all", *args)
        manifest = root / ".loopstack/install.json"
        state = json.loads(manifest.read_bytes())
        initial = entry.read_bytes()
        legacy = BEGIN + b"\nold references\n" + END + b"\n"
        state["entries"]["AGENTS.md"]["sha256"] = hashlib.sha256(legacy).hexdigest()
        state.pop("integrity")
        state["integrity"] = "sha256:" + hashlib.sha256(
            json.dumps(state, sort_keys=True).encode()
        ).hexdigest()
        manifest.write_text(json.dumps(state))
        entry.write_bytes(initial.split(BEGIN)[0] + legacy)
        self.run_cli("--check", *args)
        self.run_cli("--upgrade", *args)
        self.assertEqual(entry.read_bytes(), initial)
        self.run_cli("--uninstall", *args)
        self.assertEqual(entry.read_bytes(), b"user constraints")

    def test_blocks_entry_conflicts_before_touching_either_host(self):
        codex = self.home / CODEX / "AGENTS.md"
        codex.parent.mkdir()
        codex.write_bytes(b"User rules")
        antigravity = self.home / ANTIGRAVITY / "AGENTS.md"
        antigravity.parent.mkdir()
        antigravity.write_bytes(BEGIN)
        before = snapshot(self.home)
        self.run_cli("--host", "all", success=False)
        self.assertEqual(snapshot(self.home), before)
        antigravity.write_bytes(b"Original\n")
        self.run_cli("--host", "all")
        intact = antigravity.read_bytes()
        for changed in (b"Original\n", intact.replace(b"Antigravity]", b"Altered]")):
            with self.subTest(changed=changed):
                antigravity.write_bytes(changed)
                before = snapshot(self.home)
                for action in ("--check", "--upgrade", "--uninstall"):
                    self.run_cli(action, success=False)
                    self.assertEqual(snapshot(self.home), before)

    def test_blocks_unmanaged_and_modified_payload_and_keeps_unowned_files(self):
        payload = self.store / "current"
        payload.mkdir(parents=True)
        unmanaged = payload / "unowned.txt"
        unmanaged.write_bytes(b"keep")
        before = snapshot(self.home)
        self.run_cli("--host", "codex", success=False)
        self.assertEqual(snapshot(self.home), before)
        unmanaged.unlink()
        payload.rmdir()
        self.run_cli("--host", "codex")
        readme = payload / "README.md"
        original = readme.read_bytes()
        readme.write_bytes(b"local edit")
        before = snapshot(self.home)
        for action in ("--check", "--upgrade", "--uninstall"):
            self.run_cli(action, success=False)
            self.assertEqual(snapshot(self.home), before)
        readme.write_bytes(original)
        unrelated = payload / "extra.txt"
        unrelated.write_bytes(b"keep")
        self.run_cli("--uninstall")
        self.assertEqual(unrelated.read_bytes(), b"keep")
        self.assertFalse(readme.exists())
        self.assertFalse(self.manifest.exists())

    def test_rejects_escaping_manifest_and_symlink_paths(self):
        target = self.sandbox / "unowned"
        target.mkdir()
        outside = target / "AGENTS.md"
        outside.write_bytes(b"outside original")
        host = self.home / CODEX
        host.symlink_to(target, target_is_directory=True)
        self.run_cli("--host", "codex", success=False)
        self.assertEqual(outside.read_bytes(), b"outside original")
        host.unlink()
        self.run_cli("--host", "codex")
        entry = host / "AGENTS.md"
        data = entry.read_bytes()
        entry.unlink()
        entry.symlink_to(outside)
        self.run_cli("--uninstall", success=False)
        self.assertEqual(outside.read_bytes(), b"outside original")
        entry.unlink()
        entry.write_bytes(data)
        manifest = json.loads(self.manifest.read_text())
        manifest["files"]["../../unowned/AGENTS.md"] = hashlib.sha256(outside.read_bytes()).hexdigest()
        manifest["version"] = "sha256:" + hashlib.sha256(
            json.dumps(manifest["files"], sort_keys=True).encode()
        ).hexdigest()
        self.manifest.write_text(json.dumps(manifest))
        before = snapshot(self.home)
        self.run_cli("--uninstall", success=False)
        self.assertEqual(snapshot(self.home), before)
        self.assertEqual(outside.read_bytes(), b"outside original")

    def test_rejects_missing_project_source_tree_and_lifecycle_host_flags(self):
        before = snapshot(self.home)
        self.run_cli("--host", "codex", "--project", self.sandbox / "missing", success=False)
        self.run_cli("--host", "codex", "--project", REPO, success=False)
        for path in (MODULE, MODULE / "adapters/codex", REPO / "loops/workloop"):
            self.run_cli("--host", "codex", "--project", path, success=False)
        self.run_cli("--host", "codex", "--check", success=False)
        self.assertEqual(snapshot(self.home), before)

    def test_blocks_overlapping_write_in_same_scope(self):
        before = snapshot(self.home)
        fd = os.open(self.home, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            run = self.run_cli("--host", "codex", success=False)
            self.assertIn("该范围正在执行 LoopStack 操作", run.stderr)
            self.assertEqual(snapshot(self.home), before)
        finally:
            os.close(fd)

    def test_readonly_or_hardlinked_entry_is_not_replaced(self):
        entry = self.home / CODEX / "AGENTS.md"
        entry.parent.mkdir()
        entry.write_bytes(b"keep")
        entry.chmod(0o444)
        before = snapshot(self.home)
        self.run_cli("--host", "codex", success=False)
        self.assertEqual(snapshot(self.home), before)
        entry.chmod(0o600)
        alias = self.home / "alias"
        os.link(entry, alias)
        self.run_cli("--host", "codex", "--dry-run", success=False)
        self.run_cli("--host", "codex", success=False)
        self.assertTrue(entry.samefile(alias))
        self.assertEqual(entry.read_bytes(), b"keep")

    def test_user_replaced_prefix_and_removed_trailing_newline(self):
        entry = self.home / CODEX / "AGENTS.md"
        entry.parent.mkdir()
        entry.write_bytes(b"old")
        self.run_cli("--host", "codex")
        entry.write_bytes(entry.read_bytes().split(b"\n",1)[1].rstrip(b"\n"))
        self.run_cli("--uninstall")
        self.assertEqual(entry.read_bytes(), b"")

    def test_rolls_back_entry_and_payload_when_manifest_write_fails(self):
        spec = importlib.util.spec_from_file_location("loopstack_installer", SCRIPT)
        installer = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {spec.name: installer}):
            spec.loader.exec_module(installer)
        entry = self.home / CODEX / "AGENTS.md"
        entry.parent.mkdir()
        entry.write_bytes(b"keep old bytes")
        entry.chmod(0o600)
        before = snapshot(self.home)
        real_write = installer.replace

        def fail_manifest(path, file):
            if path == self.manifest:
                raise OSError(28, "injected manifest write failure")
            real_write(path, file)

        with (
            patch.dict(os.environ, self.env),
            patch.object(installer, "replace", side_effect=fail_manifest),
            contextlib.redirect_stderr(io.StringIO()) as stderr,
        ):
            self.assertEqual(installer.main(["--host", "all"]), 1)
        self.assertIn("injected manifest write failure", stderr.getvalue())
        self.assertEqual(snapshot(self.home), before)
        self.run_cli("--host", "all")
        self.run_cli("--check")


if __name__ == "__main__":
    unittest.main()
