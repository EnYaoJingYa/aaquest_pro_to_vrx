"""Test sanitized file receipts with synthetic snapshots, never real devices."""
from contextlib import redirect_stdout
from copy import deepcopy
import importlib.util
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("product_receipt", HERE / "verify_product_receipt.py")
assert SPEC and SPEC.loader
verifier = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(verifier)

HASH_A = "abcdef01" * 8
HASH_B = "b" * 64
TREE = {
    "entry_count": 4,
    "file_count": 2,
    "image_sha256": "0" * 64,
    "entries": {
        "/": {"type": 4},
        "/etc/build.prop": {"type": 8, "size": 10, "sha256": HASH_A},
        "/apps/example.apk": {"type": 8, "size": 20, "sha256": HASH_B},
        "/etc/link": {"type": 10, "size": 8, "sha256": "c" * 64},
    },
}
COMPLETE = {
    "schema_version": 1,
    "partition": "product",
    "coverage": "complete",
    "origin": "synthetic_test",
    "entries": {
        "/etc/build.prop": {"sha256": HASH_A.upper(), "size": 10},
        "/apps/example.apk": {"sha256": HASH_B},
    },
}


class ReceiptTests(unittest.TestCase):
    """Check that weaker claims never become a successful full-coverage result."""

    def setUp(self) -> None:
        self.receipt = deepcopy(COMPLETE)

    def test_complete_matches_only_regular_file_content(self) -> None:
        report, code = verifier.compare_receipt(TREE, self.receipt)
        self.assertEqual((report["status"], code), ("complete_regular_file_content_match", 0))
        self.assertEqual(report["full_hash_match_count"], 2)
        self.assertFalse(report["validates_raw_image_bytes"])
        self.assertFalse(report["validates_metadata_or_verified_boot"])
        self.assertFalse(report["validates_device_or_runtime"])
        self.assertFalse(report["origin_authenticated"])

    def test_partial_match_is_not_full_pass(self) -> None:
        self.receipt["coverage"] = "partial"
        del self.receipt["entries"]["/apps/example.apk"]
        report, code = verifier.compare_receipt(TREE, self.receipt)
        self.assertEqual((report["status"], code), ("insufficient_receipt_coverage", 2))
        self.assertEqual(report["candidate_paths_not_in_receipt"], ["/apps/example.apk"])

    def test_partial_label_stays_partial_even_for_same_paths(self) -> None:
        self.receipt["coverage"] = "partial"
        _, code = verifier.compare_receipt(TREE, self.receipt)
        self.assertEqual(code, 2)

    def test_complete_receipt_missing_candidate_file(self) -> None:
        del self.receipt["entries"]["/apps/example.apk"]
        report, code = verifier.compare_receipt(TREE, self.receipt)
        self.assertEqual(code, 1)
        self.assertEqual(report["candidate_paths_not_in_receipt"], ["/apps/example.apk"])

    def test_candidate_missing_receipt_file(self) -> None:
        self.receipt["entries"]["/other/missing"] = {"sha256": HASH_A}
        report, code = verifier.compare_receipt(TREE, self.receipt)
        self.assertEqual(code, 1)
        self.assertEqual(report["mismatches"], {"/other/missing": ["missing_in_candidate"]})

    def test_receipt_regular_file_cannot_match_symlink(self) -> None:
        self.receipt["entries"]["/etc/link"] = {"sha256": "c" * 64}
        report, code = verifier.compare_receipt(TREE, self.receipt)
        self.assertEqual(code, 1)
        self.assertEqual(report["mismatches"], {"/etc/link": ["not_regular_file"]})

    def test_full_hash_mismatch(self) -> None:
        self.receipt["coverage"] = "partial"
        self.receipt["entries"]["/etc/build.prop"]["sha256"] = HASH_B
        report, code = verifier.compare_receipt(TREE, self.receipt)
        self.assertEqual(code, 1)
        self.assertEqual(report["mismatches"], {"/etc/build.prop": ["sha256_mismatch"]})

    def test_file_size_mismatch(self) -> None:
        self.receipt["entries"]["/etc/build.prop"]["size"] = 11
        report, code = verifier.compare_receipt(TREE, self.receipt)
        self.assertEqual(code, 1)
        self.assertEqual(report["mismatches"], {"/etc/build.prop": ["size_mismatch"]})

    def test_short_hash_in_full_hash_field_is_invalid(self) -> None:
        self.receipt["entries"]["/etc/build.prop"]["sha256"] = HASH_A[:16]
        with self.assertRaisesRegex(verifier.EvidenceError, "64 hexadecimal"):
            verifier.compare_receipt(TREE, self.receipt)

    def test_matching_explicit_prefix_is_insufficient(self) -> None:
        self.receipt["entries"]["/etc/build.prop"] = {"sha256_prefix": HASH_A[:16], "size": 10}
        report, code = verifier.compare_receipt(TREE, self.receipt)
        self.assertEqual(code, 2)
        self.assertEqual(report["matching_prefix_only_paths"], ["/etc/build.prop"])
        self.assertEqual(report["full_hash_match_count"], 1)

    def test_inconsistent_prefix_is_mismatch(self) -> None:
        self.receipt["entries"]["/etc/build.prop"] = {"sha256_prefix": "0" * 16}
        report, code = verifier.compare_receipt(TREE, self.receipt)
        self.assertEqual(code, 1)
        self.assertEqual(report["mismatches"], {"/etc/build.prop": ["sha256_prefix_mismatch"]})

    def test_prefix_and_full_hash_cannot_coexist(self) -> None:
        self.receipt["entries"]["/etc/build.prop"]["sha256_prefix"] = HASH_A[:16]
        with self.assertRaisesRegex(verifier.EvidenceError, "exactly one"):
            verifier.compare_receipt(TREE, self.receipt)

    def test_duplicate_json_keys_are_invalid(self) -> None:
        with self.assertRaisesRegex(verifier.EvidenceError, "Duplicate"):
            json.loads('{"entries":{"a":1,"a":2}}', object_pairs_hook=verifier.unique_object)

    def test_empty_receipt_is_invalid(self) -> None:
        self.receipt["entries"] = {}
        with self.assertRaisesRegex(verifier.EvidenceError, "no file evidence"):
            verifier.compare_receipt(TREE, self.receipt)

    def test_path_traversal_and_control_characters_are_invalid(self) -> None:
        for path in ("/../../etc/build.prop", "/etc//a", "/etc\\a", "/etc/\u202ea", "etc/a", "/"):
            with self.subTest(path=path):
                self.receipt["entries"] = {path: {"sha256": HASH_A}}
                with self.assertRaisesRegex(verifier.EvidenceError, "Invalid receipt path"):
                    verifier.compare_receipt(TREE, self.receipt)

    def test_unknown_metadata_claim_is_rejected(self) -> None:
        self.receipt["entries"]["/etc/build.prop"]["file_content"] = "not permitted"
        with self.assertRaisesRegex(verifier.EvidenceError, "Invalid receipt file row"):
            verifier.compare_receipt(TREE, self.receipt)

    def test_candidate_snapshot_missing_count_is_invalid(self) -> None:
        tree = deepcopy(TREE)
        tree["file_count"] = 3
        with self.assertRaisesRegex(verifier.EvidenceError, "file count mismatch"):
            verifier.compare_receipt(tree, self.receipt)

    def test_missing_input_cli_reports_nonzero(self) -> None:
        output = io.StringIO()
        with redirect_stdout(output):
            code = verifier.main(["--candidate-tree", "nonexistent-product-candidate-tree.json", "--receipt", "unused.json"])
        self.assertEqual(code, 3)
        self.assertEqual(json.loads(output.getvalue())["status"], "invalid_or_missing_evidence")

    def test_cli_hashes_of_provided_json_bound_to_result(self) -> None:
        output = io.StringIO()
        with patch.object(verifier, "load_json", side_effect=[(TREE, HASH_A), (self.receipt, HASH_B)]):
            with redirect_stdout(output):
                code = verifier.main(["--candidate-tree", "candidate.json", "--receipt", "receipt.json"])
        report = json.loads(output.getvalue())
        self.assertEqual(code, 0)
        self.assertEqual(report["candidate_tree_json_sha256"], HASH_A)
        self.assertEqual(report["receipt_json_sha256"], HASH_B)


if __name__ == "__main__":
    unittest.main(verbosity=2)


