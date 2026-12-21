"""Source-only regression tests for the manual system delta and member builds."""

from __future__ import annotations

import io
import json
import struct
import sys
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import verify_system_ext_members as verifier
import audit_system_trees as audit
import build_system_ext_config as config
import build_system_ext_native as native
import build_camera_factory_pair as pair
import imu_profile


class AuditTests(unittest.TestCase):
    def test_compare_only_the_linear_base(self):
        stream = io.BytesIO(b"otherFOOTERcow")
        anchor = {"bytes": 6, "offset": 5}
        result = audit.compare_bytes(io.BytesIO(b"FOOTER"), stream, anchor)
        self.assertEqual(result, {"matches_bytes": True, "bytes_compared": 6, "first_difference": None})
        self.assertEqual(stream.tell(), 11)
        result = audit.compare_bytes(io.BytesIO(b"FOOTEX"), stream, anchor)
        self.assertFalse(result["matches_bytes"])
        self.assertEqual(result["first_difference"], 5)
        with self.assertRaises(ValueError):
            audit.compare_bytes(io.BytesIO(b"FOOTER"), io.BytesIO(b"short"), anchor)
        with self.assertRaises(ValueError):
            audit.compare_bytes(io.BytesIO(b"FOOTER!"), stream, anchor)

    def test_bounded_partition(self):
        window = audit.Window(io.BytesIO(b"preREALtail"), 3, 4)
        self.assertEqual(window.read(20), b"REAL")
        self.assertEqual(window.read(1), b"")
        self.assertEqual(window.seek(-1, 2), 3)
        self.assertEqual(window.read(2), b"L")
        for offset, origin in [(-1, 0), (1, 2), (0, -1)]:
            with self.assertRaises(ValueError):
                window.seek(offset, origin)

    def test_owner_removal(self):
        old = [[("/a", 0), ("/b", 0), ("/c", 4)], [("/b", 1), ("/c", 6)]]
        new = [[("/a", 0), ("/c", 4)]]
        delta = audit.sharing_delta(old, new, {"/b"})
        self.assertEqual(delta["removed_references"], {"/b": 2})
        self.assertEqual(delta["groups_dissolved_by_removals"], 1)
        self.assertEqual(delta["missing_retained_groups"], 0)
        self.assertEqual(delta["unexpected_groups"], 0)

    def test_wrong_logical_offset_fails(self):
        old = [[("/a", 0), ("/b", 0)]]
        new = [[("/a", 0), ("/b", 1)]]
        delta = audit.sharing_delta(old, new, set())
        self.assertEqual(delta["missing_retained_groups"], 1)
        self.assertEqual(delta["unexpected_groups"], 1)

    def test_stock_and_readback_identity(self):
        data = json.loads((ROOT / "tests/package_validation/system_tree_delta.lock.json").read_text("utf-8"))["partitions"]
        pins = json.loads((ROOT / "tests/package_validation/readback_b_base_receipt.json").read_text("utf-8"))["partitions"]
        for key, source in (("system_b", audit.SYSTEM_BASE_SHA), ("system_ext_b", audit.STOCK_EXT)):
            self.assertEqual(data[key]["input_sha256"], source)
            ref = data[key]["reference"]
            self.assertEqual(ref["sha256"], pins[key]["base_sha256"])
            self.assertEqual(ref["bytes"], pins[key]["logical_bytes"])
            self.assertEqual(ref["cow_present"], pins[key]["same_name_cow_present_but_not_read"])
            self.assertEqual(data[key]["diff"]["sharing"]["unexpected_groups"], 0)

    def test_exact_remaining_content_paths(self):
        lock = json.loads((ROOT / "tests/package_validation/system_tree_delta.lock.json").read_text("utf-8"))["partitions"]
        ext = lock["system_ext_b"]["diff"]
        dirs = {"/lib64/vrx_qxr", "/overlay", "/priv-app/xrcbservice"}
        dirs.update(f"/app/VrxPoseGatewayV{i}" for i in range(2, 8))
        changed = (set(ext["added"]) - dirs) | {p for p, keys in ext["changed"].items() if "sha256" in keys}
        self.assertEqual(len(changed), 59)
        new = [p for pins in verifier.LANES.values() for p in pins]
        earlier = list(verifier.earlier("sample"))
        inventory = new + earlier + [verifier.POSE]
        self.assertEqual(len(new), 46)
        self.assertEqual(len(set(inventory)), 55)
        inventory.extend(pair.TARGETS)
        self.assertEqual(len(set(inventory)), 57)
        # The readback contains the old pose sender. The current image only
        # installs the pairing UI at a separate package path.
        self.assertEqual(verifier.POSE, "app/VrxControllerPairing/VrxControllerPairing.apk")
        self.assertEqual(changed ^ {"/" + p for p in inventory}, {
            "/app/VrxPoseGatewayV7/PoseGateway.apk",
            "/" + verifier.POSE,
            "/framework/oat/arm64/oculus-system-services.art",
            "/framework/oat/arm64/oculus-system-services.odex",
        })
        self.assertEqual(ext["changed"]["/framework/oat/arm64/oculus-system-services.vdex"], ["times"])
        system = lock["system_b"]["diff"]
        self.assertEqual(system["removed"], ["/system/etc/init/watchdogd.rc"])
        self.assertEqual(system["changed"]["/system/framework/oat/arm64/ethernet-service.vdex"], ["times"])
        self.assertEqual(len(system["changed"]), 6)


