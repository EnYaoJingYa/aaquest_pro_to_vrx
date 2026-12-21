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

    def test_guardian_dispatch_preserves_runtime_decision(self):
        from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
        from unicorn.arm64_const import UC_ARM64_REG_PC, UC_ARM64_REG_W0
        from zipfile import ZipFile

        g = writer.guardian
        apk = writer.ROOT / "inputs/quest_pro_v74/filesystem/system_ext" / g.APK.lstrip("/")
        with ZipFile(apk) as archive:
            stock = archive.read("lib/arm64-v8a/libguardian.so")
        built = g.build(apk.read_bytes())
        end = 0
        for start, length in ((0x19c1d4, 4), (0x19c548, 4), (0x19c6e8, 32), (0x19c940, 4),
                              (0x19ca04, 64), (g.FLOOR, 48),
                              *((pc, 4) for pc, _, _ in g.STATIONARY_EDITS),
                              (g.CHECK, 4), (g.RAW, 4), (g.CONTACT, 220)):
            self.assertEqual(stock[end:start], built[end:start])
            self.assertNotEqual(stock[start:start+length], built[start:start+length])
            end = start + length
        self.assertEqual(stock[end:], built[end:])
        with self.assertRaises(ValueError):
            g.build(apk.read_bytes()[:-1])
        for code, model in ((stock, 6), (built, 3)):
            vm = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
            page = g.CHECK & ~4095
            vm.mem_map(page, 4096)
            vm.mem_write(page, code[page:page + 4096])
            # Stop at the unchanged virtual call. Resume after the call
            # with each possible decision from AllowMRVRSwitching.
            for kind in range(9):
                vm.reg_write(UC_ARM64_REG_W0, kind)
                vm.emu_start(g.CHECK, 0x23FAF4, count=2)
                self.assertEqual(vm.reg_read(UC_ARM64_REG_PC),
                                 0x23FAF4 if kind == model else 0x23FB64)
            for allowed in (0, 1):
                vm.reg_write(UC_ARM64_REG_W0, allowed)
                vm.emu_start(0x23FB04, 0x23FB08, count=1)
                self.assertEqual(vm.reg_read(UC_ARM64_REG_PC),
                                 0x23FB08 if allowed else 0x23FB64)

    def test_roomscale_paint_fills_enclosed_cells_and_preserves_open_gaps(self):
        """Replay the v74 brush and flood fill, upstream of polygon validation."""
        from struct import pack
        from zipfile import ZipFile
        from unicorn import Uc, UC_ARCH_ARM64, UC_HOOK_CODE, UC_MODE_ARM
        import unicorn.arm64_const as reg

        g = writer.guardian
        apk = writer.ROOT / "inputs/quest_pro_v74/filesystem/system_ext" / g.APK.lstrip("/")
        with ZipFile(apk) as archive:
            stock = archive.read("lib/arm64-v8a/libguardian.so")
        adapted = g.build(apk.read_bytes())

        def replay(code, strokes):
            # GuardianRoomscalePaintingHelper with an identity floor transform.
            # Supply already projected XZ points. Each stroke starts a new pen
            # path on the same canvas. No tracking, trigger or UI simulation.
            vm = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
            helper, grid, stack = 0x620000, 0x700000, 0x6ff000
            vm.mem_map(0x600000, 0x200000)
            for page in (0x410000, 0x4f2000):
                vm.mem_map(page, 4096)
                vm.mem_write(page, code[page:page + 4096])
            vm.mem_map(0x59f000, 4096)
            vm.mem_write(0x59f930, bytes.fromhex("00008052c0035fd6"))  # ATrace_isEnabled = 0
            vm.reg_write(reg.UC_ARM64_REG_TPIDR_EL0, 0x600000)
            vm.mem_write(helper + 0x50, pack("<Q4f", grid, 0, 0, 0, 1))
            vm.mem_write(helper + 0x7d, b"\x01")  # valid floor hit
            vm.mem_write(grid + 0xa0000, code[0x5ccb0:0x5ccc0] + b"\x01")  # initial bounds

            # Skip downstream contour publication and service calls only.
            # Keep the native stores of the preceding point for interpolation.
            def skip_publish(machine, pc, size, resume):
                machine.reg_write(reg.UC_ARM64_REG_PC, resume)

            for start, resume in ((0x410450, 0x4104b0), (0x410a3c, 0x410a9c)):
                vm.hook_add(UC_HOOK_CODE, skip_publish, resume, begin=start, end=start)
            for stroke in strokes:
                for index, (x, z) in enumerate(stroke):
                    vm.mem_write(helper + 0x9c, pack("<3f", x, 0, z))
                    vm.reg_write(reg.UC_ARM64_REG_SP, stack)
                    vm.reg_write(reg.UC_ARM64_REG_X0, helper)
                    start, end = (0x410258, 0x4104bc) if index == 0 else (0x4107ac, 0x410ab4)
                    vm.emu_start(start, end, count=4_000_000)
                    self.assertEqual(vm.reg_read(reg.UC_ARM64_REG_PC), end)
            return vm.mem_read(grid, 256 * 256)

        path = [(-1, 0), (-1, -1), (1, -1), (1, 1), (-1, 1)]
        opened = path + [(-1, 0.2)]
        cases = [
            ("closed", [path + [path[0]]], 255),
            ("small gap", [path + [(-1, 0.1)]], 255),
            ("open", [opened], 0),
            ("separate strokes", [path[:3], path[3:] + [path[0]]], 0),
            ("overlapping repair", [opened, [(-1, 0.25), (-1, -0.05)]], 255),
        ]
        for name, strokes, center in cases:
            with self.subTest(name=name):
                expected = replay(stock, strokes)
                self.assertEqual(expected[128 * 256 + 128], center)
                self.assertEqual(expected[128 * 256 + 152], 255)  # painted right edge
                self.assertEqual(expected[0], 0)
                self.assertEqual(replay(adapted, strokes), expected)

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

    def test_ring_replay_projects_each_aim_pose_and_rejects_missing_contact(self):
        import math
        import struct
        from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
        import unicorn.arm64_const as reg
        g = writer.guardian
        apk = writer.ROOT / "inputs/quest_pro_v74/filesystem/system_ext" / g.APK.lstrip("/")
        built = g.build(apk.read_bytes())
        rings = g.ring_vertices(g.SCTRL_CONFIG.read_bytes())
        self.assertEqual(tuple(map(len, rings)), (7, 7))
        with self.assertRaises(ValueError):
            g.ring_vertices(g.SCTRL_CONFIG.read_bytes() + b" ")

        vm = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        for addr in (0x19c000, 0x4e6000, 0x4e7000):
            vm.mem_map(addr, 4096)
            vm.mem_write(addr, built[addr:addr+4096])
        vm.mem_map(0x10000, 4096)
        sp = 0x10800
        vm.reg_write(reg.UC_ARM64_REG_SP, sp)
        vm.reg_write(reg.UC_ARM64_REG_X29, 0x10100)
        vm.reg_write(reg.UC_ARM64_REG_X19, sp)
        vm.reg_write(reg.UC_ARM64_REG_X11, 0x10200)
        vm.mem_write(0x10108, struct.pack("<Q", g.CONTACT))
        # A missing controller must go to v74's invalid result.
        vm.mem_write(sp, bytes(32))
        vm.emu_start(g.CONTACT, 0x4e7150, count=5)
        self.assertEqual(vm.reg_read(reg.UC_ARM64_REG_PC), 0x4e7150)
        for side, points in enumerate(rings):
            vm.reg_write(reg.UC_ARM64_REG_X10, 0x10200 + 56 * side)
            vm.emu_start(g.RAW, 0x4e682c, count=15)
            self.assertEqual(vm.reg_read(reg.UC_ARM64_REG_PC), 0x4e682c)
            self.assertEqual(vm.mem_read(sp+28, 2), bytes([1, 1+56*side]))
            for q in [(0., 0., 0., 1.), (0., 0., 1., 0.), (.5, .5, .5, .5),
                      (-.5, .5, .5, .5), (math.sin(-1.17), 0., 0., math.cos(-1.17))]:
                x, y, z, w = q
                up = (2*(x*y+z*w), 1-2*(x*x+z*z), 2*(y*z-x*w))
                expected = -.826 + min(sum(a*b for a, b in zip(up, point)) for point in points)
                # The independent body reference above stays fixed. The located
                # S1154 ray starts five millimetres along body X for either hand.
                vm.mem_write(sp, struct.pack("<7f", *q, 0., -.826 + .005 * up[0], 0.))
                vm.emu_start(g.CONTACT, 0x4e7160, count=180)
                self.assertEqual(vm.reg_read(reg.UC_ARM64_REG_PC), 0x4e7160)
                height, = struct.unpack("<f", struct.pack("<I", vm.reg_read(reg.UC_ARM64_REG_S0)))
                self.assertAlmostEqual(height, expected, delta=math.sqrt(3)/2048 + 1e-6)

    def test_floor_handoff_uses_the_confirmed_sample_without_rereading_the_map(self):
        import struct
        from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
        import unicorn.arm64_const as reg

        g = writer.guardian
        apk = writer.ROOT / "inputs/quest_pro_v74/filesystem/system_ext" / g.APK.lstrip("/")
        built = g.build(apk.read_bytes())
        for flag in (0, 1):
            for valid, height, send in [(0, -0.8, False), (1, float("nan"), False),
                                        (1, float("inf"), False), (1, -0.868806, True),
                                        (1, 0.0, True), (1, 0.127, True)]:
                vm = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
                vm.mem_map(0x19c000, 4096)
                vm.mem_write(0x19c000, built[0x19c000:0x19d000])
                vm.mem_map(0x10000, 0x4000)
                vm.mem_write(0x101a8, bytes([valid]))
                vm.mem_write(0x10140, struct.pack("<Q", 0x11000))
                vm.mem_write(0x11000, struct.pack("<Q", 0x12000))
                vm.mem_write(0x121d0, struct.pack("<Q", 0x13000))
                vm.reg_write(reg.UC_ARM64_REG_X20, 0x10000)
                vm.reg_write(reg.UC_ARM64_REG_W0, flag)
                raw = struct.unpack("<I", struct.pack("<f", height))[0]
                vm.reg_write(reg.UC_ARM64_REG_S8, raw)
                stop = 0x13000 if send else 0x19c718
                vm.emu_start(0x19c6e8, stop, count=12)
                self.assertEqual(vm.reg_read(reg.UC_ARM64_REG_PC), stop)
                if send:
                    self.assertEqual(vm.reg_read(reg.UC_ARM64_REG_X0), 0x11000)
                    self.assertEqual(vm.reg_read(reg.UC_ARM64_REG_X1), raw | (1 << 32))
                    self.assertEqual(vm.reg_read(reg.UC_ARM64_REG_LR), 0x19c718)

    def test_guardian_manual_floor_callback(self):
        """Execute v74's actual callback with optional heights and a mock preview."""
        import struct
        from zipfile import ZipFile
        from unicorn import UC_ARCH_ARM64, UC_MODE_ARM, UC_HOOK_CODE, Uc
        import unicorn.arm64_const as reg

        g = writer.guardian
        store = writer.ROOT / "inputs"
        name = "filesystem/system_ext" + g.APK
        apk = store / "quest_pro_v74" / name
        with ZipFile(apk) as src, ZipFile(store / "quest3_v74" / name) as q3:
            lib = "lib/arm64-v8a/libguardian.so"
            stock = src.read(lib)
            self.assertEqual(stock, q3.read(lib))
        built = g.build(apk.read_bytes())
        bad = bytearray(stock)
        bad[g.FLOOR] ^= 1
        with self.assertRaises(ValueError):
            g.manual_floor(bad)

        # Execute both re-arm paths, explicit confirmation and nonmatching
        # message dispatch against the installed ARM64 code.
        for site in (0x19c548, 0x19c940):
            vm = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
            vm.mem_map(0x19c000, 4096)
            vm.mem_write(0x19c000, built[0x19c000:0x19d000])
            vm.mem_map(0x10000, 0x2000)
            vm.mem_write(0x10008, struct.pack("<Q", 0x11000))
            vm.reg_write(reg.UC_ARM64_REG_X19, 0x10000)
            vm.reg_write(reg.UC_ARM64_REG_X20, 0x11000)
            vm.mem_write(0x111a8, b"\1")
            vm.emu_start(site, site+4, count=8)
            self.assertEqual(vm.reg_read(reg.UC_ARM64_REG_PC), site+4)
            self.assertEqual(vm.mem_read(0x111a8, 1), b"\0")
            for valid, compare, target in ((0, 0, 0x19c888), (1, 0, 0x19c338),
                                            (0, 1, 0x19c1d8), (1, 1, 0x19c1d8)):
                vm.mem_write(0x111a8, bytes([valid]))
                vm.reg_write(reg.UC_ARM64_REG_W0, compare)
                vm.emu_start(0x19c1d4, target, count=5)
                self.assertEqual(vm.reg_read(reg.UC_ARM64_REG_PC), target)
            vm.emu_start(0x19ca04, 0x19ca44, count=1)
            self.assertEqual(vm.reg_read(reg.UC_ARM64_REG_PC), 0x19ca44)

        def replay(code, samples):
            vm = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
            vm.mem_map(0x19c000, 4096)
            vm.mem_write(0x19c000, code[0x19c000:0x19d000])
            vm.mem_map(0x10000, 0x10000)
            def put(address, value):
                vm.mem_write(address, struct.pack("<Q", value))
            put(0x10008, 0x11000)  # callback parent
            put(0x10010, 0x12000)
            put(0x10018, 0x12001)
            put(0x10020, 0x12002)
            put(0x11140, 0x13000)
            put(0x13000, 0x14000)
            put(0x14210, 0x16004)
            put(0x14218, 0x16008)
            put(0x15000, 0x14000)
            put(0x14058, 0x16000)
            vm.mem_write(0x16000, struct.pack("<I", 0xd65f03c0) * 3)
            preview = [-1.67]

            def callback(cpu, pc, size, unused):
                if pc == 0x16000:
                    cpu.reg_write(reg.UC_ARM64_REG_X0, optional)
                elif pc == 0x16004:
                    cpu.reg_write(reg.UC_ARM64_REG_S0, bits(preview[-1]))
                else:
                    value = cpu.reg_read(reg.UC_ARM64_REG_S0)
                    preview.append(struct.unpack("<f", struct.pack("<I", value))[0])

            def bits(f):
                return struct.unpack("<I", struct.pack("<f", f))[0]

            vm.hook_add(UC_HOOK_CODE, callback, begin=0x16000, end=0x16008)
            for height, adjust in samples:
                optional = 0 if height is None else bits(height) | 1 << 32
                vm.mem_write(0x12000, bytes([adjust > 0, adjust < 0, 0]))
                vm.reg_write(reg.UC_ARM64_REG_X0, 0x10000)
                vm.reg_write(reg.UC_ARM64_REG_X1, 0x15000)
                vm.reg_write(reg.UC_ARM64_REG_SP, 0x1f000)
                vm.reg_write(reg.UC_ARM64_REG_LR, 0x17000)
                vm.emu_start(0x19ccd4, 0x17000, count=100)
                self.assertEqual(vm.reg_read(reg.UC_ARM64_REG_PC), 0x17000)
            return [round(v, 4) for v in preview]

        sweep = [(-0.45, 0), (-0.3, 0), (-1.48, 0), (None, 0), (-0.8, 0)]
        self.assertEqual(replay(stock, sweep), [-1.67])
        invalid = [(v, 0) for v in (None, float("nan"), float("inf"), -float("inf"))]
        self.assertEqual(replay(built, invalid), [-1.67])
        self.assertEqual(replay(built, invalid + sweep), [-1.67, -0.45, -1.48])
        adjustments = [(-1.8, 0), (-1.7, 1), (-1.7, -1)]
        self.assertEqual(replay(built, adjustments), replay(stock, adjustments))
        self.assertEqual(len(replay(built, adjustments)), 4)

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
                                "/app/VrxPoseGatewayV7"})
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
