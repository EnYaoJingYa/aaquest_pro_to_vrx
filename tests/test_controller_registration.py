"""Offline replay of the VRX factory transform and both production pose headers."""
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
import unittest
from xml.etree import ElementTree
from zipfile import ZipFile

from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
import unicorn.arm64_const as reg

ROOT = Path(__file__).resolve().parents[1]
PERSIST = ROOT / "inputs/device/vrx_1154/vrx_persist.img"
NDK = ROOT / "toolchain/local/android-sdk/ndk/27.3.13750724/toolchains/llvm/prebuilt/windows-x86_64"
OEM = ROOT / "inputs/vrx_1154/filesystem/system/system/app/SnapdragonSpacesServices/lib/arm64/libmonado-service.so"
IDENTITY = (0, 0, 0, 1, 0, 0, 0)
MS = 1_000_000
NOW = 2000 * MS


def quest_trigger_levels(binary, start, stop, travel, grip, contact):
    """Run v74 SyncBoss -> controller input conversion before HIDL narrowing.

    Replay independent mechanical travel and touch, with no proximity sensor.
    """
    vm = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    vm.mem_map(0x1000, 0x4000)
    vm.mem_write(0x1000, binary[start:stop])
    vm.reg_write(reg.UC_ARM64_REG_X19, 0x2000)
    vm.reg_write(reg.UC_ARM64_REG_SP, 0x3000)
    for offset in (0x26, 0x29):
        vm.mem_write(0x2000 + offset, bytes([int(contact)]))
    vm.mem_write(0x2044, struct.pack("<ff", 1 - grip, 1 - travel))
    vm.emu_start(0x1000, 0x1000 + stop - start, count=100)
    if vm.reg_read(reg.UC_ARM64_REG_PC) != 0x1000 + stop - start:
        raise RuntimeError("Unexpected Quest HID conversion path")
    return struct.unpack("<5Q4f", vm.mem_read(0x3048, 56))


