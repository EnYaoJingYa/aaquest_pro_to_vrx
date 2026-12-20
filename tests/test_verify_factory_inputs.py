"""Small factory-origin and no-clobber checks. No firmware or private files needed."""
from __future__ import annotations

import bz2
import hashlib
import io
import lzma
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import verify_factory_inputs as factory


def varint(value):
    if value < 128:
        return bytes([value])
    return bytes([0x80 | (value & 127)]) + varint(value >> 7)


def item(number, data):
    if isinstance(data, int):
        return varint(number << 3) + varint(data)
    return varint(number << 3 | 2) + varint(len(data)) + data


def identity(data):
    return {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def operation(kind=0, start=0, digest=None):
    original = b"x" * 4096
    data = {0: bytes, 1: bz2.compress, 8: lzma.compress}.get(kind, bytes)(original)
    sha = hashlib.sha256
    extent = item(1, start) + item(2, 1)
    op = item(1, kind) + item(3, len(data)) + item(6, extent) + item(8, digest or sha(data).digest())
    info = item(1, len(original)) + item(2, sha(original).digest())
    return io.BytesIO(b"head" + data), 4, {7: [info], 8: [op]}, identity(original)


class FactoryTests(unittest.TestCase):
    def test_exact_inventory(self):
        lock = factory.factory_lock()
        self.assertEqual(len(lock["originals"]), 4)
        self.assertEqual(len(factory.partition_pins()), 10)
        self.assertEqual(len(factory.stock.manifest_inventory()), 20)
        self.assertEqual(factory.stock.stock.STOCK_DIR, factory.BLOBS / "vrx_1154/partitions")
        self.assertEqual(lock["approved_apex"]["path"], factory.APEX)

    def test_duplicate_inputs_rejected(self):
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            factory.unique_fields([("bytes", 42), ("bytes", 11)])
        rows = list(factory.partition_pins().values())
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            factory.checked_partitions(rows + [dict(rows[0], sha256="c" * 64)])

    def test_real_ota_codecs(self):
        for kind in (0, 1, 8):
            with self.subTest(kind=kind):
                self.assertEqual(b"".join(factory.ota_blocks(*operation(kind))), b"x" * 4096)

    def test_unsupported_incremental_operation(self):
        with self.assertRaisesRegex(ValueError, "Unsupported"):
            list(factory.ota_blocks(*operation(kind=4)))

    def test_bad_op_hash(self):
        with self.assertRaisesRegex(ValueError, "digest"):
            list(factory.ota_blocks(*operation(digest=bytes(32))))

    def test_gap_or_overlap(self):
        args = operation(start=1)
        with self.assertRaisesRegex(ValueError, "Gap"):
            list(factory.ota_blocks(*args))
        args = operation()
        args[2][8] *= 2
        with self.assertRaisesRegex(ValueError, "overlap"):
            list(factory.ota_blocks(*args))

    def test_bad_partition_hash(self):
        stream, start, part, pin = operation()
        with self.assertRaisesRegex(ValueError, "partition pin"):
            list(factory.ota_blocks(stream, start, part, dict(pin, sha256="00" * 32)))

    def test_slot_extent_order(self):
        stream = io.BytesIO(b"ABCDEFGHIJKL")
        spans = {"extents": [(8, 4), (None, 2), (1, 3)]}
        self.assertEqual(b"".join(factory.vrx_blocks(stream, spans)), b"IJKL\0\0BCD")
        with self.assertRaises(ValueError):
            list(factory.vrx_blocks(stream, {"extents": [(10, 4)]}))

    def test_restore_no_clobber(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            path = Path(folder) / "sample.img"
            with self.assertRaises(ValueError):
                factory.check_blocks([b"bad"], identity(b"xyz"), path)
            self.assertEqual(list(path.parent.iterdir()), [])
            factory.check_blocks([b"ab", b"c"], identity(b"abc"), path)
            self.assertEqual(path.stat().st_nlink, 1)
            with self.assertRaises(FileExistsError):
                factory.check_blocks([b"xyz"], identity(b"xyz"), path)
            self.assertEqual(path.read_bytes(), b"abc")
            other = path.with_suffix(".link")
            other.hardlink_to(path)
            with self.assertRaisesRegex(ValueError, "standalone"):
                factory.verify_file(path, identity(b"abc"))


if __name__ == "__main__":
    unittest.main()
