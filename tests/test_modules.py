"""Local, offline, isolated CodeLoop installation and isolation checks."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

import test_install as fixture

GUIDE = "modes/documentation.md"


class Modules(unittest.TestCase):
    setUp = fixture.InstallerTests.setUp
    run_cli = fixture.InstallerTests.run_cli
    release_fixture = fixture.InstallerTests.release_fixture

    def state(self):
        return json.loads(self.manifest.read_bytes())

    def test_release_scope(self):
        project = self.sandbox / "project"
        project.mkdir()
        for args, base in [((), self.home), (("--project", project), project)]:
            for name in ("codeloop", "all"):
                with self.subTest(name=name, base=base):
                    install = (*args, "--host", "all", "--loop", name)
                    before = fixture.snapshot(base)
                    self.run_cli(*install, "--dry-run")
                    self.assertEqual(fixture.snapshot(base), before)
                    self.run_cli(*install)
                    store = base / ".loopstack"
                    record = json.loads((store / "install.json").read_bytes())
                    self.assertEqual(record["modules"], ["codeloop"])
                    self.assertEqual(record["hosts"], ["codex", "antigravity"])
                    self.assertEqual(record["owners"], {k: ["codeloop"] for k in record["files"]})
                    self.assertFalse((store / "current/loops").exists())
                    self.assertEqual((store / "current" / GUIDE).read_bytes(), (fixture.MODULE / GUIDE).read_bytes())
                    installed = fixture.snapshot(base)
                    self.run_cli(*install)
                    self.run_cli("--check", *args)
                    self.run_cli("--upgrade", *args)
                    self.assertEqual(fixture.snapshot(base), installed)
                    self.run_cli("--uninstall", "--loop", name, *args)
                    self.assertFalse(store.exists())

    def test_unreleased_modules_are_never_selected(self):
        for name in ("workloop", "writeloop", "codeloop,workloop", "other", "codeloop,codeloop", ""):
            self.run_cli("--loop", name, "--host", "codex", success=False)
        self.assertEqual(fixture.snapshot(self.home), {})
        self.run_cli("--host", "codex")
        before = fixture.snapshot(self.home)
        self.run_cli("--uninstall", "--loop", "workloop", success=False)
        self.assertEqual(fixture.snapshot(self.home), before)

    def test_release_rejects_blank_guide_and_ignores_unreleased_sources(self):
        self.run_cli("--host", "codex")
        source, script = self.release_fixture("release")
        self.run_cli("--upgrade", script=script)
        other = source.parent / "workloop"
        other.mkdir()
        (other / "README.md").write_text("not part of the release")
        before = fixture.snapshot(self.home)
        self.run_cli("--host", "codex", script=script)
        self.assertEqual(fixture.snapshot(self.home), before)
        (source / GUIDE).write_text("  ")
        self.run_cli("--upgrade", script=script, success=False)
        self.assertEqual(fixture.snapshot(self.home), before)

    def test_reject_foreign_manifest(self):
        self.run_cli("--host", "codex")
        original = self.state()
        for field, value in (("schema", 1), ("modules", ["workloop"]), ("owners", {})):
            self.manifest.write_text(json.dumps({**original, field: value}))
            before = fixture.snapshot(self.home)
            for action in ("--check", "--upgrade", "--uninstall"):
                self.run_cli(action, success=False)
                self.assertEqual(fixture.snapshot(self.home), before)

    def test_registered_interpreter_and_explicit_repair(self):
        venv = self.sandbox / "alternate"
        subprocess.run([sys.executable, "-B", "-m", "venv", "--without-pip", venv],
                       env=self.env, check=True)
        python = venv / "bin/python"
        subprocess.run([python, "-B", fixture.SCRIPT, "--host", "codex", "--with-review", "--with-api"],
                       check=True, capture_output=True, env=self.env)
        old = fixture.snapshot(self.home)
        self.assertEqual(self.state()["review_python"], str(python))
        self.run_cli("--upgrade")
        self.assertEqual(old, fixture.snapshot(self.home))
        python.unlink()
        error = self.run_cli("--upgrade", success=False)
        for command in ("workflow-review", "workflow-api"):
            self.assertIn(command, error.stderr)
        self.run_cli("--repair-python", "/not/a/python", success=False)
        self.assertEqual(old, fixture.snapshot(self.home))
        self.run_cli("--repair-python", sys.executable)
        self.assertEqual(self.state()["api_python"], sys.executable)
        self.assertEqual(self.state()["review_python"], sys.executable)
        self.run_cli("--check")
        self.run_cli("--upgrade")
        self.run_cli("--repair-python", sys.executable, success=False)

    def test_manifest_failure_restores_installation(self):
        self.run_cli("--host", "all", "--with-review", "--loop", "all")
        before = fixture.snapshot(self.home)
        spec = importlib.util.spec_from_file_location("module_installer", fixture.SCRIPT)
        installer = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {spec.name: installer}):
            spec.loader.exec_module(installer)
        replace = installer.replace

        def fail(path, prepared):
            if path == self.manifest:
                raise OSError("injected")
            replace(path, prepared)

        with (patch.dict(os.environ, self.env, clear=True), patch.object(installer, "replace", fail),
              contextlib.redirect_stderr(io.StringIO()) as err):
            self.assertEqual(installer.main(["--uninstall", "--loop", "codeloop"]), 1)
            self.assertIn("injected", err.getvalue())
        self.assertEqual(before, fixture.snapshot(self.home))

    def test_concurrent_guide_creation_is_preserved(self):
        self.run_cli("--host", "codex")
        original = self.manifest.read_bytes()
        spec = importlib.util.spec_from_file_location("race_installer", fixture.SCRIPT)
        installer = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {spec.name: installer}):
            spec.loader.exec_module(installer)
        target = self.store / "current/core/extra.md"
        sources = installer.source_files()
        sources["core/extra.md"] = installer.File(b"release", 0o644)
        check = installer.verify_target

        def race(change, scope):
            check(change, scope)
            if change.path == target and list(target.parent.glob(".loopstack-write-*")):
                target.write_text("concurrent")

        with (patch.dict(os.environ, self.env, clear=True),
              patch.object(installer, "source_files", return_value=sources),
              patch.object(installer, "verify_target", race),
              contextlib.redirect_stderr(io.StringIO())):
            self.assertEqual(installer.main(["--upgrade"]), 1)
        self.assertEqual(target.read_text(), "concurrent")
        self.assertEqual(self.manifest.read_bytes(), original)
        self.run_cli("--check")
