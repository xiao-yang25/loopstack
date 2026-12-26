"""Offline lifecycle checks for the optional workflow-review launcher."""

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shlex
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import test_install as fixture


class ReviewInstallTests(unittest.TestCase):
    run_cli = fixture.InstallerTests.run_cli

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix=".review-install-", dir=fixture.REPO)
        self.addCleanup(temporary.cleanup)
        self.sandbox = Path(temporary.name)
        self.home = self.sandbox / "isolated 'home' with $spaces"
        self.home.mkdir()
        self.store = self.home / ".loopstack"
        self.manifest = self.store / "install.json"
        self.review = self.home / ".local/bin/workflow-review"
        self.api = self.home / ".local/bin/workflow-api"
        self.env = {"HOME": str(self.home), "USERPROFILE": str(self.home), "TMPDIR": str(self.sandbox),
                    "PATH": "/usr/bin:/bin"}

    def test_review_hint_tracks_both_hosts_without_touching_personal_text(self):
        entries = [self.home / folder / "AGENTS.md" for folder in (".codex", ".gemini")]
        personal = b"Personal settings\r\n"
        for path in entries:
            path.parent.mkdir()
            path.write_bytes(personal)
        self.run_cli("--host", "all", "--with-api")
        original = [path.read_bytes() for path in entries]
        for args, expected in [(("--with-review",), 1), ((), 1), (("--without-review",), 0)]:
            self.run_cli("--upgrade", *args)
            self.run_cli("--check")
            for path in entries:
                data = path.read_bytes()
                self.assertTrue(data.startswith(personal))
                self.assertEqual(data.count(b"workflow-review"), expected)
                self.assertNotIn(b"\n", data.replace(b"\r\n", b""))
        self.assertEqual([path.read_bytes() for path in entries], original)

    def test_upgrade_independently_enables_and_disables_launchers(self):
        self.run_cli("--host", "all")
        default = json.loads(self.manifest.read_bytes())
        self.assertEqual(default["schema"], 4)
        self.assertNotIn("review_python", default)
        self.assertFalse(self.review.exists())
        for name in ("tools/workflow_review.py", "docs/review-cli.md"):
            self.assertIn(name, default["files"])
            self.assertTrue((self.store / "current" / name).is_file())

        self.run_cli("--upgrade", "--with-api")
        api_original = self.api.read_bytes()
        self.assertEqual(json.loads(self.manifest.read_bytes())["schema"], 4)
        self.assertFalse(self.review.exists())
        before = fixture.snapshot(self.home)
        self.run_cli("--upgrade", "--with-review", "--dry-run")
        self.assertEqual(fixture.snapshot(self.home), before)
        self.run_cli("--upgrade", "--with-review")
        both = json.loads(self.manifest.read_bytes())
        self.assertEqual(both["schema"], 4)
        self.assertEqual((both["review_python"], both["api_python"]), (sys.executable, sys.executable))
        self.assertEqual(self.api.read_bytes(), api_original)

        self.run_cli("--upgrade")
        self.run_cli("--check")
        self.assertTrue(self.review.exists())
        self.run_cli("--upgrade", "--without-api")
        only_review = json.loads(self.manifest.read_bytes())
        self.assertEqual(only_review["schema"], 4)
        self.assertNotIn("api_python", only_review)
        self.assertTrue(self.review.exists())
        self.assertFalse(self.api.exists())

        self.run_cli("--upgrade", "--without-review", "--with-api")
        only_api = json.loads(self.manifest.read_bytes())
        self.assertEqual(only_api["schema"], 4)
        self.assertNotIn("review_python", only_api)
        self.assertFalse(self.review.exists())
        self.assertEqual(self.api.read_bytes(), api_original)
        self.run_cli("--check")

        self.run_cli("--upgrade", "--with-review")
        self.run_cli("--uninstall")
        self.assertFalse(self.review.exists())
        self.assertFalse(self.api.exists())

    def test_personal_install_uses_isolated_python_and_preserves_state(self):
        state = self.store / "state/reviews.sqlite"
        state.parent.mkdir(parents=True)
        state.write_bytes(b"synthetic private state")
        self.run_cli("--host", "codex", "--with-review")
        self.assertFalse(self.api.exists())
        self.assertEqual((self.home / ".codex/AGENTS.md").read_bytes().count(b"workflow-review"), 1)
        self.assertFalse((self.home / ".gemini/AGENTS.md").exists())
        self.assertEqual(stat.S_IMODE(self.review.stat().st_mode), 0o700)
        lines = self.review.read_text().splitlines()
        script = self.store / "current/tools/workflow_review.py"
        self.assertEqual(shlex.split(lines[2]), ["export", f"HOME={self.home}"])
        self.assertEqual(shlex.split(lines[3]), ["exec", sys.executable, "-I", "-B", str(script), "$@"])
        result = subprocess.run([self.review, "--help"], cwd=self.sandbox,
                                env=dict(self.env, HOME=str(self.sandbox)),
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("workflow-review", result.stdout)

        self.run_cli("--upgrade", "--without-review")
        self.assertEqual(json.loads(self.manifest.read_bytes())["schema"], 4)
        self.assertFalse(self.review.exists())
        self.run_cli("--upgrade", "--with-review")
        self.run_cli("--uninstall")
        self.assertFalse(self.review.exists())
        self.assertEqual(state.read_bytes(), b"synthetic private state")

    def test_project_and_read_only_actions_cannot_enable_launcher(self):
        project = self.sandbox / "project"
        project.mkdir()
        self.run_cli("--project", project, "--host", "codex", "--with-review", success=False)
        self.assertEqual(list(project.iterdir()), [])
        self.run_cli("--project", project, "--host", "codex")
        self.assertFalse((project / ".local").exists())
        self.assertNotIn(b"workflow-review", (project / "AGENTS.md").read_bytes())
        for args in (("--check", "--with-review"), ("--uninstall", "--without-review"),
                     ("--host", "codex", "--without-review"),
                     ("--upgrade", "--with-review", "--without-review")):
            with self.subTest(args=args):
                self.run_cli(*args, success=False)
        self.assertFalse(self.review.exists())

    def test_unmanaged_and_modified_launcher_paths_are_preserved(self):
        self.review.parent.mkdir(parents=True)
        unrelated = self.sandbox / "script"
        unrelated.write_bytes(b"user script")
        self.review.symlink_to(unrelated)
        before = fixture.snapshot(self.home)
        self.run_cli("--host", "codex", "--with-api", "--with-review", success=False)
        self.assertEqual(fixture.snapshot(self.home), before)
        self.run_cli("--host", "codex")
        self.review.unlink()
        self.review.write_bytes(b"user command")
        before = fixture.snapshot(self.home)
        self.run_cli("--upgrade", "--with-review", success=False)
        self.assertEqual(fixture.snapshot(self.home), before)
        self.run_cli("--uninstall")
        self.assertEqual(self.review.read_bytes(), b"user command")

        self.review.unlink()
        self.run_cli("--host", "codex", "--with-review")
        self.review.write_bytes(b"user replacement")
        before = fixture.snapshot(self.home)
        for args in (("--check",), ("--upgrade", "--without-review"), ("--uninstall",)):
            with self.subTest(args=args):
                self.run_cli(*args, success=False)
                self.assertEqual(fixture.snapshot(self.home), before)
        self.assertEqual(unrelated.read_bytes(), b"user script")

    def test_missing_registered_launcher_can_be_disabled_or_uninstalled(self):
        self.run_cli("--host", "codex", "--with-review")
        self.review.unlink()
        self.run_cli("--check", success=False)
        self.run_cli("--upgrade", "--without-review")
        self.assertEqual(json.loads(self.manifest.read_bytes())["schema"], 4)
        self.run_cli("--upgrade", "--with-review")
        self.review.unlink()
        self.run_cli("--uninstall")
        self.assertFalse(self.manifest.exists())

    def test_failed_upgrade_restores_both_launchers(self):
        self.run_cli("--host", "codex", "--with-api", "--with-review")
        before = fixture.snapshot(self.home)
        spec = importlib.util.spec_from_file_location("review_installer", fixture.SCRIPT)
        installer = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {spec.name: installer}):
            spec.loader.exec_module(installer)
        replace = installer.replace

        def fail_manifest(path, prepared):
            if path == self.manifest:
                self.assertFalse(self.api.exists())
                self.assertFalse(self.review.exists())
                raise OSError("synthetic manifest update failure")
            replace(path, prepared)

        with (patch.dict(os.environ, self.env, clear=True),
              patch.object(installer, "replace", fail_manifest),
              contextlib.redirect_stderr(io.StringIO()) as stderr):
            self.assertEqual(installer.main(["--upgrade", "--without-api", "--without-review"]), 1)
            self.assertIn("synthetic manifest update failure", stderr.getvalue())
        self.assertEqual(fixture.snapshot(self.home), before)
        self.run_cli("--check")
