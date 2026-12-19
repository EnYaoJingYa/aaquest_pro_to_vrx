"""Synthetic-only source provenance fixture for the two unresolved ODM XR targets.

This checks consistency of independently pinned JSON witnesses. It does not
authenticate real issuers, inspect any library/image, or authorize a writer.
"""

from __future__ import annotations

import hashlib
import json
import re
import unittest
from dataclasses import dataclass
from typing import Any

SHA256 = re.compile(r"[a-f0-9]{64}")
RUN_ID = re.compile(r"synthetic-[a-z0-9-]{2,60}")
LIBRARIES = ("libvrapiimpl.so", "libvrruntimeservice.so")
BASELINE_ID = "synthetic-odm-b-reference"
BUILD_ISSUER = "synthetic-native-builder"
WITNESS_ISSUER = "synthetic-independent-witness"


@dataclass(frozen=True)
class Pins:
    """Independent synthetic pins; the builder receipts cannot supply them."""

    source_id: str
    source_sha256: str
    toolchain_id: str
    toolchain_sha256: str
    output_sha256: str
    output_bytes: int


def _synthetic_hash(label: str) -> str:
    return hashlib.sha256(f"synthetic-test-only:{label}".encode("ascii")).hexdigest()


PINS = {
    target: Pins(
        source_id=f"synthetic-xr-source-{index}",
        source_sha256=_synthetic_hash(f"source-{index}"),
        toolchain_id="synthetic-ndk-lock",
        toolchain_sha256=_synthetic_hash("toolchain"),
        output_sha256=_synthetic_hash(f"output-{index}"),
        output_bytes=100 + index,
    )
    for index, target in enumerate(LIBRARIES)
}


def _keys(record: Any, required: set[str]) -> bool:
    return isinstance(record, dict) and set(record) == required


def _digest(value: Any, pin: str) -> bool:
    return isinstance(value, str) and bool(SHA256.fullmatch(value)) and value == pin


def _identity(record: Any, target: str, pins: Pins) -> bool:
    return (
        _keys(record, {"name", "sha256", "bytes"})
        and record["name"] == target
        and _digest(record["sha256"], pins.output_sha256)
        and type(record["bytes"]) is int
        and record["bytes"] == pins.output_bytes
    )


def _input(record: Any, kind: str, identity: str, digest: str) -> bool:
    return (
        _keys(record, {"kind", "identity", "sha256"})
        and record["kind"] == kind
        and record["identity"] == identity
        and _digest(record["sha256"], digest)
    )


def validate_synthetic_proofs(builds: Any, witnesses: Any) -> tuple[str, ...]:
    """Return stable blockers for fake builder and independent target records.

    Real evidence, omitted libraries, prior outputs, and inputs beyond the
    explicitly pinned synthetic source and toolchain fail closed.
    """
    if not _keys(builds, set(LIBRARIES)) or not _keys(witnesses, set(LIBRARIES)):
        return ("incomplete_library_coverage",)
    errors = []
    for target, pins in PINS.items():
        build, witness = builds[target], witnesses[target]
        if not _keys(
            build,
            {"mode", "issuer", "run_id", "build_kind", "exit_code", "inputs", "output"},
        ):
            errors.append(f"{target}:invalid_source_record")
            continue
        if not _keys(
            witness,
            {"mode", "issuer", "run_id", "origin", "baseline_id", "used_as_build_input", "member"},
        ):
            errors.append(f"{target}:invalid_target_witness")
            continue
        expected_build = (
            build["mode"] == "synthetic_only"
            and build["issuer"] == BUILD_ISSUER
            and isinstance(build["run_id"], str)
            and RUN_ID.fullmatch(build["run_id"])
            and build["build_kind"] == "source_compile"
            and type(build["exit_code"]) is int
            and build["exit_code"] == 0
        )
        if not expected_build:
            errors.append(f"{target}:not_a_successful_source_build")
            continue
        if (
            not _keys(build["inputs"], {"source", "toolchain"})
            or not _input(build["inputs"]["source"], "source_snapshot", pins.source_id, pins.source_sha256)
            or not _input(
                build["inputs"]["toolchain"], "toolchain_lock", pins.toolchain_id, pins.toolchain_sha256
            )
        ):
            errors.append(f"{target}:source_or_toolchain_pin_mismatch")
            continue
        if not _identity(build["output"], target, pins):
            errors.append(f"{target}:source_output_pin_mismatch")
            continue
        independent = (
            witness["mode"] == "synthetic_only"
            and witness["issuer"] == WITNESS_ISSUER
            and isinstance(witness["run_id"], str)
            and RUN_ID.fullmatch(witness["run_id"])
            and witness["run_id"] != build["run_id"]
            and witness["origin"] == "independent_target_witness"
            and witness["baseline_id"] == BASELINE_ID
            and witness["used_as_build_input"] is False
            and _identity(witness["member"], target, pins)
        )
        if not independent:
            errors.append(f"{target}:independent_target_mismatch")
    return tuple(errors)


