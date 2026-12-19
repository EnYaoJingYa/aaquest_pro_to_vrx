"""Synthetic VDEX 027 checks. No ROMs, compiler or device are needed."""

from io import BytesIO
from struct import pack, pack_into
import sys
from pathlib import Path
import unittest
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vdex_order as vdex


def fixture() -> tuple[bytes, bytes]:
    """Two DEX classes, each referencing one extra descriptor, interned out of order."""
    buf = BytesIO()
    header = bytearray(112)
    pack_into("<I", header, 56, 200)
    pack_into("<I", header, 96, 2)
    with ZipFile(buf, "w") as archive:
        archive.writestr("classes.dex", header)
        crc = archive.getinfo("classes.dex").CRC
    deps = pack("<4I", 4, 16, 19, 22) + b"\x01\xc9\x01\xc8\x01\x02\0\0"
    deps += pack("<3I", 2, 36, 40) + b"LBB\0LA\0"
    sections = pack("<13I", 4, 0, 60, 4, 1, 0, 0, 2, 64, len(deps), 3, 108, 4)
    return b"vdex027\0" + sections + pack("<I", crc) + deps + b"\0tail", buf.getvalue()


class VerifierTests(unittest.TestCase):
    def test_idempotent_and_reversible(self):
        raw, jar = fixture()
        final, orders = vdex.stabilize(raw, jar, "ethernet-service")
        self.assertEqual(orders, [[1, 0]])
        self.assertEqual(raw[:64], final[:64])
        self.assertEqual(raw[107:], final[107:])
        self.assertEqual(vdex.stabilize(final, jar, "ethernet-service"), (final, [[0, 1]]))
        before = vdex.read_table(raw[64:107], 4, 43, 200, 2)
        after = vdex.read_table(final[64:107], 4, 43, 200, 2)
        self.assertEqual(before.meaning(), after.meaning())
        self.assertEqual(after.strings, [b"LA", b"LBB"])
        restored = bytearray(final[64:107])
        vdex.reorder(restored, after, [1, 0])
        self.assertEqual(restored, raw[64:107])

    def test_reject_missing_or_repeated_index(self):
        raw, _ = fixture()
        data = raw[64:107]
        table = vdex.read_table(data, 4, 43, 200, 2)
        for order in ([0], [1, 1], [2, 0]):
            with self.assertRaises(ValueError):
                vdex.reorder(bytearray(data), table, order)

    def test_reject_inconsistent_jar_or_structure(self):
        raw, jar = fixture()
        for offset in (0, 8, 60, 64, 68, 82, 92):
            changed = bytearray(raw)
            changed[offset] ^= 0x40
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                vdex.stabilize(bytes(changed), jar, "ethernet-service")

    def test_invalid_uleb_and_dependency_order(self):
        for data in (b"\x80", b"\x01", b"\x01\x02\x01\x02", b"\x02\x01\x01\x03",
                     b"\xff\xff\xff\xff\xff\x01\x00"):
            with self.assertRaises(ValueError):
                vdex.pairs(data)

    def test_services_class_priority_and_unreferenced_name(self):
        names = [b"Landroid/content/ContextWrapper;", b"Ljava/text/Format;",
                 b"Landroid/net/PlatformVpnProfile;"] + [bytes([i]) for i in range(18)]
        refs = [(1435, 0, 0, [(101, 1)]), (1442, 0, 0, [(100, 1)])]
        refs.extend((1500 + i, 0, 0, [(100 + i, 1)]) for i in range(3, len(names)))
        table = vdex.Table(0, 0, 100, names, refs)
        order = vdex.order_for(table, True)
        self.assertEqual(order[:2], [0, 1])
        self.assertEqual(order[17], 2)
        with self.assertRaises(ValueError):
            vdex.order_for(table, False)


if __name__ == "__main__":
    unittest.main()
