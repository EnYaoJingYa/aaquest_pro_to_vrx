"""Guardrails for the SYSTEM_EXT deterministic stock subset recipe."""
import io
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

import build_stock_ui_subset as stock


class ExtentViewTest(unittest.TestCase):
    """Use tiny fake backing bytes; never open a real image for these tests."""

    @staticmethod
    def view() -> stock.ExtentView:
        extents = [
            {"logical_offset_bytes": 0, "physical_offset_bytes": 2, "bytes": 2, "type": "linear"},
            {"logical_offset_bytes": 2, "bytes": 2, "type": "zero"},
            {"logical_offset_bytes": 4, "physical_offset_bytes": 6, "bytes": 2, "type": "linear"},
        ]
        return stock.ExtentView(io.BytesIO(b"abcdefghij"), extents, 6)

    def test_reads_only_mapped_data(self) -> None:
        self.assertEqual(self.view().read(), b"cd\0\0gh")

    def test_peek_does_not_advance_position(self) -> None:
        view = self.view()
        view.seek(1)
        self.assertEqual(view.peek(3), b"d\0\0")
        self.assertEqual(view.tell(), 1)

    def test_relative_seek_and_short_read_at_eof(self) -> None:
        view = self.view()
        view.seek(-2, io.SEEK_END)
        self.assertEqual(view.read(10), b"gh")
        self.assertEqual(view.read(1), b"")

    def test_rejects_out_of_scope_seek_and_read(self) -> None:
        for offset in (-1, 7):
            with self.assertRaisesRegex(ValueError, "Seek escaped"):
                self.view().seek(offset)
        with self.assertRaisesRegex(ValueError, "Read request exceeds"):
            self.view().read(9 * stock.CHUNK)

    def test_rejects_short_backing_and_logical_gap(self) -> None:
        extents = [{"logical_offset_bytes": 0, "physical_offset_bytes": 1, "bytes": 3, "type": "linear"}]
        short = stock.ExtentView(io.BytesIO(b"ab"), extents, 3)
        with self.assertRaisesRegex(ValueError, "Short logical"):
            short.read(3)
        gap = stock.ExtentView(io.BytesIO(b"abcd"), extents, 4)
        with self.assertRaisesRegex(ValueError, "Gap in logical"):
            gap.read(4)


class ScopeTest(unittest.TestCase):
    """Reject ambiguous output directories and malicious run names."""

    def test_rejects_escape(self) -> None:
        with self.assertRaisesRegex(ValueError, "Invalid allowlisted"):
            stock.checked_run("../../escape", fresh=True)

    def test_requires_fresh_build_or_existing_result(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder).resolve()
            root = project / "out/system_recovery"
            first = "system-ext-stock-ui-test"
            with patch.multiple(stock, PROJECT=project, RUN_ROOT=root):
                self.assertEqual(stock.checked_run(first, fresh=True), root / first)
                with self.assertRaisesRegex(ValueError, "existing comparison directory"):
                    stock.checked_run(first, fresh=False)
                (root / first).mkdir(parents=True)
                self.assertEqual(stock.checked_run(first, fresh=False), root / first)
                with self.assertRaisesRegex(ValueError, "Fresh build directory"):
                    stock.checked_run(first, fresh=True)


if __name__ == "__main__":
    unittest.main()
