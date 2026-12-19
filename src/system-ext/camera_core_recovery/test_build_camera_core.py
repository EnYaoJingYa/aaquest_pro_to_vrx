"""Synthetic guards plus project source-lock validation; no headset operations."""
import importlib.util
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("camera_build_core", HERE / "build_camera_core.py")
core = importlib.util.module_from_spec(spec)
spec.loader.exec_module(core)

class Guards(unittest.TestCase):
    def test_recovered_source_digest(self):
        self.assertEqual(len(core.source_paths()), 32)

    def test_archive_rejects_traversal(self):
        for name in ("../x", "a/../../x", "/x", "C:/x", "a\\x", "."):
            with self.subTest(name=name), self.assertRaises(ValueError):
                core.archive_target(name, core.REPO / "out")

    def test_archive_accepts_regular_path(self):
        expected = core.REPO / "out/headers/external/libcxx/include/vector"
        self.assertEqual(core.archive_target("external/libcxx/include/vector",
                                           core.REPO/"out/headers"), expected)

    def test_path_outside_checkout_rejected(self):
        with self.assertRaises(ValueError):
            core.confined(core.REPO.parent / "outside.txt")

    def test_dotdot_outside_checkout_rejected(self):
        with self.assertRaises(ValueError):
            core.confined(core.REPO / ".." / "outside.txt")

    def test_object_machine_and_kind(self):
        data = b"\x7fELF\x02\x01"+b"\0"*10+struct.pack("<HH",1,183)
        with tempfile.TemporaryDirectory(dir=core.REPO/"out/camera_core_recovery") as d:
            p=Path(d)/"synthetic.o"
            p.write_bytes(data)
            self.assertEqual(core.check_object(p)["machine"], "AArch64")

    def test_object_rejects_executable_and_other_machine(self):
        with tempfile.TemporaryDirectory(dir=core.REPO/"out/camera_core_recovery") as d:
            for kind,machine in ((2,183),(1,62),(0,0)):
                p=Path(d)/"synthetic.o"
                p.write_bytes(b"\x7fELF\x02\x01"+b"\0"*10+struct.pack("<HH",kind,machine))
                with self.subTest(kind=kind,machine=machine),self.assertRaises(ValueError):
                    core.check_object(p)

    def test_object_rejects_truncation(self):
        with tempfile.TemporaryDirectory(dir=core.REPO/"out/camera_core_recovery") as d:
            p=Path(d)/"synthetic.o"
            p.write_bytes(b"\x7fELF")
            with self.assertRaises(ValueError):
                core.check_object(p)

    def test_source_lock_detects_tamper(self):
        with tempfile.TemporaryDirectory(dir=core.REPO/"out/camera_core_recovery") as d:
            p=Path(d)
            (p/"a.cpp").write_bytes(b"x")
            (p/"source-lock.json").write_text(json.dumps({"files":[{"path":"a.cpp",
                "bytes":1,"sha256":"0"*64}]}),encoding="utf-8")
            with patch.object(core,"HERE",p),self.assertRaises(ValueError):
                core.source_paths()

    def test_source_lock_rejects_nonflat_path(self):
        with tempfile.TemporaryDirectory(dir=core.REPO/"out/camera_core_recovery") as d:
            p=Path(d)
            (p/"source-lock.json").write_text(json.dumps({"files":[{"path":"../a.cpp",
                "bytes":1,"sha256":"0"*64}]}),encoding="utf-8")
            with patch.object(core,"HERE",p),self.assertRaises(ValueError):
                core.source_paths()

if __name__=="__main__":
    unittest.main(verbosity=2)
