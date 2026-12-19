"""Separate candidate functional evidence from offline and reference observations."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re


GROUPS = {
    "display": ("stereo_optics", "motion_to_display"),
    "tracking": ("head_rotation_translation", "recenter_floor_recovery"),
    "controllers": ("both_hands_pose_and_input", "haptic_reconnect"),
    "passthrough": ("binocular_color_and_depth", "toggle_preserves_tracking"),
    "quest_shell": ("home_panels_and_input", "app_launch_resume_exit"),
    "stability": ("sleep_wake", "sustained_performance_and_thermal"),
}
PHYSICAL_SOURCES = {"headset_observation", "instrumented_headset_run"}
NONCANDIDATE_SOURCES = {"offline_component", "reference_headset"}


def sha256_id(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def assess(data: dict) -> dict:
    """Do not infer behavior from hashes, mocks, registration, or another firmware."""
    expected = {case for group in GROUPS.values() for case in group}
    manifest = data.get("candidate_build_sha256")
    baseline = data.get("reference_build_sha256")
    if manifest is not None and not sha256_id(manifest):
        raise ValueError("Invalid candidate build identity")
    if baseline is not None and not sha256_id(baseline):
        raise ValueError("Invalid reference build identity")
    candidate_session = data.get("candidate_session_id")
    reference_session = data.get("reference_session_id")
    for session in (candidate_session, reference_session):
        if session is not None and (
            not isinstance(session, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", session)
        ):
            raise ValueError("Invalid test session identifier")
    if candidate_session is not None and candidate_session == reference_session:
        raise ValueError("Reference and candidate require independent test sessions")
    offline = {case: 0 for case in expected}
    reference = {case: [] for case in expected}
    candidate = {case: [] for case in expected}
    seen_evidence = set()
    for row in data.get("observations", []):
        if not isinstance(row, dict):
            raise ValueError("Observation is not an object")
        case = row.get("case")
        if case not in expected:
            raise ValueError("Unknown functional case")
        source = row.get("source")
        if source not in PHYSICAL_SOURCES | NONCANDIDATE_SOURCES:
            raise ValueError("Unknown observation source")
        value = row.get("result")
        if value not in {"pass", "fail", "inconclusive"}:
            raise ValueError("Unknown observation decision")
        receipt = row.get("evidence_id")
        if not isinstance(receipt, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,119}", receipt):
            raise ValueError("Missing or invalid evidence identifier")
        dedupe = (case, source, receipt)
        if dedupe in seen_evidence:
            raise ValueError("Duplicate evidence")
        seen_evidence.add(dedupe)
        if source == "offline_component":
            offline[case] += 1
            continue
        if source == "reference_headset":
            if baseline is None or row.get("build_sha256") != baseline:
                raise ValueError("Reference observation is not bound to the reference build")
            if reference_session is None or row.get("session_id") != reference_session:
                raise ValueError("Reference observation lacks its independent session")
            reference[case].append({"result": value, "evidence_id": receipt})
            continue
        if manifest is None or row.get("build_sha256") != manifest:
            raise ValueError("Physical observation is not bound to this candidate build")
        if candidate_session is None or row.get("session_id") != candidate_session:
            raise ValueError("Physical observation lacks its independent candidate session")
        if baseline is None or row.get("compared_with_reference_sha256") != baseline:
            raise ValueError("Physical observation lacks the pinned reference build comparison")
        if row.get("synthetic") is not False or row.get("human_reviewed") is not True:
            raise ValueError("Physical observation lacks nonsynthetic human review")
        candidate[case].append({"result": value, "evidence_id": receipt})

    report = {}
    for group, cases in GROUPS.items():
        block = {}
        for case in cases:
            values = {row["result"] for row in candidate[case]}
            if "fail" in values:
                decision = "regression_reported"
            elif not values or "inconclusive" in values or {
                row["result"] for row in reference[case]
            } != {"pass"}:
                decision = "not_verified"
            else:
                decision = "physical_pass_reported"
            block[case] = {
                "status": decision,
                "offline_observations": offline[case],
                "reference_observations_only": reference[case],
                "candidate_observations": candidate[case],
            }
        report[group] = block

    decisions = [entry["status"] for group in report.values() for entry in group.values()]
    if "regression_reported" in decisions:
        status, code = "function_regressions_reported", 1
    elif manifest is None:
        status, code = "candidate_package_missing", 2
    elif any(item != "physical_pass_reported" for item in decisions):
        status, code = "candidate_function_not_fully_evidenced", 2
    else:
        status, code = "physical_evidence_complete_manual_acceptance_required", 0
    return {
        "status": status,
        "exit_code": code,
        "candidate_build_sha256": manifest,
        "reference_build_sha256": baseline,
        "functional_cases": report,
        "evidence_content_authenticated_by_tool": False,
        "image_equivalence_evaluated": False,
        "deployment_authorized": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.evidence.stat().st_size > 1024 * 1024:
            raise ValueError("Evidence manifest exceeds the allowed size")
        with args.evidence.open("r", encoding="utf-8-sig") as stream:
            report = assess(json.load(stream))
    except (OSError, ValueError, TypeError, AttributeError) as error:
        print(json.dumps({"status": "malformed_evidence", "error": str(error)}))
        return 3
    print(json.dumps(report, indent=2))
    return report["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
