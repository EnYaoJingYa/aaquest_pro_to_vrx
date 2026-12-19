"""Synthetic-only proof that the comparison rejects incomplete and ambiguous input."""

from copy import deepcopy
import unittest

from compare_system_ext_inventory import compare_inventories

SYNTHETIC_APK = "app/VrxPoseGatewayV7/PoseGateway.apk"
SOURCE_RECEIPT = "1" * 64
PREBUILT_APPROVAL = "2" * 64
ORDINARY_DIGEST = "a" * 64
APK_DIGEST = "b" * 64


def meta(mode="0644"):
    return {"mode": mode, "uid": 0, "gid": 0, "timestamps_ns": {"mtime": 11, "ctime": 12, "birthtime": 13},
            "user_xattr_sha256": {}}


def row(path, kind, action, source="SOURCE", **detail):
    receipt = PREBUILT_APPROVAL if source == "PREBUILT" else SOURCE_RECEIPT
    return {
        "path": path, "kind": kind, "review": "ordinary_reviewed",
        "metadata": meta({"symlink": "0777", "directory": "0755"}.get(kind, "0644")),
        "origin": {"kind": source, "action": action, "receipt_sha256": receipt}, **detail,
    }


def fixture():
    expected = {
        "schema_version": 1, "scope": "synthetic_complete_ordinary_tree", "role": "expected",
        "root_metadata": meta("0755"),
        "entries": [
            row("app", "directory", "keep_locked_stock", "STOCK"),
            row("app/VrxPoseGatewayV7", "directory", "materialize_reviewed_directory"),
            row(SYNTHETIC_APK, "file", "retain_exact_prebuilt", "PREBUILT", bytes=7,
                sha256=APK_DIGEST, hardlink_group=None),
            row("bin", "directory", "materialize_reviewed_directory"),
            row("bin/service", "file", "build_from_source_add", bytes=15,
                sha256=ORDINARY_DIGEST, hardlink_group="old-group"),
            row("bin/service-alias", "file", "build_from_source_add", bytes=15,
                sha256=ORDINARY_DIGEST, hardlink_group="old-group"),
            row("bin/launcher", "symlink", "materialize_reviewed_symlink", target="service"),
        ],
    }
    projected = deepcopy(expected)
    projected["role"] = "projected"
    projected["entries"].reverse()
    for entry in projected["entries"]:
        if entry.get("hardlink_group") == "old-group":
            entry["hardlink_group"] = "new-group"
    approvals = [{"path": SYNTHETIC_APK, "bytes": 7, "sha256": APK_DIGEST,
                  "approval_receipt_sha256": PREBUILT_APPROVAL}]
    return expected, projected, approvals


def named(tree, path):
    return next(entry for entry in tree["entries"] if entry["path"] == path)


