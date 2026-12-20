"""Exercise DTBO bounds and disagreements without changing any input file."""
from pathlib import Path
from struct import pack, pack_into, unpack_from
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from src.odm.display import extract_panel_config as dt

STOCK = ROOT / "inputs/vrx_1154/partitions"


class PanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.a = STOCK / "dtbo_a.img"
        cls.b = STOCK / "dtbo_b.img"
        with cls.b.open("rb") as stream:
            size = unpack_from(">I", stream.read(8), 4)[0]
            stream.seek(0)
            cls.data = stream.read(size)

    def test_real_pair(self):
        panel = dt.load_panel(self.a, self.b)
        self.assertEqual(panel.entries, 14)
        self.assertEqual(panel.cells, (2280, 2280, 90, 2, 14, 44, 4, 8, 12))
        self.assertEqual(panel.report()["vrx_mode"], [4560, 2280, 90])
        self.assertEqual(panel.report()["vertical_lines"], [16, 2280, 2340])
        self.assertEqual(panel.report()["horizontal_total"], 4608)
        self.assertFalse(panel.report()["phase_verified"])

    def test_wrong_slot_pin(self):
        with self.assertRaisesRegex(ValueError, "dtbo_b"):
            dt.load_panel(self.a, self.a)

    def test_invalid_extent_and_fdt(self):
        first = unpack_from(">I", self.data, 36)[0]
        for offset in (0, 4, 16, 20, 32, 36, 68, first, first + 8, first + 32):
            copy = bytearray(self.data)
            pack_into(">I", copy, offset, 0xffffffff)
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                dt.read_table(copy)

    def test_missing_field_and_wrong_panel(self):
        for key in (dt.NAME, dt.PANEL.encode(), b"qcom,mdss-dsi-v-back-porch"):
            altered = self.data.replace(key, b"!" + key[1:])
            with self.subTest(key=key), self.assertRaises(ValueError):
                dt.read_table(altered)

    def test_conflicting_timings(self):
        data = bytearray(self.data)
        size, start = unpack_from(">II", data, 32)
        strings = start + unpack_from(">I", data, start + 12)[0]
        name = data.index(b"qcom,mdss-dsi-v-back-porch\0", strings, start + size) - strings
        marker = pack(">4I", 3, 4, name, 14)
        pos = data.index(marker, data.index(dt.PANEL.encode(), start), strings)
        pack_into(">I", data, pos + 12, 15)
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            dt.read_table(data)