def _fresh_json_fixture() -> tuple[dict[str, Any], dict[str, Any]]:
    builds: dict[str, Any] = {}
    witnesses: dict[str, Any] = {}
    for index, (target, pins) in enumerate(PINS.items()):
        member = {"name": target, "sha256": pins.output_sha256, "bytes": pins.output_bytes}
        builds[target] = {
            "mode": "synthetic_only",
            "issuer": BUILD_ISSUER,
            "run_id": f"synthetic-build-{index}",
            "build_kind": "source_compile",
            "exit_code": 0,
            "inputs": {
                "source": {"kind": "source_snapshot", "identity": pins.source_id, "sha256": pins.source_sha256},
                "toolchain": {
                    "kind": "toolchain_lock",
                    "identity": pins.toolchain_id,
                    "sha256": pins.toolchain_sha256,
                },
            },
            "output": dict(member),
        }
        witnesses[target] = {
            "mode": "synthetic_only",
            "issuer": WITNESS_ISSUER,
            "run_id": f"synthetic-witness-{index}",
            "origin": "independent_target_witness",
            "baseline_id": BASELINE_ID,
            "used_as_build_input": False,
            "member": dict(member),
        }
    decoded_builds, decoded_witnesses = json.loads(json.dumps([builds, witnesses]))
    return decoded_builds, decoded_witnesses


class TestOdmXrSourceProvenance(unittest.TestCase):
    """Exercise both exact targets and fail-closed synthetic anti-reuse cases."""

    def test_both_proofs_are_independently_bound(self) -> None:
        """Require both source builds and separately pinned target witnesses."""
        self.assertEqual(validate_synthetic_proofs(*_fresh_json_fixture()), ())

    def test_missing_or_extra_target_does_not_pass(self) -> None:
        """Do not count partial or extraneous library evidence as complete."""
        builds, witnesses = _fresh_json_fixture()
        builds.pop(LIBRARIES[0])
        self.assertEqual(validate_synthetic_proofs(builds, witnesses), ("incomplete_library_coverage",))
        builds, witnesses = _fresh_json_fixture()
        witnesses["synthetic_extra_target"] = {}
        self.assertEqual(validate_synthetic_proofs(builds, witnesses), ("incomplete_library_coverage",))

    def test_old_or_prebuilt_artifact_cannot_masquerade(self) -> None:
        """Reject reuse declared as the build kind or hidden in extra inputs."""
        target = LIBRARIES[0]
        for kind in ("prebuilt", "copy_old_output", "extract_whole_archive"):
            with self.subTest(kind=kind):
                builds, witnesses = _fresh_json_fixture()
                builds[target]["build_kind"] = kind
                self.assertEqual(
                    validate_synthetic_proofs(builds, witnesses),
                    (f"{target}:not_a_successful_source_build",),
                )
        builds, witnesses = _fresh_json_fixture()
        builds[target]["inputs"]["archive"] = {"kind": "old_whole_archive"}
        self.assertEqual(validate_synthetic_proofs(builds, witnesses), (f"{target}:source_or_toolchain_pin_mismatch",))
        builds, witnesses = _fresh_json_fixture()
        builds[target]["inputs"]["source"]["kind"] = "prebuilt"
        self.assertEqual(validate_synthetic_proofs(builds, witnesses), (f"{target}:source_or_toolchain_pin_mismatch",))

    def test_source_and_toolchain_are_separately_pinned(self) -> None:
        """Mutating either input, even with a matching output, fails."""
        target = LIBRARIES[1]
        for name in ("source", "toolchain"):
            with self.subTest(name=name):
                builds, witnesses = _fresh_json_fixture()
                builds[target]["inputs"][name]["sha256"] = _synthetic_hash("wrong")
                self.assertEqual(
                    validate_synthetic_proofs(builds, witnesses),
                    (f"{target}:source_or_toolchain_pin_mismatch",),
                )

    def test_self_consistent_digest_replacement_is_not_a_pin(self) -> None:
        """A forged output/witness pair cannot change the independent output pin."""
        target = LIBRARIES[0]
        builds, witnesses = _fresh_json_fixture()
        changed = _synthetic_hash("fake-output")
        builds[target]["output"]["sha256"] = changed
        witnesses[target]["member"]["sha256"] = changed
        self.assertEqual(validate_synthetic_proofs(builds, witnesses), (f"{target}:source_output_pin_mismatch",))

    def test_witness_must_be_separate_and_match_target(self) -> None:
        """Reject wrong baseline, same builder/run, used input, and member changes."""
        target = LIBRARIES[1]
        for field, value in (
            ("issuer", BUILD_ISSUER),
            ("run_id", "synthetic-build-1"),
            ("baseline_id", "synthetic-other-target"),
            ("used_as_build_input", True),
        ):
            with self.subTest(field=field):
                builds, witnesses = _fresh_json_fixture()
                witnesses[target][field] = value
                self.assertEqual(validate_synthetic_proofs(builds, witnesses), (f"{target}:independent_target_mismatch",))
        builds, witnesses = _fresh_json_fixture()
        witnesses[target]["member"]["bytes"] += 1
        self.assertEqual(validate_synthetic_proofs(builds, witnesses), (f"{target}:independent_target_mismatch",))

    def test_real_claims_and_ambiguous_exit_values_fail(self) -> None:
        """Never interpret fixture success as production, or False as integer zero."""
        target = LIBRARIES[0]
        for field, value in (("mode", "production"), ("exit_code", False), ("exit_code", 1)):
            with self.subTest(field=field):
                builds, witnesses = _fresh_json_fixture()
                builds[target][field] = value
                self.assertEqual(
                    validate_synthetic_proofs(builds, witnesses),
                    (f"{target}:not_a_successful_source_build",),
                )


if __name__ == "__main__":
    unittest.main(verbosity=2)