class OrdinaryTreeEvidenceTests(unittest.TestCase):
    def test_reordered_inventory_and_renamed_inode_group_are_equal(self):
        result = compare_inventories(*fixture())
        self.assertTrue(result.supplied_rows_match)
        self.assertEqual(result.matched_entries, 7)
        self.assertFalse(result.writer_authorized)

    def test_absolute_traversal_and_case_alias_paths_are_rejected(self):
        for path in ("/app", "bin/../file", r"bin\bad", "BIN/SERVICE"):
            with self.subTest(path=path):
                target, projection, approvals = fixture()
                projection["entries"].append(row(path, "directory", "materialize_reviewed_directory"))
                self.assertIn(compare_inventories(target, projection, approvals).reason,
                              {"noncanonical_path", "duplicate_or_path_alias"})

    def test_missing_parent_and_unsupported_metadata_are_rejected(self):
        target, projection, approvals = fixture()
        projection["entries"].remove(named(projection, "bin"))
        self.assertEqual(compare_inventories(target, projection, approvals).reason, "uncovered_parent_directory")
        for field in ("xattr", "opaque_security_label", "mtime_missing"):
            with self.subTest(field=field):
                target, projection, approvals = fixture()
                md = named(projection, "bin/service")["metadata"]
                if field == "xattr":
                    md["user_xattr_sha256"]["security.label"] = "c" * 64
                elif field == "mtime_missing":
                    del md["timestamps_ns"]["mtime"]
                else:
                    md[field] = "synthetic-unsupported"
                self.assertFalse(compare_inventories(target, projection, approvals).supplied_rows_match)

    def test_both_omit_the_required_apk_still_rejected(self):
        target, projection, approvals = fixture()
        for inventory in (target, projection):
            inventory["entries"].remove(named(inventory, SYNTHETIC_APK))
        self.assertEqual(compare_inventories(target, projection, approvals).reason, "required_prebuilt_member_missing")

    def test_prebuilt_cannot_be_classified_as_source_or_carry_wrong_identity(self):
        target, projection, approvals = fixture()
        apk = named(projection, SYNTHETIC_APK)
        apk["origin"] = {"kind": "SOURCE", "action": "build_from_source_add", "receipt_sha256": SOURCE_RECEIPT}
        self.assertEqual(compare_inventories(target, projection, approvals).reason, "required_prebuilt_provenance_changed")
        target, projection, approvals = fixture()
        named(projection, SYNTHETIC_APK)["sha256"] = "d" * 64
        self.assertEqual(compare_inventories(target, projection, approvals).reason, "prebuilt_identity_not_authorized")
        self.assertEqual(compare_inventories(target, projection, []).reason, "prebuilt_identity_not_authorized")

    def test_digest_root_metadata_leaf_metadata_and_action_differs(self):
        for field in ("root", "mode", "uid", "sha256", "action", "xattr"):
            with self.subTest(field=field):
                target, projection, approvals = fixture()
                service = named(projection, "bin/service")
                # Compare individual metadata without hardlink consistency rejecting sooner.
                for item in (target, projection):
                    named(item, "bin/service")["hardlink_group"] = None
                    named(item, "bin/service-alias")["hardlink_group"] = None
                if field == "root":
                    projection["root_metadata"]["gid"] = 99
                elif field == "mode":
                    service["metadata"]["mode"] = "0755"
                elif field == "uid":
                    service["metadata"]["uid"] = 9
                elif field == "sha256":
                    service["sha256"] = "c" * 64
                elif field == "action":
                    service["origin"]["action"] = "build_from_source_replace"
                else:
                    service["metadata"]["user_xattr_sha256"]["user.synthetic"] = "c" * 64
                self.assertEqual(compare_inventories(target, projection, approvals).reason,
                                 "member_identity_metadata_or_provenance_differs")

    def test_hardlink_groups_compare_member_sets_not_ids(self):
        target, projection, approvals = fixture()
        for path in ("bin/service", "bin/service-alias"):
            named(projection, path)["hardlink_group"] = None
        self.assertEqual(compare_inventories(target, projection, approvals).reason, "hardlink_topology_differs")

    def test_symlink_escapes_and_nonordinary_unknown_records_are_rejected(self):
        for kind in ("escape", "nonordinary", "unreviewed", "unregistered-action"):
            with self.subTest(kind=kind):
                target, projection, approvals = fixture()
                launcher = named(projection, "bin/launcher")
                if kind == "escape":
                    launcher["target"] = "../../outside"
                elif kind == "nonordinary":
                    launcher["kind"] = "device"
                elif kind == "unreviewed":
                    launcher["review"] = "unknown"
                else:
                    launcher["origin"]["action"] = "delete_subtree"
                result = compare_inventories(target, projection, approvals)
                self.assertFalse(result.supplied_rows_match)
                self.assertFalse(result.writer_authorized)

    def test_missing_ordinary_member_detected_and_production_scope_rejected(self):
        target, projection, approvals = fixture()
        projection["entries"].remove(named(projection, "bin/launcher"))
        self.assertEqual(compare_inventories(target, projection, approvals).reason, "relative_path_inventory_differs")
        projection["scope"] = "real_production_tree"
        self.assertEqual(compare_inventories(target, projection, approvals).reason, "unreviewed_inventory")


if __name__ == "__main__":
    unittest.main()
