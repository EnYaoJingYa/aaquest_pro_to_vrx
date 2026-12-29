"""Quest controller provider, OEM calibration, optical geometry and offline log analysis."""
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


def compile_probe(folder):
    output = folder / "controller"
    subprocess.run([
        NDK / "bin/clang++.exe", "--target=aarch64-linux-android32", "-std=c++20", "-O2",
        "-fno-stack-protector", "-ffreestanding", "-fno-exceptions", "-fno-rtti",
        "-fno-math-errno", "-nostdlib", "-static", "-Wl,-e,probe",
        "-I", ROOT / "src/system_ext/controller/gateway_native",
        "-I", ROOT / "src/system_ext/controller/gateway_native/sources",
        ROOT / "tests/controller_registration/timing.cpp", "-lm",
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


class Registration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        original_path = sys.path[:]
        try:
            sys.path.insert(0, str(ROOT / "toolchain/local/python-ext4"))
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
            cls.timing = compile_probe(folder)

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

    def test_nordic_vectors_and_freshness(self):
        code, _, stamp = execute(self.timing, (), t0=NOW-1, t1=7, flags=11)
        self.assertEqual((code, stamp), (0, (NOW-1) & ~255))
        for raw, address in ((NOW + 256, 7), (NOW - 101*MS, 7), (NOW, 0)):
            self.assertNotEqual(execute(self.timing, (), t0=raw, t1=address, flags=11)[0], 0)

    def test_radio_pulse_matches_s1154_native_command(self):
        for hand in range(2):
            for duration, ticks in ((100*MS, 1), (500*MS, 5), (4000*MS, 32)):
                code, _, word = execute(self.timing, (), t0=hand, t1=duration, flags=10)
                self.assertEqual((code, word), (0, 0x82000004 | (ticks << 3) | (200*3840) | 61440 | hand))
        self.assertNotEqual(execute(self.timing, (), t0=2, t1=100*MS, flags=10)[0], 0)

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
                        rc, _, sent = execute(self.timing, (), t0=raw, t1=touch, flags=12 + side)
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

    def test_s1154_emitted_led_points_and_normals_reproject_in_the_quest_body(self):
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
            for point in ((-0.1, 0.12, 0.36), (0.27, -0.15, 0.9)):
                with self.subTest(lens=name, point=point):
                    at_head = product(self.cpf_from_body, product(body_from_camera, matrix(yaw(0, point))))
                    at_world = product(matrix(quest), at_head)
                    observed = product(inverse(quest_from_camera), at_world)[12:15]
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

    def test_controller_has_no_external_pose_producer(self):
        root = ROOT / "src/system_ext"
        lock = json.loads((root / "controller-source-lock.json").read_bytes())
        for name in lock["entries"]:
            source = (root / "controller" / name).read_text("utf8")
            self.assertNotRegex(source, r"QuestTrackingInjection|ControllerGatewayPose|StartTrackingMonitor|SCTRL_CLI")
        for path in (root / "config/policy").glob("*.cil"):
            self.assertNotIn("vrx_controller_scaffold tracking_injection_service", path.read_text("utf8"))

    def test_controller_identity_cache_survives_userdata_wipe(self):
        root = ROOT / "src/system_ext"
        source = (root / "controller/quest_host/source/vrx_controller_unavailable.cpp").read_text("utf8")
        self.assertIn('"/mnt/vendor/persist/misc/vrx_controller_identities.bin"', source)
        self.assertIn('"/mnt/vendor/persist/misc/vrx_controller_identities.tmp"', source)
        self.assertIn('"/data/misc/vrx_controller/identities.bin"', source)
        self.assertIn("StoreIdentityCache(cache)", source)
        policy = (root / "config/policy/vrx_controller_identity_cache.cil").read_text("utf8")
        self.assertIn("(typetransition vrx_controller_scaffold mnt_vendor_file file vrx_controller_cache_file)", policy)
        self.assertIn("(typeattributeset system_writes_mnt_vendor_violators (vrx_controller_scaffold))", policy)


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
    def test_room_uses_mapped_head_for_geometry_and_reports_live_residual(self):
        sys.path.insert(0, str(ROOT / "tools"))
        try:
            from verify_controller_alignment import inspect_lines
        finally:
            sys.path.pop(0)
        row = ("controller align hand=0 source=quest-qvr target_ns=100 "
               "quest_head=.017,0,0 lenovo_head=0,0,0 raw_body=.5,0,0 final_body=.5,0,0 "
               "head_side_y=0,0 room_head=0,0,0 room_start=1")
        report = inspect_lines([row], required_hand=0)
        self.assertTrue(report["geometry_passed"])
        self.assertEqual(report["max_head_disagreement_mm"], [17, None])
        bad = row.replace("quest_head=.017", "quest_head=.25")
        self.assertFalse(inspect_lines([bad], required_hand=0)["geometry_passed"])

    def test_body_drift_includes_depth_and_rejects_new_reference(self):
        sys.path.insert(0, str(ROOT / "tools"))
        try:
            from verify_controller_alignment import stationary_drift
        finally:
            sys.path.pop(0)
        rows = []
        for t, z in ((100, 0), (200, .008), (300, .025)):
            key = f"hand=1 target={t} capture={t-1}"
            rows.extend([
                f"VrxCompat contact {key} ref=2 up=0,1,0 qvr_up=0,1,0 body_y=.5 head_y=1 source_y=.5",
                f"VrxCompat floor_ray {key} epoch=4 dy=0",
                f"VrxCompat displacement {key} anchor=100 head=0,0,{z*10} source=0,0,{z} mapped=0,0,{z*2}",
            ])
        report = stationary_drift(rows, 100, 300, 1)["right"]
        delta = report["body_xyz_last_minus_first_mm"]
        self.assertEqual(delta["head"], [0, 0, 250])
        self.assertEqual(delta["corrected_body"], [0, 0, 25])
        self.assertEqual(delta["registration_contribution"], [0, 0, 25])
        # The whole sweep is missed by the endpoint metric. Source and
        # mapped spans agree here, but the two motions are anti-correlated.
        sweep = rows.copy()
        sweep[5] = ("VrxCompat displacement hand=1 target=200 capture=199 anchor=100 "
                    "head=.2,0,0 source=.01,0,0 mapped=-.01,0,0")
        sweep[-1] = rows[2].replace("target=100 capture=99", "target=300 capture=299")
        report = stationary_drift(sweep, 100, 300, 1)["right"]
        self.assertEqual(report["body_xyz_last_minus_first_mm"]["registration_contribution"], [0, 0, 0])
        self.assertEqual(report["body_xyz_span_mm"]["head"], [200, 0, 0])
        self.assertEqual(report["body_xyz_span_mm"]["registration_contribution"], [20, 0, 0])
        rows[-1] = rows[-1].replace("anchor=100", "anchor=300")
        with self.assertRaises(ValueError):
            stationary_drift(rows, 100, 300, 1)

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

    def test_missing_first_pose_is_not_a_tracking_timeout(self):
        sys.path.insert(0, str(ROOT / "tools"))
        try:
            from verify_controller_alignment import inspect_lines
        finally:
            sys.path.pop(0)
        lines = ["controller session active hand=1", "SCTRL: Controller0 status: NotInitialized",
                 "OEM pose fault hand=1 reason=FIRST_POSE", "controller session closed hand=1",
                 "controller session active hand=1", "SCTRL: Controller0 status: Updated 1",
                 "OEM first pose hand=1", "SCTRL: Controller1 status: Lost"]
        trace = inspect_lines(lines)["tracking"]
        self.assertEqual(trace["timeouts_by_hand"], [0, 0])
        self.assertEqual(trace["first_pose_faults_by_hand"], [0, 1])
        self.assertEqual(trace["first_poses_by_hand"], [0, 1])
        self.assertEqual(trace["sctrl_states_by_hand"], [{"Lost": 1}, {"NotInitialized": 1, "Updated": 1}])
        self.assertIsNone(trace["sessions"][0]["first_pose"])
        self.assertEqual(trace["sessions"][1]["first_pose"], 7)

    def test_optical_residual_uses_distinct_stereo_spots_and_real_exposures(self):
        sys.path.insert(0, str(ROOT / "tools"))
        try:
            from measure_controller_stereo import intersect, fit, add, inputs, spots
        finally:
            sys.path.pop(0)
        axis = lambda x: (x/math.hypot(x, .5), 0, -.5/math.hypot(x, .5))
        left, right = ((-.05, 0, 0), axis(.05)), ((.05, 0, 0), axis(-.05))
        self.assertLess(math.dist(intersect(left, right), (0, 0, -.5)), 1e-8)
        self.assertIsNone(intersect(left, left))
        self.assertIsNone(intersect(left, ((.05, .01, 0), axis(-.05))))
        self.assertIsNone(intersect(None, right))
        self.assertEqual(spots("105,216;130,178")[0], (10.5, 21.6))
        shape = [(0, 0, -.5), (.05, .03, -.5), (-.03, .01, -.52), (.02, -.02, -.46)]
        offset = (.01, -.03, -.04)
        pairs = [(i, i, add(p, offset)) for i, p in enumerate(shape)]
        count, _, diff = fit(pairs, shape)
        self.assertEqual(count, 4)
        self.assertLess(math.dist(diff, offset), 1e-8)
        self.assertIsNone(fit([(i, 1, p) for i, _, p in pairs], shape))
        self.assertIsNone(fit(pairs+[(i+4, j+4, add(p, (.04, 0, 0))) for i, j, p in pairs], shape))
        line = "VrxCompat spots frame=1 mid=200 peer=201 a10=- b10=-"
        frames, _ = inputs([line.replace("peer=201", "peer=0"), line, line])
        self.assertEqual([f["peer"] for f in frames.values()], ["201"])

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
