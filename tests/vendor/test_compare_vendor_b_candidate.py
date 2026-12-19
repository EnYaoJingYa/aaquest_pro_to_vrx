"""Synthetic checks for the bounded VENDOR_B candidate/readback comparator."""
from __future__ import annotations

import importlib.util
import io
from pathlib import Path
import unittest

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location(
    "compare_vendor_b_candidate",
    HERE / "compare_vendor_b_candidate.py",
)
assert SPEC and SPEC.loader
comparator = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(comparator)


class DifferenceCounterTests(unittest.TestCase):
    def test_equal_streams_report_zero(self):
        self.assertEqual(
            comparator.count_differing_bytes(io.BytesIO(b"abcdef"), io.BytesIO(b"abcdef"), 6),
            0,
        )

    def test_exact_byte_count(self):
        self.assertEqual(
            comparator.count_differing_bytes(io.BytesIO(b"abcdef"), io.BytesIO(b"aXcdeY"), 6),
            2,
        )

    def test_truncated_stream_rejected(self):
        with self.assertRaisesRegex(ValueError, "Truncated"):
            comparator.count_differing_bytes(io.BytesIO(b"abc"), io.BytesIO(b"abc"), 4)

    def test_negative_range_rejected(self):
        with self.assertRaisesRegex(ValueError, "Negative"):
            comparator.count_differing_bytes(io.BytesIO(), io.BytesIO(), -1)

    def test_outside_candidate_root_rejected(self):
        with self.assertRaisesRegex(ValueError, "below out/vendor_b"):
            comparator.compare(HERE / "not-an-image.img")


if __name__ == "__main__":
    unittest.main(verbosity=2)
