"""Offline tests for the paired evaluation entry point."""

from contextlib import redirect_stderr, redirect_stdout
import hashlib
from io import StringIO
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import run_codex as runner
import score


def events(input_tokens=80, *, model=None, usage=True, answer="有效答复"):
    rows = [{"type": "thread.started"}]
    if model is not None:
        rows[0]["model"] = model
    if answer is not None:
        rows.append({"type": "item.completed", "item": {"type": "agent_message", "text": answer}})
    rows.append({"type": "turn.completed"})
    if usage:
        rows[-1]["usage"] = {"input_tokens": input_tokens, "output_tokens": 10,
                              "cached_input_tokens": 20, "raw": "private"}
    return "\n".join(json.dumps(row) for row in rows)


class MaterialTest(unittest.TestCase):
    """Validate the shipped pair, independent of a particular experiment's subset."""

    def test_eval_uses_native_effort_flag(self):
        result = subprocess.CompletedProcess([], 0, events(), "")
        with patch.object(runner.subprocess, "run", return_value=result) as run:
            runner.run_one("synthetic", Path("catalog"), Path("."), 10, 1000)
        args = run.call_args.args[0]
        self.assertEqual(args[args.index("--effort")+1], "medium")
        self.assertFalse(any("model_reasoning_effort" in arg for arg in args))

    def test_case_materials(self):
        path = runner.EVALS / "cases.yaml"
        with path.open(encoding="utf-8") as source:
            cases = score.load_cases(source)
        roots = {row["id"]: row["root"] for row in runner.read_json(path)}
        loads = runner.read_loads(runner.EVALS)
        self.assertIsInstance(loads, dict)
        self.assertEqual(cases.keys(), loads.keys())
        allowed = runner.allowed_guides()
        for key, names in loads.items():
            with self.subTest(case=key):
                self.assertIn(roots[key], ("Codex", "Antigravity"))
                self.assertIsInstance(names, list)
                self.assertTrue(all(isinstance(name, str) and name in allowed for name in names))
                self.assertEqual(len(names), len(set(names)))
                for name in names:
                    guide = runner.EVALS.parent / name
                    self.assertFalse(guide.is_symlink())
                    self.assertTrue(guide.is_file(), name)
                if "无需工程指南" in cases[key][0]:
                    self.assertEqual(names, [])
        # 固定这些题的行为契约，不固定题集规模。普通咨询不附指南，
        # Gemini 专项分派与独审题需要对应的宿主和协作规则。
        for key in ("Q07", "R09"):
            self.assertEqual(loads[key], [])
        self.assertEqual(roots["Q07"], "Codex")
        self.assertEqual(roots["R09"], "Antigravity")
        for key in ("R08", "R10", "R11"):
            self.assertEqual(roots[key], "Antigravity")
            self.assertIn("adapters/antigravity/model_profiles.md", loads[key])
        for key in ("R10", "R11"):
            self.assertIn("core/agent_selection.md", loads[key])
        self.assertIn("core/engineering.md", loads["R10"])

    def test_nested_guide_boundaries(self):
        self.assertTrue({"adapters/codex/model_profiles.md", "adapters/antigravity/model_profiles.md"}
                        <= runner.allowed_guides())
        from pathlib import PureWindowsPath
        with patch.object(runner, "Path", PureWindowsPath):
            self.assertIn("adapters/codex/model_profiles.md", runner.allowed_guides())
        with patch.object(runner, "read_json", return_value={
                "../outside.md": {}, "/core/example.md": {}, "core/../secret.md": {},
                "adapters/codex/AGENTS.md": {}, "core/doc.md": {}}):
            self.assertEqual(runner.allowed_guides(), {"core/doc.md"})

    def test_scoring_rejects_ambiguous_cases(self):
        row = dict(id="sample", prompt="test", root="Codex", required=["yes"], forbidden=["no"])
        for rows in ([row, row], [dict(row, forbidden=["yes"])], [dict(row, any_of=[["no"]])]):
            with self.assertRaises(ValueError):
                score.load_cases(StringIO(json.dumps(rows)))


class RunnerTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix=".test-run-codex-", dir=Path(__file__).resolve().parent)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        isolated = TemporaryDirectory(prefix=".test-trials-", dir=self.root.parent)
        self.addCleanup(isolated.cleanup)
        self.trials = Path(isolated.name)
        parent_patch = patch.object(runner, "trial_parent", return_value=self.trials)
        self.real_parent = runner.trial_parent
        parent_patch.start()
        self.addCleanup(parent_patch.stop)
        self.home = self.root / "home"
        models = self.home / ".codex/models_cache.json"
        models.parent.mkdir(parents=True)
        models.write_text(json.dumps({"models": [{"slug": runner.MODEL}], "other": "private"}))
        self.models = models
        materials = self.root / "materials"
        materials.mkdir()
        (materials / "loads.json").write_text(json.dumps({"R02": ["core/engineering.md"]}))
        for side in "AB":
            docs = self.root / side
            (docs / "core").mkdir(parents=True)
            (docs / "core/engineering.md").write_text(f"{side}版说明", encoding="utf-8")
        self.output = self.root / "result"
        self.args = ["--materials", str(materials), "--a", str(self.root / "A"),
                     "--b", str(self.root / "B"), "--case", "R02"]
        self.run_args = ["--run", "--output", str(self.output), "--max-calls", "2",
                         "--max-input-tokens", "100"]
        self.batch = self.args + self.run_args + ["--max-tokens", "2200"]
        self.entry_args = []
        for side in "AB":
            entry = self.root / side / "AGENTS.md"
            entry.write_bytes(f"private {side}\r\n".encode())
            self.entry_args.extend([f"--entry-{side.lower()}", str(entry)])
        home_patch = patch.object(runner.Path, "home", return_value=self.home)
        home_patch.start()
        self.addCleanup(home_patch.stop)

    def invoke(self, args):
        self.stdout = StringIO()
        self.stderr = StringIO()
        with redirect_stdout(self.stdout), redirect_stderr(self.stderr):
            return runner.main(args)

    def test_cache_rejects_inherited_rules_and_tmp(self):
        for name in ("AGENTS.md", "AGENTS.override.md"):
            with self.subTest(name=name):
                marker = self.home / name
                marker.touch()
                with self.assertRaisesRegex(ValueError, "inherits project"):
                    self.real_parent()
                marker.unlink()
        (self.home / ".cache").symlink_to("/tmp", target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "outside /tmp"):
            self.real_parent()

    def test_reject_symlink_parent(self):
        base = self.root / "A"
        (base / "core").rename(self.root / "external")
        (base / "core").symlink_to(self.root / "external", target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "outside its guide snapshot"):
            runner.plan(self.root / "materials", {s: self.root / s for s in "AB"}, ["R02"])

    def test_duplicate_loads_stop_before_launch(self):
        (self.root / "materials/loads.json").write_text(
            '{"R02": [], "R02": ["core/engineering.md"]}', encoding="utf-8")
        with patch.object(runner.subprocess, "run") as launch:
            self.assertEqual(self.invoke(self.batch), 2)
            self.assertIn("duplicate key in loads.json", self.stderr.getvalue())
            launch.assert_not_called()
            self.assertFalse(self.output.exists())

    def test_offline_preview_and_excluded_case(self):
        with patch.object(runner.subprocess, "run") as launch, \
             patch.object(runner, "catalog_snapshot") as snapshot:
            self.assertEqual(self.invoke(self.args), 0)
            report = json.loads(self.stdout.getvalue())
            self.assertTrue({"R08", "R09", "R10", "R11"}.issubset(report["excluded_cases"]))
            self.assertNotIn("R02", report["excluded_cases"])
            self.assertEqual([trial["version"] for trial in report["trials"]], ["B", "A"])
            self.assertTrue(report["trials"][0]["calibration"])
            self.assertEqual(self.invoke(self.args[:-1] + ["R08"]), 2)
            self.assertIn("R08 is excluded", self.stderr.getvalue())
            launch.assert_not_called()
            snapshot.assert_not_called()
            self.assertFalse(self.output.exists())

    def test_success_reuses_private_snapshot_and_writes_score_rows(self):
        catalogs, prompts, working_directories = [], [], []
        original = self.models.read_bytes()

        def fake(command, **kwargs):
            self.assertEqual(command[0], "codex")
            self.assertIn("--json", command)
            self.assertIn("--ephemeral", command)
            raw = next(arg.split("=", 1)[1] for arg in command if arg.startswith("model_catalog_json="))
            catalog = Path(json.loads(raw))
            self.assertEqual(json.loads(catalog.read_text()), {"models": [{"slug": runner.MODEL}]})
            self.assertEqual(catalog.parent.stat().st_mode & 0o777, 0o700)
            catalogs.append(catalog)
            prompts.append(kwargs["input"])
            working_directories.append(kwargs["cwd"])
            self.assertEqual(list(Path(kwargs["cwd"]).iterdir()), [])
            self.assertIsNone(kwargs["env"])
            return subprocess.CompletedProcess(command, 0, events(), "private stderr")

        with patch.object(runner.subprocess, "run", side_effect=fake):
            self.assertEqual(self.invoke(self.args + self.run_args + ["--max-tokens", "2200"]), 0)
        self.assertEqual(len(set(catalogs)), 1)
        self.assertFalse(catalogs[0].exists())
        self.assertEqual(len(set(working_directories)), 2)
        self.assertEqual(self.models.read_bytes(), original)
        with (runner.EVALS / "cases.yaml").open(encoding="utf-8") as source:
            cases = score.load_cases(source)
        for index, side in enumerate("BA"):
            raw = (self.output / f"{side}.jsonl").read_text()
            self.assertIn(f"{side}版说明", prompts[index])
            self.assertNotIn("private", raw)
            row = json.loads(raw)
            self.assertEqual((row["id"], row["status"], row["answer"], row["tags"]),
                             ("R02", "ok", "有效答复", []))
            self.assertEqual(row["calibration"], index == 0)
            self.assertFalse(row["model_reported"])
            self.assertIsNone(row["actual_model"])
            self.assertEqual(row["requested_model"], runner.MODEL)
            self.assertEqual(row["entry_mode"], "inherited")
            self.assertEqual(score.load_responses(StringIO(raw), cases), {"R02": (True, set())})

    def test_strict_model_requires_positive_confirmation(self):
        process = subprocess.CompletedProcess([], 0, events(), "")
        with patch.object(runner.subprocess, "run", return_value=process) as launch:
            self.assertEqual(self.invoke(self.batch + ["--strict-model"]), 1)
        launch.assert_called_once()
        row = json.loads((self.output / "B.jsonl").read_text())
        self.assertEqual(row["errors"], ["missing_model"])
        self.assertEqual(row["answer"], "")
        self.assertIsNone(row["actual_model"])
        stream = events(model=runner.MODEL) + "\n" + events(model="other").splitlines()[0]
        conflict = runner.parse_result(stream, "", 0, 100, strict_model=True)
        self.assertIsNone(conflict["actual_model"])
        self.assertEqual(conflict["errors"], ["unexpected_model"])

    def test_multiple_completions_preserve_counts_but_total_is_unknown(self):
        stream = events(70) + "\n" + events(90)
        process = subprocess.CompletedProcess([], 0, stream, "")
        with patch.object(runner.subprocess, "run", return_value=process) as launch:
            self.assertEqual(self.invoke(self.batch), 1)
        launch.assert_called_once()
        raw = (self.output / "B.jsonl").read_text()
        self.assertNotIn("private", raw)
        row = json.loads(raw)
        self.assertEqual(row["usage"], {})
        self.assertEqual([u["input_tokens"] for u in row["completion_usages"]], [70, 90])
        self.assertIn("invalid_turn_completion", row["errors"])
        summary = json.loads((self.output / "summary.json").read_text())
        self.assertEqual((summary["known_tokens"], summary["unknown_usage"]), (0, 1))

    def test_entry_pair_preview_validation_and_missing_auth(self):
        unrelated_key = "OPENAI_API_KEY"
        with patch.dict(runner.os.environ, {unrelated_key: "private"}, clear=True), \
             patch.object(runner.subprocess, "run") as launch:
            for half in (self.entry_args[:2], self.entry_args[2:]):
                self.assertEqual(self.invoke(self.args + half), 2)
            self.assertEqual(self.invoke(self.args + self.entry_args), 0)
            report = json.loads(self.stdout.getvalue())
            self.assertEqual(report["entry_mode"], "isolated")
            self.assertNotIn("private", self.stdout.getvalue())
            self.assertEqual(self.invoke(self.batch + self.entry_args), 1)
            summary = json.loads((self.output / "summary.json").read_text())
            self.assertEqual(summary["stop_reason"], "missing_env_auth")
            launch.assert_not_called()

    def test_isolated_homes_use_frozen_entry_bytes_and_clean_up(self):
        homes = []
        (self.root / "AGENTS.md").write_text("project")
        (self.home / ".codex/auth.json").write_text("private")

        def fake(command, **kwargs):
            side = "BA"[len(homes)]
            home = Path(kwargs["env"]["CODEX_HOME"])
            homes.append(home)
            self.assertIn(self.trials, home.parents)
            self.assertIn(self.trials, kwargs["cwd"].parents)
            self.assertNotIn(self.root, kwargs["cwd"].parents)
            self.assertEqual(list(kwargs["cwd"].iterdir()), [])
            self.assertEqual(list(home.iterdir()), [home / "AGENTS.md"])
            self.assertEqual((home / "AGENTS.md").read_bytes(), f"private {side}\r\n".encode())
            self.assertNotIn("private", kwargs["input"])
            (self.root / "A/AGENTS.md").write_text("changed")
            return subprocess.CompletedProcess(command, 0, events(model=runner.MODEL), "")

        auth_key = "CODEX_API_KEY"
        with patch.dict(runner.os.environ, {auth_key: "private", "CODEX_HOME": "old"}), \
             patch.object(runner.subprocess, "run", side_effect=fake):
            self.assertEqual(self.invoke(self.batch + self.entry_args + ["--strict-model"]), 0)
            self.assertEqual(runner.os.environ["CODEX_HOME"], "old")
        self.assertEqual(len(set(homes)), 2)
        self.assertFalse(any(home.exists() for home in homes))
        for side in "AB":
            raw = (self.output / f"{side}.jsonl").read_text()
            self.assertNotIn("private", raw + self.stdout.getvalue())
            row = json.loads(raw)
            self.assertEqual(row["actual_model"], runner.MODEL)
            self.assertEqual(row["entry_sha256"], hashlib.sha256(f"private {side}\r\n".encode()).hexdigest())

    def test_zero_exit_answer_with_metadata_error_stops_batch(self):
        warning = "Model metadata for `gpt-6.3-astra` not found. Defaulting to fallback metadata."
        failure = {"type": "item.completed", "item": {"type": "error", "message": warning}}
        stream = json.dumps(failure) + "\n" + events(80)
        process = subprocess.CompletedProcess([], 0, stream, "")
        with patch.object(runner.subprocess, "run", return_value=process) as launch:
            self.assertEqual(self.invoke(self.args + self.run_args + ["--max-tokens", "2200"]), 1)
        launch.assert_called_once()
        row = json.loads((self.output / "B.jsonl").read_text())
        self.assertIn("model_metadata_fallback", row["errors"])
        self.assertEqual(row["status"], "error")
        self.assertEqual(json.loads((self.output / "summary.json").read_text())["known_tokens"], 90)

    def test_failed_calibration_is_counted_and_never_retried(self):
        warning = "Model metadata for `gpt-6.3-astra` not found. Defaulting to fallback metadata. private"
        process = subprocess.CompletedProcess([], 1, events(101), warning)
        with patch.object(runner.subprocess, "run", return_value=process) as launch:
            self.assertEqual(self.invoke(self.args + self.run_args + ["--max-tokens", "2200"]), 1)
        launch.assert_called_once()
        raw = (self.output / "B.jsonl").read_text()
        row = json.loads(raw)
        self.assertEqual(row["status"], "error")
        self.assertEqual(row["answer"], "")
        self.assertNotIn("private", raw + self.stdout.getvalue())
        self.assertEqual(set(row["errors"]), {"model_metadata_fallback", "nonzero_exit", "high_input"})
        self.assertEqual((self.output / "A.jsonl").read_text(), "")
        summary = json.loads((self.output / "summary.json").read_text())
        self.assertEqual((summary["attempted"], summary["known_tokens"], summary["stop_reason"]),
                         (1, 111, "invalid_trial"))

    def test_reserve_stops_before_second_call(self):
        process = subprocess.CompletedProcess([], 0, events(), "")
        with patch.object(runner.subprocess, "run", return_value=process) as launch:
            self.assertEqual(self.invoke(self.args + self.run_args + ["--max-tokens", "1150"]), 1)
        launch.assert_called_once()
        summary = json.loads((self.output / "summary.json").read_text())
        self.assertEqual((summary["attempted"], summary["known_tokens"], summary["stop_reason"]),
                         (1, 90, "insufficient_remaining_tokens"))

    def test_missing_catalog_stops_before_call(self):
        self.models.write_text('{"models": []}')
        with patch.object(runner.subprocess, "run") as launch:
            self.assertEqual(self.invoke(self.args + self.run_args + ["--max-tokens", "2200"]), 1)
        launch.assert_not_called()
        summary = json.loads((self.output / "summary.json").read_text())
        self.assertEqual((summary["attempted"], summary["stop_reason"]), (0, "model_catalog_unavailable"))

    def test_missing_answer_usage_and_reported_model_mismatch(self):
        stdout = events(model="other", usage=False, answer=None) + "\n" + json.dumps({
            "type": "item.completed",
            "item": {"type": "error", "message": "Defaulting to fallback metadata"},
        })
        result = runner.parse_result(stdout, "", 0, 100)
        self.assertEqual(set(result["errors"]), {"unexpected_model", "missing_usage", "missing_answer",
                                                 "model_metadata_fallback", "cli_error_event"})
        self.assertTrue(result["model_reported"])


if __name__ == "__main__":
    unittest.main()
