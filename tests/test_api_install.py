"""Only synthetic homes. Never invoke a model or depend on a user's PATH."""
import contextlib
import importlib.util
import io
import json
import os
import stat
import subprocess
import sys
import unittest
from unittest.mock import patch

import test_install as fixture
from test_install import SCRIPT, snapshot


class ApiInstallTests(unittest.TestCase):
    run_cli = fixture.InstallerTests.run_cli

    def setUp(self):
        fixture.InstallerTests.setUp(self)
        self.home = self.sandbox / "home with 'quotes' and $spaces"
        self.home.mkdir()
        self.store = self.home / ".loopstack"
        self.manifest = self.store / "install.json"
        self.command = self.home / ".local/bin/workflow-api"
        self.env = {"HOME": str(self.home), "USERPROFILE": str(self.home), "TMPDIR": str(self.sandbox),
                    "PATH": "/usr/bin:/bin"}
        self.private_dir = self.store / "local"
        self.private_dir.mkdir(parents=True, mode=0o700)
        (self.private_dir / "api.env").write_text("# Offline placeholder\n")
        (self.private_dir / "api.env").chmod(0o600)

    def test_optional_upgrade_and_remove(self):
        private = snapshot(self.private_dir)
        self.run_cli("--host", "all")
        self.assertFalse(self.command.exists())
        self.assertTrue((self.store / "current/tools/workflow_api.py").is_file())
        before = snapshot(self.home)
        self.run_cli("--upgrade", "--with-api", "--dry-run")
        self.assertEqual(snapshot(self.home), before)
        self.run_cli("--upgrade", "--with-api")
        self.assertEqual(stat.S_IMODE(self.command.stat().st_mode), 0o700)
        self.assertEqual(json.loads(self.manifest.read_text())["schema"], 4)
        for provider in ("openai", "deepseek"):
            # Invalid arguments stop before credential lookup and HTTP.
            result = subprocess.run([self.command, provider, "--timeout", "0"], env=self.env,
                                    cwd=self.sandbox, text=True, capture_output=True)
            self.assertEqual((result.returncode, result.stdout, result.stderr.splitlines()[-1]),
                             (2, "", "workflow-api: invalid_arguments"))
        self.run_cli("--upgrade")
        self.run_cli("--check")
        self.assertTrue(self.command.exists())
        self.run_cli("--upgrade", "--without-api")
        self.assertFalse(self.command.exists())
        self.assertEqual(json.loads(self.manifest.read_text())["schema"], 4)
        self.run_cli("--upgrade", "--with-api")
        self.run_cli("--uninstall")
        self.assertFalse(self.command.exists())
        self.assertEqual(snapshot(self.private_dir), private)

    def test_unmanaged_command_and_link_are_never_replaced(self):
        self.command.parent.mkdir(parents=True)
        old = self.sandbox / "old-tool"
        old.write_bytes(b"old")
        self.command.symlink_to(old)
        before = snapshot(self.home)
        self.run_cli("--host", "codex", "--with-api", success=False)
        self.assertEqual(snapshot(self.home), before)
        self.run_cli("--host", "codex")
        self.assertTrue(self.command.is_symlink())
        self.command.unlink()
        self.command.write_bytes(b"user script")
        before = snapshot(self.home)
        self.run_cli("--upgrade", "--with-api", success=False)
        self.assertEqual(snapshot(self.home), before)
        self.run_cli("--uninstall")
        self.assertEqual(self.command.read_bytes(), b"user script")
        self.assertEqual(old.read_bytes(), b"old")

    def test_missing_launcher_can_be_disabled_or_uninstalled(self):
        self.run_cli("--host", "all", "--with-api")
        self.command.unlink()
        self.run_cli("--check", success=False)
        self.run_cli("--upgrade", "--without-api")
        self.assertEqual(json.loads(self.manifest.read_text())["schema"], 4)
        self.run_cli("--upgrade", "--with-api")
        self.command.unlink()
        self.run_cli("--uninstall")
        self.assertFalse(self.manifest.exists())

    def test_launcher_uses_install_home_with_no_credentials(self):
        self.run_cli("--host", "all", "--with-api")
        config = self.private_dir / "api.env"
        config.chmod(0o640)
        other = self.sandbox / "other"
        other.mkdir()
        result = subprocess.run([self.command, "openai"], env=dict(self.env, HOME=str(other)),
                                cwd=other, input="", text=True, capture_output=True)
        self.assertEqual((result.returncode, result.stderr), (1, "workflow-api: invalid_credentials_file\n"))

    def test_changed_launcher_blocks_all_mutations(self):
        self.run_cli("--host", "all", "--with-api")
        self.command.write_bytes(b"user replacement")
        before = snapshot(self.home)
        for args in (("--check",), ("--upgrade",), ("--upgrade", "--without-api"), ("--uninstall",)):
            self.run_cli(*args, success=False)
            self.assertEqual(snapshot(self.home), before)

    def test_no_project_launcher_or_implicit_opt_in(self):
        project = self.sandbox / "repo"
        project.mkdir()
        for args in (("--project", project, "--host", "all", "--with-api"),
                     ("--check", "--with-api"), ("--uninstall", "--without-api")):
            self.run_cli(*args, success=False)
        self.assertFalse(self.command.exists())
        self.assertFalse(list(project.iterdir()))

    def installer_module(self):
        spec = importlib.util.spec_from_file_location("isolated_installer", SCRIPT)
        installer = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {spec.name: installer}):
            spec.loader.exec_module(installer)
        return installer

    def test_concurrent_command_creation_does_not_clobber(self):
        installer = self.installer_module()
        verify = installer.verify_target
        self.command.parent.mkdir(parents=True)
        self.run_cli("--host", "codex")
        before = snapshot(self.home)

        def create_after_check(change, scope):
            verify(change, scope)
            if change.path == self.command and any(self.command.parent.glob(".loopstack-write-*")):
                self.command.write_bytes(b"concurrent user command")

        with (patch.dict(os.environ, self.env, clear=True),
              patch.object(installer, "verify_target", create_after_check),
              contextlib.redirect_stderr(io.StringIO())):
            self.assertEqual(installer.main(["--upgrade", "--with-api"]), 1)
        self.assertEqual(self.command.read_bytes(), b"concurrent user command")
        self.command.unlink()
        self.assertEqual(snapshot(self.home), before)

    def test_concurrent_replacement_is_preserved_on_uninstall(self):
        installer = self.installer_module()
        self.run_cli("--host", "all", "--with-api")
        original = snapshot(self.home)
        verify = installer.verify_target

        def swap_after_check(change, scope):
            verify(change, scope)
            if change.path == self.command and any(self.command.parent.glob(".loopstack-write-*")):
                self.command.unlink()
                self.command.write_bytes(b"concurrent replacement")

        with (patch.dict(os.environ, self.env, clear=True),
              patch.object(installer, "verify_target", swap_after_check),
              contextlib.redirect_stderr(io.StringIO())):
            self.assertEqual(installer.main(["--uninstall"]), 1)
        self.assertEqual(self.command.read_bytes(), b"concurrent replacement")
        after = snapshot(self.home)
        name = self.command.relative_to(self.home)
        self.assertEqual([key for key in after if after[key] != original.get(key)], [name])
        self.assertEqual(original.keys(), after.keys())

    def test_filled_template_blocks_distribution(self):
        installer = self.installer_module()
        read = installer.read_file
        def filled(path, scope):
            if path.name == "api.env.example":
                return installer.File(b"SYNTHETIC", 0o600)
            return read(path, scope)
        with patch.object(installer, "read_file", filled), self.assertRaises(installer.InstallError):
            installer.source_files()

    def test_failed_enable_removes_only_its_own_launcher(self):
        installer = self.installer_module()
        self.command.parent.mkdir(parents=True)
        self.run_cli("--host", "all")
        before = snapshot(self.home)
        write = installer.replace

        def fail_manifest(path, prepared):
            if path == self.manifest:
                self.assertEqual(self.command.stat().st_nlink, 1)
                raise OSError("synthetic write failure")
            write(path, prepared)

        with (patch.dict(os.environ, self.env, clear=True), patch.object(installer, "replace", fail_manifest),
              contextlib.redirect_stderr(io.StringIO())):
            self.assertEqual(installer.main(["--upgrade", "--with-api"]), 1)
        self.assertEqual(snapshot(self.home), before)

    def test_failed_upgrade_restores_payload_and_launcher(self):
        installer = self.installer_module()
        self.run_cli("--host", "all", "--with-api")
        before = snapshot(self.home)
        write = installer.replace

        def fail_manifest(path, prepared):
            if path == self.manifest:
                self.assertFalse(self.command.exists())
                raise OSError("synthetic write failure")
            write(path, prepared)

        with (patch.dict(os.environ, self.env, clear=True), patch.object(installer, "replace", fail_manifest),
              contextlib.redirect_stderr(io.StringIO()) as stderr):
            self.assertEqual(installer.main(["--upgrade", "--without-api"]), 1)
            self.assertIn("synthetic write failure", stderr.getvalue())
        self.assertEqual(snapshot(self.home), before)
        self.run_cli("--check")
