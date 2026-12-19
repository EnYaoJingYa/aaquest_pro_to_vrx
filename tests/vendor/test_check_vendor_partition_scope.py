"""Exercise metadata parsing failures with synthetic in-memory metadata only."""

import hashlib
import io
import struct
import unittest

from check_vendor_partition_scope import inspect_stock_metadata

IMAGE_BYTES = 65536
COPY_BYTES = 1024
PREFIX_BYTES = 12288 + 2 * COPY_BYTES


def _fixture(*, shared_extent: bool = False) -> bytearray:
    """Construct test tables, not a real or flashable image."""
    blob = bytearray(PREFIX_BYTES)
    geometry = bytearray(struct.pack("<II32sIII", 0x616C4467, 52, bytes(32), COPY_BYTES, 1, 4096))
    geometry[8:40] = hashlib.sha256(geometry).digest()
    for start in (4096, 8192):
        blob[start:start + len(geometry)] = geometry

    entries = [
        (struct.pack("<36sIIII", b"system_a", 1, 0, 1, 0)
         + struct.pack("<36sIIII", b"vendor_a", 1, 1, 1, 0), 2),
        (struct.pack("<QIQI", 8, 0, 32, 0)
         + struct.pack("<QIQI", 8, 0, 32 if shared_extent else 40, 0), 2),
        (struct.pack("<36sIQ", b"default", 0, 8192), 1),
        (struct.pack("<QIIQ36sI", 32, 4096, 0, IMAGE_BYTES, b"super", 0), 1),
    ]
    tables = b"".join(raw for raw, _ in entries)
    header = bytearray(128)
    struct.pack_into("<IHHI", header, 0, 0x414C5030, 10, 0, len(header))
    struct.pack_into("<I", header, 44, len(tables))
    header[48:80] = hashlib.sha256(tables).digest()
    cursor = 0
    for index, (raw, count) in enumerate(entries):
        struct.pack_into("<III", header, 80 + 12 * index, cursor, count, len(raw) // count)
        cursor += len(raw)
    header[12:44] = hashlib.sha256(header).digest()
    for start in (12288, 12288 + COPY_BYTES):
        blob[start:start + len(header) + len(tables)] = bytes(header) + tables
    return blob


class _StrictMetadataStream(io.BytesIO):
    """Reject parser reads outside the reserved metadata region."""

    def read(self, size: int = -1) -> bytes:
        if size < 0 or self.tell() + size > PREFIX_BYTES:
            raise AssertionError("Parser attempted to read partition payload or used an unbounded read.")
        return super().read(size)


class PartitionScopeTests(unittest.TestCase):
    def test_valid_metadata(self) -> None:
        result = inspect_stock_metadata(_StrictMetadataStream(_fixture()), IMAGE_BYTES)
        self.assertEqual(result["scope"], "stock_reference_super_metadata_only")
        self.assertEqual(result["active_slot"], "not_inferred")
        self.assertEqual(result["layouts_by_metadata_index"][0]["groups"][0]["used_bytes"], 8192)
        self.assertEqual(result["layouts_by_metadata_index"][0]["logical_partitions"][1]["bytes"], 4096)

    def test_corrupt_checksum_stops_before_parsing(self) -> None:
        damaged = _fixture()
        damaged[12288 + 128] ^= 1
        with self.assertRaisesRegex(ValueError, "tables SHA-256 mismatch"):
            inspect_stock_metadata(_StrictMetadataStream(damaged), IMAGE_BYTES)

    def test_geometry_checksum_mismatch(self) -> None:
        damaged = _fixture()
        damaged[8192 + 8] ^= 1
        with self.assertRaisesRegex(ValueError, "Geometry SHA-256 mismatch"):
            inspect_stock_metadata(_StrictMetadataStream(damaged), IMAGE_BYTES)

    def test_overlap_with_intact_checksums_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "Physical extents overlap"):
            inspect_stock_metadata(_StrictMetadataStream(_fixture(shared_extent=True)), IMAGE_BYTES)


if __name__ == "__main__":
    unittest.main()