def avatar_index_action(binary, model, side, travel, touch):
    """Replay the v74 avatar selector given an input context, not a rendered hand.

    Use the original name table and branching code. Each input hand is 24 bytes
    after a 4-byte header. Stop at the weight setter or the next (grip) branch.
    This does not assume VrShell delivered the FMQ level to the input context.
    """
    vm = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    vm.mem_map(0x1000, 0x3000)
    vm.mem_map(0x2af000, 0x1000)
    vm.mem_write(0x2af000, binary[0x2af000:0x2b0000])
    # The pointer table lives in the second ELF segment, VA = file offset + 4096.
    vm.mem_map(0x765000, 0x2000)
    vm.mem_write(0x765000, binary[0x764000:0x766000])
    vm.mem_write(0x1000 + side * 24 + 8, struct.pack("<I", touch))
    vm.mem_write(0x1000 + side * 24 + 20, struct.pack("<f", travel))
    vm.reg_write(reg.UC_ARM64_REG_X20, 0x1000)
    vm.reg_write(reg.UC_ARM64_REG_X21, 0x2000)
    vm.reg_write(reg.UC_ARM64_REG_W24, side)
    pc = 0x2afd04
    for _ in range(20):
        vm.emu_start(pc, 0x2afd5c, count=1)
        pc = vm.reg_read(reg.UC_ARM64_REG_PC)
        if pc == 0x2afd5c:
            return None, 0.
        if pc == 0x2afd58:
            break
    else:
        raise RuntimeError("Unexpected avatar trigger branch")
    weight, = struct.unpack("<f", struct.pack("<I", vm.reg_read(reg.UC_ARM64_REG_S0)))
    vm.reg_write(reg.UC_ARM64_REG_X0, vm.reg_read(reg.UC_ARM64_REG_X8) // 16)
    vm.reg_write(reg.UC_ARM64_REG_X1, model)
    vm.reg_write(reg.UC_ARM64_REG_X2, side)
    vm.emu_start(0x2af524, 0x2af544, count=12)
    name = vm.reg_read(reg.UC_ARM64_REG_X0)
    size = vm.reg_read(reg.UC_ARM64_REG_X1)
    return binary[name:name + size].decode("ascii"), weight


def factory_matrices(sensor):
    """Execute S1154 ComputePoseTransformations with the 0.1.7 configuration ABI."""
    data = OEM.read_bytes()
    if hashlib.sha256(data).hexdigest() != "126e9fb2a81c599998d1ac4ab6dd022edf13a3aa681b6045813cabe5165b0136":
        raise ValueError("VRX 1154 reference library does not match the tested ABI")
    vm = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    base, obj = 0x400000, 0x200000
    sincos = base + 0x4D780
    vm.mem_map(base, 0x116000)
    vm.mem_write(base, data[:0x11536C])
    vm.mem_map(obj, 0x20000)
    vm.mem_map(0, 4096)
    vm.reg_write(reg.UC_ARM64_REG_SP, obj + 0x1F000)
    vm.reg_write(reg.UC_ARM64_REG_X0, obj)
    vm.reg_write(reg.UC_ARM64_REG_LR, sincos)
    vm.mem_write(obj + 0x88, struct.pack("<3f", *sensor["sensorOrientationCorrect"]))
    vm.mem_write(obj + 0x98, struct.pack("<3f", *sensor["sensorHeadOffset"]))
    # Major version 0. Resolve the matrix multiply PLT to the local implementation.
    vm.mem_write(obj + 0x116, struct.pack("<H", 0))
    vm.mem_write(base + 0x4F6B0, struct.pack("<I", 0x14000000 + (0x84E9C - 0x4F6B0) // 4))
    addr = base + 0xB1E78
    for _ in range(4):
        vm.emu_start(addr, sincos, count=5000)
        if vm.reg_read(reg.UC_ARM64_REG_PC) != sincos:
            raise RuntimeError("Unexpected factory execution path")
        addr = vm.reg_read(reg.UC_ARM64_REG_LR)
        if addr == sincos:
            values = struct.unpack("<32f", vm.mem_read(obj, 128))
            return tuple(tuple(values[i:i+16]) for i in (0, 16))
        x = struct.unpack("<f", struct.pack("<I", vm.reg_read(reg.UC_ARM64_REG_S0)))[0]
        vm.mem_write(vm.reg_read(reg.UC_ARM64_REG_X0), struct.pack("<f", math.sin(x)))
        vm.mem_write(vm.reg_read(reg.UC_ARM64_REG_X1), struct.pack("<f", math.cos(x)))
    raise RuntimeError("S1154 transform did not return")


def compile_probe(folder, system_ext, *, timing=False):
    output = folder / ("system_ext" if system_ext else "odm")
    extra = []
    if timing:
        for path in ("src/system_ext/controller/gateway_native/sources",
                     "src/system_ext/pose_gateway/native", "src/system_ext/native_services",
                     "src/system", "src/odm/qvr_pose_probe/include"):
            extra.extend(("-I", ROOT / path))
    subprocess.run([
        NDK / "bin/clang++.exe", "--target=aarch64-linux-android32", "-std=c++20", "-O2",
        "-fno-stack-protector", "-ffreestanding", "-fno-exceptions", "-fno-rtti",
        "-fno-math-errno", "-nostdlib", "-static", "-Wl,-e,probe", "-I", folder,
        *(["-DSYSTEM_EXT", "-I", ROOT / "src/system_ext/controller",
           "-I", ROOT / "src/system_ext/controller/gateway_native/sources",
           "-I", ROOT / "src/system_ext/controller/gateway_state/source"] if system_ext else []),
        *extra, ROOT / "tests/controller_registration" / ("timing.cpp" if timing else "probe.cpp"), "-lm",
        NDK / "lib/clang/18/lib/linux/libclang_rt.builtins-aarch64-android.a", "-o", output,
    ], check=True, env=dict(os.environ, TMP=str(folder), TEMP=str(folder)))
    return output.read_bytes()


def execute(elf, poses, t0=0, t1=NOW, target=NOW, flags=0):
    vm = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    entry, table = struct.unpack_from("<QQ", elf, 24)
    count = struct.unpack_from("<H", elf, 56)[0]
    vm.mem_map(0x100000, 0x300000)
    for index in range(count):
        kind, _, offset, addr, _, size = struct.unpack_from("<IIQQQQ", elf, table + 56 * index)
        if kind == 1 and size:
            vm.mem_write(addr, elf[offset:offset + size])
    stop, data, anchor = 0x500000, 0x501000, 0x50F000
    vm.mem_map(stop, 0x81000 if flags == 4 and isinstance(poses, bytes) else 0x20000)
    vm.reg_write(reg.UC_ARM64_REG_TPIDR_EL0, 0x510000)
    vm.reg_write(reg.UC_ARM64_REG_SP, 0x51F000)
    vm.reg_write(reg.UC_ARM64_REG_LR, stop)
    vm.mem_write(data, poses if isinstance(poses, bytes) else
                 b"".join(struct.pack("<7f", *p) for p in poses))
    for index, value in enumerate((data, t0, t1, target, anchor, flags)):
        vm.reg_write(reg.UC_ARM64_REG_X0 + index, value)
    vm.emu_start(entry, stop, count=100000 + len(poses) * 500)
    if vm.reg_read(reg.UC_ARM64_REG_PC) != stop:
        raise RuntimeError("AArch64 probe did not return")
    return (vm.reg_read(reg.UC_ARM64_REG_W0), struct.unpack("<7f", vm.mem_read(data + 84, 28)),
            struct.unpack("<Q", vm.mem_read(anchor, 8))[0])


def matrix(pose):
    x, y, z, w, a, b, c = pose
    return (1-2*(y*y+z*z), 2*(x*y+w*z), 2*(x*z-w*y), 0,
            2*(x*y-w*z), 1-2*(x*x+z*z), 2*(y*z+w*x), 0,
            2*(x*z+w*y), 2*(y*z-w*x), 1-2*(x*x+y*y), 0,
            a, b, c, 1)


def product(a, b):
    return tuple(sum(a[4*k+r] * b[4*c+k] for k in range(4)) for c in range(4) for r in range(4))


def numbers(node, key):
    return tuple(map(float, node.attrib[key].split()))


def rigid(rows, translation):
    return tuple(v for col in zip(*rows) for v in (*col, 0)) + (*translation, 1)


def inverse(m):
    rows = [m[i:i+3] for i in (0, 4, 8)]
    t = [-sum(a*b for a, b in zip(row, m[12:15])) for row in rows]
    return rigid(rows, t)


def yaw(degrees, xyz=(0, 0, 0)):
    half = math.radians(degrees) / 2
    return (0, math.sin(half), 0, math.cos(half), *xyz)


class S1154Publication:
    """Run the S1154 pose publication path with an isolated, already-solved body."""

    def __init__(self, sensor):
        stock = ROOT / "inputs/vrx_1154/filesystem"
        with ZipFile(stock / "vendor/app/ScHandShankService/ScHandShankService.apk") as apk:
            solver = apk.read("lib/arm64-v8a/libsctrl.so")
            camera = apk.read("lib/arm64-v8a/libhandshankservicehelper.so")
        client = (stock / "system_ext/priv-app/ScHandShankOpenxrPlugin/lib/arm64/libsctrlclient.so").read_bytes()
        vm = self.vm = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        vm.mem_map(0x200000, 0x60000)
        vm.mem_map(0x400000, 0x500000)
        for base, image, expected in (
            (0x400000, solver, "6c728c3882ada707a2d521a6dd51d1f37b995538278ecdf0b7bac1a77f542e8c"),
            (0x700000, camera, "75b73297e128a98e35d022ab8953e8df8e98f2b9da4b66f8c75b4357b8a84e3b"),
            (0x800000, client, "ecb198426f4d4c487dc53f4b36f1e67bd96e13bcc87828641681c1dfa138bb99"),
        ):
            if hashlib.sha256(image).hexdigest() != expected:
                raise ValueError("Changed S1154 publication ABI")
            vm.mem_write(base, image)
        # Start after the JSON reader. Supply the real private calibration in
        # the same registers/stack slots. Only the external sincosf is hosted.
        self.context, self.stack = 0x210000, 0x240000
        vm.reg_write(reg.UC_ARM64_REG_SP, self.stack)
        vm.reg_write(reg.UC_ARM64_REG_X19, self.context)
        x, y, z = sensor["sensorOrientationCorrect"]
        dx, dy, dz = sensor["sensorHeadOffset"]
        vm.reg_write(reg.UC_ARM64_REG_D9, int.from_bytes(struct.pack("<ff", x, y), "little"))
        vm.reg_write(reg.UC_ARM64_REG_S8, int.from_bytes(struct.pack("<f", z), "little"))
        vm.mem_write(self.stack + 0x10, struct.pack("<ff", dx, dy))
        vm.mem_write(self.stack + 0x30, struct.pack("<f", dz))
        self.run(0x533184, 0x6889A0)
        theta, = struct.unpack("<f", struct.pack("<I", vm.reg_read(reg.UC_ARM64_REG_S0)))
        vm.mem_write(vm.reg_read(reg.UC_ARM64_REG_X0), struct.pack("<f", math.sin(theta)))
        vm.mem_write(vm.reg_read(reg.UC_ARM64_REG_X1), struct.pack("<f", math.cos(theta)))
        self.run(0x533250, 0x53336C)

    def run(self, start, stop):
        self.vm.emu_start(start, stop, count=500)
        if self.vm.reg_read(reg.UC_ARM64_REG_PC) != stop:
            raise RuntimeError(f"Unexpected S1154 path from {start:x}")

    def delta(self, observation):
        vm = self.vm
        head, body, data = 0x215000, 0x212000, 0x220000
        # SC::toMatrix. A constant translation of the input world origin
        # cancels in the difference below. Only the measured rotation matters.
        vm.mem_write(0x735F28, struct.pack("<Q", 0x736E7C))
        vm.mem_write(data, struct.pack("<7f", *observation))
        for i, value in enumerate((data, data + 16, head + 16)):
            vm.reg_write(reg.UC_ARM64_REG_X0 + i, value)
        self.run(0x723D80, 0x723E7C)
        # SolverThread::publish, after checking the config and normal tracking
        # mode. Skip its two mutex calls. Stop at Pose::set_pose's matrix input.
        vm.reg_write(reg.UC_ARM64_REG_X19, body + 0x2000)
        vm.reg_write(reg.UC_ARM64_REG_X20, self.context)
        vm.reg_write(reg.UC_ARM64_REG_X21, body)
        vm.mem_write(body + 0x20F8, struct.pack("<Q", head + 0x2000))
        vm.mem_write(head + 0x2028, struct.pack("<Q", head))
        vm.mem_write(body + 0x50, struct.pack("<16f", *matrix(yaw(40, (.3, -.7, .4)))))
        self.run(0x525D6C, 0x525DB8)
        self.run(0x525DBC, 0x525E14)
        self.run(0x525E18, 0x525F50)
        published = bytes(vm.mem_read(vm.reg_read(reg.UC_ARM64_REG_X1), 64))

        def exported():
            # Pose::to_qvr_pose, normal S1154 mode, followed by libprediction's
            # world Rz(+90). Its right multiplication leaves translation intact.
            for i, value in enumerate((body, data, 1)):
                vm.reg_write(reg.UC_ARM64_REG_X0 + i, value)
            vm.reg_write(reg.UC_ARM64_REG_S0, 0)
            self.run(0x87DBA0, 0x87DD70)
            x, y, z = struct.unpack("<3f", vm.mem_read(data + 48, 12))
            return -y, x, z

        before = exported()
        vm.mem_write(body + 0x50, published)
        return tuple(a - b for a, b in zip(exported(), before))


class Registration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        original_path = sys.path[:]
        try:
            sys.path.insert(0, str(ROOT / "src/odm"))
            from build_controller_head_helper import factory_header
            header, _ = factory_header(PERSIST)
            from ext4 import Volume
            with PERSIST.open("rb") as stream:
                volume = Volume(stream)
                config = json.loads(volume.inode_at("/slam/xr_device_config.json").open().read())
                xml = volume.inode_at("/slam/device_calibration.xml").open().read()
            sys.path.insert(0, str(ROOT / "src/system_ext/native_services"))
            import imu_profile
            cls.xml = ElementTree.fromstring(xml)
            sys.path.insert(0, str(ROOT / "tools"))
            from generate_camera_factory_header import render_header
            cls.lens_header = render_header(xml, config, 1).decode("ascii")
            cls.rotation_vector = staticmethod(imu_profile._rotation_vector_matrix)
            imu = imu_profile.read_vrx_imu_calibration(xml, config).cpf_from_vio_imu
            cls.cpf_from_body = matrix((*imu.rotation_xyzw, *imu.translation_m))
            cls.left, cls.right = factory_matrices(config["sensor"])
            cls.sensor = config["sensor"]
        finally:
            sys.path[:] = original_path
        (ROOT / "out").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=ROOT / "out") as tmp:
            folder = Path(tmp)
            (folder / "vrx_factory_head.inc").write_text(header, encoding="ascii")
            cls.odm = compile_probe(folder, False)
            cls.ext = compile_probe(folder, True)
            cls.timing = compile_probe(folder, False, timing=True)

    def test_pairing_confirmation_cancel_and_timeout_by_hand(self):
        for hand in (0, 1):
            for peer_mask in (0, 1 << (1 - hand)):
                with self.subTest(hand=hand, peer=peer_mask):
                    result = execute(self.timing, (IDENTITY,), t0=hand, t1=peer_mask, flags=8)
                    self.assertEqual(result[0], 0)

    def test_stable_hand_survives_peer_transition_during_radio_query(self):
        for stable in (0, 1):
            for action in range(5):
                with self.subTest(stable=stable, action=action):
                    result = execute(self.timing, (IDENTITY,), t0=stable, t1=action, flags=9)
                    self.assertEqual(result[0], 0)

    def test_common_head_turn_and_relocalization(self):
        self.assertEqual(execute(self.ext, (), flags=1 << 39)[0], 0)

    def test_head_service_generation_change(self):
        self.assertEqual(execute(self.ext, (), flags=1 << 38)[0], 0)

    def test_qvr_progress_reports_each_active_stall_once(self):
        self.assertEqual(execute(self.odm, (IDENTITY,), flags=1 << 41)[0], 0)

    def test_controller_reacquisition(self):
        # First two accepted positions in wrist.log were 495 mm apart at 17 ms.
        old = (*IDENTITY[:4], -0.031, 0.001, 0.017)
        new = (*IDENTITY[:4], 0.117, -0.189, 0.450)
        self.assertEqual(execute(self.ext, (old, new), flags=1 << 34)[0], 0)

    def test_independent_hands_and_release(self):
        for side in (0, 1):
            self.assertEqual(execute(self.ext, (), flags=(1 << 35) | side)[0], 0)

    def test_trigger_contact_and_pressure_against_stock_v74(self):
        # The Pro and Quest 2 share this packing sequence. Quest 3 schedules
        # the instructions differently. No Quest 2 image is a build input.
        references = []
        for name, start, stop, pin in (
                ("quest_pro_v74", 0x9d1ac, 0x9d288,
                 "b961e66640cbf105329787e2ca5cbf378ec9a9a239ee24d4658654b42c345fb2"),
                ("quest3_v74", 0xaf62c, 0xaf73c,
                 "9fbe7c4fb328635b391ba249861d00d81e230f2ad7d4e851ec4dadc7e76e184a")):
            service = ROOT / "inputs" / name / "filesystem/odm/bin/hw/vendor.oculus.hardware.sensors@1.0-service"
            binary = service.read_bytes()
            self.assertEqual(hashlib.sha256(binary).hexdigest(), pin)
            references.append((binary, start, stop))
        with ZipFile(ROOT / "inputs/quest_pro_v74/filesystem/system_ext/priv-app/VrShell/VrShell.apk") as apk:
            avatar = apk.read("lib/arm64-v8a/libovravatar2p.so")
        self.assertEqual(hashlib.sha256(avatar).hexdigest(),
                         "98f3e334e44455d51d7186d4b79bea16cc88362669bbd16bde43b22a0064d579")
        for raw in range(11):
            for touch in (0, 1):
                travel = 0 if raw >= 9 else (10 - raw) / 10
                for side in (0, 1):
                    with self.subTest(side=side, raw=raw, touch=touch):
                        rc, _, sent = execute(self.ext, (), t0=raw, t1=touch, flags=(1 << 45) | side)
                        self.assertEqual(rc, 0)
                        masks = tuple((sent & 0xffffffff).to_bytes(4, "little"))
                        level, = struct.unpack("<f", struct.pack("<I", sent >> 32))
                        self.assertAlmostEqual(level, travel, places=6)
                        for ref in references:
                            values = quest_trigger_levels(*ref, travel, 0.5, touch)
                            self.assertEqual(values[0], 0)
                            self.assertEqual(values[1:5], masks)
                            self.assertEqual(values[7], 0.5)
                            self.assertAlmostEqual(values[8], travel, places=6)
                        for model, generation in ((2, 2), (4, 3)):
                            name, weight = avatar_index_action(avatar, model, side, level, masks[0])
                            prefix = f"hands_quest{generation}Controller_{'lr'[side]}_trigger"
                            self.assertEqual(name, prefix if travel else prefix + "_rest" if touch else None)
                            self.assertAlmostEqual(weight, travel or float(touch), places=6)

    def test_gateway_classifies_each_hand_without_rebinding(self):
        jdk = ROOT / "toolchain/local/android-sdk/jdk17tmp/jdk-17.0.20.1+1/bin"
        with tempfile.TemporaryDirectory(dir=ROOT / "out") as folder:
            subprocess.run([jdk / "javac.exe", "-J-XX:-UsePerfData", "--release", "8", "-d", folder,
                            ROOT / "src/system_ext/pose_gateway/java/ControllerPoseHealth.java",
                            ROOT / "tests/controller_registration/PoseHealthTest.java"], check=True)
            subprocess.run([jdk / "java.exe", "-XX:-UsePerfData", "-ea", "-cp", folder,
                            "local.vrx.bridge.PoseHealthTest"], check=True)

    def test_s1154_clock_query_reaches_requested_time_on_both_controller_modes(self):
        # Native gateway -> OEM clock translation -> timestamp at the actual
        # SCTRL_CLI_getPredictPoseWithQuality call. Also verify a suspend offset.
        plugin = ROOT / ("inputs/vrx_1154/filesystem/system_ext/priv-app/"
                         "ScHandShankOpenxrPlugin/lib/arm64/libprediction.so")
        code = plugin.read_bytes()
        self.assertEqual(hashlib.sha256(code).hexdigest(),
                         "8ca4930de3eb1393199055bdb181d7690e1370acbce001492a3526bfebcf9af0")
        base, sp, imu = 0x100000, 0x208000, 0x300000
        vm = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        vm.mem_map(base, 0x10000)
        vm.mem_write(base, code)
        vm.mem_map(sp - 0x8000, 0x10000)
        vm.mem_map(imu, 0x80000)
        vm.reg_write(reg.UC_ARM64_REG_SP, sp)
        vm.reg_write(reg.UC_ARM64_REG_X25, base + 0x9000)
        vm.mem_write(base + 0x90a0, struct.pack("<Q", imu))
        target = 311201 * MS
        for mode, lag in ((0, 11), (1, 22), (2, 11)):
            ring = bytearray(512008)
            ring[0x3e888] = mode
            vm.mem_write(imu, bytes(ring))
            status, _, query = execute(self.timing, bytes(ring), t0=target, flags=4)
            self.assertEqual((status, query - target), (0, lag * MS))
            for hand in (0, 1):
                for suspend in (0, 119300 * MS):
                    vm.reg_write(reg.UC_ARM64_REG_X20, hand)
                    vm.reg_write(reg.UC_ARM64_REG_X21, query)
                    for offset, clock in ((0x28, 311200 * MS), (0x50, 311200 * MS + suspend)):
                        vm.mem_write(sp + offset, struct.pack("<QQ", *divmod(clock, 10**9)))
                    vm.emu_start(base + 0x1e38, base + 0x1eb4, count=42)
                    self.assertEqual(vm.reg_read(reg.UC_ARM64_REG_PC), base + 0x1eb4)
                    bits = vm.reg_read(reg.UC_ARM64_REG_D0)
                    seconds, = struct.unpack("<d", bits.to_bytes(8, "little"))
                    self.assertAlmostEqual(seconds * 1e9, target + suspend, delta=1.)
        for bad in (0, 2**63 - 1):
            self.assertNotEqual(execute(self.timing, bytes(ring), t0=bad, flags=4)[0], 0)

    def test_single_snapshot_keeps_coordinates_and_status_together(self):
        memory = bytearray(27208)
        struct.pack_into("<ii", memory, 0, 99, 0)
        for index, quality in ((99, 0.), (100, 1.)):
            start = 8 + 136 * index
            struct.pack_into("<d", memory, start, float(index))
            struct.pack_into("<fff", memory, start+8+4*4, index, -2., 3.)
            struct.pack_into("<ff", memory, start+8+23*4, quality*2, quality)
        left, values, capture = execute(self.timing, bytes(memory), t0=0, flags=3)
        self.assertEqual((left, values[:5], capture), (0, (100, 3, 2, 1, 2), 100_000_000_000))
        right, values, capture = execute(self.timing, bytes(memory), t0=1, flags=3)
        self.assertNotEqual(right, 0)
        self.assertEqual((values[:5], capture), ((99, 3, 2, 0, 0), 99_000_000_000))
        struct.pack_into("<f", memory, 8 + 100*136 + 8 + 4*4, float("nan"))
        self.assertNotEqual(execute(self.timing, bytes(memory), t0=0, flags=3)[0], 0)

    def test_camera_ring_transition(self):
        # The first timestamp is a safe lower bound for freshness, but
        # cannot tell us which head attitude was used at publication.
        first, last = 224763363328, 224796721152
        status, _, anchor = execute(self.timing, (IDENTITY,), first, last, last + 28*MS)
        self.assertEqual((status, anchor), (0xfffffff5, 0))  # Android -EAGAIN
        # A new read/predict/read after the rollover can safely identify slot zero.
        status, _, anchor = execute(self.timing, (IDENTITY,), last, last, last + 28*MS, 5)
        self.assertEqual((status, anchor), (0, last))
        for end, target, mode in [(first, first + 81*MS, 5), (first, first - 1, 5),
                                  (first, last + 28*MS, 1), (first, last + 28*MS, 2),
                                  (first, last + 28*MS, 6), (first, last + 28*MS, 7),
                                  (last, last + 28*MS, 5),
                                  (first + 66*MS, first + 76*MS, 0),
                                  (first + 300*MS, first + 314*MS, 0)]:
            self.assertNotEqual(execute(self.timing, (IDENTITY,), first, end, target, mode)[0], 0)
        source = ROOT / "src/system_ext/pose_gateway/java"
        code = (source / "ControllerPoseGateway.java").read_text(encoding="utf8")
        self.assertIn("PoseSample pose = evidence.sample", code)
        self.assertNotIn("source.prediction.read(", code)
        self.assertIn("reading.measurementNs == -android.system.OsConstants.EAGAIN", code)
        self.assertIn("out.measurementNs = correlate(first, last, maxAgeNs);",
                      (source / "LenovoControllerPoseBridge.java").read_text(encoding="utf8"))

    def test_s1154_publish_removed_at_observation_before_quest_mapping(self):
        solver = S1154Publication(self.sensor)
        flag = 1 << 44
        body = yaw(20, (.15, -.24, -.29))
        points = (body, yaw(61, (.154, -.22, -.32)), yaw(20, (.155, -.24, -.29)))
        for observation, later in ((IDENTITY, yaw(30)), (yaw(-45), yaw(-60)),
                                   ((.5, .5, .5, .5, .3, -.7, .4), yaw(10))):
            added = solver.delta(observation)
            stamp = NOW - 40 * MS
            rc, delta, echo = execute(self.odm, (observation, later), stamp, NOW, NOW, flag | stamp)
            self.assertEqual((rc, echo), (0, stamp))
            self.assertLess(math.dist(added, delta[4:]), 1e-6)
            self.assertGreater(math.dist(added, solver.delta(later)), .003)
            published = [(*p[:4], *(x+y for x, y in zip(p[4:], added))) for p in points]
            for i, point in enumerate(points):
                rc, restored, _ = execute(self.ext, (*published, delta), t0=i, flags=flag)
                self.assertEqual(rc, 0)
                self.assertLess(math.dist(restored, point), 1e-6)

    def test_s1154_publish_interpolates_and_rejects_missing_measurements(self):
        solver = S1154Publication(self.sensor)
        flag = 1 << 44
        interval = NOW - 60 * MS
        poses = (yaw(-25), yaw(35))
        rc, delta, _ = execute(self.odm, poses, interval, NOW, NOW, flag | (NOW - 30 * MS))
        self.assertEqual(rc, 0)
        self.assertLess(math.dist(delta[4:], solver.delta(yaw(5))), 1e-6)
        for stamp in (interval - 1, NOW - 81 * MS, NOW + 1):
            self.assertNotEqual(execute(self.odm, poses, interval, NOW, NOW, flag | stamp)[0], 0)
        self.assertNotEqual(execute(self.odm, poses, interval, NOW, NOW + MS, flag | (NOW + 1))[0], 0)

    def test_head_history_delayed_second_hand(self):
        # Actual rejected request and newest timestamp. The intermediate
        # captures are synthetic because the old helper never logged them.
        target, newest = 658651757768, 658653852820
        t0, t1 = target - 7 * MS, target + MS
        first = yaw(12, (0, .5, 0))
        second = yaw(16, (.02, .52, -.01))
        third = yaw(17, (.03, .53, -.02))
        self.assertNotEqual(execute(self.odm, (second, third), t1, newest, target)[0], 0)
        expected = execute(self.odm, (first, second), t0, t1, target)
        self.assertEqual((expected[0], expected[2]), (0, t0))
        actual = execute(self.odm, (first, second, third), t0, t1, target, flags=1 << 42)
        self.assertEqual(actual, expected)

    def test_head_history_wrap_expiry_and_6dof_loss(self):
        self.assertEqual(execute(self.odm, (IDENTITY,), t0=NOW, flags=1 << 43)[0], 0)

    def test_factory_order_and_prediction(self):
        for degrees, delta in ((0, 0), (47, -10), (-137, 20), (174, 10)):
            with self.subTest(degrees=degrees, delta=delta):
                raw = yaw(degrees, (0.3, -0.2, 0.4))
                prev = yaw(degrees - 30, (0.28, -0.2, 0.4))
                status, result, anchor = execute(self.odm, (prev, raw), NOW-20*MS, NOW, NOW+delta*MS)
                self.assertEqual(status, 0)
                self.assertEqual(anchor, NOW-20*MS if delta < 0 else NOW)
                expected = yaw(degrees + 1.5*delta, (0.3+0.001*delta, -0.2, 0.4))
                target = product(product(self.left, matrix(expected)), self.right)
                self.assertLess(max(abs(a-b) for a, b in zip(matrix(result), target)), 2e-6)

    def test_static_hands_through_head_motion_and_recenter(self):
        hands = (yaw(17, (-0.21, 1.14, -0.32)), yaw(-34, (0.27, 1.25, -0.51)))
        for angle in (0, 63, -112):
            world = yaw(angle, (0.5, -0.04, 0.2))
            for tilt in (-90, 0, 65):
                raw = yaw(tilt, (0.31, 1.52, 0.03))
                status, head, _ = execute(self.odm, (IDENTITY, raw))
                self.assertEqual(status, 0)
                # Independent VRX world -> Quest world yaw and translation.
                x, y, z, w = head[:4]
                s, c = world[1], world[3]
                quest = (c*x+s*z, c*y+s*w, c*z-s*x, c*w-s*y,
                         *product(matrix(world), matrix(head))[12:15])
                for body in hands:
                    status, result, _ = execute(self.ext, (quest, head, body))
                    self.assertEqual(status, 0)
                    expected = product(matrix(world), matrix(body))
                    self.assertLess(max(abs(a-b) for a, b in zip(matrix(result), expected)), 2e-6)

    def test_rigid_registration_preserves_head_relative_pose(self):
        # Both table observations are ring-down. Also test a deliberately
        # tilted moving hand: a per-controller leveling filter would fail.
        for raw in ((0.241, 0.379, 0.887, -0.105), (0.125, 0.394, 0.908, -0.064),
                    (0.5, 0.5, 0.5, 0.5)):
            body = (*[v/math.hypot(*raw) for v in raw], 0.23, -0.37, -0.49)
            for degrees in (-7, 0, 9):
                roll = math.radians(degrees) / 2
                s, c = math.sin(roll), math.cos(roll)
                _, y, _, w, *_ = yaw(65)
                # Heading followed by an inconsistent HMD roll estimate.
                quest = (y*s, y*c, w*s, w*c, 0, 0, 0)
                result, pose, _ = execute(self.ext, (quest, IDENTITY, body))
                self.assertEqual(result, 0)
                expected = product(matrix(quest), matrix(body))
                self.assertLess(max(abs(a-b) for a, b in zip(matrix(pose), expected)), 2e-6)
                relative = product(inverse(matrix(quest)), matrix(pose))
                self.assertLess(max(abs(a-b) for a, b in zip(relative, matrix(body))), 2e-6)

    def test_calibrated_ray_and_grip_use_same_floor_even_when_looking_down(self):
        # S1154 gives both hands the same local 5 mm aim offset.
        s = math.sqrt(0.5)
        for sign in (-1, 1):
            head = (-s, 0, 0, s, 0, 1.5, 0)
            quest = (-s*sign, 0, 0, s*sign, 0, 0.5, 0)
            wrist = (0, 0, s, s, .2, .82, -.6)
            for offset in ((.005, 0, 0), (0, -.012, .008)):
                xyz = product(matrix(wrist), matrix(IDENTITY[:4] + offset))[12:15]
                point = (*wrist[:4], *xyz)
                rc, mapped, _ = execute(self.ext, (quest, head, wrist, IDENTITY, point),
                                        flags=1 << 40)
                self.assertEqual(rc, 0)
                self.assertLess(math.dist(mapped[4:], (xyz[0], xyz[1]-1, xyz[2])), 1e-6)

    def test_body_gyro_uses_wrist_and_head_registration(self):
        # A local X spin after +90 degrees about Z is world Y.
        # A second +90 degree Z turn in the Quest reference makes it -X.
        s = math.sqrt(.5)
        wrist = (0, 0, s, s, 0, 0, 0)
        for quest, vrx, expected in ((IDENTITY, IDENTITY, (0, 1, 0)),
                                     (wrist, IDENTITY, (-1, 0, 0)),
                                     (IDENTITY, wrist, (1, 0, 0))):
            for sign in (-1, 1):
                q = tuple(x * sign for x in wrist)
                poses = [quest, vrx, q, IDENTITY, (0, 0, 0, 1, 1, 0, 0)]
                rc, result, _ = execute(self.ext, poses, flags=1 << 33)
                self.assertEqual(rc, 0)
                for a, b in zip(result[4:], expected):
                    self.assertAlmostEqual(a, b, places=5)

    def test_delivery_compensates_transport_only(self):
        pose = yaw(90, (.15, .33, -.48))
        def delivered(ms, linear=IDENTITY, angular=IDENTITY):
            return execute(self.ext, (pose, linear, angular), target=NOW,
                           t1=NOW + ms * MS, flags=1 << 37)[:2]
        for dt in (-1, 0, 9, 60):
            status, actual = delivered(dt)
            self.assertEqual(status, 0)
            for a, b in zip(actual, pose):
                self.assertAlmostEqual(a, b, places=6)
        for ms in (0, 3, 10, 40):
            status, actual = delivered(ms, (0,0,0,1,1,-2,3), (0,0,0,1,2,0,0))
            self.assertEqual(status, 0)
            dt = min(ms / 1000, 1 / 90)
            a, b = math.sin(dt) / math.sqrt(2), math.cos(dt) / math.sqrt(2)
            expected = (a,b,a,b,.15+dt,.33-2*dt,-.48+3*dt)
            for value, want in zip(actual, expected):
                self.assertAlmostEqual(value, want, places=6)
        self.assertNotEqual(delivered(81)[0], 0)
        self.assertNotEqual(delivered(5, (0,0,0,1,math.nan,0,0))[0], 0)

    def test_injection_rechecks_after_binder_wait(self):
        for delay, latest, valid, expected in (
                (1, 7, True, True), (80, 7, True, True), (81, 7, True, False),
                (100, 7, True, False), (0, 8, True, False), (1, 7, False, False),
                (-5, 7, True, True), (-6, 7, True, False)):
            with self.subTest(delay=delay, latest=latest, valid=valid):
                flags = (1 << 32) | (int(valid) << 16) | latest
                status, _, _ = execute(self.ext, (IDENTITY,), t0=7, t1=NOW+delay*MS,
                                       target=NOW, flags=flags)
                self.assertEqual(status == 0, expected)

    def test_timing_and_invalid_tracking(self):
        valid = (IDENTITY,) * 3
        bad = (0, 0, 0, 0, 0, 0, 0)
        for index in range(3):
            poses = list(valid)
            poses[index] = bad
            self.assertNotEqual(execute(self.ext, poses)[0], 0)
        for delta, accepted in ((-81, False), (-80, True), (5, True), (6, False)):
            self.assertEqual(execute(self.ext, valid, target=NOW+delta*MS)[0] == 0, accepted)
        for previous, delta, accepted in ((0, 6, False), (0, 5, True), (1990, -11, False),
                                          (1990, 101, False), (1990, 100, True), (1800, 6, False)):
            self.assertEqual(execute(self.odm, valid, previous*MS, NOW, NOW+delta*MS)[0] == 0, accepted)
        self.assertNotEqual(execute(self.odm, (IDENTITY, bad))[0], 0)

    def test_s1154_emitted_led_points_and_normals_reproject_in_the_injected_body(self):
        """Run Lenovo's two ARM64 basis changes independently of the profile writer."""
        stock = ROOT / "inputs/vrx_1154/filesystem"
        with ZipFile(stock / "vendor/app/ScHandShankService/ScHandShankService.apk") as apk:
            solver = apk.read("lib/arm64-v8a/libsctrl.so")
        plugin = stock / "system_ext/priv-app/ScHandShankOpenxrPlugin/lib/arm64/libprediction.so"
        prediction = plugin.read_bytes()
        self.assertEqual(hashlib.sha256(solver).hexdigest(),
                         "6c728c3882ada707a2d521a6dd51d1f37b995538278ecdf0b7bac1a77f542e8c")
        self.assertEqual(hashlib.sha256(prediction).hexdigest(),
                         "8ca4930de3eb1393199055bdb181d7690e1370acbce001492a3526bfebcf9af0")
        vm = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        base, pred, data = 0x400000, 0x100000, 0x200000
        for addr, code in ((base, solver), (pred, prediction)):
            vm.mem_map(addr, (len(code) + 0x2fff) & ~4095)
            vm.mem_write(addr, code)
        vm.mem_map(data, 0x10000)
        sp = data + 0x8000
        vm.reg_write(reg.UC_ARM64_REG_SP, sp)
        # Constructor fills the OEM pre- and post-rotation matrices.
        vm.emu_start(pred + 0x1330, pred + 0x13a4)

        def convert(raw):
            vm.mem_write(data + 0x50, struct.pack("<16f", *raw))
            vm.reg_write(reg.UC_ARM64_REG_X0, data)
            vm.reg_write(reg.UC_ARM64_REG_X1, sp + 0xd0)
            vm.reg_write(reg.UC_ARM64_REG_W2, 1)
            vm.reg_write(reg.UC_ARM64_REG_S0, 0)
            vm.reg_write(reg.UC_ARM64_REG_LR, data + 0x1000)
            vm.emu_start(base + 0x16eac4, data + 0x1000, count=200)
            self.assertEqual(vm.reg_read(reg.UC_ARM64_REG_PC), data + 0x1000)
            # Start after SCTRL_CLI_getPredictPoseWithQuality, end before Eigen
            # converts the resulting 3x3 to a quaternion. No prediction here.
            vm.reg_write(reg.UC_ARM64_REG_X29, sp + 0x160)
            vm.reg_write(reg.UC_ARM64_REG_X23, sp + 0x20)
            vm.reg_write(reg.UC_ARM64_REG_X24, sp + 0xd0)
            vm.emu_start(pred + 0x1eb8, pred + 0x2010)
            return struct.unpack("<16f", vm.mem_read(sp + 0x50, 64))

        sys.path.insert(0, str(ROOT / "src/system_ext/config"))
        try:
            import vrx_controller_geometry as geometry
        finally:
            sys.path.pop(0)
        raw = geometry.SCTRL_CONFIG.read_text(encoding="ascii")

        def values(name, hand):
            rows = re.findall(name + r":\s*\[([^\]]+)\]", raw)
            return tuple(map(float, rows[1-hand].split(",")))

        for hand, text in enumerate(geometry.tracking_profiles()):
            points = json.loads(text)["TrackedObject"]["ModelPoints"]
            self.assertEqual(set(points), {f"Point{i}" for i in range(14)})
            for pose in (IDENTITY, yaw(53, (.22, -.58, 1.26)), (.5, .5, -.5, .5, .4, .6, -.3)):
                sensor = matrix(pose)
                published = convert(sensor)
                for offset, name in ((0, "leds_pos"), (3, "leds_normal")):
                    raw_values = values(name, hand)
                    for i in range(14):
                        physical = raw_values[3*i:3*i+3]
                        local = points[f"Point{i}"][offset:offset+3]
                        # Move the OEM sensor origin along this marker vector.
                        # This must match the same vector in the advertised pose.
                        shifted = product(sensor, matrix((0, 0, 0, 1, *physical)))
                        expected = convert(shifted)
                        actual = product(published, matrix((0, 0, 0, 1, *local)))
                        self.assertLess(math.dist(expected[12:15], actual[12:15]), 3e-7,
                                        (hand, name, i))

    def test_controller_points_in_factory_camera_frames(self):
        # Place a known point in each physical lens frame. Predict where Quest
        # must see it via the factory IMU profile, independently of the helper.
        state = self.xml.find("SFConfig/Stateinit")
        body_from_a = rigid(self.rotation_vector(numbers(state, "ombc")), numbers(state, "tbc"))
        quest = yaw(24, (0.1, 1.6, -0.1))
        for name in ("ctrl-trackingA", "ctrl-trackingB", "rgb-left", "rgb-right"):
            rig = self.xml.find(f"Camera[@cam_name='{name}']/Rig")
            rows = numbers(rig, "rowMajorRotationMat")
            camera_from_a = rigid([rows[i:i+3] for i in (0, 3, 6)], numbers(rig, "translation"))
            body_from_camera = product(body_from_a, inverse(camera_from_a))
            quest_from_camera = product(matrix(quest), product(self.cpf_from_body, body_from_camera))
            for pose in (IDENTITY, (0.5, -0.5, 0.5, 0.5, 0.23, -0.34, 0.51)):
                status, head, _ = execute(self.odm, (IDENTITY, pose))
                self.assertEqual(status, 0)
                vrx_from_camera = product(product(self.left, matrix(pose)), body_from_camera)
                for point in ((-0.1, 0.12, 0.36), (0.27, -0.15, 0.9)):
                    with self.subTest(lens=name, point=point):
                        vrx_point = product(vrx_from_camera, matrix(yaw(0, point)))[12:15]
                        status, body, _ = execute(self.ext, (quest, head, yaw(47, vrx_point)))
                        self.assertEqual(status, 0)
                        observed = product(inverse(quest_from_camera), matrix(body))[12:15]
                        self.assertLess(math.dist(point, observed), 2e-6)

    def test_passthrough_rgb_lines_and_depth_in_factory_frame(self):
        # Forward via the original XML. Decode via the independent generated
        # calibration records, including their lens order and extrinsics.
        # This tests camera input to MR, not its renderer or panel warp.
        state = self.xml.find("SFConfig/Stateinit")
        body_from_a = rigid(self.rotation_vector(numbers(state, "ombc")), numbers(state, "tbc"))
        cpf_from_a = product(self.cpf_from_body, body_from_a)
        records = [line for line in self.lens_header.splitlines() if line.startswith('    {"')]
        origins = []
        for index, name in enumerate(("rgb-left", "rgb-right"), 4):
            entry = records[index]
            self.assertTrue(entry.startswith('    {"' + name + '", 2460, 2460, '))
            focal, center, coeff, rotation, trans = [
                tuple(map(float, block.split(","))) for block in re.findall(r"\{([^{}\"]+)\}", entry)]
            lens = self.xml.find(f"Camera[@cam_name='{name}']")
            optics, rig = lens.find("Calibration"), lens.find("Rig")
            native = numbers(optics, "radial_distortion")[:4]
            f = numbers(optics, "focal_length")
            c = numbers(optics, "principal_point")
            rows = numbers(rig, "rowMajorRotationMat")
            camera_from_cpf = product(rigid([rows[i:i+3] for i in (0, 3, 6)],
                                            numbers(rig, "translation")), inverse(cpf_from_a))
            decoded = product(cpf_from_a, inverse(rigid([rotation[i:i+3] for i in (0, 3, 6)], trans)))
            origins.append(decoded[12])

            def radius(theta, k):
                return theta + sum(v*theta**(3+2*i) for i, v in enumerate(k))

            limit = math.atan(float(optics.get("distortion_limit")))
            self.assertAlmostEqual(radius(limit, coeff), float(optics.get("undistortion_limit")), delta=1e-6)
            for i in range(101):
                t = i * limit / 100
                self.assertGreater(1 + sum((3+2*j)*v*t**(2+2*j) for j, v in enumerate(coeff)), 0)
            for depth in (0.4, 1.0, 2.0):
                for row in (-0.3, 0.0, 0.3):
                    for col in range(-5, 6):
                        point = (depth*col/10, depth*row, -depth)
                        x, y, z = product(camera_from_cpf, matrix((*IDENTITY[:4], *point)))[12:15]
                        self.assertGreater(z, 0)
                        rho = math.hypot(x, y)
                        theta = math.atan2(rho, z)
                        self.assertLess(theta, limit)
                        pix = [c[i] + f[i]*v*radius(theta, native)/rho for i, v in enumerate((x, y))]
                        self.assertTrue(all(0 <= v < 2460 for v in pix))
                        uv = [(v-center[i])/focal[i] for i, v in enumerate(pix)]
                        r = math.hypot(*uv)
                        lo, hi = 0., limit
                        for _ in range(40):
                            mid = (lo + hi)/2
                            if radius(mid, coeff) < r:
                                lo = mid
                            else:
                                hi = mid
                        scale = z*math.tan(mid)/r if r else 0.
                        recovered = product(decoded, matrix((*IDENTITY[:4], uv[0]*scale, uv[1]*scale, z)))
                        self.assertLess(math.dist(point, recovered[12:15]), 1e-5)
        self.assertLess(origins[0], 0)
        self.assertGreater(origins[1], 0)

    def test_matching_wire_contract(self):
        self.assertEqual((ROOT / "src/odm/vrx_controller_qvr_protocol.h").read_text(),
                         (ROOT / "src/system_ext/controller/vendor_protocol/vrx_controller_qvr_protocol.h").read_text())
        for elf in (self.odm, self.ext):
            for age, seq, flags, ok in ((0, 1, 4, True), (60, 1, 4, True), (101, 1, 4, False),
                                        (-1, 1, 4, False), (10, 2, 4, False), (10, 1, 1, False)):
                result = execute(elf, (IDENTITY,), NOW-age*MS, seq, NOW, flags)[0]
                self.assertEqual(result == 0, ok)

    def test_transport_uses_only_registered_body(self):
        source = ROOT / "src/system_ext/controller/gateway_state/source/vrx_controller_state_stream.cpp"
        code = source.read_text(encoding="utf-8")
        self.assertIn("RegisterControllerSample(", code)
        self.assertIn("body.position = samples[hand].body.position;", code)
        self.assertIn("ControllerAngularVelocityInQuest(", code)
        self.assertNotIn("head_bias", code)
        self.assertNotIn("aligned = body", code)
        self.assertNotIn("identity_fallback", code)


class MotionAxes(unittest.TestCase):
    def test_motion_is_local_and_handles_quaternion_sign(self):
        sys.path.insert(0, str(ROOT / "tools/controller_probe"))
        from analyze_controller_motion import motion
        # Rotate a quarter turn about Z, then spin around the local X axis.
        h = math.sqrt(.5)
        lines = []
        for i in range(3):
            a = i * .02
            c, s = math.cos(a) * h, math.sin(a) * h
            q = [v * (-1)**i for v in (s, s, c, c)]
            for hand in (0, 1):
                stamp = NOW + i * 40 * MS
                lines.append(f"stream=sample hand={hand} t={stamp} measured={stamp-20*MS} "
                             f"quality=1 q={json.dumps(q, separators=(',', ':'))} w=[1,0,0]")
        for row in motion(lines):
            self.assertEqual(row["moving_pairs"], 2)
            self.assertLess(row["median_body_error_rad_s"], 1e-6)
            self.assertGreater(row["median_world_error_rad_s"], 1)
        with self.assertRaises(ValueError):
            motion(lines + lines)


class ControllerProfiles(unittest.TestCase):
    def test_v74_action_constructors(self):
        # Exercise the actual v74 selectors and copy, without a prior build.
        before, sdk = sys.path[:], os.environ.get("VRX_ANDROID_SDK")
        try:
            sys.path[:0] = [str(ROOT / "recipes/images/odm_apex"), str(ROOT / "tools")]
            from build_xr_apex import load_modules
            from verify_controller_alignment import installed_frames
            from controller_probe.replay_index import ControllerHand, POINT, TOUCH, replay
            modules = load_modules(ROOT / "toolchain/local/android-sdk")
            apex = ROOT / "inputs/quest_pro_v74/filesystem/odm/apex/com.meta.xr.apex"
            with ZipFile(apex) as archive:
                payload = io.BufferedReader(io.BytesIO(archive.read("apex_payload.img")))
            driver = modules["ext4"].Volume(payload).inode_at("/priv-app/VrDriver/VrDriver.apk")
            with ZipFile(io.BytesIO(driver.open().read())) as apk:
                code = bytearray(apk.read("lib/arm64-v8a/libvrapiimpl.so"))
            self.assertEqual(hashlib.sha256(code).hexdigest(),
                             "600e0e01ac844e4981537cd72577af84046793e986f8f3a1e5345986c202f681")
            original = bytes(code)
            # Stand in for the unrelated optical code in the last LOAD.
            table, address = (len(code) + 4095) & ~4095, 0x7ad000
            code.extend(bytes(table + 1732 - len(code)))
            code[table:table + 10*56] = original[64:64 + 10*56]
            struct.pack_into("<Q", code, 32, table)
            struct.pack_into("<II6Q", code, table+4*56, 1, 5, table, address, address,
                             1732, 1732, 4096)
            registered = modules["guardian"].select_vrx_ring_model(bytes(code))
            with tempfile.TemporaryDirectory(dir=ROOT / "out") as tmp:
                client, _ = modules["guardian"].adapt_controller_frames(registered, Path(tmp))
                altered = bytearray(registered)
                altered[0x340094] ^= 1
                with self.assertRaisesRegex(ValueError, "finger solver"):
                    modules["guardian"].adapt_controller_frames(altered, Path(tmp))
        finally:
            sys.path[:] = before
            if sdk is None:
                os.environ.pop("VRX_ANDROID_SDK", None)
            else:
                os.environ["VRX_ANDROID_SDK"] = sdk
        a = math.radians(42.34) / 2
        grip = struct.pack("<7f", math.sin(a), 0, 0, math.cos(a), 0, -.012, .008)
        aim = struct.pack("<7f", 0, 0, 0, 1, .005, 0, 0)
        self.assertEqual(struct.pack("<7f", *installed_frames(client)["grip"]), grip)
        # Replay the actual OpenXR joints, independently of avatar animation.
        rows = replay(original, client)["controller_source_replay"]
        for row in rows:
            if row["state"] == hex(POINT) and row["travel"] == 1:
                self.assertLess(row["stock_pip_deg"], 15)
                self.assertGreater(row["candidate_pip_deg"], 45)
        stock, adapted = ControllerHand(original), ControllerHand(client)
        for side in (0, 1):
            for state in (0, POINT, TOUCH):
                for level in (0., .01, .5, 1.):
                    # A grip alone cannot force index contact. A pressed
                    # trigger must keep the native grip and all other joints.
                    expected = TOUCH if level > .01 else state
                    self.assertEqual(adapted.solve(side, level, state, grip=1.),
                                     stock.solve(side, level, expected, grip=1.))
                    for model in (2, 3, 4, 5, 6):
                        self.assertEqual(adapted.solve(side, level, state, family=model, curl=.6),
                                         stock.solve(side, level, state, family=model, curl=.6))
                    self.assertEqual(adapted.solve(side, level, state, family=0),
                                     stock.solve(side, level, expected, family=0))
                self.assertEqual(adapted.solve(side, 1., state, unrestricted=True),
                                 stock.solve(side, 1., TOUCH, unrestricted=True))
        vm = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        for pc, size in ((0x4c5000, 0x3000), (0x4bb000, 4096), (0x3c2000, 4096), (0x2b1000, 4096)):
            vm.mem_map(pc, size)
            vm.mem_write(pc, client[pc:pc+size])
        vm.mem_map(address, 4096)
        vm.mem_write(address, client[table:])
        for device, model, row in ((-1, 6000, 2), (0, 6000, 2), (0x104, 6000, 2), (0x100, 4000, 1),
                                   (0x105, 7000, 4), (0x10e, 8000, 5), (0x226, 0, 0)):
            vm.reg_write(reg.UC_ARM64_REG_W0, device & 0xffffffff)
            vm.emu_start(0x3c2694, 0x3c26fc, count=48)
            self.assertEqual(vm.reg_read(reg.UC_ARM64_REG_W0), model)
            vm.emu_start(0x2b10a0, 0x2b1130, count=48)
            self.assertEqual(vm.reg_read(reg.UC_ARM64_REG_W0), row)
        for seen in (4007, 6002, 7001, 8003):
            vm.reg_write(reg.UC_ARM64_REG_W0, seen)
            vm.emu_start(0x3c2684, 0x3c26fc, count=2)
            self.assertEqual(vm.reg_read(reg.UC_ARM64_REG_PC), 0x3c26fc)
            self.assertEqual(vm.reg_read(reg.UC_ARM64_REG_W0), seen)
        vm.mem_map(0x900000, 8192)
        vm.reg_write(reg.UC_ARM64_REG_SP, 0x900000)
        for start, call, field, expected in (
                (0x4c5540, 0x4c5558, 16, grip), (0x4c55bc, 0x4c55d8, 2, aim),
                (0x4c67ec, 0x4c680c, 16, grip), (0x4c6870, 0x4c6894, 2, aim),
                (0x4c7cf4, 0x4c7d14, 16, grip), (0x4c7d78, 0x4c7d9c, 2, aim)):
            with self.subTest(start=hex(start)):
                vm.reg_write(reg.UC_ARM64_REG_X4, 0)
                vm.emu_start(start, start+8)
                # Skip only the Plus/Pro static initializer. The selector
                # survives in an ABI-preserved register in both cases.
                vm.emu_start(start + (8 if start < 0x4c6000 else 12), call)
                self.assertEqual(vm.reg_read(reg.UC_ARM64_REG_W2), field)
                vm.mem_write(0x901010, bytes(28))
                vm.reg_write(reg.UC_ARM64_REG_X20, 0x901000)
                vm.emu_start(0x4bb414, 0x4bb424)
                self.assertEqual(vm.mem_read(0x901010, 28), expected)
                damaged = bytearray(client)
                damaged[call] ^= 1
                with self.assertRaises(ValueError):
                    installed_frames(damaged)
        with self.assertRaises(ValueError):
            installed_frames(client[:-1] + bytes([client[-1] ^ 1]))


class LogAudit(unittest.TestCase):
    def test_separate_source_motion_from_registration(self):
        sys.path.insert(0, str(ROOT / "tools"))
        try:
            from verify_controller_alignment import stationary_drift
        finally:
            sys.path.pop(0)
        # Lowering the head by 30 cm while the controller stays still
        # must not be reported as a change in the controller's height.
        rows = []
        for target, head, source, mapped in ((100, 1, .5, .6), (200, .7, .5, .6), (300, .7, .47, .58)):
            key = f"hand=0 target={target} capture={target-10}"
            rows.extend([
                f"VrxCompat contact {key} ref=7 up=0,1,0 qvr_up=0,1,0 body_y={mapped} head_y={head}",
                f"VrxCompat floor_ray {key} epoch=3 dy={mapped-source}",
                f"VrxCompat local {key} body=0,{mapped-head},0",
                f"VrxCompat local_q {key} body=0,0,0,1",
            ])
        still = stationary_drift(rows, 100, 200, 0)["left"]["last_minus_first_mm"]
        self.assertEqual(still["head"], -300)
        self.assertEqual(still["lenovo_ring"], 0)
        self.assertEqual(still["quest_ring"], 0)
        rows[8] += " source_y=.47"
        report = stationary_drift(rows[:10], 100, 300, 0)["left"]
        self.assertEqual(report["direct_source_heights"], 1)
        self.assertEqual(report["last_minus_first_mm"]["lenovo_ring"], -30)
        self.assertEqual(report["last_minus_first_mm"]["quest_ring"], -20)
        self.assertEqual(report["last_minus_first_mm"]["registration_contribution"], 10)
        self.assertIsNone(report["prediction_delta_peak_abs_mm"])
        direct = rows[:]
        direct[0] += " source_y=.5"
        direct.extend(["VrxCompat prediction hand=0 target=100 capture=90 raw_y=.5 delta=0,0,0",
                       "VrxCompat prediction hand=0 target=300 capture=290 raw_y=.48 delta=.01,-.01,-.02"])
        matched = stationary_drift(direct, 100, 300, 0)["left"]
        self.assertEqual(matched["prediction_delta_peak_abs_mm"], [10, 10, 20])
        self.assertEqual(matched["body_y_last_minus_first_mm"],
                         {"before_prediction": -20, "after_prediction": -30})
        shifted = direct[:]
        shifted[0] = shifted[0].replace("source_y=.5", "source_y=.47 published_y=.5 shift=0,.03,0")
        shifted[8] += " published_y=.47 shift=.03,0,0"
        corrected = stationary_drift(shifted, 100, 300, 0)["left"]
        self.assertEqual(corrected["published_vs_corrected_drift_y_mm"],
                         {"published": -30, "corrected": 0})
        self.assertEqual(corrected["body_y_last_minus_first_mm"],
                         matched["body_y_last_minus_first_mm"])
        shifted[0] = shifted[0].replace("shift=0,.03", "shift=0,-.03")
        with self.assertRaises(ValueError):
            stationary_drift(shifted, 100, 300, 0)
        direct[-1] = direct[-1].replace("capture=290", "capture=289")
        with self.assertRaises(ValueError):
            stationary_drift(direct, 100, 300, 0)
        for index, old, new in [(4, "ref=7", "ref=8"), (5, "epoch=3", "epoch=4"),
                                (7, "capture=190", "capture=189")]:
            bad = rows[:]
            bad[index] = bad[index].replace(old, new)
            with self.assertRaises(ValueError):
                stationary_drift(bad, 100, 300, 0)

    def test_stationary_pair_motion_distinguishes_shared_shift_from_spread(self):
        sys.path.insert(0, str(ROOT / "tools"))
        try:
            from verify_controller_alignment import stationary_drift
        finally:
            sys.path.pop(0)
        rows = []
        for h in (0, 1):
            for capture, offset in ((100, 0), (200, 1)):
                key = f"hand={h} target={capture+2+h} capture={capture}"
                height = .1 - .03 * offset
                origin = f"{h*.2+.01*offset:.2f},{height},{-.5-.04*offset}"
                rows += [
                    f"VrxCompat contact {key} ref=5 up=0,1,0 qvr_up=0,1,0 "
                    f"body_y={height} head_y=1 source_y={height}",
                    f"VrxCompat floor_ray {key} epoch={h} origin={origin} dir=0,0,-1",
                ]
        def motion(lines):
            return stationary_drift(lines, 100, 300)["pair_motion"]

        still = motion(rows)
        self.assertEqual(still["shared_captures"], 2)
        self.assertEqual(still["midpoint_last_minus_first_mm"], [10, -30, -40])
        low, high = still["center_distance_range_mm"]
        self.assertEqual(low, high)
        changed = rows[:]
        changed[-1] = changed[-1].replace("origin=0.21,", "origin=0.26,")
        self.assertGreater(motion(changed)["center_distance_range_mm"][1], high + 49)
        for old, new in (("capture=200", "capture=201"), ("ref=5", "ref=6")):
            self.assertIsNone(motion(rows[:4] + [row.replace(old, new) for row in rows[4:]]))
        vertical = [line.replace(" up=0,1,0", " up=0,0,1").replace("dir=0,0,-1", "dir=0,-1,0")
                    for line in rows]
        self.assertIsNone(motion(vertical))
        with self.assertRaises(ValueError):
            motion(rows[:-1] + [rows[-1].replace("dir=0,0,-1", "dir=0,-1,0")])

    def test_replay_same_hand_time_and_signed_rotation(self):
        sys.path.insert(0, str(ROOT / "tools"))
        try:
            from verify_controller_alignment import replay_frames
        finally:
            sys.path.pop(0)
        # Half-turn around Y, translated body. Aim quaternion uses the
        # equivalent opposite sign. Grip turns 90 degrees in local X.
        s = math.sqrt(.5)
        frames = {"aim": (0, 0, 0, 1, .005, 0, 0), "grip": (s, 0, 0, s, 0, -.012, .008)}
        p = "VrxCompat local hand=0 target=100 body=1,2,3 aim=.995,2,3 grip=1,1.988,2.992"
        q = f"VrxCompat local_q hand=0 target=100 body=0,1,0,0 aim=0,-1,0,0 grip=0,{s},{-s},0"
        report = replay_frames([q, p], frames, 0)
        self.assertTrue(report["passed"])
        self.assertFalse(report["physical_alignment_verified"])
        self.assertFalse(replay_frames([p, q], frames)["passed"])
        for wrong in (p.replace("=100", "=101"), p.replace("hand=0", "hand=1"),
                      p.replace(".995", "1.005"), p.replace("2.992", "3.008")):
            self.assertFalse(replay_frames([wrong, q], frames, 0)["passed"])
        with self.assertRaises(ValueError):
            replay_frames([p, q.replace("body=0,1", "body=0,0")], frames, 0)
        with self.assertRaises(ValueError):
            replay_frames([p, q, q], frames, 0)

    def test_prediction_clock_uses_the_matching_hand_thread_and_observation(self):
        sys.path.insert(0, str(ROOT / "tools"))
        try:
            from verify_controller_alignment import PredictionClock
        finally:
            sys.path.pop(0)

        def report(rows):
            audit = PredictionClock()
            for n, line in enumerate(rows, 1):
                audit.read(n, line)
            return audit.summary()

        prefix = " 1797794952.129  6601  6618 D "
        native = prefix + "SCTRL_CLIENT: predict_dt0: 420.500000, 420.521000, 420.530000; 0.030000, 0.009000, 0.009000"
        gateway = prefix + "VrxCompat: VrxCompat "
        request = gateway + "request hand=1 target=311030000000 query=311041000000"
        sample = gateway + "prediction hand=1 target=311030000000 capture=311000000000 raw_y=0"
        ok = report([native, request, sample])
        self.assertEqual(ok["matched_by_hand"], [0, 1])
        self.assertEqual(ok["max_time_error_us"], [None, 0.])
        self.assertEqual(ok["error_count"], 0)
        for other in (native.replace("dt0", "dt1"), native.replace("6618", "6619"),
                      native.replace("6601", "6602")):
            self.assertEqual(report([other, request, sample])["matched_by_hand"], [0, 0])
        for other in (sample.replace("hand=1", "hand=0"), sample.replace("311030", "311031")):
            self.assertEqual(report([native, request, other])["matched_by_hand"], [0, 0])
        clamped = native[:-8] + "0.001000"
        self.assertEqual(report([clamped, request, sample])["max_time_error_us"], [None, 8000.])
        self.assertEqual(report([clamped, request, sample])["error_count"], 1)
        self.assertEqual(report([native, request.replace("311041", "311030"), sample])["error_count"], 1)

    def test_last_submission_projection_is_per_hand_and_bound_to_loss_time(self):
        sys.path.insert(0, str(ROOT / "tools"))
        try:
            from verify_controller_alignment import TrackingTrace
        finally:
            sys.path.pop(0)
        trace = TrackingTrace()
        sample = ("VrxCompat last_submit hand=0 loss=1000000000 target=750000000 "
                  "capture=730000000 epoch=2 body=0,-0.14,-0.4 q=0,0,0,1")
        loss = "pose_timeout hand=0 timestamp=1000000000 age_ms=250"
        trace.read(1, sample)
        trace.read(2, loss.replace("hand=0", "hand=1"))
        trace.read(3, loss)
        trace.read(4, sample)
        trace.read(5, loss.replace("1000000000", "1000000001"))
        trace.read(6, loss)
        missed, matched, stale, duplicate = trace.summary()["losses"]
        for row in (missed, stale, duplicate):
            self.assertNotIn("last_submit", row)
        data = matched["last_submit"]
        self.assertFalse(data["optical_detection_verified"])
        self.assertEqual(data["capture_before_loss_ms"], 270)
        self.assertEqual(data["target_before_loss_ms"], 250)
        for name in ("trackingA", "trackingB"):
            self.assertEqual(data["predicted_leds"][name], {"in_frame": 14, "facing_lens": 7})
        # A controller behind the head must not pass a front-camera projection.
        trace.read(7, sample.replace("-0.4 ", "0.4 "))
        trace.read(8, loss)
        lenses = trace.losses[-1]["last_submit"]["predicted_leds"]
        self.assertEqual(len(lenses), 4)
        self.assertTrue(all(v["in_frame"] == 0 for v in lenses.values()))
        with self.assertRaises(ValueError):
            trace.read(9, sample.replace("750000000", "1000000001"))

    def test_log_integrity(self):
        sys.path.insert(0, str(ROOT / "tools"))
        try:
            from verify_controller_alignment import inspect_lines
        finally:
            sys.path.pop(0)
        rows = [f"controller align hand={hand} source=quest-qvr target_ns=100 "
                "quest_head=0,0,1 lenovo_head=0,0,0 raw_body=1,0,0 final_body=0,1,1"
                for hand in (0, 1)]
        self.assertTrue(inspect_lines(rows)["passed"])
        trace = ["SCTRL : Frame 4130: 225030029312", "SCTRL : Controller0 status: Lost",
                 "pose_timeout hand=1 age_ms=250", "SCTRL : Frame 4131: 225330003968",
                 "OEM pose resumed hand=1 gapMs=320"]
        report = inspect_lines(rows + trace)
        self.assertFalse(report["passed"])
        self.assertTrue(report["geometry_passed"])
        self.assertEqual(report["tracking"]["losses"][0]["last_sctrl"], "Lost")
        self.assertAlmostEqual(report["tracking"]["losses"][0]["image_gap_ms"], 299.975)
        self.assertEqual(report["tracking"]["reported_recoveries"], [0, 1])
        waiting = inspect_lines(rows + ["pose_loss hand=0 age_ms=0"])
        self.assertFalse(waiting["passed"])
        self.assertEqual(waiting["tracking"]["loss_count"], 0)
        self.assertEqual(waiting["tracking"]["no_prior_pose_count"], 1)
        self.assertEqual(report["tracking"]["timeouts_by_hand"], [0, 1])
        self.assertEqual(inspect_lines(rows + ["pose_loss hand=1 age_ms=250"])["tracking"]["loss_count"], 1)
        self.assertFalse(inspect_lines([r + " side_y=0.01,0.1" for r in rows])["passed"])
        self.assertTrue(inspect_lines([r + " side_y=0.01,0.01" for r in rows])["passed"])
        self.assertFalse(inspect_lines([r + " head_side_y=0.01,0.1" for r in rows])["passed"])
        self.assertFalse(inspect_lines(rows[:1])["passed"])
        self.assertTrue(inspect_lines(rows[:1], required_hand=0)["passed"])
        self.assertFalse(inspect_lines(rows[:1], required_hand=1)["passed"])
        warning = inspect_lines(rows + ["SCTRL : Image delta time is abnormal: 0.333308",
            "OEM pose resumed hand=0 gapMs=471 captureDeltaNs=499970048"])["tracking"]
        self.assertAlmostEqual(warning["sctrl_image_warnings"][0]["interval_ms"], 333.308)
        self.assertAlmostEqual(warning["resumptions"][0]["capture_interval_ms"], 499.97)
        self.assertFalse(warning["sctrl_image_gaps_ms"])
        local = ("VrxCompat local hand=0 target=100 body=0,0,-0.5 grip=0,-0.012,-0.492 "
                 "aim=0.005,0,-0.5 side_y=0.01,0.01")
        result = inspect_lines(rows + [local])
        self.assertTrue(result["passed"])
        self.assertEqual(result["source_body_range_m"], [[.5, .5], None])
        for bad in [local.replace("0.005,", "0.05,"), local.replace("0.005,", "nan,"),
                    local.replace("0.01,0.01", "0.1,0.01"), local.replace("0.012", "0.024")]:
            self.assertFalse(inspect_lines(rows + [bad])["geometry_passed"])
        self.assertFalse(inspect_lines(rows + [local, local])["passed"])
        self.assertFalse(inspect_lines(rows + rows)["passed"])
        self.assertFalse(inspect_lines([row.replace("0,1,1", "0,1.05,1") for row in rows])["passed"])
        legacy = [row.replace("target_ns=100", "") for row in rows]
        self.assertFalse(inspect_lines(legacy)["passed"])
        self.assertTrue(inspect_lines(legacy, allow_legacy=True)["passed"])
