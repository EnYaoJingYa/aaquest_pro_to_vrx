"""Run v74 timing selectors with the real VRX assembly and synthetic board properties."""
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from zipfile import ZipFile

from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM, UC_HOOK_CODE
import unicorn.arm64_const as arm

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / "src/odm/xr_apex"), str(ROOT / "toolchain/local/python-ext4")]
import vrx_compositor_timing as timing
from src.odm.display.extract_panel_config import load_panel
from build_vrx_performance_profile import PROPERTY_GET_PLT, STRCMP_PLT

BOARD = {b"ro.product.vendor.brand": b"Lenovo", b"ro.product.vendor.device": b"kona",
         b"ro.product.vendor.model": b"VRX"}
ENTRY = 0xA128D0
GET_BOOL = 0x46A4EC


class CompositorTimingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        apk = ROOT / "inputs/quest_pro_v74/filesystem/com.meta.xr/priv-app/VrDriver/VrDriver.apk"
        with ZipFile(apk) as archive:
            donor = archive.read("lib/arm64-v8a/libvrruntimeservice.so")
        q3 = ROOT / "inputs/quest3_v74/filesystem/com.meta.xr/priv-app/VrDriver/VrDriver.apk"
        with ZipFile(q3) as archive:
            if archive.read("lib/arm64-v8a/libvrruntimeservice.so") != donor:
                raise ValueError("Quest 3 and Pro v74 timing references diverged")
        ndk = ROOT / "toolchain/local/android-sdk/ndk/27.3.13750724/toolchains/llvm/prebuilt/windows-x86_64/bin"
        (ROOT / "out").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=ROOT / "out") as directory:
            dt = ROOT / "inputs/vrx_1154/partitions"
            panel = load_panel(dt / "dtbo_a.img", dt / "dtbo_b.img")
            cls.code = timing.assemble(ndk, Path(directory), ENTRY, panel)
        cls.target = bytearray(donor[0x4AD000:0x4AE000])
        timing.write_branch(cls.target, timing.TARGET - 0x4AD000, 0x1E604008, ENTRY + 28 - 0x4AD000)
        cls.window = bytearray(donor[0x47D000:0x47E000])
        for pc, word, offset in ((timing.WINDOW, 0x2A1F03E1, 24),
                                 (timing.AUTO_REFRESH, 0x1A9FA7E1, 56)):
            timing.write_branch(cls.window, pc - 0x47D000, word, ENTRY + offset - 0x47D000)
        cls.egl = donor[0x704000:0x705000]
        if len(cls.code) > 4096 - (ENTRY & 4095):
            raise ValueError(f"Timing module exceeds page ({len(cls.code)} bytes)")
        cls.vsync = donor[0x6F2000:0x6F4000]
        page = bytearray(donor[0x4BC000:0x4BD000])
        for site, delta, expected in ((timing.SLICE, 0, 0x510412A8), (timing.ACK, 32, 0x51041113)):
            word, = struct.unpack_from("<I", page, site & 4095)
            if word != expected:
                raise ValueError("Unexpected v74 timing site")
            struct.pack_into("<I", page, site & 4095, 0x14000000 | ((ENTRY + delta - site) // 4))
        cls.page = bytes(page)
        extra = bytearray(donor[0x4C7000:0x4C8000])
        timing.write_branch(extra, timing.VSYNC - 0x4C7000, 0xF9403F20, ENTRY + 64 - 0x4C7000)
        cls.extra = bytes(extra)

    def machine(self, device, props, disabled=False):
        vm = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        for address in (0x4BC000, 0x4C7000, ENTRY, PROPERTY_GET_PLT, GET_BOOL, 0x350000, 0x9B2000, 0x10000, 0x20000):
            vm.mem_map(address & ~4095, 4096)
        vm.mem_map(0x6F2000, 8192)
        for page in (0x94e000, 0x94f000, 0x950000):
            if page not in (PROPERTY_GET_PLT & ~4095, STRCMP_PLT & ~4095):
                vm.mem_map(page, 4096)
        vm.mem_write(0x6F2000, self.vsync)
        vm.mem_write(0x4BC000, self.page)
        vm.mem_write(0x4C7000, self.extra)
        vm.mem_write(ENTRY, self.code)
        vm.reg_write(arm.UC_ARM64_REG_SP, 0x10800)
        vm.reg_write(arm.UC_ARM64_REG_X23, 0x20000)
        vm.mem_write(0x2011C, struct.pack("<i", device))
        vm.mem_write(0x20200, bytes([disabled, 1]))

        def intercept(cpu, pc, size, data):
            x0 = cpu.reg_read(arm.UC_ARM64_REG_X0)
            x1 = cpu.reg_read(arm.UC_ARM64_REG_X1)
            def cstring(addr):
                return bytes(cpu.mem_read(addr, 48)).split(b"\0")[0]
            if pc == PROPERTY_GET_PLT:
                value = props.get(cstring(x0), b"")
                cpu.mem_write(x1, value + b"\0")
                result = len(value)
            elif pc == STRCMP_PLT:
                result = int(cstring(x0) != cstring(x1))
            elif pc == 0x6F336C:
                if getattr(self, "race", 0):
                    n = struct.unpack("<I", cpu.mem_read(0x45180, 4))[0]
                    cpu.mem_write(0x45100 + (n & 15)*8, struct.pack("<Q", 999_000_000))
                    cpu.mem_write(0x45180, struct.pack("<I", n+1))
                    self.race -= 1
                for r in range(1, 18):
                    cpu.reg_write(arm.UC_ARM64_REG_X0 + r, 0)
                result = 1_000_000_000
            elif pc == 0x3505E8:
                self.events.append(cstring(cpu.reg_read(arm.UC_ARM64_REG_X2)))
                result = 0
            elif pc == GET_BOOL:
                result = 0x20200
            else:
                return
            cpu.reg_write(arm.UC_ARM64_REG_X0, result)
            cpu.reg_write(arm.UC_ARM64_REG_PC, cpu.reg_read(arm.UC_ARM64_REG_LR))

        vm.hook_add(UC_HOOK_CODE, intercept)
        return vm

    def select(self, device, props=BOARD, disabled=False):
        vm = self.machine(device, props, disabled)
        results = []
        for begin, end in ((0x4BC130, 0x4BC18C), (0x4BC33C, 0x4BC3B0)):
            vm.reg_write(arm.UC_ARM64_REG_X24, 0x20400)
            vm.emu_start(begin, end, count=300)
            self.assertEqual(vm.reg_read(arm.UC_ARM64_REG_PC), end)
            self.assertEqual(vm.reg_read(arm.UC_ARM64_REG_SP), 0x10800)
            results.append(vm.reg_read(arm.UC_ARM64_REG_W8))
        self.assertEqual(bytes(vm.mem_read(0x2011C, 4)), struct.pack("<i", device))
        return tuple(results)

    def panel(self, vm=None, *, device=-1, width=4560, height=2280, hz=89.92,
              previous=987_870_000, last=999_000_000, count=2, source=1, fd=5,
              path=b"/sys/class/drm/sde-crtc-0/vsync_event", timer=True, disabled=False,
              donor=False, simulated=False, clock=True):
        if vm is None:
            self.events = []
            vm = self.machine(device, getattr(self, "board", BOARD), disabled)
            vm.mem_map(0x30000, 0x16000)
            vm.mem_write(0x4434c, bytes([timer and not disabled]))
        self.vm = vm
        vm.reg_write(arm.UC_ARM64_REG_X23, 0x30000)
        vm.reg_write(arm.UC_ARM64_REG_X25, 0x44328)
        vm.mem_write(0x34378, struct.pack("<i", device))
        vm.mem_write(0x344B0, struct.pack("<II", width, height))
        vm.mem_write(0x431B0, bytes([timer]))
        vm.mem_write(0x443A0, struct.pack("<Q", 0x45000 if clock else 0))
        vm.mem_write(0x45070, struct.pack("<f", hz))
        vm.mem_write(0x45090, struct.pack("<I", source))
        vm.mem_write(0x450A0, b"\1")
        vm.mem_write(0x450B0, struct.pack("<Qi", 0x45400, fd))
        vm.mem_write(0x45400, path + b"\0")
        vm.mem_write(0x45188, bytes([simulated]))
        vm.mem_write(0x45180, struct.pack("<I", count))
        for i, stamp in ((count-2, previous), (count-1, last)):
            vm.mem_write(0x45100 + (i & 15)*8, struct.pack("<Q", stamp))
        for i, reg in enumerate((arm.UC_ARM64_REG_X22, arm.UC_ARM64_REG_X21,
                                 arm.UC_ARM64_REG_X19, arm.UC_ARM64_REG_X20)):
            vm.reg_write(reg, 0x44330 + 4 * i)
        expected = timing.VSYNC + 4 if donor else timing.VSYNC_DONE
        vm.emu_start(timing.VSYNC, expected, count=400)
        self.assertEqual(vm.reg_read(arm.UC_ARM64_REG_PC), expected)
        self.assertEqual(vm.reg_read(arm.UC_ARM64_REG_SP), 0x10800)
        return (vm.reg_read(arm.UC_ARM64_REG_X0), vm.mem_read(0x4434c, 1)[0],
                struct.unpack("<4I", vm.mem_read(0x44330, 16)))

    def test_native_success_bypasses_fallback(self):
        # Emulate a successful native sscanf, including refresh and front porch.
        vm = self.machine(-1, {})
        vm.mem_write(0x20600, struct.pack("<4I", 7, 1800, 0, 80))
        vm.mem_write(0x1080C, struct.pack("<I", 23))
        vm.reg_write(arm.UC_ARM64_REG_W0, 4)
        for i, reg in enumerate((arm.UC_ARM64_REG_X22, arm.UC_ARM64_REG_X21,
                                 arm.UC_ARM64_REG_X19, arm.UC_ARM64_REG_X20)):
            vm.reg_write(reg, 0x20600 + 4 * i)
        vm.emu_start(0x4C7378, timing.VSYNC_DONE, count=30)
        self.assertEqual(vm.reg_read(arm.UC_ARM64_REG_PC), timing.VSYNC_DONE)
        self.assertEqual(vm.reg_read(arm.UC_ARM64_REG_W0), 1)
        self.assertEqual(struct.unpack("<4I", vm.mem_read(0x20600, 16)), (7, 1800, 1830, 80))

    def test_cold_start_recovery_and_wake(self):
        self.assertEqual(self.panel(hz=72), (0, 0, (0, 0, 0, 72)))
        self.assertEqual(self.panel(self.vm, count=1)[0:2], (0, 0))
        ready = (1, 1, (16, 2280, 2340, 90))
        self.assertEqual(self.panel(self.vm), ready)
        self.assertEqual(self.panel(self.vm, count=17), ready)
        self.assertEqual(len(self.events), 2)
        self.assertEqual(self.panel(self.vm, count=0), (0, 0, (0, 0, 0, 90)))
        self.assertEqual(self.panel(self.vm, last=800_000_000, previous=788_889_000)[0:2], (0, 0))
        self.assertEqual(self.panel(self.vm), ready)
        self.assertEqual(len(self.events), 4)

    def test_racing_vsync_retries_only_once(self):
        self.race = 1
        self.assertEqual(self.panel(previous=976_740_000, last=987_870_000)[:2], (1, 1))
        self.race = 2
        self.assertEqual(self.panel(previous=976_740_000, last=987_870_000)[:2], (0, 0))

    def test_retarget_only_missed_physical_back_buffer_edge(self):
        for now, expected, options in (
            (98.2, 99, {}), (99.0, 99, {}), (99.15, 100, {}), (99.98, 100, {}),
            (100.1, 99, {}), (float("nan"), 99, {}), (99.5, 99, dict(hz=72)),
            (99.2, 99, dict(width=3600)), (99.2, 99, dict(simulated=True)),
            (99.2, 99, dict(source=2)), (99.2, 99, dict(clock=False)),
            (99.2, 99, dict(device=260, donor=True)), (99.2, 99, dict(timer=False, donor=True)),
        ):
            with self.subTest(now=now, options=options):
                self.panel(**options)
                vm = self.vm
                vm.mem_map(0x4AD000, 4096)
                vm.mem_write(0x4AD000, bytes(self.target))
                vm.reg_write(arm.UC_ARM64_REG_X19, 0x30000)
                vm.reg_write(arm.UC_ARM64_REG_X24, 0x44388)
                def number(n):
                    return struct.unpack("<Q", struct.pack("<d", n))[0]
                def current(cpu, pc, size, data):
                    cpu.reg_write(arm.UC_ARM64_REG_D0, number(now))
                    cpu.reg_write(arm.UC_ARM64_REG_PC, cpu.reg_read(arm.UC_ARM64_REG_LR))
                vm.hook_add(UC_HOOK_CODE, current, begin=0x6f3f70, end=0x6f3f70)
                vm.reg_write(arm.UC_ARM64_REG_D0, number(99))
                vm.emu_start(timing.TARGET, timing.TARGET + 4, count=150)
                self.assertEqual(vm.reg_read(arm.UC_ARM64_REG_PC), timing.TARGET + 4)
                self.assertEqual(vm.reg_read(arm.UC_ARM64_REG_D8), number(expected))

    def test_sde_diagnostics_off_by_default(self):
        expected = self.panel(count=8)
        self.assertFalse(self.events)
        self.board = {**BOARD, b"log.tag.VrxCompat": b"D"}
        self.assertEqual(self.panel(count=8), expected)
        self.assertTrue(self.events[0].startswith(b"VrxCompat sde"))
        self.assertEqual(self.panel(count=9), expected)
        self.assertFalse(self.events)

    def test_missing_and_invalid_samples(self):
        for kwargs in (dict(width=3600), dict(height=1920), dict(hz=0), dict(hz=120),
                       dict(hz=float("nan")), dict(source=2), dict(fd=-1), dict(simulated=True),
                       dict(path=b"/sys/class/drm/sde-crtc-1/vsync_event"), dict(clock=False),
                       dict(previous=985_111_111), dict(previous=0), dict(previous=999_000_001),
                       dict(last=1_000_000_001), dict(last=0), dict(count=0)):
            with self.subTest(kwargs=kwargs):
                self.assertEqual(self.panel(**kwargs)[:2], (0, 0))

    def test_debug_ack_disabled_stays_disabled_after_retry(self):
        self.panel(disabled=True, count=0)
        self.assertEqual(self.panel(self.vm)[:2], (1, 0))
        self.assertFalse(self.events)

    def test_use_donor_on_known_device_or_failed_gpu_probe(self):
        for kwargs in (dict(device=269), dict(timer=False)):
            self.assertEqual(self.panel(donor=True, **kwargs)[0], 0x45000)

    def test_vrx_timers_and_adaptive_kickoff(self):
        self.assertEqual(self.select(-1), (1, 1))
        self.assertEqual(self.select(-1, disabled=True), (0, 0))

    def test_vrx_window_mode_and_present(self):
        # Execute the real window selector, EGL attribute packing, present
        # condition and activation. Never substitute Quest layer flags.
        for props, dims, expected in ((BOARD, (4560, 2280), 1), ({}, (4560, 2280), 0),
                                      (BOARD, (3600, 1800), 0), (BOARD, (4560, 1080), 0)):
            vm = self.machine(-1, props)
            vm.mem_map(0x47D000, 4096)
            vm.mem_write(0x47D000, bytes(self.window))
            vm.mem_map(0x704000, 4096)
            vm.mem_write(0x704000, self.egl)
            vm.reg_write(arm.UC_ARM64_REG_X19, 0x20000)
            vm.reg_write(arm.UC_ARM64_REG_X29, 0x10900)
            vm.mem_write(0x20030, struct.pack("<II", *dims))
            vm.mem_write(0x10810, struct.pack("<Q", 0x20400))
            vm.emu_start(0x47D2F8, 0x47D30C, count=200)
            self.assertEqual(vm.reg_read(arm.UC_ARM64_REG_X0), 0x20400)
            self.assertEqual(vm.reg_read(arm.UC_ARM64_REG_W1), expected)
            vm.mem_write(0x200D8, struct.pack("<Q", 0x20400))
            vm.mem_write(0x20400, struct.pack("<Q", 0x20500))
            vm.emu_start(0x47D660, 0x47D674, count=200)
            self.assertEqual(vm.reg_read(arm.UC_ARM64_REG_W1), 1 - expected)
            self.assertEqual(vm.reg_read(arm.UC_ARM64_REG_X0), 0x20400)
            self.assertEqual(vm.reg_read(arm.UC_ARM64_REG_X9), 0x20500)
            self.assertEqual(vm.reg_read(arm.UC_ARM64_REG_SP), 0x10800)
            vm.reg_write(arm.UC_ARM64_REG_X19, 0x20400)
            vm.mem_write(0x20408, struct.pack("<I", expected))
            vm.emu_start(0x704784, 0x7047B0, count=16)
            self.assertEqual(struct.unpack("<II", vm.mem_read(0x10900-0x24, 8)),
                             (0x3086, 0x3084 if expected else 0x3085))
            vm.emu_start(0x704B88, 0x704BB4, count=5)
            self.assertEqual(vm.reg_read(arm.UC_ARM64_REG_PC), 0x704BB4 if expected else 0x704B9C)

    def test_activation_preserves_driver_pacing_and_original_swap(self):
        self.events = []
        for props in (BOARD, {}):
            vm = self.machine(-1, props)
            vm.mem_map(0x47d000, 4096)
            vm.mem_write(0x47d000, bytes(self.window))
            vm.reg_write(arm.UC_ARM64_REG_X19, 0x20000)
            vm.mem_write(0x20030, struct.pack("<II", 4560, 2280))
            vm.mem_write(0x200d8, struct.pack("<Q", 0x20400))
            vm.mem_write(0x20400, struct.pack("<QI", 0x20500, 1))
            vm.mem_write(0x20420, struct.pack("<QQ", 0xabcd, 0x1234))

            def unexpected_egl(cpu, pc, size, data):
                self.assertNotIn(pc, (0x94f980, 0x94eb30, 0x94eec0))

            vm.hook_add(UC_HOOK_CODE, unexpected_egl)
            vm.emu_start(0x47d660, 0x47d674, count=250)
            self.assertEqual(vm.reg_read(arm.UC_ARM64_REG_PC), 0x47d674)
            self.assertEqual(vm.reg_read(arm.UC_ARM64_REG_SP), 0x10800)
            self.assertEqual(vm.reg_read(arm.UC_ARM64_REG_X0), 0x20400)
            self.assertEqual(vm.reg_read(arm.UC_ARM64_REG_X9), 0x20500)
            self.assertEqual(vm.reg_read(arm.UC_ARM64_REG_W1), int(not props))

    def test_unrelated_boards_keep_fallback(self):
        for key in BOARD:
            self.assertEqual(self.select(-1, {**BOARD, key: b"other"}), (0, 0))
        self.assertEqual(self.select(-1, {}), (0, 0))

    def test_preserve_donor_mask_for_known_devices(self):
        for device in range(259, 283):
            expected = int(device in (260, 261, 269, 272, 274, 280, 281))
            self.assertEqual(self.select(device), (expected, expected), device)
