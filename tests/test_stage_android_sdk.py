"""Small offline SDK staging checks. No build, installed SDK or device needed."""
import hashlib
from pathlib import Path
import stat
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).absolute().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import stage_android_sdk as sdk


class StageTests(unittest.TestCase):
    def test_copy_and_conflict(self):
        sdk.directory(sdk.LOCAL, True)
        with tempfile.TemporaryDirectory(dir=sdk.LOCAL) as tmp:
            src = Path(tmp) / "source"
            dst = Path(tmp) / "dest"
            src.write_bytes(b"abc")
            self.assertEqual(sdk.copy_one(src, dst, 3), hashlib.sha256(b"abc").hexdigest())
            self.assertFalse(src.samefile(dst))
            before = dst.stat().st_mtime_ns
            sdk.copy_one(src, dst, 3)
            self.assertEqual(dst.stat().st_mtime_ns, before)
            src.write_bytes(b"def")
            with self.assertRaises(ValueError):
                sdk.copy_one(src, dst, 3)
            self.assertEqual(dst.read_bytes(), b"abc")

    def test_unsafe_inputs(self):
        for mode, attr in [(stat.S_IFLNK, 0), (stat.S_IFREG, 0x400), (stat.S_IFREG, 0x1000)]:
            with self.assertRaises(ValueError):
                sdk.regular(SimpleNamespace(st_mode=mode, st_file_attributes=attr), "test")
        with self.assertRaises(ValueError):
            sdk.stage(sdk.SDK)
        with self.assertRaises(ValueError):
            sdk.stage(Path("../sdk"))

    def test_project_locks(self):
        pins = sdk.pins()
        for name in [sdk.JDK + "/bin/javac.exe", sdk.BUILD + "/lib/d8.jar",
                     sdk.PLATFORM + "/android.jar", sdk.LLVM + "/bin/clang.exe",
                     sdk.LLVM + "/bin/clang++.exe", sdk.LIB + "/32/libandroid.so"]:
            self.assertIn(name, pins)
        with patch.dict(pins, {sdk.JDK + "/bin/java.exe": "0" * 64}):
            with self.assertRaisesRegex(ValueError, "lock mismatch"):
                sdk.verify_locks(pins)


if __name__ == "__main__":
    unittest.main()
