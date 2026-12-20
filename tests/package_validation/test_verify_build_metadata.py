"""Only synthetic files under tests/package_validation are read or written by this suite."""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

from verify_build_metadata import verify_build_metadata
from verify_package_images import PARTITIONS

HERE = Path(__file__).resolve().parent
SOURCE = "recipes/images/build.py"
TOOL = "toolchain/local/synthetic-tool"
SCHEMA = {"schema": 1, "target": "V365"}


def _identity(data: bytes) -> dict[str, Any]:
    return {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}


class BuildMetadataTests(unittest.TestCase):
    """Test the independent policy, declared pins, and real artifact gate."""

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="synthetic_metadata_", dir=HERE)
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.output = self.root / "out" / "images"
        self.receipt = self.root / "out" / "receipt.json"
        self.ref: dict[str, Any] = {"version": "V365", "images": {}}
        self.lock: dict[str, Any] = {**SCHEMA, "items": []}
        self.policy: dict[str, Any] = {**SCHEMA, "images": {}, "source_files": []}
        self.build: dict[str, Any] = {**SCHEMA, "images": {}}
        self.originals = {name: f"inputs/vrx_1154/partitions/vrx_{name}_b.img" for name in PARTITIONS}
        source = self.write_bytes(SOURCE, b"# synthetic source only\n")
        tool = self.write_bytes(TOOL, b"synthetic tool; do not execute")
        self.policy["source_files"].append(source)
        self.lock["items"].append({**tool, "kind": "offline_tool"})
        for name in PARTITIONS:
            original = self.write_bytes(self.originals[name], f"synthetic original {name}".encode())
            self.lock["items"].append({**original, "kind": "vrx_1154_extracted"})
            out = self.write_bytes(f"out/images/{name}.img", f"synthetic output {name}".encode())
            self.ref["images"][name] = {"sha256": out["sha256"], "size_bytes": out["bytes"]}
            self.policy["images"][name] = {"originals": [original["path"]], "sources": [SOURCE], "tools": [TOOL]}
            self.build["images"][name] = {
                "inputs": [dict(original), dict(source), dict(tool)],
                "output": {"sha256": out["sha256"], "bytes": out["bytes"]},
            }

    def write_bytes(self, path: str, data: bytes) -> dict[str, Any]:
        absolute = self.root / path
        absolute.parent.mkdir(exist_ok=True, parents=True)
        absolute.write_bytes(data)
        return {"path": path, **_identity(data)}

    def write_documents(self) -> None:
        documents = (
            ("manifests/images-v365.json", self.ref),
            ("manifests/local-inputs.lock.json", self.lock),
            ("manifests/dependencies-v365.json", self.policy),
            ("out/receipt.json", self.build),
        )
        for path, value in documents:
            self.write_bytes(path, json.dumps(value).encode())

    def verify(self) -> dict[str, Any]:
        self.write_documents()
        return verify_build_metadata(self.root, self.receipt, self.output)

    def assert_rejected(self, report: dict[str, Any], reason: str) -> None:
        self.assertEqual(report["status"], "rejected")
        self.assertIn(reason, json.dumps(report))
        self.assertFalse(report["fresh_source_build_verified"])

    def test_policy_and_bytes_match_without_source_build_claim(self) -> None:
        result = self.verify()
        self.assertEqual(result["status"], "metadata_and_bytes_match_only")
        self.assertTrue(result["declared_dependency_metadata_verified"])
        self.assertTrue(result["historical_byte_match"])
        self.assertFalse(result["fresh_source_build_verified"])
        self.assertFalse(result["complete_delivery_verified"])

    def test_cli_strict_release_rejects_matching_bytes_without_build_proof(self) -> None:
        self.write_documents()
        script_dir = self.root / "tests" / "package_validation"
        script_dir.mkdir(parents=True)
        for name in ("verify_build_metadata.py", "verify_package_images.py"):
            shutil.copyfile(HERE / name, script_dir / name)
        base_command = [
            sys.executable, "-E", "-B", "-s", str(script_dir / "verify_build_metadata.py"),
            "--metadata", str(self.receipt), "--images-dir", str(self.output),
        ]
        for strict in (False, True):
            with self.subTest(strict=strict):
                command = [*base_command, "--require-release-verified"] if strict else base_command
                result = subprocess.run(command, cwd=self.root, capture_output=True, timeout=10)
                self.assertEqual(result.returncode, 1 if strict else 0, result.stderr)
                report = json.loads(result.stdout)
                self.assertEqual(report["status"], "metadata_and_bytes_match_only")
                self.assertIs(report["historical_byte_match"], True)
                self.assertIs(report["declared_dependency_metadata_verified"], True)
                self.assertIs(report["fresh_source_build_verified"], False)
                self.assertIs(report["complete_delivery_verified"], False)
                if strict:
                    self.assertIs(report["release_verification_required"], True)
                    self.assertEqual(
                        report["unverified_release_requirements"],
                        ["fresh_source_build_verified", "complete_delivery_verified"],
                    )
                else:
                    self.assertNotIn("release_verification_required", report)
                    self.assertNotIn("unverified_release_requirements", report)

    def test_missing_per_image_declaration(self) -> None:
        del self.build["images"]["odm"]
        self.assert_rejected(self.verify(), "Exactly five per-image records")

    def test_omitted_tool_is_rejected(self) -> None:
        self.build["images"]["vendor"]["inputs"].pop()
        self.assert_rejected(self.verify(), "dependency_set_mismatch")

    def test_unreviewed_extra_original_is_rejected(self) -> None:
        self.build["images"]["odm"]["inputs"].append(self.build["images"]["vendor"]["inputs"][0])
        self.assert_rejected(self.verify(), "dependency_set_mismatch")

    def test_governance_cannot_use_unpinned_original(self) -> None:
        self.lock["items"].pop()
        self.assert_rejected(self.verify(), "dependency not pinned")

    def test_forged_declared_digest_is_rejected(self) -> None:
        self.build["images"]["odm"]["inputs"][0]["sha256"] = "b" * 64
        self.assert_rejected(self.verify(), "declared_pin_mismatch")

    def test_changed_source_is_rejected(self) -> None:
        self.write_bytes(SOURCE, b"changed contents")
        self.assert_rejected(self.verify(), "actual_pin_mismatch")

    def test_historical_path_is_rejected(self) -> None:
        self.build["images"]["odm"]["inputs"][0]["path"] = "releases/v365/odm.img"
        self.assert_rejected(self.verify(), "dependency_set_mismatch")

    def test_known_historical_hash_under_approved_path_is_rejected(self) -> None:
        self.build["images"]["odm"]["inputs"][0].update(self.build["images"]["odm"]["output"])
        self.assert_rejected(self.verify(), "historical_v365_as_input")

    def test_lock_cannot_reclassify_historical_hash_as_original(self) -> None:
        self.lock["items"][-1].update(self.build["images"]["odm"]["output"])
        self.assert_rejected(self.verify(), "historical V365 bytes cannot be pinned")

    def test_traversal_path_is_rejected(self) -> None:
        self.build["images"]["odm"]["inputs"][0]["path"] = "../old_v365/odm.img"
        self.assert_rejected(self.verify(), "Non-canonical project path")

    def test_case_alias_duplicate_is_rejected(self) -> None:
        original = self.build["images"]["product"]["inputs"][0]
        self.build["images"]["product"]["inputs"].append({**original, "path": original["path"].upper()})
        self.assert_rejected(self.verify(), "Duplicate dependency path")

    def test_source_binary_is_rejected_even_if_pinned(self) -> None:
        source = self.write_bytes("src/old.img", b"synthetic binary")
        self.policy["source_files"].append(source)
        self.assert_rejected(self.verify(), "Not a permitted project source path")

    def test_missing_output_is_rejected_despite_valid_declaration(self) -> None:
        (self.output / "system.img").unlink()
        report = self.verify()
        self.assert_rejected(report, "missing_output_or_declared_output_mismatch")
        self.assertFalse(report["historical_byte_match"])

    def test_new_different_bytes_can_match_receipt_but_still_fail_release(self) -> None:
        image = self.write_bytes("out/images/system.img", b"changed synthetic output")
        self.build["images"]["system"]["output"] = {"sha256": image["sha256"], "bytes": image["bytes"]}
        report = self.verify()
        self.assert_rejected(report, "one_or_more_historical_image_checks_failed")
        self.assertTrue(report["declared_dependency_metadata_verified"])
        self.assertFalse(report["historical_byte_match"])

    def test_copied_matching_bytes_even_with_valid_receipt_are_not_build_proof(self) -> None:
        self.write_documents()
        copies = self.root / "copies"
        shutil.copytree(self.output, copies)
        report = verify_build_metadata(self.root, self.receipt, copies)
        self.assertEqual(report["status"], "metadata_and_bytes_match_only")
        self.assertFalse(report["fresh_source_build_verified"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
