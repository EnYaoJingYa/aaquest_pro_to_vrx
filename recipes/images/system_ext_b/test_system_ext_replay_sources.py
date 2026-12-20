"""Offline SYSTEM_EXT B source and recipe checks. No SDK, images or device required."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
# Support direct execution with -I. The imported recipes also prepend their own paths.
with patch.object(sys, "path", [str(HERE), str(ROOT / "src/system_ext/camera_replay"), *sys.path]):
    import build_system_ext_replay_members as members
    import build_system_ext_replay_motion as motion
    import replay_system_ext_base as base
    import build_camera_replay_files as camera


# Independent expectations for the ten historical outputs, not hashes of their sources.
OUTPUTS = {
    "V217": "16872ea2271268613766517358bb5a7ffd1fb14546c60c3cf7db3ed513bd273b",
    "V234": "9bb4d7f0c9ec714f182d79f6bc97f6809187ab8f20838113ff7aeae0e61a6435",
    "V260": "f360abcda3c97c1a0c15a529cfce0e8477b8f40e1e496bafe659392278fcc8d5",
    "V275": "302e5c31146d5fbe053c557e7cc245099f7997ec8e58d468969918ee52fe85f0",
    "V282": "eca09af0e46b08e6d2641d7816af2861c87fb6cfc2d450627a6bb97cdc93580f",
    "V283": "ee723f314ee8c57de59b31c132f58a23e06b5456be96b980f5bfb587b4dee461",
    "V284": "361074f2ab3138fcffa3375c2f8c8e3cfded86f8f1b15775493dfa6e29fe29f6",
    "V286": "cb9c68f5c3b6b2fe175a45c79259ebce8f5dd5358836c1fdd29af57ee9b05e77",
    "V288": "d445f38b2eac9bf030a5f5ba53b58fee6e0ad97b16e4374482cd997469744b02",
    "V289": "fe4c73d14a2ddb02f4726d1931097a7cfceda79c418896e98583349e4efffb2f",
}
CIL = "etc/selinux/system_ext_sepolicy.cil"
QVR = "vrx_qvr_camera.h"
INDIRECT = {"vrx_android_imu.h", "vrx_meta_imu_packet.h", "vrx_sensor_time.h"}


def digest(data: bytes) -> str:
    return sha256(data).hexdigest()


class OfflineCase(unittest.TestCase):
    def setUp(self):
        # Python 3.10: register cleanup immediately, including for failing tests.
        tmp = tempfile.TemporaryDirectory(prefix="test_se_", dir=ROOT)
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.stub(subprocess, "Popen", side_effect=AssertionError("External process in offline test"))

    def stub(self, obj, name, *args, **kwargs):
        change = patch.object(obj, name, *args, **kwargs)
        self.addCleanup(change.stop)
        return change.start()


class HistoricalMembers(OfflineCase):
    def test_ten_outputs_and_later_replacements(self):
        groups = (members.PINS, motion.TARGETS, camera.TARGETS)
        self.assertEqual(sum(map(len, groups)), 10)
        self.assertEqual(members.PINS | motion.TARGETS | camera.TARGETS, OUTPUTS)
        self.assertEqual(set(camera.TARGETS), {"V260", "V286"})
        self.assertEqual(set(motion.TARGETS), {"V283", "V288"})
        self.assertEqual(OUTPUTS["V282"], dict(members.mr.STAGE_HASHES)["labels4"])
        later = {
            "V217": members.config.PINS["etc/init/vrx-controller-scaffold.rc"],
            "V234": members.config.PINS["etc/init/vrx-usb-diagnostic.rc"],
            "V260": camera.pair.service.TARGET_SHA256,
            "V275": members.native.OUTPUTS["bin/vrx-charger"],
            "V282": members.mr.load_lock()["target_member_sha256"],
            "V284": members.config.PINS[CIL],
            "V286": camera.backend.EXPECTED,
            "V288": motion.imu.TARGET_SHA,
            "V289": members.native.OUTPUTS["bin/vrx-devicecert-unavailable"],
        }
        for version, pin in later.items():
            with self.subTest(version=version):
                self.assertNotEqual(OUTPUTS[version], pin)

    def test_real_text_and_reconstructed_source(self):
        rc = (members.config.HERE / "vrx_controller_unavailable.rc").read_bytes()
        self.assertEqual(digest(members.checked("V217", rc)), OUTPUTS["V217"])
        self.assertEqual(digest(members.checked("V234", members.config.USB)), OUTPUTS["V234"])
        source = members.v289_source()
        self.assertEqual(digest(source), "d3fc30b129e9dbb803d9e30695fee67e266d4cc89fa8258995c9111515b1f3e5")
        self.assertIn(b"case 12:", source)
        self.assertNotIn(b"if (code == 12)", source)
        self.assertNotEqual(source, (members.native.HERE / "vrx_devicecert_unavailable.cpp").read_bytes())

    def test_bad_member_or_stock_renderer_is_rejected(self):
        for version in members.PINS:
            with self.subTest(version=version), self.assertRaisesRegex(ValueError, version):
                members.checked(version, b"drift")
        with self.assertRaisesRegex(ValueError, "renderer"):
            members.charger(b"wrong donor")

    def test_v275_changes_only_the_rotation_instruction(self):
        # Only the stock file pin is substituted. Exercise the instruction guard separately.
        renderer = b"x" * 0x29730 + bytes.fromhex("e8031f2a89008052") + b"tail"
        stock_hash = "b6f2bd4ba642838e2b967f63e6e3844fa222e9152ed77163f7cbbd80c5a5906e"
        with patch.object(members, "sha256") as checksum:
            checksum.return_value.hexdigest.return_value = stock_hash
            result = members.charger(renderer)
            checksum.assert_called_once_with(renderer)
            with self.assertRaisesRegex(ValueError, "rotation branch"):
                members.charger(renderer[:0x29730] + b"bad site")
        self.assertEqual(result, renderer[:0x29734] + bytes.fromhex("e9031f2a") + b"tail")

    def test_early_stop_before_final_mrengine_and_policy(self):
        system, ext = self.work / "quest_system.img", self.work / "quest_system_ext.img"
        self.stub(members.native, "verify_inputs", return_value={"sys": system, "ext": ext})
        read = self.stub(members.native, "member", return_value=b"stock")
        self.stub(members.mr, "verify_tool")
        assembler = self.stub(members.mr, "Assembler")
        lib = self.stub(members.mr, "build_library", return_value=b"labels4")
        policy = self.stub(members.config, "policies", return_value={CIL: b"early policy"})
        self.stub(members, "charger", return_value=b"early charger")
        self.stub(members, "unavailable", return_value=b"early service")
        samples = {"V275": b"early charger", "V282": b"labels4", "V284": b"early policy", "V289": b"early service"}
        with patch.dict(members.PINS, {key: digest(data) for key, data in samples.items()}):
            result = members.members(self.work, self.work)
        self.assertEqual(set(result), set(members.PINS))
        self.assertEqual({k: result[k] for k in samples}, samples)
        read.assert_any_call(ext, "/lib64/libmrengine.so")
        read.assert_any_call(system, "/system/bin/charger")
        lib.assert_called_once_with(b"stock", assembler.return_value, stop_at_v282=True)
        policy.assert_called_once_with({"quest_system": system, "quest_system_ext": ext}, stop_at_v284=True)


class SourceLocks(OfflineCase):
    def test_motion_inventory_and_transitive_headers(self):
        self.assertEqual(motion.LOCKS, {
            "V283": ("controller_replay", "cd3c7e6fb866352e16d96913bd5b3f2a0e3798db98b89315c4e609e6c0ae4358"),
            "V288": ("imu_replay", "bfe2a63046f6eeaaac2f41833db2358d2576daf2a110a4e49f9ceec7ed082b84"),
        })
        controller, no_aidl = motion.sources("V283")
        sensor, aidl = motion.sources("V288")
        for version, files, local, reused, extra in (
            ("V283", controller, 8, 9, INDIRECT), ("V288", sensor, 5, 10, {QVR})
        ):
            folder, pin = motion.LOCKS[version]
            here = ROOT / "src/system_ext" / folder
            raw = (here / "sources.lock.json").read_bytes()
            self.assertEqual(digest(raw), pin)
            records = json.loads(raw)["sources"]
            self.assertEqual(len(records), local + reused)
            self.assertEqual(set(files) - set(records), extra)
            parents = [(ROOT / "src" / row["path"]).parent for row in records.values()]
            self.assertEqual(parents.count(here), local)
            for name, row in records.items():
                self.assertEqual(digest(files[name]), row["sha256"], name)
        self.assertEqual(digest(controller["vrx_controller_state_stream.cpp"]),
                         "f149013b87197a219da9c935e39890b26bccfa8dad5f47847be7ea0f622930b7")
        self.assertEqual(set(sensor), set(motion.imu.TRANSLATION_UNITS + motion.imu.LOCAL_HEADERS))
        self.assertEqual(len(motion.imu.TRANSLATION_UNITS), 7)
        self.assertFalse(no_aidl)
        self.assertEqual(set(aidl), {"IImuTemperature.aidl", "TemperatureSample.aidl"})
        for name, pin in aidl.items():
            path = motion.imu.HERE / "aidl" / motion.imu.PACKAGE_PATH / name
            self.assertEqual(digest(path.read_bytes()), pin)
        for name in INDIRECT | {"vrx_meta_fmq_signal.cpp", "vrx_meta_fmq_signal.h", "vrx_meta_imu.h"}:
            self.assertEqual(controller[name], sensor[name], name)
        self.assertEqual(sensor[QVR], camera.sources()[QVR].read_bytes())

    def test_camera_ordinary_sources_and_reuse(self):
        self.assertEqual(camera.LOCK, "5c45b610564e71a065391dc672cfa5a6d3486764543ca794d3c6a8846ddf9fb8")
        raw = (camera.HERE / "sources.lock.json").read_bytes()
        self.assertEqual(digest(raw), camera.LOCK)
        files = camera.sources()
        self.assertEqual(len(files), 37)
        self.assertEqual(sum(p.parent == camera.HERE for p in files.values()), 18)
        self.assertEqual(sum(p.parent == camera.backend.HERE / "sources" for p in files.values()), 19)
        self.assertFalse({camera.backend.CAL_HEADER, camera.pair.pose.NAME} & files.keys())
        for name, row in json.loads(raw)["sources"].items():
            self.assertEqual(digest(files[name].read_bytes()), row["sha256"], name)
        self.assertNotEqual(digest(files["vrx_meta_camera_service.cpp"].read_bytes()),
                            camera.pair.service.SOURCE_SHA256)

    def test_motion_rejects_bad_lock_path_and_content(self):
        src = self.work / "src"
        folder, _ = motion.LOCKS["V283"]
        here = src / "system_ext" / folder
        here.mkdir(parents=True)
        self.stub(motion, "SRC", src)
        lock = here / "sources.lock.json"
        lock.write_bytes(b"{}")
        with self.assertRaisesRegex(ValueError, "mismatch"):
            motion.sources("V283")
        for rel, name, reason in (("../outside.h", "outside.h", "path"), ("other.h", "alias.h", "path"),
                                  ("data.bin", "data.bin", "path"), ("file.cpp", "file.cpp", "changed")):
            (src / rel).write_bytes(b"changed")
            row = {"path": rel, "sha256": digest(b"original")}
            lock.write_bytes(json.dumps({"sources": {name: row}}).encode())
            with self.subTest(rel=rel), patch.dict(motion.LOCKS, {"V283": (folder, digest(lock.read_bytes()))}):
                with self.assertRaisesRegex(ValueError, reason):
                    motion.sources("V283")

    def test_camera_rejects_private_or_invalid_inputs(self):
        here = self.work / "camera_replay"
        here.mkdir()
        self.stub(camera, "HERE", here)
        lock = here / "sources.lock.json"
        lock.write_bytes(b"{}")
        with self.assertRaisesRegex(ValueError, "mismatch"):
            camera.sources()
        for name, reason in ((camera.backend.CAL_HEADER, "Unexpected"), (camera.pair.pose.NAME, "Unexpected"),
                             ("bad.o", "Unexpected"), ("drift.h", "mismatch"), ("single.cpp", "count")):
            (here / name).write_bytes(b"sample")
            row = {"source": f"camera_replay/{name}", "sha256": digest(b"" if name == "drift.h" else b"sample")}
            lock.write_bytes(json.dumps({"sources": {name: row}}).encode())
            with self.subTest(name=name), patch.object(camera, "LOCK", digest(lock.read_bytes())):
                with self.assertRaisesRegex(ValueError, reason):
                    camera.sources()


class BuildIsolation(OfflineCase):
    """Exercise the command construction with fake external dependencies."""

    def check_motion_failure(self, version, runner):
        self.stub(motion, "ROOT", self.work)
        out = self.work / "out"
        out.mkdir()
        with self.assertRaisesRegex(ValueError, version + " mismatch"):
            motion.build(version, self.work / "sdk")
        runner.assert_called_once()
        self.assertEqual(list(out.iterdir()), [])
        return runner.call_args

    def test_v283_units_and_fmq_diagnostic_path(self):
        self.stub(motion.native, "verify")
        self.stub(motion.native, "extract_headers")
        self.stub(motion.native, "member", return_value=b"stub")
        archive = self.stub(motion, "ZipFile")
        archive.return_value.__enter__.return_value.read.return_value = b"stub"
        volume = self.stub(motion, "Volume")
        volume.return_value.inode_at.return_value.open.return_value.read.return_value = b"stub"

        def compile_stub(command, *, cwd, env, **kwargs):
            self.assertEqual(cwd.parent, self.work / "out")
            self.assertEqual(env["TEMP"], str(cwd))
            self.assertEqual(env["TMP"], str(cwd))
            self.assertEqual(command[-1].parent, cwd)
            command[-1].write_bytes(b"bad output")

        run = self.stub(subprocess, "run", side_effect=compile_stub)
        call = self.check_motion_failure("V283", run)
        command, cwd = call.args[0], call.kwargs["cwd"]
        old = r"E:\Gao_Ji\ThinkReality_VRX\analysis_quest\rom_v74_vrx\tmptt8bvef5"
        self.assertIn(f"-ffile-prefix-map={cwd}={old}", command)
        self.assertEqual([arg.name for arg in command if isinstance(arg, Path) and arg.suffix == ".cpp"], [
            "vrx_controller_unavailable.cpp", "vrx_controller_paired.cpp", "vrx_controller_nordic_query.cpp",
            "vrx_controller_state_stream.cpp", "vrx_meta_fmq_signal.cpp",
        ])

    def test_v288_aidl_and_pacing_diagnostic_path(self):
        imu = motion.imu
        verify = self.stub(imu, "verify_file")
        self.stub(imu, "read_stock_libraries", return_value=({}, {}))
        self.stub(imu, "stage_headers")
        self.stub(imu, "generate_aidl", return_value=(self.work, []))

        def link_stub(command, stage, temp, label):
            self.assertEqual(stage.parent.parent, self.work / "out")
            self.assertEqual(temp.parent, stage.parent)
            (stage.parent / imu.SONAME).write_bytes(b"bad output")

        run = self.stub(imu, "run_tool", side_effect=link_stub)
        command, stage, _, _ = self.check_motion_failure("V288", run).args
        old = (r"E:\Gao_Ji\ThinkReality_VRX\analysis_quest\rom_v74_vrx"
               r"\offline_vrx_imu_pacing_v288\compile_7n6c1gby")
        maps = [arg for arg in command if str(arg).startswith("-ffile-prefix-map=")]
        self.assertIn(f"-ffile-prefix-map={stage}={old}", maps)
        self.assertNotIn("=/vrx-build", " ".join(maps))
        self.assertIn(f"-ffile-prefix-map={stage.parent / 'src'}=/vrx-rom", maps)
        for name, pin in motion.sources("V288")[1].items():
            verify.assert_any_call(imu.HERE / "aidl" / imu.PACKAGE_PATH / name, pin)

    def prepare_camera(self):
        pair, backend = camera.pair, camera.backend
        # Keep the protected build scratch area inside the fixture.
        self.stub(pair, "ROOT", self.work / "project")
        self.stub(pair, "BLOBS", self.work / "fixtures")
        core = SimpleNamespace(confined=lambda path: path, PREFIXES=())
        self.stub(backend, "core_module", return_value=core)
        verified = self.stub(backend, "verified", side_effect=lambda path, pin: path)
        self.stub(backend, "load", return_value={"ndk": {"root": "sdk", "files": []}, "driver_runtime": {}})
        private = self.stub(pair, "create_private", side_effect=lambda path: path.mkdir())
        owner = self.stub(backend, "owner_only")
        self.stub(camera, "sources", return_value={})
        self.stub(pair, "stage_links", side_effect=lambda inputs, stage: stage.mkdir())
        self.stub(backend, "stage_private_headers")
        self.stub(pair, "stage_headers")
        self.stub(camera.shutil, "copyfile")
        return private, owner, verified

    def test_camera_links_only_historical_units_and_checks_both_outputs(self):
        private, _, verified = self.prepare_camera()

        def compile_stub(command, *, cwd, **kwargs):
            output = command[-1]
            self.assertTrue(output.is_relative_to(cwd.parent))
            output.write_bytes(output.name.encode())
            return SimpleNamespace(returncode=0)

        run = self.stub(subprocess, "run", side_effect=compile_stub)
        result = camera.build()
        assembly, library, service = [call.args[0] for call in run.call_args_list]
        work = private.call_args.args[0]
        src = work / "source"
        self.assertIn(src / camera.backend.ASSEMBLY, assembly)
        units = [src / (name + ".cpp") for name in camera.backend.ORDER[:15]]
        units.insert(3, work / "stage/image_buffer_factory.o")
        self.assertEqual([p for p in library if isinstance(p, Path) and p.suffix in (".o", ".cpp")], units)
        self.assertIn(src / "vrx_meta_camera_service.cpp", service)
        for version, name in (("V286", camera.backend.TARGET), ("V260", camera.pair.service.TARGET)):
            verified.assert_any_call(work / name, OUTPUTS[version])
            self.assertEqual(result[version], name.encode())
        self.assertFalse(work.parent.exists())

    def test_camera_private_workspace_and_redacted_failure(self):
        private, owner, _ = self.prepare_camera()
        run = self.stub(subprocess, "run", return_value=SimpleNamespace(returncode=1, stderr=b"error: private"))
        with self.assertRaisesRegex(ValueError, "^V286 compiler returned 1, errors: 1$"):
            camera.build()
        path = private.call_args.args[0]
        owner.assert_called_once_with(path)
        self.assertEqual(path.parent.parent, self.work / 'project/out/camera')
        self.assertFalse(path.parent.exists())
        opts = run.call_args.kwargs
        self.assertTrue(opts["capture_output"])
        self.assertEqual(opts["cwd"], path / "stage")
        for key in ("TEMP", "TMP", "TMPDIR"):
            self.assertEqual(opts["env"][key], str(path / "stage"))


LABEL = b"u:object_r:system_file:s0\0"
ATTRS = (0, 0, 0o100644, {"security.selinux": LABEL})
VNDK = b"    <vendor-ndk>\n        <version>30</version>\n    </vendor-ndk>\n"
CAC = b"    setprop ro.surface_flinger.has_writeback_dpu_cac "
# Synthetic factory members. Never open an image from inputs/ or a prior stage.
CASES = (
    ("V2", "/etc/build.prop", b"\npersist.sys.usb.config=none\n", b"\npersist.sys.usb.config=adb\n"),
    ("V3", "/etc/init/vendor.oculus.hardware.composer-service.rc", CAC + b"1\n", CAC + b"0\n"),
    ("V4", "/etc/vintf/manifest.xml", b"<manifest>\n</manifest>\n", b"<manifest>\n" + VNDK + b"</manifest>\n"),
)


class BaseReplay(OfflineCase):
    def test_factory_and_stage_pins(self):
        self.assertEqual(base.QUEST, ROOT / "inputs/quest_pro_v74/partitions/quest_system_ext.img")
        self.assertEqual(base.VRX, ROOT / "inputs/vrx_1154/partitions/vrx_system_ext_b.img")
        self.assertEqual(base.QUEST_SHA, "ff249729db14b2014688ee3431df3289028ffaef16ed1a74d557926cb80eea4b")
        self.assertEqual(base.base.VRX_SYSTEM_EXT_SHA,
                         "dac890fb750122be346524f3c38d4ed89ed963a7bf3ba01d9921057bc1743dcd")
        self.assertEqual([(s.version, s.path) for s in base.STAGES], [c[:2] for c in CASES])
        self.assertEqual([s.member_sha for s in base.STAGES], [
            "9b6c1ca0b86c02c2502952d3227c71d0ee3bdd8e3d258ddff4ccede346334375",
            "4302a84149ca59d880af9de87be15ef5e25c1a2a1350e7f58ab488ab2c596cd0",
            "9ee3fa81b1bebf5c7370071be3c08c03c0b014bc1bcee2d52586e199babd8f5e",
        ])
        self.assertEqual([s.image_sha for s in base.STAGES], [
            "f4fd9e5cd7ea97a7b540520d56a966db3e5005667a4ae9456b3f4d4b9b8b6172",
            "d83c78883252b372d89ccffe34391cc09f95e125270b7a6778a22f11ab4f93df",
            "0a08731fc7317ff6b3b2c2f243cf60fe47764a35380e9c55387bbee5e588b525",
        ])
        self.assertEqual([base.commands(s, ATTRS).splitlines()[0] for s in base.STAGES], [
            "set_current_time 20261116141012", "set_current_time 20261116141644", "set_current_time 20261116142019",
        ])

    def test_patch_and_inode_guards(self):
        for stage, (_, _, before, _) in zip(base.STAGES, CASES):
            with self.subTest(version=stage.version):
                with self.assertRaisesRegex(RuntimeError, "Wrong base member"):
                    base.patch(stage, before, VNDK)
                with self.assertRaisesRegex(RuntimeError, "Unexpected factory file"):
                    base.patch(stage, before * 2, VNDK)
                with self.assertRaisesRegex(RuntimeError, "Wrong label"):
                    base.commands(stage, (*ATTRS[:3], {}))
                with self.assertRaisesRegex(RuntimeError, "operation drift"):
                    base.commands(stage, (1, *ATTRS[1:]))
        for source, donor in ((CASES[-1][2], b""), (CASES[-1][2], VNDK * 2), (CASES[-1][3], VNDK)):
            with self.assertRaisesRegex(RuntimeError, "VNDK 30 source"):
                base.patch(base.STAGES[-1], source, donor)

    def prepare_replay(self, work):
        quest = self.stub(base, "QUEST", self.work / "quest")
        vrx = self.stub(base, "VRX", self.work / "vrx")
        quest.write_bytes(b"quest")
        vrx.write_bytes(b"vrx")
        self.stub(base, "QUEST_SHA", digest(b"quest"))
        self.stub(base.base, "VRX_SYSTEM_EXT_SHA", digest(b"vrx"))
        self.stub(base.base, "TOOLS", {})
        self.stub(base.base, "ext4_fingerprint", return_value=base.base.EXT4_PY_SHA)
        self.stub(base.base, "inode_attrs", return_value=ATTRS)
        image = work / "system_ext.img"
        stages = []
        content = b"quest"
        for stage, (_, _, _, after) in zip(base.STAGES, CASES):
            content += after
            stages.append(replace(stage, member_sha=digest(after), image_sha=digest(content)))
        self.stub(base, "STAGES", stages)

        def volume(handle):
            if Path(handle.name) == vrx:
                path, data = base.MANIFEST, b"VRX only\n" + VNDK
            else:
                self.assertEqual(Path(handle.name), image)
                _, path, data, _ = CASES[step]
            inode = Mock()
            inode.open.return_value = io.BytesIO(data)
            return SimpleNamespace(inode_at={path: inode}.__getitem__)

        step = 0

        def run(cmd, log, *, cwd):
            nonlocal step
            stage = stages[step]
            self.assertEqual(cwd.parent, work)
            self.assertEqual(log.parent, cwd)
            self.assertEqual((cwd / cmd[-1]).resolve(), image)
            if Path(cmd[0]).name == "debugfs.exe":
                data = (cwd / stage.file).read_bytes()
                self.assertEqual(data, CASES[step][3])
                self.assertEqual((cwd / (stage.file + ".security.selinux")).read_bytes(), LABEL)
                self.assertEqual((cwd / "debugfs.txt").read_text("ascii"), base.commands(stage, ATTRS))
                with image.open("ab") as target:
                    target.write(data)
            else:
                self.assertEqual(Path(cmd[0]).name, "e2fsck.exe")
                self.assertEqual(cmd[1], "-fn")
                step += 1
            return 0

        self.stub(base, "Volume", side_effect=volume)
        return self.stub(base.base, "run_tool", side_effect=run)

    def test_one_disposable_copy_for_all_three_stages(self):
        tool = self.prepare_replay(self.work)
        image, rows = base.replay(self.work)
        self.assertEqual(tool.call_count, 6)
        expected = [dict(version=s.version, sha256=s.image_sha, debugfs=0, e2fsck=0) for s in base.STAGES]
        self.assertEqual(rows, expected)
        self.assertEqual(image.read_bytes(), b"quest" + b"".join(c[3] for c in CASES))
        self.assertEqual(base.QUEST.read_bytes(), b"quest")
        self.assertEqual(base.VRX.read_bytes(), b"vrx")
        self.assertEqual(set(self.work.iterdir()), {image, base.QUEST, base.VRX})
        with self.assertRaises(FileExistsError):
            base.replay(self.work)

    def test_reject_changed_donors_before_copy(self):
        tool = self.prepare_replay(self.work)
        for donor, message in ((base.QUEST, "Quest"), (base.VRX, "VRX")):
            original = donor.read_bytes()
            donor.write_bytes(b"changed")
            with self.assertRaisesRegex(RuntimeError, message):
                base.replay(self.work)
            donor.write_bytes(original)
        tool.assert_not_called()
        self.assertFalse((self.work / "system_ext.img").exists())

    def test_stop_on_write_check_or_image_failure(self):
        for codes, reason in (([1], "debugfs failed"), ([0, 4], "check failed at V2"), ([0, 0], "mismatch at V2")):
            with self.subTest(reason=reason):
                work = self.work / reason
                work.mkdir()
                tool = self.prepare_replay(work)
                tool.side_effect = codes
                with self.assertRaisesRegex(RuntimeError, reason):
                    base.replay(work)
                self.assertEqual(list(work.iterdir()), [work / "system_ext.img"])


if __name__ == "__main__":
    unittest.main()
