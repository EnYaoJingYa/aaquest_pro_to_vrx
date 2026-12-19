"""Synthetic tests for the decision rules; no headset or raw evidence."""
import copy
import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).parents[2]
SPEC = importlib.util.spec_from_file_location(
    "check_functional_status", ROOT / "tools/check_functional_status.py"
)
gate = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gate)
CANDIDATE = "a" * 64
REFERENCE = "b" * 64
CASES = [case for values in gate.GROUPS.values() for case in values]


def batch():
    versions = {
        "candidate_build_sha256": CANDIDATE,
        "reference_build_sha256": REFERENCE,
        "candidate_session_id": "new-run",
        "reference_session_id": "prior-run",
    }
    rows = []
    for case in CASES:
        rows.append({
            "case": case, "source": "reference_headset", "status": "unused",
            "evidence_id": "ref-" + case, "result": "pass", "session_id": "prior-run",
            "build_sha256": REFERENCE,
        })
        rows.append({
            "case": case, "source": "headset_observation",
            "evidence_id": "candidate-" + case, "result": "pass", "session_id": "new-run",
            "build_sha256": CANDIDATE, "compared_with_reference_sha256": REFERENCE,
            "synthetic": False, "human_reviewed": True,
        })
    return {**versions, "observations": rows}


class FunctionalStatusTests(unittest.TestCase):
    def test_no_package_never_passes(self):
        data = {"observations": [{
            "case": "stereo_optics", "source": "offline_component",
            "result": "pass", "evidence_id": "fixture",
        }]}
        result = gate.assess(data)
        self.assertEqual(result["status"], "candidate_package_missing")
        self.assertEqual(result["functional_cases"]["display"]["stereo_optics"]["status"], "not_verified")

    def test_reference_observations_never_pass_candidate(self):
        data = batch()
        data["observations"] = data["observations"][::2]
        self.assertEqual(gate.assess(data)["exit_code"], 2)

    def test_missing_baseline_case_blocks_claim(self):
        data = batch()
        del data["observations"][0]
        self.assertEqual(gate.assess(data)["exit_code"], 2)

    def test_regression_beats_another_pass(self):
        data = batch()
        failure = dict(data["observations"][1], evidence_id="retest", result="fail")
        data["observations"].append(failure)
        self.assertEqual(gate.assess(data)["status"], "function_regressions_reported")

    def test_synthetic_and_wrong_build_or_session_rejected(self):
        for field, value in {
            "synthetic": True, "human_reviewed": False, "build_sha256": REFERENCE,
            "session_id": "prior-run", "compared_with_reference_sha256": CANDIDATE,
        }.items():
            with self.subTest(field=field), self.assertRaises(ValueError):
                data = batch()
                data["observations"][1][field] = value
                gate.assess(data)

    def test_two_observations_can_compare_identical_build_bytes(self):
        data = batch()
        data["candidate_build_sha256"] = REFERENCE
        for row in data["observations"]:
            row["build_sha256"] = REFERENCE
        result = gate.assess(data)
        self.assertEqual(result["exit_code"], 0)
        self.assertFalse(result["deployment_authorized"])
        self.assertFalse(result["evidence_content_authenticated_by_tool"])

    def test_inconclusive_is_not_erased_by_pass(self):
        data = batch()
        data["observations"].append(dict(data["observations"][1], evidence_id="again", result="inconclusive"))
        self.assertEqual(gate.assess(data)["exit_code"], 2)

    def test_duplicate_record_is_rejected(self):
        data = batch()
        data["observations"].append(copy.deepcopy(data["observations"][1]))
        with self.assertRaises(ValueError):
            gate.assess(data)


if __name__ == "__main__":
    unittest.main()
