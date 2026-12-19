"""Synthetic-only VENDOR member selection and cumulative read-budget guards."""
from __future__ import annotations

from importlib.util import module_from_spec, spec_from_file_location
import io
from pathlib import Path
import unittest
from unittest.mock import Mock

from vendor_recovery_delta import BoundedReader

_RECIPE = Path(__file__).resolve().parents[2] / "recipes/images/vendor_multimedia/build_vendor_multimedia.py"
_SPEC = spec_from_file_location("vendor_multimedia_guard_fixture", _RECIPE)
assert _SPEC is not None and _SPEC.loader is not None
_BUILD = module_from_spec(_SPEC)
_SPEC.loader.exec_module(_BUILD)


class _SyntheticReadMeter:
    """Model the one-file proof's pre-read cap over an in-memory source only."""

    def __init__(self, raw: io.BytesIO, global_cap: int) -> None:
        self.raw = raw
        self.global_cap = global_cap
        self.used_total = 0
        self.begin_member(global_cap)

    def begin_member(self, cap: int) -> None:
        """Refresh individual member allowance without resetting the global ledger."""
        self.member_cap = cap
        self.used_for_member = 0

    def seek(self, offset: int) -> int:
        return self.raw.seek(offset)

    def read(self, count: int) -> bytes:
        if not 0 <= count <= self.member_cap - self.used_for_member:
            raise ValueError("individual cap")
        if count > self.global_cap - self.used_total:
            raise ValueError("cumulative cap")
        self.used_for_member += count
        self.used_total += count
        result = self.raw.read(count)
        if len(result) != count:
            raise ValueError("short read")
        return result


class VendorSingleMemberGuardTests(unittest.TestCase):
    def test_unreviewed_name_rejected_without_lookup(self) -> None:
        volume = Mock()
        with self.assertRaisesRegex(ValueError, "Not a reviewed multimedia asset"):
            _BUILD.describe(volume, "etc/synthetic-off-allowlist.xml")
        volume.inode_at.assert_not_called()

    def test_allowlisted_but_nonregular_inode_rejected_without_data(self) -> None:
        volume = Mock()
        inode = volume.inode_at.return_value
        with self.assertRaisesRegex(ValueError, "Invalid asset"):
            _BUILD.describe(volume, "etc/media_codecs_google_audio.xml")
        volume.inode_at.assert_called_once_with("/etc/media_codecs_google_audio.xml")
        inode.open.assert_not_called()

    def test_aggregate_cap_survives_new_member_and_rejects_before_read(self) -> None:
        raw = io.BytesIO(b"UNREAD-XY")
        meter = _SyntheticReadMeter(raw, global_cap=6)
        meter.begin_member(4)
        first = BoundedReader(meter, 0, 4)
        self.assertEqual(first.read(4), b"UNRE")
        meter.begin_member(4)
        second = BoundedReader(meter, 4, 4)
        with self.assertRaisesRegex(ValueError, "cumulative cap"):
            second.read(3)
        self.assertEqual(raw.tell(), 4)  # Seek took place, but denied data read did not.
        self.assertEqual(second.tell(), 0)
        self.assertEqual(meter.used_total, 4)
        self.assertEqual(meter.used_for_member, 0)
        self.assertEqual(second.read(2), b"AD")
        self.assertEqual(meter.used_total, 6)

    def test_individual_cap_holds_even_with_aggregate_allowance_left(self) -> None:
        raw = io.BytesIO(b"ABCD")
        meter = _SyntheticReadMeter(raw, global_cap=8)
        meter.begin_member(2)
        member = BoundedReader(meter, 0, 4)
        self.assertEqual(member.read(2), b"AB")
        with self.assertRaisesRegex(ValueError, "individual cap"):
            member.read(1)
        self.assertEqual(raw.tell(), 2)
        self.assertEqual(member.tell(), 2)
        self.assertEqual(meter.used_total, 2)


if __name__ == "__main__":
    unittest.main()
