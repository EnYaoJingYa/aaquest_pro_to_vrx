"""Independent invariants for the source-only SYSTEM_EXT_B assembly."""

from __future__ import annotations

import io
import json
import math
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_system_ext_b as writer


def map_boundary_page(vm, code):
    """Map the added RX segment from the actual ELF headers."""
    import struct
    from unicorn import UC_PROT_EXEC, UC_PROT_READ
    table, = struct.unpack_from("<Q", code, 32)
    if table == 64:
        return
    entry = struct.Struct("<II6Q")
    kind, flags, start, va, _, size, memory, align = entry.unpack_from(code, table+4*entry.size)
    if (kind, flags, start, memory, align) != (1, 5, table, size, 4096) or va % align or size >= align:
        raise ValueError("bad Guardian executable segment")
    vm.mem_map(va, align, UC_PROT_READ | UC_PROT_EXEC)
    vm.mem_write(va, code[start:start+size])
    # The real PLT requires Android. Default to tracing off and permit
    # individual cases to replace this stand-in with an enabled logger.
    if not any(lo <= 0x5a03f0 <= hi for lo, hi, _ in vm.mem_regions()):
        vm.mem_map(0x5a0000, 4096)
    vm.mem_write(0x5a03f0, struct.pack("<II", 0x52800000, 0xd65f03c0))


