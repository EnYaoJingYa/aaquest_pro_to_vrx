import hashlib
import importlib.util
import os
from pathlib import Path
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "system_ext_b_staging_validator_test", ROOT / "tools/validate_system_ext_b_staging.py"
)
v = importlib.util.module_from_spec(spec)
spec.loader.exec_module(v)


class StagingAuditTests(unittest.TestCase):
    def test_only_unambiguous_partition_relative_paths(self):
        self.assertEqual(v.relative_parts("lib64/example.so"), ("lib64", "example.so"))
        for path in ("../outside", "/absolute", "lib64/../a", r"lib64\name", "C:/drive",
                     "lib64/file:stream", "lib64/NUL.txt", "lib64/a.", "lib64//x"):
            with self.subTest(path=path), self.assertRaises(v.InvalidInput):
                v.relative_parts(path)

    def test_private_locator_is_rejected_before_open(self):
        good, errors = v._ordinary_source(
            ROOT, {"source_product_binding_required": True, "source_product": "out/granted-looking"},
            "lib64/nonordinary.so"
        )
        self.assertFalse(good)
        self.assertEqual(errors, ("private_locator_not_allowed_in_manifest",))

    def test_controller_rejects_unreviewed_source_paths(self):
        row = {"source_runner":"src/system-ext/build_controller_scaffold.py",
               "source_product":"out/manual-readback/controller-local-exact/vrx-controller-scaffold",
               "source_receipt":"out/manual-readback/controller-local-exact/verification-receipt.json"}
        good, errors = v._ordinary_source(ROOT,row,"bin/vrx-controller-scaffold")
        self.assertFalse(good)
        self.assertEqual(errors, ("source_paths_not_in_reviewed_ordinary_run",))

    def test_private_service_requires_fresh_backend_and_exact_b_flags(self):
        n,h=102448,"8abf0168258cff0da1facd7999aa4c595ac9b313a9f0d001d17c932545a55a9e"
        r={"mode":"standalone_service","service":{"bytes":n,"sha256":h},
           "known_B_reference_exact":True,"linked_fresh_verified_B_backend":True,
           "device_operations":[],"deployment_eligible":False,"readback_used_as_input":False}
        self.assertTrue(v._private_receipt_ok("service",r,n,h))
        self.assertFalse(v._private_receipt_ok("service",r|{"readback_used_as_input":True},n,h))
        self.assertFalse(v._private_receipt_ok("service",r|{"linked_fresh_verified_B_backend":False},n,h))

    def test_imu_service_requires_independent_b_pin(self):
        run="out/system_recovery/imu_v336/service-verify-20261219-a6c1/"
        row={"source_product":run+"vrx-meta-imu-service","source_receipt":run+"service-result.json",
             "source_receipt_sha256":"0"*64,"manual_B_receipt":run+"verification-receipt.json"}
        ok,errs=v._ordinary_source(ROOT,row,"bin/vrx-meta-imu-service")
        self.assertFalse(ok)
        self.assertEqual(errs,("imu_service_two_receipt_pins_required",))
        ok,errs=v._ordinary_source(ROOT,row|{"manual_B_receipt_sha256":"0"*64},"bin/vrx-meta-imu-service")
        self.assertFalse(ok)
        self.assertEqual(errs,("imu_service_receipts_must_be_independent",))

    def test_collisions_are_held(self):
        row={"disposition":"keep_stock_unchanged","expected_B_bytes":1,"expected_B_sha256":"0"*64}
        report=v.audit(ROOT,{"stock_members":[row|{"path":"p"},row|{"path":"P"},row|{"path":"p/x"}]})
        self.assertEqual(report["blockers"]["duplicate_target_path"],1)
        self.assertEqual(report["blockers"]["file_directory_target_collision"],1)
        self.assertFalse(report["writer_authorized"])
        self.assertFalse(report["destination_created"])


