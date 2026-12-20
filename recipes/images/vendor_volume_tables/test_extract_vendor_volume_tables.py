"""Self-contained fixture for the original-only volume table builder."""
from __future__ import annotations

from hashlib import sha256
from io import BytesIO
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import extract_vendor_volume_tables as recipe


class VolumeTablesFixture(unittest.TestCase):
    """Exercise input identity and known negative flows without real images."""

    def setUp(self) -> None:
        """Create a stand-in original and nominal audio XML in a fresh folder."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.project = self.root / "repo"
        self.source = self.project / recipe.FACTORY_VENDOR
        self.source.parent.mkdir(parents=True)
        self.image = b"synthetic volume-table original"
        self.source.write_bytes(self.image)
        self.data = b"<volumes>" + b"<volume/>" * 15 + b"</volumes>"
        self.run_dir = self.root / "new-run"
        for name, value in {
            "PROJECT": self.project,
            "VENDOR_SIZE": len(self.image),
            "FACTORY_VENDOR_SHA": sha256(self.image).hexdigest(),
            "RESOURCE_BYTES": len(self.data),
            "RESOURCE_HASH": sha256(self.data).hexdigest(),
        }.items():
            override = patch.object(recipe, name, value)
            override.start()
            self.addCleanup(override.stop)

    def fake_reader(self) -> SimpleNamespace:
        """Provide just one regular file inode, requiring the exact stock stream."""
        def make_volume(stream):
            self.assertEqual(stream.read(), self.image)
            inode = SimpleNamespace(
                i_mode=0o100644, i_size=len(self.data), open=lambda: BytesIO(self.data),
            )
            def expected_inode(path):
                self.assertEqual(path, "/etc/default_volume_tables.xml")
                return inode
            return SimpleNamespace(inode_at=expected_inode)
        return SimpleNamespace(load_ext4=lambda: SimpleNamespace(Volume=make_volume))

    def test_project_local_original_only(self) -> None:
        """A successful build cannot call the manual super verifier or use another input."""
        with (
            patch.object(recipe, "check_original_filesystem") as fsck,
            patch.object(recipe, "load_scoped_reader", return_value=self.fake_reader()),
            patch.object(recipe, "bounded_image_resource", side_effect=AssertionError("Opened manual super")),
        ):
            receipt = recipe.build(self.run_dir)
        fsck.assert_called_once_with(self.source)
        self.assertEqual((self.run_dir / recipe.NAME).read_bytes(), self.data)
        self.assertEqual(receipt["original_partition"], "inputs/vrx_1154/partitions/vrx_vendor_b.img")
        self.assertFalse(receipt["external_super_opened"])
        self.assertFalse(receipt["manual_readback_used"])
        self.assertFalse(receipt["device_touched"])
        self.assertEqual(receipt["read_only_e2fsck_exit"], 0)

    def test_bad_hash_fails_before_fsck_and_reader(self) -> None:
        """Even equal-size unpinned original bytes cannot enter parsing or output."""
        self.source.write_bytes(b"z" * len(self.image))
        with (
            patch.object(recipe, "check_original_filesystem") as fsck,
            patch.object(recipe, "load_scoped_reader") as reader,
            self.assertRaisesRegex(ValueError, "VENDOR_B SHA-256 mismatch"),
        ):
            recipe.build(self.run_dir)
        fsck.assert_not_called()
        reader.assert_not_called()
        self.assertFalse(self.run_dir.exists())

    def test_missing_original_has_no_super_fallback(self) -> None:
        """A backup/readback route is not even considered when the original is absent."""
        self.source.unlink()
        with (
            patch.object(recipe, "bounded_image_resource", side_effect=AssertionError("Opened manual super")),
            self.assertRaises(FileNotFoundError),
        ):
            recipe.build(self.run_dir)
        self.assertFalse(self.run_dir.exists())

    def test_fsck_uses_pinned_tool_read_only(self) -> None:
        """Use exact -fn command and fail on a nonzero fsck status."""
        directory = self.project / "toolchain/local/ext4"
        directory.mkdir(parents=True)
        executable = directory / "e2fsck.exe"
        executable.write_bytes(b"mock pinned executable")
        pins = {executable.name: sha256(executable.read_bytes()).hexdigest()}
        mocked = subprocess.CompletedProcess([], 4)
        with (
            patch.object(recipe, "E2FSCK_TOOL_PINS", pins),
            patch.object(recipe.subprocess, "run", return_value=mocked) as process,
            self.assertRaisesRegex(ValueError, "filesystem check failed: 4"),
        ):
            recipe.build(self.run_dir)
        self.assertEqual(process.call_args.args[0], [str(executable), "-fn", str(self.source)])
        self.assertFalse(self.run_dir.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