class RecipeTests(unittest.TestCase):
    def test_service_accepts_new_code_only_with_current_source_and_receipt(self):
        name = "bin/vrx-meta-iad-service"
        registry = {"system-ext-native": {name: None}}
        self.assertIn(name, verifier.SERVICE_OUTPUTS)
        with tempfile.TemporaryDirectory(dir=ROOT / "out") as folder:
            root = Path(folder)
            lane = root / "system-ext-native"
            path = lane / name
            path.parent.mkdir(parents=True)
            exe = bytearray(136)
            exe[:7] = b"\x7fELF\x02\x01\x01"
            struct.pack_into("<HHIQQ", exe, 16, 3, 183, 1, 120, 64)
            struct.pack_into("<HH", exe, 54, 56, 1)
            struct.pack_into("<II6Q", exe, 64, 1, 5, 0, 0, 0, 136, 136, 8)
            receipt = lane / "receipt.json"

            def publish(sources):
                path.write_bytes(exe)
                record = {"bytes": len(exe), "sha256": sha256(exe).hexdigest()}
                receipt.write_text(json.dumps({"members": {name: record}, "sources": sources}), "utf8")

            for version in (b"first", b"second"):
                exe.extend(version)
                publish(native.source_hashes())
                self.assertEqual(verifier.check_run(root, registry), {name: path})
            path.write_bytes(exe + b"changed")
            with self.assertRaisesRegex(ValueError, "Receipt mismatch"):
                verifier.check_run(root, registry)
            publish({})
            with self.assertRaisesRegex(ValueError, "source changed"):
                verifier.check_run(root, registry)
            exe[18] = 0
            publish(native.source_hashes())
            with self.assertRaisesRegex(ValueError, "ARM64"):
                verifier.check_run(root, registry)

    def test_reject_unbound_calibration(self):
        with self.assertRaises(ValueError):
            pair.headers(b"<Fake/>", b"{}", 0)

    def test_fresh_camera_paths(self):
        with self.assertRaises(ValueError):
            pair.run_root("../escape")
        root = pair.run_root("check")
        self.assertEqual(root.parent, ROOT / "out/camera")
        files = pair.locations(root, "check")
        self.assertEqual(files.keys(), pair.TARGETS.keys())
        self.assertTrue(all(p.is_relative_to(root) for p in files.values()))

    def test_private_link_input_pin(self):
        with self.assertRaises(ValueError):
            pair.backend.verified(Path(__file__), "0" * 64)

    def test_members_are_disjoint(self):
        paths = [p for lane in verifier.LANES.values() for p in lane]
        self.assertEqual(len(paths), len(set(paths)))
        self.assertFalse(any(p.startswith("/") or ".." in p.split("/") for p in paths))

    def test_config_preconditions(self):
        for data in (b"", b"key key"):
            with self.assertRaises(ValueError):
                config.replace(data, b"key", b"value")
        with self.assertRaises(ValueError):
            config.properties(b"\npersist.sys.usb.config=none\n")
        with self.assertRaises(ValueError):
            config.tracker(b"")

    def test_policy_fragments(self):
        fragments = {f"vrx_{p}.cil" for p in config.POLICY_ORDER if p != "world_v274"}
        self.assertEqual(fragments, {p.name for p in (config.HERE / "policy").glob("*.cil")})
        self.assertEqual(len(fragments), len(config.POLICY_ORDER) - 1)
        self.assertLess(config.POLICY_ORDER.index("meta_camera_service"),
                        config.POLICY_ORDER.index("color_passthrough_v357"))

    def test_native_inputs_fail_closed(self):
        with self.assertRaisesRegex(ValueError, "Unexpected original charger"):
            native.charger(b"unverified", b"{}")
        for function in (native.spacing, imu_profile.compose_qvr_imu_axes):
            with self.assertRaises(ValueError):
                function(b"unverified")
        with self.assertRaises(ValueError):
            native.verify_outputs({})

    def test_no_nonfinite_calibration(self):
        for vector in ([0, 1], [0, 1, float("nan")], [0, 1, float("inf")]):
            with self.assertRaises(ValueError):
                imu_profile.finite_vector(vector, 3, "test")

    def test_receipt_checks_bytes_and_set(self):
        pin = sha256(b"x").hexdigest()
        registry = {"lane": {"file": pin}}
        (ROOT / "out").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=ROOT / "out") as temp:
            root = Path(temp)
            lane = root / "lane"
            lane.mkdir()
            path = lane / "file"
            path.write_bytes(b"x")
            receipt = lane / "receipt.json"
            receipt.write_text(json.dumps({"members": {"file": {"bytes": 1, "sha256": pin}}}), "utf-8")
            self.assertEqual(verifier.check_run(root, registry), {"file": path})
            path.write_bytes(b"y")
            with self.assertRaises(ValueError):
                verifier.check_run(root, registry)
            receipt.write_text('{"members":{}}', "utf-8")
            with self.assertRaises(ValueError):
                verifier.check_run(root, registry)


if __name__ == "__main__":
    unittest.main()
