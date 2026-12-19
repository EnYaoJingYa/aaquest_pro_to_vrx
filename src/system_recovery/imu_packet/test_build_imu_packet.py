"""Unit tests for the IMU leaf audit parser, before compiling or emulating."""
from struct import pack_into
import unittest

import build_imu_packet as recipe


def sample(*, address: int = 0x100000, entry: int = 0x100000, arch: int = 183,
           flags: int = 5, step: int = 56, size: int = 8, mem_size: int = 8) -> bytes:
    """Create an ELF header with one tiny test segment; never run its bytes."""
    data = bytearray(136)
    data[:7] = b"\x7fELF\x02\x01\x01"
    pack_into("<HHIQQ", data, 16, 2, arch, 1, entry, 64)
    pack_into("<HH", data, 54, step, 1)
    pack_into("<IIQQQQQQ", data, 64, 1, flags, 128, address, address, size, mem_size, 4096)
    return bytes(data)


class TestParser(unittest.TestCase):
    """Reject corrupt inputs and unsafe extraction or output names."""

    def test_valid_elf_and_host(self) -> None:
        entry, loads = recipe.parse_elf(sample())
        self.assertEqual(entry, 0x100000)
        row = "1: 0000000000100004 4 FUNC GLOBAL DEFAULT 1 VrxEncodeMetaHostImuPacket"
        self.assertEqual(recipe.host_address(row, loads), 0x100004)

    def test_rejects_short_or_wrong_arch(self) -> None:
        for payload in (b"", sample()[:63], sample(arch=62)):
            with self.subTest(length=len(payload)), self.assertRaises(ValueError):
                recipe.parse_elf(payload)

    def test_rejects_wrong_entry_or_segment(self) -> None:
        for opts in ({"entry": 0x100008}, {"flags": 4}, {"address": recipe.MEM_LIMIT},
                     {"size": 9}, {"mem_size": 7}, {"step": 24}):
            with self.subTest(options=opts), self.assertRaises(ValueError):
                recipe.parse_elf(sample(**opts))

    def test_rejects_undefined_or_duplicate_host(self) -> None:
        _, loads = recipe.parse_elf(sample())
        row = "1: 0000000000100004 4 FUNC GLOBAL DEFAULT 1 VrxEncodeMetaHostImuPacket"
        for text in ("", row + "\n" + row, row.replace("DEFAULT 1", "DEFAULT UND"),
                     row.replace("100004", "200004")):
            with self.subTest(table=text), self.assertRaises(ValueError):
                recipe.host_address(text, loads)

    def test_header_traversal_and_windows_redirects(self) -> None:
        prefix = recipe.HEADER_PREFIX
        self.assertEqual(recipe.header_path(prefix + "__memory/allocator.h").as_posix(), "__memory/allocator.h")
        for value in ("array", prefix + "../array", prefix + "/array", prefix + "bad\\array", prefix + "C:array"):
            with self.subTest(path=value), self.assertRaises(ValueError):
                recipe.header_path(value)

    def test_output_names(self) -> None:
        for value in ("../imu-packet-test", "imu-packet-a/b", "imu-packet-A", "imu-packet-"):
            with self.subTest(name=value), self.assertRaises(ValueError):
                recipe.output_directory(value)


if __name__ == "__main__":
    unittest.main()