def extract_contours(vm, code, grid, stack):
    """Run v74 contour extraction on the final grid, including its 16 tile cases."""
    from struct import pack, unpack, iter_unpack
    from unicorn import UC_HOOK_CODE
    import unicorn.arm64_const as reg

    for page in (0x5c000, 0x176000, 0x4f3000, 0x4f4000, 0x5a0000):
        if not any(lo <= page <= hi for lo, hi, _ in vm.mem_regions()):
            vm.mem_map(page, 4096)
        vm.mem_write(page, code[page:page+4096])
    vm.mem_map(0x5d3000, 4096)
    vm.mem_write(0x5d3000, code[0x5d2000:0x5d3000])
    heap = 0x800000
    vm.mem_map(heap, 0x200000)

    def library(cpu, address, size, unused):
        nonlocal heap
        n = cpu.reg_read(reg.UC_ARM64_REG_X0)
        if address == 0x5a0c70:  # operator new
            cpu.reg_write(reg.UC_ARM64_REG_X0, heap)
            heap += (n+15) & ~15
            assert heap <= 0xa00000
        elif address == 0x59fab0:  # next_prime for libc++ unordered_map
            n = max(2, n)
            while any(n % d == 0 for d in range(2, math.isqrt(n)+1)):
                n += 1
            cpu.reg_write(reg.UC_ARM64_REG_X0, n)
        elif address == 0x5a0f60:  # memmove
            source = cpu.reg_read(reg.UC_ARM64_REG_X1)
            count = cpu.reg_read(reg.UC_ARM64_REG_X2)
            cpu.mem_write(n, bytes(cpu.mem_read(source, count)))

    for address in (0x5a0c70, 0x5a0c40, 0x59fab0, 0x5a0f60):
        vm.mem_write(address, pack("<I", 0xd65f03c0))
        vm.hook_add(UC_HOOK_CODE, library, begin=address, end=address)
    vm.reg_write(reg.UC_ARM64_REG_SP, stack)
    vm.reg_write(reg.UC_ARM64_REG_X22, 0x600100)  # scratch, keep actual ink bounds
    vm.emu_start(0x4102c4, 0x410344, count=100000)
    assert vm.reg_read(reg.UC_ARM64_REG_PC) == 0x410344
    result, stop = 0x601000, 0x602000
    bounds = unpack("<4I", vm.mem_read(grid+0xa0000, 16))
    for i, arg in enumerate((grid, *bounds, 256, 256, result)):
        vm.reg_write(reg.UC_ARM64_REG_X0+i, arg)
    vm.reg_write(reg.UC_ARM64_REG_LR, stop)
    vm.emu_start(0x4f3b68, stop, count=4000000)
    assert vm.reg_read(reg.UC_ARM64_REG_PC) == stop
    start, end = unpack("<2Q", vm.mem_read(result, 16))
    contours = []
    for i in range(start, end, 24):
        a, b = unpack("<2Q", vm.mem_read(i, 16))
        contours.append(list(iter_unpack("<2f", vm.mem_read(a, b-a))))
    return contours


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
        self.assertIn("2 秒", p.NOTIFICATIONS["controller_disconnected_text"][0])
        for side in ("both", "left", "right"):
            self.assertEqual(p.NOTIFICATIONS[f"dual_controller_{side}_controller_not_tracking_text"],
                             p.FOLLOW)
        self.assertNotIn("配对", p.GUARDIAN["guardian_surface_creation_controllers_req_body"][0])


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
        changes = [(32, 8), (56, 2), (0x19c1d4, 4), (0x19c548, 4), (0x19c6e8, 32),
                   (0x19c940, 4), (0x19ca04, 40), (g.FLOOR, 48),
                   *((pc, 4) for pc, _, _ in g.STATIONARY_EDITS), (g.CHECK, 4),
                   *((pc, 4) for pc, _ in g.SITES),
                   *((pc+off, 4) for pc in g.ALLOCATIONS for off in (0, 12))]
        for start, length in sorted(changes):
            self.assertGreaterEqual(start, end)
            self.assertEqual(stock[end:start], built[end:start])
            self.assertNotEqual(stock[start:start+length], built[start:start+length])
            end = start + length
        self.assertEqual(stock[end:], built[end:len(stock)])
        self.assertEqual([i for i in range(g.EXTRA//4096)
                          if stock[i*4096:(i+1)*4096] != built[i*4096:(i+1)*4096]], list(g.CHANGED))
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
        """Replay v74 brush, flood fill and contour extraction before publication."""
        from struct import pack
        from zipfile import ZipFile
        from unicorn import Uc, UC_ARCH_ARM64, UC_HOOK_CODE, UC_MODE_ARM
        import unicorn.arm64_const as reg

        g = writer.guardian
        apk = writer.ROOT / "inputs/quest_pro_v74/filesystem/system_ext" / g.APK.lstrip("/")
        with ZipFile(apk) as archive:
            stock = archive.read("lib/arm64-v8a/libguardian.so")
        adapted = g.build(apk.read_bytes())

        def replay(code, strokes, events=None, *, contours=False):
            # GuardianRoomscalePaintingHelper with an identity floor transform.
            # Supply already projected XZ points. Each stroke starts a new pen
            # path on the same canvas. No tracking, trigger or UI simulation.
            vm = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
            helper, grid, stack = 0x620000, 0x700000, 0x6ff000
            vm.mem_map(0x600000, 0x200000)
            vm.mem_unmap(g.ADDRESS, 4096)
            map_boundary_page(vm, code)
            for page in (0x410000, 0x4f2000):
                vm.mem_map(page, 4096)
                vm.mem_write(page, code[page:page + 4096])
            vm.mem_map(0x59f000, 4096)
            vm.mem_write(0x59f930, bytes.fromhex("00008052c0035fd6"))  # ATrace_isEnabled = 0
            if events is not None:
                def trace(cpu, pc, size, unused):
                    if pc == 0x5a03f0:
                        self.assertEqual(cpu.mem_read(cpu.reg_read(reg.UC_ARM64_REG_X0), 18),
                                         b"log.tag.VrxCompat\0")
                        cpu.mem_write(cpu.reg_read(reg.UC_ARM64_REG_X1), b"D\0")
                        cpu.reg_write(reg.UC_ARM64_REG_X0, 1)
                    else:
                        events.append(bytes(cpu.mem_read(cpu.reg_read(reg.UC_ARM64_REG_X3), 32))
                                      .split(b"\0")[0].decode())
                        self.assertEqual(cpu.reg_read(reg.UC_ARM64_REG_W6), 0)
                    for register in (reg.UC_ARM64_REG_X1, reg.UC_ARM64_REG_X8, reg.UC_ARM64_REG_X9,
                                     reg.UC_ARM64_REG_X10, reg.UC_ARM64_REG_Q2):
                        cpu.reg_write(register, 0)
                for pc in (0x5a03f0, 0x59fe50):
                    vm.mem_write(pc, pack("<I", 0xd65f03c0))
                    vm.hook_add(UC_HOOK_CODE, trace, begin=pc, end=pc)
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
            for start, resume in ((0x4105c4, 0x4104bc), (0x410ad4, 0x410ab4)):
                vm.hook_add(UC_HOOK_CODE, skip_publish, resume, begin=start, end=start)
            for stroke in strokes:
                for index, point in enumerate(stroke):
                    vm.mem_write(helper + 0x7d, bytes([point is not None]))
                    if point is not None:
                        xyz = point if len(point) == 3 else (point[0], 0, point[1])
                        vm.mem_write(helper + 0x9c, pack("<3f", *xyz))
                    vm.reg_write(reg.UC_ARM64_REG_SP, stack)
                    vm.reg_write(reg.UC_ARM64_REG_X0, helper)
                    start, end = (0x410258, 0x4104bc) if index == 0 else (0x4107ac, 0x410ab4)
                    vm.emu_start(start, end, count=4_000_000)
                    self.assertEqual(vm.reg_read(reg.UC_ARM64_REG_PC), end)
            if contours:
                return extract_contours(vm, code, grid, stack)
            return vm.mem_read(grid, 256 * 256)

        def smooth(stroke):
            # Continuous movement in sub-brush time steps. A pair of samples
            # separated by a two-metre teleport is not a continuous edge.
            result = [stroke[0]]
            for (a, b), (x, z) in zip(stroke, stroke[1:]):
                steps = max(1, math.ceil(math.hypot(x-a, z-b) / .125))
                result.extend((a+(x-a)*i/steps, b+(z-b)*i/steps) for i in range(1, steps+1))
            return result

        path = [(-1, 0), (-1, -1), (1, -1), (1, 1), (-1, 1)]
        opened = path + [(-1, 0.2)]
        cases = [
            ("closed", [path + [path[0]]], 255),
            ("small gap", [path + [(-1, 0.1)]], 255),
            ("open", [opened], 0),
            ("overlapping repair", [opened, [(-1, 0.25), (-1, -0.05)]], 255),
        ]
        for name, strokes, center in cases:
            with self.subTest(name=name):
                strokes = list(map(smooth, strokes))
                expected = replay(stock, strokes)
                self.assertEqual(expected[128 * 256 + 128], center)
                self.assertEqual(expected[128 * 256 + 152], 255)
                self.assertEqual(expected[0], 0)
                self.assertEqual(replay(adapted, strokes), expected)

        initial = smooth(path[:3])
        original = replay(stock, [initial])
        remote = smooth(path[3:] + [path[0]])
        self.assertNotEqual(replay(stock, [initial, remote]), original)
        self.assertEqual(replay(adapted, [initial, remote]), original)
        self.assertEqual(replay(adapted, [initial + remote]), original)
        # A lost ray followed by a point outside the previous footprint
        # would otherwise be interpolated, even at a modest 24 cm gap.
        self.assertEqual(replay(adapted, [initial + [None, (1, -.76), (1, -.72)]]), original)
        self.assertNotEqual(replay(stock, [initial + [None, (1, -.76)]]), original)
        resumed = smooth(path[2:] + [path[0]])
        self.assertEqual(replay(adapted, [initial, remote, resumed]),
                         replay(stock, [initial, resumed]))
        self.assertEqual(replay(adapted, [initial + [None] + resumed])[128*256 + 128], 255)
        events = []
        self.assertEqual(replay(adapted, [initial + [None] + resumed, remote], events),
                         replay(stock, [initial, resumed]))
        self.assertEqual(events, ["stroke_start", "stroke_gap", "rejoin", "stroke_refused"])
        # Refuse wrong-plane points, non-finite coordinates, invalid first
        # samples, and attempts to start midway through a rejected stroke.
        for wrong in [[(1, .35, -.88)], [(math.inf, -1)], [(math.nan, -1)], [(9, -1)]]:
            self.assertEqual(replay(adapted, [initial + wrong]), original)
        self.assertEqual(replay(adapted, [[None, (1, 1)]]), bytes(256*256))
        self.assertEqual(replay(adapted, [initial, [(1, .15, -1), (1, 0)]]), original)

        # Test FinalizePoints too. An open stroke can have its own closed
        # outline but does not enclose the user at the centre of the grid.
        def contains_center(points):
            return sum((y > 0) != (v > 0) and x-y*(u-x)/(v-y) > 0
                       for (x, y), (u, v) in zip(points, points[1:]+points[:1])) % 2

        circle = [(.95*math.cos(i*math.pi/32), .95*math.sin(i*math.pi/32)) for i in range(65)]
        for strokes, inside in (([circle], True), ([smooth(opened)], False),
                                ([smooth(opened), smooth([(-1, .25), (-1, -.05)])], True)):
            outlines = replay(adapted, strokes, contours=True)
            self.assertEqual(outlines, replay(stock, strokes, contours=True))
            self.assertEqual(len(outlines), 1)
            self.assertEqual(contains_center(outlines[0]), inside)
        self.assertEqual(replay(adapted, [initial, remote], contours=True),
                         replay(stock, [initial], contours=True))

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
        map_boundary_page(vm, built)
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
        vm.emu_start(g.CONTACT, 0x4e7150, count=10)
        self.assertEqual(vm.reg_read(reg.UC_ARM64_REG_PC), 0x4e7150)
        for side, points in enumerate(rings):
            vm.reg_write(reg.UC_ARM64_REG_X10, 0x10200 + 56 * side)
            vm.mem_write(0x10200 + 56*side + 16, b"\x0f")
            vm.reg_write(reg.UC_ARM64_REG_Q1, 0x3f800000 << 96)
            vm.emu_start(g.RAW, 0x4e682c, count=50)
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

    def test_floor_and_roomscale_share_one_tracked_aim(self):
        """Run v74 from input-source selection through the manual preview and ray snapshot."""
        import struct
        from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
        import unicorn.arm64_const as reg
        g = writer.guardian
        apk = writer.ROOT / "inputs/quest_pro_v74/filesystem/system_ext" / g.APK.lstrip("/")
        code = g.build(apk.read_bytes())
        vm = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        map_boundary_page(vm, code)
        for page in (0x19c000, 0x410000, 0x411000, 0x4e6000, 0x4e7000,
                     0x28a000, 0x293000, 0x4f1000, 0x4f2000):
            vm.mem_map(page, 4096)
            vm.mem_write(page, code[page:page+4096])
        vm.mem_map(0x10000, 0x30000)
        sp, inp, view, stop = 0x3e000, 0x20000, 0x15000, 0x17000
        vm.reg_write(reg.UC_ARM64_REG_TPIDR_EL0, 0x30000)

        def put(addr, fmt, *vals):
            vm.mem_write(addr, struct.pack("<"+fmt, *vals))

        def run(begin, end=stop):
            vm.emu_start(begin, end, count=1800)
            self.assertEqual(vm.reg_read(reg.UC_ARM64_REG_PC), end)

        # No replayer, mutex calls are no-ops. Use the donor's actual
        # GuardianMapDataMgr preview, room and user-preference accessors.
        for addr in (0x5a0300, 0x5a0310):
            put(addr, "I", 0xd65f03c0)
        put(inp+0x28, "Q", 0x16000)
        put(0x16000, "Q", 0x16100)
        put(0x16140, "Q", 0x16200)
        put(0x16200, "II", 0x52800000, 0xd65f03c0)
        put(view, "QIIQ", 0x15100, 0x7f, 6, inp)
        put(0x15138, "Q", 0x4e6684)
        put(0x15150, "QQ", 0x4e6c48, 0x4e6d88)
        put(inp+0x105c, "I", 1)
        put(0x10008, "QQQQ", 0x11000, 0x12000, 0x12001, 0x12002)
        put(0x11140, "Q", 0x13000)
        put(0x13000, "Q", 0x14000)
        put(0x13038, "Q", 0x1a000)
        put(0x13080, "Q", 0x1a400)
        put(0x1a000, "Q", 0x1a100)
        for offset in (0x1d0, 0x1d8, 0x210, 0x218):
            vm.mem_write(0x14000+offset, code[0x5b5ba0+offset:0x5b5ba8+offset])
        vm.mem_write(0x1a148, code[0x5b6698:0x5b66a8])
        # Service provides its own height and a nullable shared room.
        put(0x1a400, "QQf", 0x1a500, 0x1a600, -1.67)
        put(0x1a568, "QQ", 0x16300, 0x16308)
        put(0x16300, "4I", 0xbd401000, 0xd65f03c0, 0xbd001000, 0xd65f03c0)
        put(0x1a600, "Q", 0x16310)
        put(0x16310, "3I", 0xf9400809, 0xa9007d09, 0xd65f03c0)
        put(0x1a852, "B", 1)
        put(0x1a920, "Q", 0x1aa00)
        put(0x1aa00, "Q", 0x1ab00)
        put(0x1ab10, "Q", 0x16320)
        put(0x16320, "II", 0x52800040, 0xd65f03c0)  # room shape type 2
        put(inp+8, "3f", .2, .05, -.3)  # nonzero v74 tracking origin

        def locate(hand, q, y, flags):
            put(inp+0x102c, "3I", 4, 2 << hand, hand)
            put(inp+0x90+hand*56+16, "Q7f", flags, *q, .1, y, -.4)

        def preview():
            vm.reg_write(reg.UC_ARM64_REG_SP, sp)
            vm.reg_write(reg.UC_ARM64_REG_LR, stop)
            vm.reg_write(reg.UC_ARM64_REG_X0, 0x10000)
            vm.reg_write(reg.UC_ARM64_REG_X1, view)
            run(0x19ccd4)
            return struct.unpack("<f", vm.mem_read(0x1a410, 4))[0]

        upright = (0., 0., 0., 1.)
        down = (math.sin(-1.17), 0., 0., math.cos(-1.17))
        for hand, ring in enumerate(g.ring_vertices(g.SCTRL_CONFIG.read_bytes())):
            put(0x111a8, "B", 0)
            put(0x1a410, "f", -1.67)
            put(0x12000, "3B", 0, 0, 0)
            for q, flags in [(upright, 15), (down, 3), (down, 10), ((0.,)*4, 15)]:
                locate(hand, q, -.07, flags)
                self.assertAlmostEqual(preview(), -1.67, places=5)
                self.assertEqual(vm.mem_read(0x111a8, 1), b"\0")
            locate(hand, down, -1.1, 15)
            floor = -.05 - 1 + min(math.cos(-2.34)*y - math.sin(-2.34)*z for _, y, z in ring)
            self.assertAlmostEqual(preview(), floor, places=5)
            self.assertEqual(vm.mem_read(0x111a8, 1), b"\1")
            locate(hand, upright, -.07, 15)
            self.assertAlmostEqual(preview(), floor, places=5)
            put(0x12000, "B", 1)
            self.assertAlmostEqual(preview(), floor+.006, places=5)

            # Start at the real call to InputSourceView. No synthetic model
            # transform is installed, so using a second model pose will fault.
            vm.reg_write(reg.UC_ARM64_REG_SP, sp)
            vm.reg_write(reg.UC_ARM64_REG_X29, sp+0xa0)
            vm.reg_write(reg.UC_ARM64_REG_X20, view)
            vm.mem_write(sp+0x40, bytes(64))
            run(0x410088, 0x4100d0)
            self.assertEqual(vm.mem_read(sp+0x43, 1), bytes([1+56*hand]))
            # Change live input before ray projection. The old pose must own
            # the visual pointer AND the intersection in this same update.
            locate(hand, down, -.95, 15)
            put(0x18008, "Q", 0x410178)
            vm.reg_write(reg.UC_ARM64_REG_X29, 0x18000)
            vm.reg_write(reg.UC_ARM64_REG_X19, sp+0x40)
            vm.reg_write(reg.UC_ARM64_REG_X8, 0x18100)
            vm.reg_write(reg.UC_ARM64_REG_X9, 0)
            run(0x411adc, 0x411ae0)
            self.assertEqual(vm.mem_read(0x18100, 28), vm.mem_read(sp+0x44, 28))
            xyz = struct.unpack("<3f", vm.mem_read(0x18110, 12))
            self.assertEqual([round(v, 4) for v in xyz], [.3, -.02, -.7])
            self.assertEqual(vm.mem_read(0x1811c, 1), b"\1")

        # Exercise the real plane getter, projection and line intersection.
        # This also checks the tail dispatch and the ABI used by the hook.
        for page in (0x5b000, 0x517000, 0x59f000, 0x5d3000):
            vm.mem_map(page, 4096)
            vm.mem_write(page, code[page:page+4096])
        put(0x59f930, "II", 0x52800000, 0xd65f03c0)  # ATrace_isEnabled
        put(0x5d3658, "Q", 0x19000)
        put(0x19000, "Q", 0x19100)
        put(0x19100, "Q", 0x19200)
        put(0x19210, "Q", 0x51742c)
        put(0x19300, "Q", 0x19400)
        put(0x19360, "Q", 0x13000)
        put(0x19440, "QQ", 0x411a28, 0x411a80)
        put(0x19540, "Q", 0x19300)
        put(0x19550, "Q4f", 0x700000, *upright)
        vm.mem_map(0x700000, 0xb0000)

        def cast(angle, height, hand=1):
            if height is not None:
                put(0x1a410, "f", height)
            # Use the pointer sample, then move the simulated live input.
            q = (math.sin(angle/2), 0., 0., math.cos(angle/2))
            locate(hand, q, -.07, 15)
            vm.reg_write(reg.UC_ARM64_REG_SP, sp)
            vm.reg_write(reg.UC_ARM64_REG_X29, sp+0xa0)
            vm.reg_write(reg.UC_ARM64_REG_X20, view)
            vm.mem_write(sp+0x40, bytes(64))
            run(0x410088, 0x4100d0)
            locate(hand, upright, 1., 15)
            vm.reg_write(reg.UC_ARM64_REG_X19, 0x19500)
            vm.reg_write(reg.UC_ARM64_REG_X21, 0x19300)
            run(0x41015c, 0x410190)
            return vm.mem_read(0x1957d, 1)[0], struct.unpack("<3f", vm.mem_read(0x1959c, 12))

        for height in (-1.07748, -.854568, .1):
            for angle in (-math.pi/4, -math.pi/3, -.3, .25):
                valid, hit = cast(angle, height)
                expected = int(angle < 0 and height < -.02)
                self.assertEqual(valid, expected)
                if valid:
                    self.assertAlmostEqual(hit[0], .3, places=5)
                    self.assertAlmostEqual(hit[1], height, places=5)
                    self.assertAlmostEqual(hit[2], -.7 - (height+.02)/math.tan(angle), places=5)
        # The same setup can lose or obtain an active room before the
        # first press. The manual sample must survive both height stores.
        for page in (0x129000, 0x133000):
            vm.mem_map(page, 4096)
        put(0x129520, "I", 0xd65f03c0)  # Android logger
        put(0x133b88, "II", 0xaa1f03e1, 0xd65f03c0)  # empty method name
        put(0x59fe10, "II", 0xa9007d1f, 0xd65f03c0)  # empty formatted float
        put(0x11138, "Q", 0x1ac00)
        put(0x11150, "Q", 0x1ac00)
        put(0x1ac00, "Q", 0x1ad00)
        for offset in (0x50, 0xf8, 0x108):
            put(0x1ad00+offset, "Q", 0x16200)

        def press(allowed):
            vm.reg_write(reg.UC_ARM64_REG_SP, sp)
            vm.reg_write(reg.UC_ARM64_REG_X0, 0x19500)
            run(0x410258, 0x4f2b28 if allowed else 0x4105c4)
            self.assertEqual(vm.mem_read(0x7a0018, 1), bytes([allowed]))
            vm.mem_write(0x7a0014, bytes(12))

        for room in (0, 0x1a800):
            put(0x1a418, "Q", room)
            put(0x111a8, "B", 0)
            put(0x12000, "3B", 0, 0, 0)
            locate(1, down, -1.1, 15)
            measured = preview()
            self.assertAlmostEqual(measured, floor, places=5)
            raw = bytes(vm.mem_read(0x1a410, 4))
            if room:
                self.assertEqual(vm.mem_read(room+0x7c, 4), raw)
                self.assertEqual(vm.mem_read(0x1aa10, 4), raw)
            vm.reg_write(reg.UC_ARM64_REG_X19, 0x10000)
            vm.reg_write(reg.UC_ARM64_REG_X20, 0x11000)
            vm.reg_write(reg.UC_ARM64_REG_X24, 0)
            vm.reg_write(reg.UC_ARM64_REG_W0, 0)
            run(0x19c1d4, 0x19c718)
            self.assertEqual(vm.mem_read(0x1a068, 5), raw+b"\x01")
            valid, hit = cast(-.5, None)
            self.assertTrue(valid)
            self.assertAlmostEqual(hit[1], measured, places=5)
            press(True)
        # Switch to an inconsistent room between commit and press. The
        # adapter must refuse to lock this one in as a new canvas plane.
        put(0x1a87c, "f", -.082888)
        self.assertAlmostEqual(cast(-.5, None)[1][1], -.082888, places=5)
        put(0x5a03f0, "4I", 0x52800880, 0x39000020, 0x52800020, 0xd65f03c0)  # property D
        vm.ctl_remove_cache(0x5a03f0, 0x5a0400)
        vm.reg_write(reg.UC_ARM64_REG_SP, sp)
        vm.reg_write(reg.UC_ARM64_REG_X0, 0x19500)
        run(0x410258, 0x59fe50)
        self.assertEqual(vm.mem_read(vm.reg_read(reg.UC_ARM64_REG_X3), 15), b"plane_conflict\0")
        self.assertEqual(vm.reg_read(reg.UC_ARM64_REG_W5), 0)
        self.assertEqual(vm.reg_read(reg.UC_ARM64_REG_W7), (-83) & 0xffffffff)
        put(0x5a03f0, "II", 0x52800000, 0xd65f03c0)
        vm.ctl_remove_cache(0x5a03f0, 0x5a0400)
        press(False)
        for difference, allowed in ((.0005, True), (-.002, False)):
            put(0x1a87c, "f", measured+difference)
            self.assertTrue(cast(-.5, None)[0])
            press(allowed)
        put(0x1a418, "Q", 0)
        self.assertAlmostEqual(cast(-.5, None)[1][1], measured, places=5)
        press(True)
        put(0x1a06c, "B", 0)
        self.assertTrue(cast(-.5, -.854568)[0])
        press(True)  # no saved preference, native map remains authoritative
        # A plane change after the first mark cannot produce a second plane
        # on this canvas. Resetting the grid clears the latch.
        put(0x7a0014, "fB", -1.07748, 1)
        self.assertEqual(cast(-.5, -.854568)[0], 0)
        self.assertEqual(vm.mem_read(0x7a001a, 1), b"\x01")
        self.assertEqual(cast(-.5, -1.07748)[0], 1)
        # A transient switch is still a gap when the original hand returns
        # before the next held callback. Merely aiming does not rejoin it.
        put(0x7a0019, "4B", 1, 0, 57, 57)
        self.assertEqual(cast(-.5, -1.07748, 0)[0], 0)
        self.assertEqual(cast(-.5, -1.07748)[0], 1)
        self.assertEqual(vm.mem_read(0x7a001a, 1), b"\x01")
        for entry, end in ((0x410178, 0x410190), (0x4101c0, 0x4101d8)):
            put(0x7a001a, "B", 0)
            vm.mem_write(sp+0x40, bytes(48))
            run(entry, end)
            self.assertEqual(vm.mem_read(0x7a001a, 1), b"\x01")
            self.assertEqual(vm.mem_read(0x1957d, 1), b"\0")
        # Null room, ordinary release, then release of an unaccepted press.
        for room, active, end in ((0, 1, 0x410c30), (1, 1, 0x410b74), (1, 0, 0x410c30)):
            put(0x7a0019, "B", active)
            vm.reg_write(reg.UC_ARM64_REG_X22, room)
            run(0x410b70, end)
            self.assertEqual(vm.mem_read(0x7a0018, 2), b"\1\0")

        # Reuse dirty storage on every native allocation path, including a
        # redraw that frees and replaces the original grid. Emulate only the
        # allocator and libc memset, guarding the adjacent allocation.
        from unicorn import UC_HOOK_CODE
        vm.mem_map(0x40f000, 4096)
        vm.mem_write(0x40f000, code[0x40f000:0x410000])
        size = 0xa0020
        freed = []

        def heap(cpu, pc, width, unused):
            ptr = cpu.reg_read(reg.UC_ARM64_REG_X0)
            if pc == 0x5a0c40:
                freed.append(ptr)
                self.assertEqual(cpu.mem_read(0x19550, 8), bytes(8))
            elif pc == 0x5a0c70:
                self.assertEqual(ptr, size)
                cpu.reg_write(reg.UC_ARM64_REG_X0, 0x700000)
            else:
                value = cpu.reg_read(reg.UC_ARM64_REG_W1)
                count = cpu.reg_read(reg.UC_ARM64_REG_X2)
                self.assertTrue(0x700000 <= ptr < ptr+count <= 0x700000+size)
                cpu.mem_write(ptr, bytes([value])*count)

        for stub in (0x5a0c40, 0x5a0c70, 0x5a0f80):
            put(stub, "I", 0xd65f03c0)
            vm.hook_add(UC_HOOK_CODE, heap, begin=stub, end=stub)
        for entry in g.ALLOCATIONS:
            vm.mem_write(0x700000, b"\xaa"*(size+8))
            run(0x40fd3c if entry == 0x40fd54 else entry, entry+0x3c)
            self.assertEqual(vm.mem_read(0x700000, size+8), bytes(size)+b"\xaa"*8)
            self.assertEqual(vm.mem_read(0x19550, 8), struct.pack("<Q", 0x700000))
        self.assertEqual(freed, [0x700000])
        self.assertEqual(cast(-.5, -.854568)[0], 1)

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
            map_boundary_page(vm, code)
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
