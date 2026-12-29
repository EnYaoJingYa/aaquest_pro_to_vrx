"""Offline integrity, compiler environment and historical edit sequence tests."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_system_b as writer
import art_inputs as inputs
import build_system_art
from art_guest import Guest, PAGE


class WriterTests(unittest.TestCase):
    def test_ring_tracking_is_selected_at_root_and_keeps_pro_tables(self):
        source = writer.ROOT / "inputs/quest_pro_v74/filesystem/system" / writer.TRACKING.lstrip("/")
        pro = source.read_bytes()
        result = writer.tracking_config(pro)
        root, tables = result.split(b"\n\n", 1)
        self.assertEqual(root, b'nice_constellation = "jedi"')
        self.assertEqual(tables, pro)
        with self.assertRaises(ValueError):
            writer.tracking_config(result)
        with self.assertRaises(ValueError):
            writer.tracking_config(b'nice_constellation = "ruby"\n' + pro)

    def setUp(self):
        self.attrs = dict.fromkeys(writer.PATHS, (0, 0, 0o100644,
                                                 {"security.selinux": b"u:object_r:system_file:s0\0"}))

    def test_remove_before_reallocation(self):
        edits, cleanup = writer.scripts(self.attrs)
        self.assertEqual(edits[0], "set_current_time 20261119032048")
        self.assertEqual(edits[1:7], ["rm " + p for p in writer.PATHS.values()])
        self.assertEqual([s.split()[1] for s in edits if s.startswith("write ")], list(writer.PATHS))
        self.assertEqual(cleanup, ["set_current_time 20261119064156", "rm /system/etc/init/watchdogd.rc"])

    def test_label_mismatch(self):
        self.attrs["services.art"] = (0, 0, 0o100644, {})
        with self.assertRaises(ValueError):
            writer.scripts(self.attrs)

    def test_open_dev_default_properties(self):
        source = (
            b"ro.build.type=user\n"
            b"ro.debuggable=0\n"
            b"ro.secure=1\n"
            b"ro.adb.secure=1\n"
            b"persist.sys.usb.config=adb\n"
        )
        result = writer.open_dev_build_prop(source)
        self.assertIn(b"ro.build.type=userdebug\n", result)
        self.assertIn(b"ro.debuggable=1\n", result)
        self.assertIn(b"ro.secure=1\n", result)
        self.assertIn(b"ro.adb.secure=0\n", result)
        self.assertIn(b"service.adb.root=1\n", result)
        writer.verify_open_dev_build_prop(result)
        with self.assertRaises(ValueError):
            writer.open_dev_build_prop(result)

    def test_open_dev_policy_adds_only_root_debug_branch(self):
        source = (
            b"(allow adbd self (process (getattr)))\n"
            b"(neverallow adbd domain (process (dyntransition)))\n"
        )
        result = writer.open_dev_policy(source)
        self.assertNotIn(writer.ORIGINAL_ADBD_NEVERALLOW, result)
        self.assertIn(b"(allow adbd su (process (dyntransition)))\n", result)
        self.assertIn(b"(typepermissive su)\n", result)
        writer.verify_open_dev_policy(result)
        with self.assertRaises(ValueError):
            writer.open_dev_policy(b"(allow adbd self (process (setcurrent)))\n")
        with self.assertRaises(ValueError):
            writer.verify_open_dev_policy(source)

    def test_open_dev_fragment_is_pinned_source(self):
        fragment = writer.open_dev_fragment()
        self.assertTrue(fragment.endswith(b"\n"))
        self.assertEqual(writer.OPEN_DEV_CIL.read_bytes(), fragment)
        self.assertIn(b"(typepermissive su)", fragment)

    def test_external_input(self):
        with self.assertRaises(ValueError):
            writer.checked_output(Path(__file__), "system_b")

    def test_incomplete_runs(self):
        with self.assertRaises(ValueError):
            writer.checked_art([])

    def test_partition_split(self):
        self.assertEqual(set(inputs.TARGETS) - set(writer.ART_ORDER),
                         {"oculus-system-services." + ext for ext in ("art", "vdex", "odex")})

    def test_wrong_member_set(self):
        with self.assertRaises(ValueError):
            build_system_art.validate("services", {}, {"services.odex": b"invalid"})


class AssemblyTests(unittest.TestCase):
    """Use synthetic receipts and members only inside a disposable SYSTEM_B directory."""

    def setUp(self):
        root = writer.OUT / "system_b"
        root.mkdir(parents=True, exist_ok=True)
        temp = tempfile.TemporaryDirectory(prefix="test-", dir=root)
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        targets = {name: inputs.digest(name.encode()) for name in inputs.TARGETS}
        overrides = patch.multiple(writer, OUT=self.work, TARGETS=targets)
        overrides.start()
        self.addCleanup(overrides.stop)

    def receipt(self, key):
        run = self.work / "system_art" / key
        run.mkdir(parents=True)
        members = {}
        for name, sha in writer.TARGETS.items():
            if name.startswith(key + "."):
                (run / name).write_bytes(name.encode())
                members[name] = {"bytes": len(name), "sha256": sha}
        report = {
            "quest_system": inputs.SYSTEM, "quest_system_ext": inputs.EXT, "patched_jar": inputs.JAR,
            "unicorn_dll": build_system_art.UNICORN_DLL, "sources": build_system_art.recipe_hashes(),
            "readback_used_as_input": False, "historical_binary_used_as_build_input": False,
            "device_operations": [], "members": members,
            "commands": {key: {"exit": 0, "argv_sha256": build_system_art.COMMANDS[key]}},
        }
        (run / "receipt.json").write_text(json.dumps(report), encoding="utf-8")
        return run

    def test_split_runs_and_changed_vdex(self):
        services = self.receipt("services")
        ethernet = self.receipt("ethernet-service")
        files = writer.checked_art([ethernet, services])
        self.assertEqual(tuple(files), writer.ART_ORDER)
        vdex = files["ethernet-service.vdex"]
        vdex.write_bytes(b"X" * vdex.stat().st_size)
        with self.assertRaisesRegex(ValueError, "Unexpected compiled member"):
            writer.checked_art([services, ethernet])

    def test_overlap_and_missing_component(self):
        services = self.receipt("services")
        with self.assertRaisesRegex(ValueError, "Overlapping"):
            writer.checked_art([services, services])
        with self.assertRaisesRegex(ValueError, "Missing ART"):
            writer.checked_art([services])

    def test_reject_unverified_receipt(self):
        run = self.receipt("services")
        path = run / "receipt.json"
        report = json.loads(path.read_text("utf-8"))
        for field, value, message in (
            ("sources", {}, "identity mismatch"),
            ("readback_used_as_input", True, "inputs unverified"),
            ("historical_binary_used_as_build_input", True, "inputs unverified"),
            ("device_operations", ["unexpected"], "inputs unverified"),
            ("commands", {"unknown": {}}, "command mismatch"),
            ("commands", {"services": {"exit": False, "argv_sha256": build_system_art.COMMANDS["services"]}},
             "command mismatch"),
            ("members", {}, "Incomplete compiler outputs"),
        ):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, message):
                path.write_text(json.dumps({**report, field: value}), encoding="utf-8")
                writer.checked_art([run])

    def test_component_provenance_and_size(self):
        group = "system_services_jar"
        run = self.work / group / "test"
        run.mkdir(parents=True)
        jar = run / "services.jar"
        jar.write_bytes(b"synthetic")
        sha = inputs.digest(jar.read_bytes())
        report = {
            "status": "test", "candidate_bytes": jar.stat().st_size, "candidate_sha256": sha,
            "input_sha256": inputs.SYSTEM, "originals_unchanged": True, "device_access": False,
            "source_jar_sha256": inputs.ORIGINAL_JAR, "modified_dex": "classes2.dex",
        }
        path = run / "result.json"
        path.write_text(json.dumps(report), encoding="utf-8")
        self.assertEqual(writer.component(jar, group, "test", sha), report)
        for field, value in (("readback_used_as_build_input", True), ("historical_binary_used_as_build_input", True),
                             ("candidate_bytes", float(jar.stat().st_size)), ("modified_dex", "classes.dex")):
            path.write_text(json.dumps({**report, field: value}), encoding="utf-8")
            with self.subTest(field=field), self.assertRaises(ValueError):
                writer.component(jar, group, "test", sha)

    def test_fresh_destination(self):
        root = self.work / "system_b"
        dest = root / "trial"
        self.assertEqual(writer.fresh_output(dest), dest)
        dest.mkdir(parents=True)
        for bad in (root, dest, self.work / "elsewhere", root / ".." / "outside"):
            with self.subTest(path=bad), self.assertRaises(ValueError):
                writer.fresh_output(bad)

    def test_stage_rejects_tool_failure(self):
        image = self.work / "test.img"
        image.write_bytes(b"synthetic")
        for codes, message in (([1], "debugfs"), ([0, 4], "e2fsck")):
            with self.subTest(codes=codes), patch.object(writer.base, "run_tool", side_effect=codes):
                with self.assertRaisesRegex(ValueError, "V152 " + message):
                    writer.replay(self.work, image, ["test"], "V152", writer.V152)


    def test_stage_records_new_image_digest(self):
        image = self.work / "test.img"
        image.write_bytes(b"synthetic")
        with patch.object(writer.base, "run_tool", side_effect=[0, 0]):
            result = writer.replay(self.work, image, ["test"], "V152", writer.V152)
        self.assertFalse(result["matches_historical_image"])
        self.assertEqual(result["image_sha256"], writer.base.sha256(image))


class ArtTests(unittest.TestCase):
    def test_reject_wrong_boot(self):
        fields = {"classpath": "PCL[" + inputs.LOCATION + "]", "bootclasspath": "",
                  "compiler-filter": "speed", "bootclasspath-checksums": "invalid"}
        with self.assertRaisesRegex(ValueError, "boot image"):
            inputs.command(*inputs.PLAN[0], fields)

    def test_context(self):
        fields = {"classpath": "PCL[" + inputs.LOCATION + "*123:" + inputs.SERVICES +
                  "*456:" + inputs.SERVICES + "!classes2.dex*789]", "bootclasspath": "/boot.jar",
                  "compiler-filter": "speed", "bootclasspath-checksums": "i;5/f2e95fb1:i;10/01044e3b"}
        cmd = inputs.command(*inputs.PLAN[1], fields)
        self.assertIn("--class-loader-context=PCL[" + inputs.LOCATION + ":" + inputs.WORK + "/services.jar]", cmd)
        self.assertIn("--stored-class-loader-context=PCL[" + inputs.LOCATION + ":" + inputs.SERVICES + "]", cmd)
        self.assertFalse(any(p.startswith("--app-image-file=") for p in cmd))

    def test_factory_link(self):
        view = inputs.Inputs(Path("unused"))
        link = SimpleNamespace(i_mode=SimpleNamespace(value=0o120777), readlink=lambda: b"../boot.vdex")
        plain = SimpleNamespace(i_mode=SimpleNamespace(value=0o100644), open=lambda: io.BytesIO(b"vdex"))
        view.inode = Mock(side_effect=[link, plain])
        self.assertEqual(view.read("/system/framework/arm64/boot.vdex"), b"vdex")
        view.inode.assert_called_with("/system/framework/boot.vdex")

    def test_loop_and_outside(self):
        view = inputs.Inputs(Path("unused"))
        for path in ("/system/../outside", "C:\\outside", "/host/path"):
            with self.assertRaises(FileNotFoundError):
                view.inode(path)
        with self.assertRaises(ValueError):
            view.read("/system/boot.art", 16)

    def test_shared_partial_last_page(self):
        g = Guest(inputs.Inputs(Path("unused")))
        f = g.file(inputs.WORK + "/test.vdex", 0x42)
        f.data.extend(bytes(PAGE + 3))
        g.fd[7] = f
        addr = g.mmap(0, PAGE + 3, 3, 1, 7, 0)
        g.u.mem_write(addr + PAGE - 1, b"abcde")
        g.unmap(addr, PAGE)
        self.assertEqual(f.data[-4:], b"a\0\0\0")
        g.unmap(addr + PAGE, PAGE)
        self.assertEqual(f.data[-4:], b"abcd")
        self.assertFalse(g.shared)

    def test_dontneed(self):
        g = Guest(inputs.Inputs(Path("unused")))
        addr = g.mmap(0, PAGE, 3, 34, -1, 0)
        g.u.mem_write(addr, b"data")
        self.assertEqual(g.syscall(233, addr, PAGE, 4, 0, 0, 0), 0)
        self.assertEqual(bytes(g.u.mem_read(addr, 4)), bytes(4))


if __name__ == "__main__":
    unittest.main()
