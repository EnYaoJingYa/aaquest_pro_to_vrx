"""Check that the recovery runner never equates components with a release."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).absolute().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
spec = importlib.util.spec_from_file_location(
    "recovery_runner_under_test", ROOT / "tools/build_vrx_recovery.py"
)
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


class RecoveryRunnerTests(unittest.TestCase):
    def test_full_mode_stays_incomplete_when_all_components_pass(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with (
                patch.object(runner, "ROOT", root),
                patch.object(
                    runner, "run_lane", side_effect=lambda _out, lane, _step: {
                        "lane": lane,
                        "status": "leaf_strict_link_passed_full_core_blocked"
                        if lane == "camera-link" else "tested_component",
                    },
                ),
            ):
                result = runner.main(["--run-name", "complete-components"])
            receipt = json.loads((root / "out/recovery_runs/complete-components/result.json").read_text())
            self.assertEqual(result, 2)
            self.assertFalse(receipt["complete_rom"])
            self.assertFalse(receipt["package_created"])

    def test_partial_component_failure_is_distinct(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with (
                patch.object(runner, "ROOT", root),
                patch.object(runner, "run_lane", return_value={"status": "failed"}),
            ):
                result = runner.main(["--mode", "components", "--lanes", "stock", "--run-name", "bad"])
            self.assertEqual(result, 1)

    def test_previous_receipt_is_rejected_without_running_a_command(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "result.json").write_text("{}")
            with (
                patch.object(runner, "ROOT", root),
                patch.object(runner.subprocess, "run") as process,
            ):
                result = runner.run_lane(root, "fake", ("script", [], "result.json", "status"))
            self.assertEqual(result["status"], "failed")
            process.assert_not_called()

    def test_link_lane_status_is_bound_to_its_exact_exit(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "fake.py").write_text("")
            receipt = root / "result.json"
            step = ("fake.py", [], "result.json", {0: "full_core", 2: "bounded"})
            output = root / "logs"
            output.mkdir()

            def respond(*args, **kwargs):
                receipt.write_text(json.dumps({"status": "bounded"}))
                return runner.subprocess.CompletedProcess([], 2)

            with patch.object(runner, "ROOT", root), patch.object(runner.subprocess, "run", side_effect=respond):
                result = runner.run_lane(output, "camera", step)
            self.assertEqual(result["status"], "bounded")
            self.assertEqual(result["exit_code"], 2)

    def test_unsuccessful_nonzero_exit_is_not_accepted_by_link_receipt(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "fake.py").write_text("")
            receipt = root / "result.json"
            output = root / "logs"
            output.mkdir()

            def respond(*args, **kwargs):
                receipt.write_text(json.dumps({"status": "bounded"}))
                return runner.subprocess.CompletedProcess([], 1)

            with patch.object(runner, "ROOT", root), patch.object(runner.subprocess, "run", side_effect=respond):
                result = runner.run_lane(output, "camera", ("fake.py", [], "result.json", {2: "bounded"}))
            self.assertEqual(result["status"], "failed")

    def test_qvr_followup_builds_fresh_prerequisite_first(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            calls = []

            def run_step(_output, lane, _step):
                calls.append(lane)
                state = "leaf_strict_link_passed_full_core_blocked" if lane == "camera-link" else "tested"
                return {"lane": lane, "status": state}

            with (
                patch.object(runner, "ROOT", root),
                patch.object(runner, "run_lane", side_effect=run_step),
            ):
                result = runner.main(["--mode", "components", "--lanes", "camera-qvr-pure", "--run-name", "followup"])
            self.assertEqual(result, 0)
            self.assertEqual(calls, ["camera-link", "camera-qvr-pure"])

if __name__ == "__main__":
    unittest.main()
