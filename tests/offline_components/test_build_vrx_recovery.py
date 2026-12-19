"""Check that the recovery runner never equates components with a release."""
from __future__ import annotations

from hashlib import sha256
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
    @staticmethod
    def hold_receipt():
        return {
            "schema": 1, "status": runner.PREFLIGHT_BLOCK, "metadata_preservation": runner.PREFLIGHT_BLOCK,
            "assembly_allowed": False, "deployable": False, "image_written": False,
            "tool_executed": False, "target_or_xattr_payloads_read": False,
            "donor": {
                "status": "pinned_original_verified", "source_layout_status": "shared_blocks_present_read_only_source",
                "shared_blocks": True, "ro_compat": "0x0000407b", "direct_mutation_approved": False,
            },
            "potential_tools": {"android_builder_identity": "not_installed"},
        }

    @staticmethod
    def make_preflight_stub(root):
        path = root / runner.SYSTEM_EXT4_PREFLIGHT
        path.parent.mkdir(parents=True)
        path.write_text("# mock placeholder, never executed\n")

    @staticmethod
    def respond_preflight(contents, exit_code):
        def respond(*args, **kwargs):
            kwargs["stdout"].write(contents)
            return runner.subprocess.CompletedProcess([], exit_code)
        return respond

    def test_full_mode_stays_incomplete_when_all_components_pass(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            self.make_preflight_stub(root)
            with (
                patch.object(runner, "ROOT", root),
                patch.object(runner.subprocess, "run", side_effect=self.respond_preflight(
                    json.dumps(self.hold_receipt()).encode(), 1,
                )) as preflight,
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
            preflight.assert_called_once()
            report = receipt["system_ext4_preflight"]
            self.assertEqual(report["exit_code"], 1)
            self.assertEqual(report["status"], "capability_verification_required")
            self.assertEqual(report["blockers"], ["capability_verification_required",
                                                   "shared_blocks_present_read_only_source",
                                                   "e2fsdroid_not_installed"])
            self.assertFalse(report["assembly_allowed"])
            self.assertFalse(report["deployable"])
            self.assertNotIn("system-ext4", [lane["lane"] for lane in receipt["lanes"]])

    def test_vendor_volume_is_explicit_component_and_only_runs_build(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with (
                patch.object(runner, "ROOT", root),
                patch.object(runner, "run_lane", return_value={"status": "tested"}) as call,
            ):
                self.assertNotIn(runner.VENDOR_VOLUME_LANE, runner.recipes("test-volume"))
                result = runner.main(["--mode", "components", "--lanes", runner.VENDOR_VOLUME_LANE,
                                      "--run-name", "test-volume"])
            self.assertEqual(result, 0)
            call.assert_called_once()
            _output, lane, (script, args, receipt, expected) = call.call_args.args
            self.assertEqual(lane, runner.VENDOR_VOLUME_LANE)
            self.assertEqual(script, "recipes/images/vendor_volume_tables/extract_vendor_volume_tables.py")
            self.assertEqual(args, ["build", "--run-dir", str(root / "out/vendor-volume-tables-test-volume")])
            self.assertIsNone(receipt)
            self.assertEqual(expected, runner.VENDOR_VOLUME_STATUS)
            result_path = root / "out/recovery_runs/test-volume/result.json"
            record = json.loads(result_path.read_text(encoding="utf-8"))
            self.assertFalse(record["package_created"])
            self.assertFalse(record["readback_as_build_input"])

    def test_vendor_volume_receipt_requires_reviewed_fresh_xml_and_all_safety_flags(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            artifact = root / "out/vendor-volume-tables-mock/default_volume_tables.xml"
            artifact.parent.mkdir(parents=True)
            fixture = b"<volumes/>"
            artifact.write_bytes(fixture)
            digest = sha256(fixture).hexdigest()
            receipt = {
                "status": runner.VENDOR_VOLUME_STATUS, "artifact": str(artifact),
                "bytes": len(fixture), "sha256": digest, "flashable": False,
                "full_vendor_matches": False, "manual_readback_used": False, "device_touched": False,
            }
            with (
                patch.object(runner, "ROOT", root),
                patch.object(runner, "VENDOR_VOLUME_BYTES", len(fixture)),
                patch.object(runner, "VENDOR_VOLUME_SHA", digest),
            ):
                output = root / "out/recovery_runs/mock"
                self.assertEqual(runner.vendor_volume_receipt(output, receipt)["artifact_sha256"], digest)
                for changed in ({"manual_readback_used": True}, {"flashable": None},
                                {"artifact": str(root / "out/wrong.xml")}, {"sha256": "0" * 64}):
                    with self.subTest(changed=changed), self.assertRaises(ValueError):
                        runner.vendor_volume_receipt(output, {**receipt, **changed})
                artifact.write_bytes(b"<invalid/>")
                with self.assertRaises(ValueError):
                    runner.vendor_volume_receipt(output, receipt)

    def test_partial_component_failure_is_distinct(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with (
                patch.object(runner, "ROOT", root),
                patch.object(runner, "run_lane", return_value={"status": "failed"}),
                patch.object(runner.subprocess, "run") as process,
            ):
                result = runner.main(["--mode", "components", "--lanes", "stock", "--run-name", "bad"])
            self.assertEqual(result, 1)
            process.assert_not_called()
            receipt = json.loads((root / "out/recovery_runs/bad/result.json").read_text())
            self.assertNotIn("system_ext4_preflight", receipt)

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

    def test_system_ext4_only_accepts_intentional_non_deployable_hold(self):
        base = self.hold_receipt()
        examples = (
            (1, b"{not-json}"),
            (1, json.dumps({**base, "deployable": True}).encode()),
            (1, json.dumps({**base, "assembly_allowed": True}).encode()),
            (1, json.dumps({**base, "tool_executed": True}).encode()),
            (1, json.dumps({**base, "donor": {
                **base["donor"], "ro_compat": "0x0000007b",
            }}).encode()),
            (0, json.dumps(base).encode()),
            (2, json.dumps(base).encode()),
            (1, b"x" * (runner.MAX_PREFLIGHT_RECEIPT + 1)),
        )
        for code, output in examples:
            with self.subTest(exit_code=code, length=len(output)), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                self.make_preflight_stub(root)
                with patch.object(runner, "ROOT", root), patch.object(
                    runner.subprocess, "run", side_effect=self.respond_preflight(output, code),
                ):
                    outcome = runner.system_ext4_preflight(root)
                self.assertEqual(outcome["status"], "system_ext4_preflight_failed")
                self.assertFalse(outcome["assembly_allowed"])
                self.assertFalse(outcome["deployable"])

    def test_full_mode_failed_preflight_is_separate_from_completed_components(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            self.make_preflight_stub(root)
            with (
                patch.object(runner, "ROOT", root),
                patch.object(runner, "run_lane", side_effect=lambda _out, lane, _step: {
                    "lane": lane,
                    "status": "leaf_strict_link_passed_full_core_blocked"
                    if lane == "camera-link" else "tested_component",
                }),
                patch.object(runner.subprocess, "run", side_effect=self.respond_preflight(b"{invalid}", 1)),
            ):
                code = runner.main(["--mode", "full", "--run-name", "invalid-preflight"])
            result = json.loads((root / "out/recovery_runs/invalid-preflight/result.json").read_text())
            self.assertEqual(code, 1)
            self.assertEqual(result["status"], "system_ext4_preflight_failed")
            self.assertTrue(all(lane["status"] != "failed" for lane in result["lanes"]))
            self.assertFalse(result["complete_rom"])
            self.assertFalse(result["package_created"])


if __name__ == "__main__":
    unittest.main()
