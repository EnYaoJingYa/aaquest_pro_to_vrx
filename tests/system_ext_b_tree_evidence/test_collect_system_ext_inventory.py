"""Round trip and fail-closed checks, all within newly minted synthetic trees."""

import hashlib
import os
import unittest
from unittest.mock import patch

import collect_system_ext_inventory as collector
from compare_system_ext_inventory import compare_inventories

APK = "app/PoseGateway.apk"
BLOB = b"synthetic prebuilt payload only"
BLOB_HASH = hashlib.sha256(BLOB).hexdigest()
APPROVAL = "a" * 64
SOURCE = "b" * 64
TEST_SUPPORTED = os.name == "nt" or hasattr(os.stat_result, "st_birthtime_ns")


def provenance(action, origin="SOURCE", receipt=SOURCE):
    return {"kind": origin, "action": action, "receipt_sha256": receipt}


@unittest.skipUnless(TEST_SUPPORTED, "requires native creation and change timestamps")
class SyntheticCollectorTests(unittest.TestCase):
    def test_explicit_complete_roundtrip_retains_prebuilt(self):
        with collector.SyntheticTree() as tree:
            tree.directory("app")
            tree.file(APK, BLOB)
            tree.file("task", b"from source in this synthetic fixture")
            tree.hardlink("task-link", "task")
            origins = {
                "app": provenance("materialize_reviewed_directory"),
                APK: provenance("retain_exact_prebuilt", "PREBUILT", APPROVAL),
                "task": provenance("build_from_source_add"),
                "task-link": provenance("build_from_source_add"),
            }
            expected = tree.collect("expected", origins)
            projected = tree.collect("projected", origins)
            approvals = [{"path": APK, "bytes": len(BLOB), "sha256": BLOB_HASH,
                          "approval_receipt_sha256": APPROVAL}]
            result = compare_inventories(expected, projected, approvals)
            self.assertTrue(result.supplied_rows_match, result.reason)
            self.assertFalse(result.writer_authorized)
            self.assertEqual(result.matched_entries, 4)
            rows = {row["path"]: row for row in projected["entries"]}
            self.assertEqual(rows[APK]["sha256"], BLOB_HASH)
            self.assertEqual(rows[APK]["origin"]["kind"], "PREBUILT")
            self.assertEqual(rows["task"]["hardlink_group"], rows["task-link"]["hardlink_group"])
            self.assertIsNotNone(rows["task"]["hardlink_group"])

    def test_missing_or_extra_origin_and_unregistered_disk_entry_are_rejected(self):
        with collector.SyntheticTree() as tree:
            tree.file("one", b"1")
            good = {"one": provenance("build_from_source_add")}
            for bad in ({}, good | {"other": provenance("build_from_source_add")}):
                with self.assertRaisesRegex(collector.CollectionError, "missing_or_extra_fixture_origin"):
                    tree.collect("expected", bad)
            # Deliberately create an unregistered ordinary leaf only in the synthetic root.
            tree._root.joinpath("stray").write_bytes(b"2")
            with self.assertRaisesRegex(collector.CollectionError, "unregistered_or_omitted_fixture_path"):
                tree.collect("expected", good)

    def test_declared_leaf_missing_from_disk_is_rejected(self):
        with collector.SyntheticTree() as tree:
            tree.file("one", b"1")
            tree._root.joinpath("one").unlink()
            with self.assertRaisesRegex(collector.CollectionError, "unregistered_or_omitted_fixture_path"):
                tree.collect("expected", {"one": provenance("build_from_source_add")})

    def test_unregistered_external_alias_is_rejected_before_hash(self):
        with collector.SyntheticTree() as tree, collector.SyntheticTree() as unrelated_fixture:
            tree.file("one", b"1")
            os.link(tree._root.joinpath("one"), unrelated_fixture._root.joinpath("test-alias"))
            with patch.object(tree, "_file_digest", side_effect=AssertionError("unexpected data hash")):
                with self.assertRaisesRegex(collector.CollectionError, "hardlink_outside_fixture"):
                    tree.collect("expected", {"one": provenance("build_from_source_add")})

    def test_total_budget_fails_before_hash(self):
        with collector.SyntheticTree() as tree:
            tree.file("one", b"four")
            with patch.object(collector, "MAX_HASHED_BYTES", 3):
                with patch.object(tree, "_file_digest", side_effect=AssertionError("unexpected data hash")):
                    with self.assertRaisesRegex(collector.CollectionError, "tree_exceeds_hash_budget"):
                        tree.collect("expected", {"one": provenance("build_from_source_add")})


if __name__ == "__main__":
    unittest.main()
