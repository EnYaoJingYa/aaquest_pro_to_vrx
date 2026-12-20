import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "system_ext_b_staging_validator_test", ROOT / "tools/validate_system_ext_b_staging.py"
)
v = importlib.util.module_from_spec(spec)
spec.loader.exec_module(v)


class StagingAuditTests(unittest.TestCase):
    def test_only_unambiguous_partition_relative_paths(self):
        self.assertEqual(v.relative_parts("lib64/example.so"), ("lib64", "example.so"))
        for path in ("../outside", "/absolute", "lib64/../a", r"lib64\name", "C:/drive",
                     "lib64/file:stream", "lib64/NUL.txt", "lib64/a.", "lib64//x"):
            with self.subTest(path=path), self.assertRaises(v.InvalidInput):
                v.relative_parts(path)

    def test_no_redirected_private_input(self):
        with self.assertRaises(v.InvalidInput):
            v._private_normal_path(Path("out/not-an-absolute-source"), False)
        (ROOT / "out").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=ROOT / "out") as temp:
            root = Path(temp)
            leaf = root / "artifact"
            leaf.write_bytes(b"sample")
            self.assertEqual(v._private_normal_path(leaf, False), leaf)
            (root / "duplicate").hardlink_to(leaf)
            with self.assertRaises(v.InvalidInput):
                v._private_normal_path(leaf, False)

    def test_private_acl_failure_cannot_be_ignored(self):
        with patch.object(v.shutil, "which", return_value=str(ROOT / "pwsh.exe")), \
                patch.object(v.subprocess, "run") as run:
            run.return_value.returncode = 3
            with self.assertRaises(v.InvalidInput):
                v._owner_acl(ROOT, [])
            run.return_value.returncode = 11
            with self.assertRaises(v.PrivateDenied):
                v._owner_acl(ROOT, [])

    def test_current_inventory_only(self):
        sys.path.insert(0, str(ROOT / "tools"))
        sys.path.insert(0, str(ROOT / "recipes/images/system_ext_b"))
        import build_system_ext_b as writer
        with patch.object(writer, "collect", return_value={"x": None}) as collect:
            result = v.validate_run("case-a")
            args, info = collect.call_args.args
            self.assertEqual(info, writer.plan())
            self.assertEqual((args.run, args.earlier, args.pose_run, args.camera), ("case-a",) * 4)
            self.assertEqual(args.art.name, "source-case-a")
            self.assertEqual(result["prebuilt"], {})
            self.assertFalse(result["complete_image_verified"])
            with self.assertRaises(ValueError):
                v.validate_run("../other")
            collect.assert_called_once()


if __name__ == "__main__":
    unittest.main()
