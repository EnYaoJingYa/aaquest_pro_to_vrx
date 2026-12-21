"""Independent invariants for the source-only SYSTEM_EXT_B assembly."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_system_ext_b as writer


class ControllerPromptTests(unittest.TestCase):
    def test_setup_preserves_unrelated_translations_and_replaces_both_buttons(self):
        from zipfile import ZipFile
        p = writer.controller_prompts
        apk = writer.ROOT / "inputs/quest_pro_v74/filesystem/system_ext" / p.target_apk(p.NUX).lstrip("/")
        with ZipFile(apk) as z:
            for locale, filename in p.LOCALES.items():
                with self.subTest(locale=locale):
                    data = z.read("r/" + filename + ".json")
                    before = json.loads(data)
                    after = json.loads(p.setup_dictionary(data, locale))
                    other = set(before) - p.GUIDE.keys()
                    self.assertTrue(other)
                    self.assertEqual(set(after), other | p.GUIDE.keys())
                    self.assertTrue(all(before[k] == after[k] for k in other))
                    for key, button in (("1meMf0", "X"), ("3z3Cnj", "B")):
                        msg = json.loads(after[key])
                        self.assertEqual(msg["__lvl"], 1)
                        self.assertIn(button, msg["*"])
                        self.assertNotIn("{=", msg["*"])
                    del before["1meMf0"]
                    with self.assertRaises(KeyError):
                        p.setup_dictionary(json.dumps(before), locale)

    def test_distinct_wake_locate_and_pair_instructions(self):
        p = writer.controller_prompts
        self.assertNotEqual(p.glyph(True), p.glyph(False))
        self.assertIn("X", p.SETTINGS["settings_controllers_controller_pairing_subtitle"][0])
        self.assertIn("任意按键", p.WAKE[0])
        self.assertIn("any button", p.WAKE[1])
        for key in ("controller_disconnected_text", "dual_controller_disconnected_text_single",
                    "dual_controller_disconnected_text_both", "third_party_controller_disconnected_text"):
            self.assertEqual(p.NOTIFICATIONS[key], p.WAKE)
        self.assertEqual(p.SETTINGS["quick_settings_controller_not_connected_tooltip"], p.WAKE)
        self.assertEqual(p.GUIDE["1TlO4u"], p.WAKE)
        for message in (*p.WAKE, *p.FOLLOW):
            self.assertNotRegex(message.lower(), r"长按|配对|按住|hold|pair")
        for side in ("both", "left", "right"):
            self.assertEqual(p.NOTIFICATIONS[f"dual_controller_{side}_controller_not_tracking_text"],
                             p.FOLLOW)
        self.assertNotIn("Guardian", p.TARGETS)


class LayoutTests(unittest.TestCase):
    def test_quest_ring_resources_in_s1154_grip(self):
        models = writer.controller_models
        ring = models.ring
        assets = list(models.inputs())
        self.assertEqual({name for name, _, _ in assets}, {
            f"{profile}_{side}_controller_glb" for side in ("left", "right")
            for profile in ("jedi", "lcon", "default")})
        for name, original, target in assets:
            with self.subTest(name=name):
                result = ring.register(original, target)
                report = ring.verify(original, result, target)
                self.assertLess(report["after"]["center_mm"], 0.15)
                self.assertLess(report["after"]["angle_deg"], 0.01)
                doc, buf = ring.unpack(result)
                node, points = ring.body(doc, buf)
                # Test physical contact independently of the refitted circle.
                height = min(ring.dot(target.normal, p) for p in points)
                self.assertAlmostEqual(height, ring.dot(target.normal, target.center), delta=0.0001)
                if name.startswith("jedi_"):
                    self.assertTrue(18 < report["before"]["angle_deg"] < 19)
                    self.assertTrue(26 < report["before"]["center_mm"] < 33)
                    self.assertLess(report["radius_mm"], report["s1154_radius_mm"])
                    self.assertEqual(node["rotation"][1] > 0, "left" in name)

    def test_controller_model_rejects_broken_skin_or_moved_grip(self):
        models = writer.controller_models
        ring = models.ring
        _, original, target = next(models.inputs())
        with self.assertRaises(ValueError):
            ring.register(original[:-1], target)
        data = ring.register(original, target)
        with self.assertRaisesRegex(ValueError, "outside grip"):
            ring.verify(original, data[:-1] + bytes([data[-1] ^ 1]), target)
        doc, buf = ring.unpack(data)
        node, _ = ring.body(doc, buf)
        node["translation"][1] += 0.01
        with self.assertRaisesRegex(ValueError, "outside tolerance"):
            ring.verify(original, ring.pack(doc, buf), target)

    def test_headset_mr_button(self):
        def keymap(path):
            return {int(line.split()[1]): line.split()[2] for line in path.read_text().splitlines()
                    if line.startswith("key ")}
        stock = writer.ROOT / "inputs"
        vrx = keymap(stock / "vrx_1154/filesystem/system/system/usr/keylayout/gpio-keys.kl")
        quest = keymap(stock / "quest3_v74/filesystem/odm/usr/keylayout/gpio-keys.kl")
        self.assertEqual(vrx[249], "SEE_THROUGH")
        self.assertEqual(quest[227], "TV_INPUT")
        with tempfile.TemporaryDirectory(dir=writer.OUT.parent) as tmp:
            directory = Path(tmp)
            batch = writer.install_keys(directory)
            self.assertEqual(keymap(directory / "gpio.kl"),
                             {114: vrx[114], 115: vrx[115], 249: quest[227]})
            i = batch.index("write gpio.kl gpio-keys.kl")
            self.assertEqual(batch[i - 1], "cd /usr/keylayout")
            self.assertEqual(batch[i + 1], "cd /")
            self.assertEqual((directory / "gpio.label").read_bytes(), b"u:object_r:system_file:s0\0")
            self.assertNotIn("Generic.kl", " ".join(batch))

    def test_guardian_loads_stock_embedded_library(self):
        info = writer.plan()
        for section in ("members", "inplace", "remove", "rmdir"):
            self.assertFalse(any("Guardian" in path for path in info[section]))
        with writer.QUEST.open("rb") as stream:
            writer.verify_stock_guardian(writer.Volume(stream))

    def test_ring_basis_matches_s1154_native_prediction(self):
        # Use actual S1154 code with three unit translations, not a
        # reimplementation of the packaged column order. Default IMU angle.
        from zipfile import ZipFile
        import struct
        from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
        import unicorn.arm64_const as reg
        plugin = writer.ROOT / ("inputs/vrx_1154/filesystem/system_ext/priv-app/"
                                "ScHandShankOpenxrPlugin/ScHandShankOpenxrPlugin.apk")
        with ZipFile(plugin) as archive:
            client = archive.read("lib/arm64-v8a/libsctrlclient.so")
            predictor = archive.read("lib/arm64-v8a/libprediction.so")
        axes = ((1., 0., 0.), (0., 0., -1.), (0., 1., 0.))
        for j, expected in enumerate(axes):
            vm = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
            vm.mem_map(0, 0x200000)
            vm.mem_write(0, client)
            native = [float(i % 5 == 0) for i in range(16)]
            native[12+j] = 1.
            # Start at the raw slot payload. Pose::from_pose_info copies
            # floats 4..6 to the translation before to_qvr_pose. Skip the
            # lock/unlock pair in this isolated single-threaded replay.
            raw = [1., 0., 0., 0., *native[12:15]]
            vm.mem_write(0x114000, struct.pack("<7f", *raw))
            vm.reg_write(reg.UC_ARM64_REG_X19, 0x100000)
            vm.reg_write(reg.UC_ARM64_REG_X20, 0x114000)
            vm.emu_start(0x7dfc8, 0x7e114, count=120)
            self.assertEqual(vm.reg_read(reg.UC_ARM64_REG_PC), 0x7e114)
            self.assertEqual(struct.unpack("<3f", vm.mem_read(0x100080, 12)), tuple(native[12:15]))
            vm.mem_write(0x10008c, struct.pack("<f", 1.))
            vm.reg_write(reg.UC_ARM64_REG_SP, 0x180000)
            vm.reg_write(reg.UC_ARM64_REG_X0, 0x100000)
            vm.reg_write(reg.UC_ARM64_REG_X1, 0x110000)
            vm.reg_write(reg.UC_ARM64_REG_X2, 1)
            vm.reg_write(reg.UC_ARM64_REG_LR, 0x120000)
            vm.emu_start(0x7dba0, 0x120000, count=200)  # Pose::to_qvr_pose
            self.assertEqual(vm.reg_read(reg.UC_ARM64_REG_PC), 0x120000)
            vm.mem_write(0, predictor)
            vm.emu_start(0x1330, 0x13a4, count=100)  # static transforms
            vm.reg_write(reg.UC_ARM64_REG_X29, 0x110090)
            vm.reg_write(reg.UC_ARM64_REG_X24, 0x110000)
            vm.reg_write(reg.UC_ARM64_REG_X23, 0x180028)
            vm.emu_start(0x1eb8, 0x2010, count=300)  # getPoseWithPrediction
            self.assertEqual(vm.reg_read(reg.UC_ARM64_REG_PC), 0x2010)
            out = struct.unpack("<16f", vm.mem_read(0x180050, 64))
            self.assertEqual(out[:12], tuple(native[:12]))
            self.assertEqual(out[12:15], expected)

    def test_no_other_device_keys(self):
        with tempfile.TemporaryDirectory(dir=writer.OUT.parent) as tmp:
            folder = Path(tmp)
            altered = folder / "wrong.kl"
            altered.write_bytes(writer.KEY_SOURCE.read_bytes() + b"key 116 POWER\n")
            with patch.object(writer, "KEY_SOURCE", altered), self.assertRaises((ValueError, RuntimeError)):
                writer.install_keys(folder)

    def test_current_member_inventory(self):
        info = writer.plan()
        dynamic = {"/" + p for p in writer.sources.SERVICE_OUTPUTS}
        self.assertTrue(all(path in dynamic and pin is None for path, pin in info["inplace"].items()))
        self.assertEqual({k for k,v in info["members"].items() if v.get("source_receipt")},
                         {writer.IMU, writer.SERVICE, writer.CAMERA, writer.CAMERA_SERVICE,
                          "/bin/vrx-controller-scaffold", "/" + writer.sources.POSE}
                         | (dynamic - set(info["inplace"])))
        dirs = {k for k,v in info["members"].items() if v["mode"].startswith("0o4")}
        self.assertEqual(dirs, {"/priv-app/xrcbservice", "/overlay", "/lib64/vrx_qxr",
                                "/app/VrxControllerPairing"})
        self.assertEqual(len(info["members"]) - len(dirs) + len(info["inplace"]), 60)
        self.assertTrue(set(info["inplace"]).isdisjoint(info["remove"]))
        self.assertIn(writer.UPDATER, info["remove"])
        for path, pin in writer.sources.LANES["system-ext-config"].items():
            self.assertEqual(info["members"]["/" + path]["sha256"], pin)

    def test_qxr_camera_endpoint_can_release_its_borrowed_socket(self):
        policy = writer.ROOT / "src/system_ext/config/policy/vrx_meta_camera_service.cil"
        sockets = [line.strip() for line in policy.read_text("utf8").splitlines()
                   if line.startswith("(allow vrx_meta_camera_hal vrx_qxr_client (unix_stream_socket")]
        self.assertEqual(sockets, [
            "(allow vrx_meta_camera_hal vrx_qxr_client (unix_stream_socket (read write shutdown)))"])

    def test_no_shared_unlink(self):
        inode = SimpleNamespace(has_extents=True, extents=[SimpleNamespace(ee_start=5497, len=1)])
        with self.assertRaisesRegex(RuntimeError, "Unsafe unlink"):
            writer.schedule(None, SimpleNamespace(inode_at=lambda _: inode), writer.plan(), {})

    def test_no_shared_removal_on_wrong_source(self):
        volume = SimpleNamespace(block_size=4096, superblock=SimpleNamespace(
            s_feature_ro_compat=SimpleNamespace(value=0x4000)), inode_at=lambda path: SimpleNamespace(offset=0))
        with self.assertRaisesRegex(RuntimeError, "Updater extent"):
            writer.detach(io.BytesIO(bytes(256)), volume)

    def test_no_writes_on_length_mismatch(self):
        volume = SimpleNamespace(inode_at=lambda path: SimpleNamespace(i_size=10))
        with self.assertRaisesRegex(RuntimeError, "length differs"):
            writer.write_inplace(io.BytesIO(), volume, "/bin/mrsystemservice", b"short")

    def test_shared_block_guard(self):
        extent = SimpleNamespace(ee_block=0, ee_start=5497, len=1, is_initialized=True)
        inode = SimpleNamespace(i_size=3, open=lambda: io.BytesIO(b"old"), extents=[extent])
        volume = SimpleNamespace(inode_at=lambda path: inode)
        with self.assertRaisesRegex(RuntimeError, "Invalid in-place"):
            writer.write_inplace(io.BytesIO(), volume, "/bad", b"new")

    def test_reject_changed_plan(self):
        with patch.object(writer, "LAYOUT", "0" * 64):
            with self.assertRaisesRegex(RuntimeError, "Layout recipe changed"):
                writer.plan()

if __name__ == "__main__":
    unittest.main()