class PosePrebuiltBindingTests(unittest.TestCase):
    def test_b_target_metadata_bound_independently_of_local_input(self):
        manifest, _ = v._load(ROOT, v.MANIFEST)
        report = v.audit(ROOT, manifest)
        self.assertTrue(report["pose_gateway_prebuilt_target_file_metadata_bound"])
        self.assertFalse(report["pose_gateway_prebuilt_live_binding_verified"])
        self.assertFalse(report["readback_opened"])
        self.assertFalse(report["writer_authorized"])

    def test_b_target_metadata_pin_and_scope_fail_closed(self):
        proof, digest = v._load(ROOT, v.POSE_PREBUILT_TARGET_STAT_PROOF)
        self.assertTrue(v._pose_prebuilt_target_metadata_matched(ROOT))
        original_load = v._load
        for changed, changed_pin in (
            (proof, "0" * 64),
            (proof | {"metadata": proof["metadata"] | {"uid": False}}, digest),
            (proof | {"observation": proof["observation"] | {"member_body_bytes_read": 1}}, digest),
        ):
            def read_replaced(root, rel):
                if rel == v.POSE_PREBUILT_TARGET_STAT_PROOF:
                    return changed, changed_pin
                return original_load(root, rel)
            with patch.object(v, "_load", read_replaced):
                self.assertFalse(v._pose_prebuilt_target_metadata_matched(ROOT))

    def test_unselected_or_unverified_source_is_never_opened(self):
        with patch.object(v, "_pose_prebuilt_local_path") as path_check:
            self.assertEqual(v._local_pose_prebuilt_binding(None, True),
                             (False, "pose_gateway_prebuilt_local_binding_required"))
            self.assertEqual(v._local_pose_prebuilt_binding("unchecked", False),
                             (False, "pose_gateway_prebuilt_binding_identity_unapproved"))
            path_check.assert_not_called()

    def test_invalid_selection_fails_without_hashing(self):
        for selected in ("PLACEHOLDER", r"\\remote\test\pose-gateway.apk",
                         r"C:\..\other.apk", r"C:\run\pose-gateway.apk:stream"):
            with self.subTest(selected=selected), patch.object(v, "_open_pose_prebuilt_for_hash") as opening:
                self.assertEqual(v._local_pose_prebuilt_binding(selected, True),
                                 (False, "pose_gateway_prebuilt_local_unavailable_or_invalid"))
                opening.assert_not_called()

    def test_reparse_or_symlink_ancestor_and_leaf_are_rejected(self):
        path = Path.cwd() / "synthetic-pose-run" / "pose-gateway.apk"
        for unsafe_path in (path.parent, path):
            for is_reparse in (True, False):
                def fake_lstat(observed):
                    leaf = observed == path
                    mode = stat.S_IFREG if leaf else stat.S_IFDIR
                    if observed == unsafe_path and not is_reparse:
                        mode = stat.S_IFLNK
                    return SimpleNamespace(st_mode=mode, st_ino=19, st_nlink=1,
                                           st_size=v.POSE_PREBUILT_BYTES,
                                           st_file_attributes=0x400 if observed == unsafe_path and is_reparse else 0)
                with self.subTest(leaf=unsafe_path == path, reparse=is_reparse):
                    with patch.object(type(path), "lstat", fake_lstat), self.assertRaises(v.InvalidInput):
                        v._pose_prebuilt_file_stat(path)

    @unittest.skipUnless(os.name == "nt", "Windows exclusive-read handle check")
    def test_matching_and_wrong_pin_synthetic_file(self):
        data = b"ordinary synthetic fixture; not an APK\n"
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory).resolve().joinpath(*v.relative_parts(v.POSE_PREBUILT_SOURCE_SUFFIX))
            fixture.parent.mkdir(parents=True)
            fixture.write_bytes(data)
            with patch.object(v, "POSE_PREBUILT_BYTES", len(data)):
                with patch.object(v, "POSE_PREBUILT_SHA256", hashlib.sha256(data).hexdigest()):
                    self.assertEqual(v._local_pose_prebuilt_binding(str(fixture), True), (True, None))
                with patch.object(v, "POSE_PREBUILT_SHA256", "0" * 64):
                    self.assertEqual(v._local_pose_prebuilt_binding(str(fixture), True),
                                     (False, "pose_gateway_prebuilt_local_identity_mismatch"))
            with patch.object(v, "_open_pose_prebuilt_for_hash") as opening:
                self.assertEqual(v._local_pose_prebuilt_binding(str(fixture), True),
                                 (False, "pose_gateway_prebuilt_local_unavailable_or_invalid"))
                opening.assert_not_called()


if __name__ == "__main__":
    unittest.main()
