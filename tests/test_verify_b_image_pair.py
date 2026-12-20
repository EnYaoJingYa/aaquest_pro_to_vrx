"""Offline receipt and pair checks with tiny synthetic data. No builds or real images."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack, redirect_stdout
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import verify_b_image_pair as verifier
from verify_b_image_pair import audit, odm, product, vendor


class PairTests(unittest.TestCase):
    """Exercise the CLI path with real byte comparisons and mocked ext4 traversal."""

    def setUp(self) -> None:
        stack = ExitStack()
        self.addCleanup(stack.close)
        (ROOT / "out").mkdir(exist_ok=True)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=ROOT / "out")))
        stack.enter_context(patch.object(verifier, "ROOT", root))
        payload = b"tree+footer"
        stack.enter_context(patch.object(product, "IMAGE_BYTES", len(payload)))
        self.digest = sha256(payload).hexdigest()
        pin = {"logical_bytes": len(payload), "base_sha256": self.digest}
        pins = root / "tests/package_validation/readback_b_base_receipt.json"
        pins.parent.mkdir(parents=True)
        pins.write_text(json.dumps({"partitions": {"product_b": pin}}), encoding="utf-8")
        self.row = {
            "candidate_bytes": len(payload), "candidate_sha256": self.digest, "deployable": False,
            "e2fsck_exit": 0, "status": "bounded_recipe_passed_not_v365_release", "input_sha256": product.SOURCE_SHA,
            "inputs": {"source": str(root / "inputs/quest_pro_v74/partitions/quest_product.img"), "reference": None},
            "reference_compared": False, "reference_sha256": None, "originals_unchanged": True,
            "candidate_to_v365": None, "exact_v365_match_claimed": False, "security_configuration_changed": False,
            "exact_20261218_B_base_expected": True, "tail_unchanged": True, "runtime_validated": False,
            "source_to_candidate": {"added": [], "removed": sorted(product.REMOVALS),
                                    "changed": {"/etc/build.prop": ["sha256", "size"]}},
            "usb_adb_change": {"stage_image_sha256": product.V2_IMAGE_SHA},
            "geometry_change": {"stage_image_sha256": product.TIMEWARP_IMAGE_SHA}, "tool_sha256": product.TOOLS,
        }
        self.left = root / "out/product/a/product.candidate.img"
        self.right = root / "out/product/b/product.candidate.img"
        for image in (self.left, self.right):
            image.parent.mkdir(parents=True)
            image.write_bytes(payload)
            image.with_name("result.json").write_text(json.dumps(self.row), encoding="utf-8")
        backup = root / "super"
        backup.write_bytes(b"meta" + payload[4:] + b"cow" + payload[:4])
        stack.enter_context(patch.object(audit, "READBACK", backup))
        live = root / "live.json"
        live.write_text(json.dumps({"live": {"evidence_type": audit.LIVE_TYPE, "active_slot": "_b",
                                            "partition_size_bytes": {}}}), encoding="utf-8")
        spans = [
            {"logical_offset_bytes": 0, "bytes": 4, "type": "linear", "physical_offset_bytes": 14},
            {"logical_offset_bytes": 4, "bytes": 7, "type": "linear", "physical_offset_bytes": 4},
        ]
        stack.enter_context(patch.object(audit, "DEFAULT_RECEIPT", live))
        stack.enter_context(patch.object(audit, "EXPECTED_BYTES", backup.stat().st_size))
        stack.enter_context(patch.object(audit, "_slots"))
        self.reference = stack.enter_context(patch.object(audit, "inspect_stock_metadata"))
        selected = ({"product_b": spans}, ["product_b-cow"])
        self.choose = stack.enter_context(patch.object(audit, "_choose", return_value=selected))
        volume = patch.object(audit, "Volume", side_effect=lambda s: SimpleNamespace(stream=s, block_size=1))
        stack.enter_context(volume)
        stack.enter_context(patch.object(audit, "blocks", return_value=1))
        self.tree = {"entries": {"/": {"mode": "0o40755"}}, "owners": [[("/a", 0), ("/b", 3)]], "paths": 1}
        self.snapshot = stack.enter_context(patch.object(audit, "snapshot", return_value=self.tree))
        stack.enter_context(patch.object(verifier, "_verify_tools"))
        clean = subprocess.CompletedProcess([], 0)
        self.fsck = stack.enter_context(patch.object(subprocess, "run", return_value=clean))

    def verify(self) -> dict:
        return verifier.verify_pair("product_b", self.left.parent, self.right)

    def test_default_does_not_require_historical_reference(self):
        (verifier.ROOT / "tests/package_validation/readback_b_base_receipt.json").unlink()
        with redirect_stdout(io.StringIO()):
            self.assertEqual(verifier.main(["product_b", str(self.left)]), 0)
        self.reference.assert_not_called()

    def test_development_verifies_each_build_without_readback(self) -> None:
        self.right.write_bytes(b"new+payload")
        row = dict(self.row, candidate_sha256=sha256(self.right.read_bytes()).hexdigest())
        self.right.with_name("result.json").write_text(json.dumps(row), encoding="utf8")
        result = verifier.verify_development("product_b", [self.left, self.right])
        self.assertFalse(result["identical_images"])
        self.assertFalse(result["runtime_validated"])
        self.assertEqual(self.fsck.call_count, 2)
        self.reference.assert_not_called()

    def test_development_rejects_changed_file_or_dirty_filesystem(self) -> None:
        self.fsck.return_value = subprocess.CompletedProcess([], 4)
        with self.assertRaisesRegex(ValueError, "Filesystem check failed"):
            verifier.verify_development("product_b", [self.left])
        self.left.write_bytes(b"new+payload")
        with self.assertRaisesRegex(ValueError, "candidate_sha256"):
            verifier.verify_development("product_b", [self.left])
        self.reference.assert_not_called()

    def test_both_outputs_checked_against_only_the_linear_base(self) -> None:
        result = self.verify()
        self.assertEqual(result["status"], "verified")
        self.assertTrue(result["pair"]["matches_bytes"])
        self.assertEqual(self.snapshot.call_count, 3)
        self.assertEqual(self.reference.call_count, 1)
        self.assertTrue(result["reference"]["cow_present"])
        self.assertEqual(len(result["reference"]["extents"]), 2)
        self.assertEqual(self.choose.call_args.args[1], audit.TABLE_SHA)
        self.assertNotIn("owners", result["reference_tree"])
        self.assertNotIn("entries", result["reference_tree"])
        self.assertEqual(len(result["outputs"]), 2)
        self.assertEqual(self.fsck.call_count, 2)
        for item, call, image in zip(result["outputs"], self.fsck.call_args_list, (self.left, self.right)):
            self.assertEqual(item["sha256"], self.digest)
            self.assertEqual(item["vs_reference"]["bytes_compared"], len(b"tree+footer"))
            self.assertEqual(call.args[0], [str(verifier.TOOLS / "e2fsck.exe"), "-fn", str(image)])

    def test_single_extent_uses_audit_reference_and_logical_offset(self) -> None:
        backup = io.BytesIO(b"meta" + self.left.read_bytes() + b"cow")
        anchor = {"bytes": 11, "sha256": self.digest, "offset": 4, "cow_present": False}
        volume = SimpleNamespace(stream=io.BufferedReader(audit.Window(backup, 4, 11)))
        with patch.object(audit, "reference", return_value=(volume, anchor)) as reference:
            actual, pin = verifier._reference(backup, "vendor_b", {})
            reference.assert_called_once_with(backup, "vendor_b")
            result = verifier._check_image(self.left, actual.stream, pin, self.tree)
        self.assertTrue(result["vs_reference"]["matches_bytes"])

    def test_changed_base_rejected_before_traversal(self) -> None:
        self.choose.return_value[0]["product_b"][1]["physical_offset_bytes"] += 1
        with self.assertRaisesRegex(ValueError, "B range identity"):
            self.verify()
        self.snapshot.assert_not_called()

    def test_non_linear_span_rejected_before_traversal(self) -> None:
        self.choose.return_value[0]["product_b"][1]["type"] = "zero"
        with self.assertRaisesRegex(ValueError, "linear B base"):
            self.verify()
        self.snapshot.assert_not_called()

    def test_discontiguous_reads_seek_and_stop_at_logical_end(self) -> None:
        source = io.BytesIO(b"EFG---AB---CD")
        spans = [{"logical_offset_bytes": i, "physical_offset_bytes": p, "bytes": n}
                 for i, p, n in ((0, 6, 2), (2, 11, 2), (4, 0, 3))]
        stream = verifier.LinearBase(source, spans, 7)
        self.assertEqual(stream.read(3), b"ABC")
        self.assertEqual(stream.read(99), b"DEFG")
        self.assertEqual(stream.read(1), b"")
        stream.seek(-6, 2)
        self.assertEqual(stream.read(5), b"BCDEF")
        with self.assertRaises(ValueError):
            stream.seek(8)

    def test_same_output_or_wrong_lane(self) -> None:
        with self.assertRaisesRegex(ValueError, "different output"):
            verifier.verify_pair("product_b", self.left, self.left.parent)
        with self.assertRaises(ValueError):
            verifier.verify_pair("vendor_b", self.left, self.right)
        with self.assertRaises(ValueError):
            verifier.verify_pair("product_b", self.left, self.left.parent / "../b")
        self.reference.assert_not_called()

    def test_hard_linked_image_or_receipt(self) -> None:
        for name in ("result.json", self.left.name):
            target = self.right.with_name(name)
            saved = target.read_bytes()
            target.unlink()
            target.hardlink_to(self.left.with_name(name))
            with self.assertRaisesRegex(ValueError, "standalone"):
                self.verify()
            target.unlink()
            target.write_bytes(saved)
        self.reference.assert_not_called()

    def test_reject_each_bad_receipt_before_readback(self) -> None:
        for image in (self.left, self.right):
            receipt = image.with_name("result.json")
            for key, bad in (("candidate_sha256", "0" * 64), ("candidate_bytes", 1), ("status", "failed"),
                             ("e2fsck_exit", False), ("exact_20261218_B_base_expected", False),
                             ("inputs", {"source": "history"}), ("readback_used_as_build_input", True),
                             ("originals_unchanged", False), ("partition", "vendor_b")):
                with self.subTest(key=key, image=image), self.assertRaises(ValueError):
                    receipt.write_text(json.dumps(self.row | {key: bad}), encoding="utf-8")
                    self.verify()
            receipt.write_text('{"status":"failed","status":"ok"}', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                self.verify()
            receipt.write_text(json.dumps(self.row), encoding="utf-8")
        self.reference.assert_not_called()

    def test_footer_and_truncation(self) -> None:
        self.right.write_bytes(b"tree+footeX")
        with self.assertRaisesRegex(ValueError, "Outputs differ at byte 10"):
            self.verify()
        self.left.write_bytes(self.right.read_bytes())
        with self.assertRaisesRegex(ValueError, "base differs at byte 10"):
            self.verify()
        self.right.write_bytes(b"tree")
        with self.assertRaisesRegex(ValueError, "length"):
            self.verify()
        self.fsck.assert_not_called()

    def test_second_tree_or_shared_owner_differs(self) -> None:
        for field in ("entries", "owners"):
            self.snapshot.side_effect = [self.tree, self.tree, self.tree | {field: []}]
            with self.assertRaisesRegex(ValueError, "tree or shared-block"):
                self.verify()

    def test_second_fsck_fails_cli(self) -> None:
        self.fsck.side_effect = [subprocess.CompletedProcess([], rc) for rc in (0, 4)]
        with redirect_stdout(io.StringIO()) as output:
            code = verifier.main(["--compare-readback", "PRODUCT_B", str(self.left), str(self.right.parent)])
        self.assertEqual(code, 1)
        self.assertIn("e2fsck -fn returned 4", json.loads(output.getvalue())["error"])

    def test_receipt_changed_during_verification(self) -> None:
        def replace_receipt(*args, **kwargs):
            self.left.with_name("result.json").write_text("{}", encoding="utf-8")
            return subprocess.CompletedProcess([], 0)

        self.fsck.side_effect = replace_receipt
        with self.assertRaisesRegex(ValueError, "Input changed"):
            self.verify()


class SourceRunTests(unittest.TestCase):
    """Require disjoint component runs across the two receipts only."""

    def test_system_each_source_must_change(self) -> None:
        first = {"system_base": "source-a", "services_jar": "source-a", "art_runs": ["services-a", "ethernet-a"]}
        second = {"system_base": "source-b", "services_jar": "source-b", "art_runs": ["services-b", "ethernet-b"]}
        verifier._check_source_runs("system_b", first, second)
        for key in first:
            with self.subTest(field=key), self.assertRaisesRegex(ValueError, f"reused {key} "):
                verifier._check_source_runs("system_b", first, second | {key: first[key]})

    def test_system_partial_or_reordered_art_overlap(self) -> None:
        first = {"system_base": "a", "services_jar": "a", "art_runs": ["services-a", "ethernet-a"]}
        for runs in (["ethernet-a", "services-a"], ["ethernet-b", "SERVICES-A"]):
            second = {"system_base": "b", "services_jar": "b", "art_runs": runs}
            with self.subTest(runs=runs), self.assertRaisesRegex(ValueError, "reused art_runs .*services-a"):
                verifier._check_source_runs("system_b", first, second)

    def test_system_ext_each_source_must_change(self) -> None:
        first = dict.fromkeys(("run", "earlier", "camera", "art", "pose_run"), "source-a")
        second = dict.fromkeys(first, "source-b")
        verifier._check_source_runs("system_ext_b", first, second)
        for key in first:
            with self.subTest(field=key), self.assertRaisesRegex(ValueError, f"reused {key} "):
                verifier._check_source_runs("system_ext_b", first, second | {key: "SOURCE-A"})


class ReceiptTests(unittest.TestCase):
    """Check remaining recipe schemas using in-memory records only."""

    def check(self, partition: str, fields: dict) -> None:
        group, name = verifier.IMAGES[partition]
        image = ROOT / "out" / group / "example" / name
        pin = json.loads((ROOT / "tests/package_validation/readback_b_base_receipt.json").read_text("utf-8"))["partitions"][partition]
        size, digest = pin["logical_bytes"], pin["base_sha256"]
        common = {"partition": partition, "deployable": False, "e2fsck_exit": 0, "readback_used_as_build_input": False}
        if partition == "odm_b":
            common.update(image=name, bytes=size, sha256=digest)
        else:
            common.update(candidate_bytes=size, candidate_sha256=digest)
        if partition in ("odm_b", "vendor_b"):
            common.update(originals_unchanged=True, reference_compared=False, reference_byte_equal=None,
                          full_package_created=False)
        else:
            common.update(device_access=False, historical_binary_used_as_build_input=False)
        verifier.check_receipt(partition, image, common | fields, digest, size)

    def test_vendor_stages(self) -> None:
        pins = [vendor.STAGE1_IMAGE_SHA, vendor.STAGE2_IMAGE_SHA, vendor.STAGE3_IMAGE_SHA, vendor.TARGET_SHA]
        stages = [{"name": k, "time_utc": t, "image_sha256": pin}
                  for (k, t), pin in zip(vendor.STAGE_TIMES_UTC.items(), pins)]
        row = {
            "status": "exact_20261218_vendor_b_rebuilt", "stages": stages, "target_sha256": vendor.TARGET_SHA,
            "exact_20261218_B_base_expected": True, "tail_unchanged": True, "runtime_validated": False,
            "reference_sha256": None, "candidate_to_reference": None, "tool_sha256": vendor.TOOLS,
            "donor_sha256": vendor.DONOR_SHA, "input_sha256": vendor.SOURCE_SHA,
            "stage_times_utc": vendor.STAGE_TIMES_UTC,
            "expected_changes": vendor.EXPECTED_CHANGES,
            "source_to_candidate": {"added": [], "removed": [], "changed": vendor.EXPECTED_CHANGES},
        }
        self.check("vendor_b", row)
        stages.pop()
        with self.assertRaises(ValueError):
            self.check("vendor_b", row)

    def test_odm_receipt_bound_to_directory(self) -> None:
        folder = "out/odm_b/example"
        token = sha256(str(ROOT / folder).encode()).hexdigest()[:10]
        paths = {
            "apex": f"out/odm_apex/odm-b-{token}/com.meta.xr.apex",
            "clocks": f"out/odm/clocks-local-b-{token}/vrx-clocks-hal",
            "session": f"out/odm/controller-session-local-b-{token}/vrx-controller-session",
            "helper": f"out/odm/head-b-{token}/vrx-controller-head-helper",
            "qvr": folder + "/work/components/qvr-pose/vrx-qvr-pose-probe",
            "ssc": folder + "/work/components/ssc-imu-temperature/vrx-ssc-imu-temperature",
        }
        row = {
            "status": "odm_b_built", "target_bytes": odm.IMAGE_BYTES, "device_access": False,
            "stages": [{"name": "v7-base"}, {"name": "v335-v336-preserve"}],
            "component_builds": {k: {"path": path, "bytes": 9137, "sha256": sha256(k.encode()).hexdigest()}
                                 for k, path in paths.items()},
            "inputs": {"stock_odm_sha256": odm.STOCK_ODM_SHA, "quest_odm_sha256": odm.QUEST_ODM_SHA,
                       "quest_vendor_sha256": odm.QUEST_VENDOR_SHA, "quest_system_sha256": odm.QUEST_SYSTEM_SHA,
                       "vrx_persist_sha256": odm.VRX_PERSIST_SHA, "vndk_apex_sha256": odm.VNDK_SHA},
        }
        self.check("odm_b", row)
        row["component_builds"]["ssc"]["sha256"] = "missing"
        with self.assertRaisesRegex(ValueError, "component_builds"):
            self.check("odm_b", row)
        row["component_builds"]["ssc"]["sha256"] = sha256(b"new build").hexdigest()
        row["component_builds"]["apex"]["path"] = "out/another"
        with self.assertRaisesRegex(ValueError, "component_builds"):
            self.check("odm_b", row)

    def test_system_stage_receipt(self) -> None:
        from recipes.images.system_b import build_system_b as system

        row = {
            "input_sha256": audit.SYSTEM_BASE_SHA, "art_runs": ["art"], "system_base": "base", "services_jar": "jar",
            "replacement_sha256": {k: system.TARGETS[k] for k in system.ART_ORDER} | {"services.jar": system.JAR},
            "stages": {k: {"image_sha256": h, "debugfs_exit": 0, "e2fsck_exit": 0}
                       for k, h in (("V152", system.V152), ("V161", system.V161))},
        }
        self.check("system_b", row)
        row["stages"]["V152"]["e2fsck_exit"] = 4
        with self.assertRaisesRegex(ValueError, "e2fsck_exit"):
            self.check("system_b", row)

    def test_system_ext_layout_receipt(self) -> None:
        from recipes.images.system_ext_b import build_system_ext_b as ext

        row = {
            "layout": ext.LAYOUT, "source_file_count": 59, "assembly": "final-members", "debugfs_exit": 0,
            "prebuilt": {ext.sources.POSE: sha256(b"current apk").hexdigest()}, "run": "r", "earlier": "e", "camera": "c", "art": "a",
            "input_sha256": ext.QUEST_SHA,
        }
        with self.assertRaisesRegex(ValueError, "source_file_count"):
            self.check("system_ext_b", row)
        source = row | {"prebuilt": {}, "source_file_count": 60, "pose_run": "pose-a",
                        "pose_sha256": sha256(b"current apk").hexdigest()}
        with patch.object(ext.sources, "gateway") as check, patch.object(ext.base, "sha256", return_value=source["pose_sha256"]):
            self.check("system_ext_b", source)
            check.assert_called_once_with("pose-a")
            with self.assertRaisesRegex(ValueError, "prebuilt"):
                self.check("system_ext_b", source | {"prebuilt": row["prebuilt"]})
        with self.assertRaisesRegex(ValueError, "Missing PoseGateway"):
            self.check("system_ext_b", source | {"pose_run": None})
        with self.assertRaisesRegex(ValueError, "layout"):
            self.check("system_ext_b", row | {"layout": "0" * 64})


if __name__ == "__main__":
    unittest.main()
