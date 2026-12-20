"""Offline replay of the VRX factory transform and both production pose headers."""
import hashlib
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

from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
import unicorn.arm64_const as reg

ROOT = Path(__file__).resolve().parents[1]
PERSIST = ROOT / "inputs/device/vrx_1154/vrx_persist.img"
NDK = ROOT / "toolchain/local/android-sdk/ndk/27.3.13750724/toolchains/llvm/prebuilt/windows-x86_64"
OEM = ROOT / "inputs/vrx_1154/filesystem/system/system/app/SnapdragonSpacesServices/lib/arm64/libmonado-service.so"
IDENTITY = (0, 0, 0, 1, 0, 0, 0)
MS = 1_000_000
NOW = 2000 * MS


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
        for path in ("src/system_ext/pose_gateway/native", "src/system_ext/native_services",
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
    vm.mem_map(stop, 0x20000)
    vm.reg_write(reg.UC_ARM64_REG_TPIDR_EL0, 0x510000)
    vm.reg_write(reg.UC_ARM64_REG_SP, 0x51F000)
    vm.reg_write(reg.UC_ARM64_REG_LR, stop)
    vm.mem_write(data, b"".join(struct.pack("<7f", *p) for p in poses))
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
        finally:
            sys.path[:] = original_path
        (ROOT / "out").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=ROOT / "out") as tmp:
            folder = Path(tmp)
            (folder / "vrx_factory_head.inc").write_text(header, encoding="ascii")
            cls.odm = compile_probe(folder, False)
            cls.ext = compile_probe(folder, True)
            cls.timing = compile_probe(folder, False, timing=True)

    def test_common_head_turn_and_relocalization(self):
        self.assertEqual(execute(self.ext, (), flags=1 << 39)[0], 0)

    def test_head_service_restart_and_bounded_reopen(self):
        self.assertEqual(execute(self.ext, (), flags=1 << 38)[0], 0)

    def test_qvr_progress_reopens_once_only_on_demand(self):
        self.assertEqual(execute(self.odm, (IDENTITY,), flags=1 << 41)[0], 0)

    def test_controller_reacquisition(self):
        # First two accepted positions in wrist.log were 495 mm apart at 17 ms.
        old = (*IDENTITY[:4], -0.031, 0.001, 0.017)
        new = (*IDENTITY[:4], 0.117, -0.189, 0.450)
        self.assertEqual(execute(self.ext, (old, new), flags=1 << 34)[0], 0)

    def test_independent_hands_and_release(self):
        for side in (0, 1):
            self.assertEqual(execute(self.ext, (), flags=(1 << 35) | side)[0], 0)

    def test_gateway_recovers_without_resetting_a_healthy_peer(self):
        jdk = ROOT / "toolchain/local/android-sdk/jdk17tmp/jdk-17.0.20.1+1/bin"
        with tempfile.TemporaryDirectory(dir=ROOT / "out") as folder:
            subprocess.run([jdk / "javac.exe", "-J-XX:-UsePerfData", "--release", "8", "-d", folder,
                            ROOT / "src/system_ext/pose_gateway/java/ControllerPoseHealth.java",
                            ROOT / "tests/controller_registration/PoseHealthTest.java"], check=True)
            subprocess.run([jdk / "java.exe", "-XX:-UsePerfData", "-ea", "-cp", folder,
                            "local.vrx.bridge.PoseHealthTest"], check=True)

    def test_camera_ring_transition(self):
        # Real SCTRL captures on wake, one frame at 30 Hz. Keep the earlier
        # capture as the freshness anchor even across the 99 -> 0 rollover.
        first, last = 224763363328, 224796721152
        status, _, anchor = execute(self.timing, (IDENTITY,), first, last, last + 28*MS)
        self.assertEqual(status, 0)
        self.assertEqual(anchor, first)
        for end, target, mode in [(last, first + 81*MS, 0), (last, last - 1, 0),
                                  (last, last + 28*MS, 1), (last, last + 28*MS, 2),
                                  (first + 66*MS, first + 76*MS, 0),
                                  (first + 300*MS, first + 314*MS, 0)]:
            self.assertNotEqual(execute(self.timing, (IDENTITY,), first, end, target, mode)[0], 0)
        source = ROOT / "src/system_ext/pose_gateway/java"
        code = (source / "ControllerPoseGateway.java").read_text(encoding="utf8")
        self.assertIn("PoseSample pose = evidence.sample", code)
        self.assertNotIn("source.prediction.read(", code)
        self.assertIn("MAX_OBSERVATION_ADVANCE_NS = 35_000_000L",
                      (source / "LenovoControllerPoseBridge.java").read_text(encoding="utf8"))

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


class LogAudit(unittest.TestCase):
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
