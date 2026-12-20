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
        self.assertEqual(stock[:g.FLOOR], built[:g.FLOOR])
        self.assertEqual(stock[g.FLOOR+48:g.CHECK], built[g.FLOOR+48:g.CHECK])
        self.assertEqual(stock[g.CHECK+4:], built[g.CHECK+4:])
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

    def test_complete_tree_delta(self):
        info = writer.plan()
        data = json.loads((writer.ROOT / "tests/package_validation/system_tree_delta.lock.json").read_text("utf-8"))
        ext = data["partitions"]["system_ext_b"]
        delta = ext["diff"]
        names = set(delta["added"]) | set(delta["changed"])
        targets = {name for name in info["members"] if name.startswith("/")} | info["inplace"].keys()
        self.assertEqual(names - targets, {"/", "/app", "/lib64"})
        self.assertFalse(targets - names)
        self.assertEqual(len(targets), 69)
        self.assertEqual(ext["reference"]["sha256"], writer.TARGET)
        self.assertEqual(ext["reference"]["bytes"], writer.SIZE)
        self.assertEqual(len(info["members"]), 77)
        self.assertEqual(len(writer.OLD), 10)

    def test_allocations_do_not_overlap(self):
        info = writer.plan()
        placed = {info["lib64_expand"]} | writer.SHARED
        active = {}
        retired = set()
        for stage in info["history"]:
            for action in stage["operations"]:
                op, name = action.split("/", 1)
                name = "/" + name
                if op in ("r", "-"):
                    if name in active:
                        stage_key, pages = active.pop(name)
                        placed -= pages
                        if stage_key in writer.OLD:
                            retired.add(stage_key)
                    continue
                self.assertNotIn(name, active)
                if op == "~":
                    active[name] = (None, set())
                    continue
                key = op if op in writer.OLD else name
                runs = info["members"][key]["runs"]
                self.assertTrue(all(b > 0 and length > 0 and b + length <= 326237 for b, length in runs))
                pages = writer.points(runs)
                self.assertFalse(placed & pages, (name, stage["step"]))
                self.assertEqual(len(pages), sum(n for _, n in runs))
                active[name] = (key, pages)
                placed.update(pages)
        self.assertEqual(retired, writer.OLD.keys())
        self.assertEqual(set(active), set(info["members"]) - writer.OLD.keys())
        self.assertFalse(any(key != name for name, (key, _) in active.items()))

    def test_allocation_coalescing(self):
        self.assertEqual(list(writer.compact(set())), [])
        runs = list(writer.compact({17, 8, 7, 9, 12, 18}))
        self.assertEqual(runs, [(7, 3), (12, 1), (17, 2)])
        self.assertEqual(writer.points(runs), {7, 8, 9, 12, 17, 18})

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

    def test_closed_retired_set(self):
        with patch.object(writer, "OLD", {}):
            with self.assertRaisesRegex(RuntimeError, "superseded"):
                writer.plan()


if __name__ == "__main__":
    unittest.main()
