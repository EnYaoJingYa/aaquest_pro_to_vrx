"""Construct tiny independent raw super fixtures and exercise the offline comparison gate."""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import struct
import subprocess
import sys
import unittest

from verify_full_offline_candidate import (
    _known_references,
    _pair_table,
    compare_super,
    inspect_candidate,
    inspect_stock_metadata,
)

BLOCK = 4096
SIZE = BLOCK * 8
COPY = 1024
START = BLOCK * 3
DATA_A, DATA_B, DATA_COW = BLOCK * 4, BLOCK * 5, BLOCK * 6
TEST_A = b"A" * BLOCK
TEST_B = b"B" * BLOCK
LOGICAL = {0: {"system_a"}, 1: {"system_b"}}


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _make_metadata(partition: str, physical: int, *, zero: bool = False, cow: bool = False) -> bytes:
    parts = [struct.pack("<36sIIII", partition.encode(), 1, 0, 1 + int(zero), 0)]
    extents = [struct.pack("<QIQI", BLOCK // 512, 0, physical // 512, 0)]
    if zero:
        extents.append(struct.pack("<QIQI", BLOCK // 512, 1, 0, 0))
    if cow:
        parts.append(struct.pack("<36sIIII", b"system_b-cow", 1, len(extents), 1, 0))
        extents.append(struct.pack("<QIQI", BLOCK // 512, 0, DATA_COW // 512, 0))
    groups = [struct.pack("<36sIQ", b"default", 0, BLOCK * 3)]
    devices = [struct.pack("<QIIQ36sI", DATA_A // 512, BLOCK, 0, SIZE, b"super", 0)]
    rows = (parts, extents, groups, devices)
    tables = b"".join(entry for listing in rows for entry in listing)
    header = bytearray(128)
    struct.pack_into("<IHHI", header, 0, 0x414C5030, 10, 0, len(header))
    struct.pack_into("<I", header, 44, len(tables))
    header[48:80] = hashlib.sha256(tables).digest()
    offset = 0
    for index, listing in enumerate(rows):
        struct.pack_into("<III", header, 80 + index * 12, offset, len(listing), len(listing[0]))
        offset += sum(map(len, listing))
    header[12:44] = hashlib.sha256(header).digest()
    return bytes(header) + tables


def make_raw_super(*, alias: bool = False, cow: bool = False, b_moved: bool = False) -> bytearray:
    """Encode a deterministic, tiny raw container for tests, never for deployment."""
    out = bytearray(SIZE)
    geometry = bytearray(struct.pack("<II32sIII", 0x616C4467, 52, bytes(32), COPY, 2, BLOCK))
    geometry[8:40] = hashlib.sha256(geometry).digest()
    for offset in (BLOCK, BLOCK * 2):
        out[offset:offset + len(geometry)] = geometry
    offset_b = DATA_A if alias else DATA_COW if b_moved else DATA_B
    rows = (_make_metadata("system_a", DATA_A, zero=True), _make_metadata("system_b", offset_b, cow=cow))
    for index, row in enumerate(rows):
        for offset in (START + index * COPY, START + (index + 2) * COPY):
            out[offset:offset + len(row)] = row
    out[DATA_A:DATA_A + BLOCK] = TEST_A
    out[offset_b:offset_b + BLOCK] = TEST_B
    if cow:
        out[DATA_COW:DATA_COW + BLOCK] = b"X" * BLOCK
    return out


def _reference(*, alias: bool = False, cow: bool = False, include_a: bool = True) -> dict:
    # A separate in-memory capture. Payload identities are of the source
    # fixture blocks, never inferred from the candidate under verification.
    ref_layout = inspect_stock_metadata(io.BytesIO(make_raw_super(alias=alias, cow=cow)), SIZE)
    a_bytes = (TEST_B if alias else TEST_A) + bytes(BLOCK)
    identities = {"system_b": (_sha(TEST_B), BLOCK)}
    if include_a:
        identities["system_a"] = (_sha(a_bytes), 2 * BLOCK)
    return {
        "geometry": (SIZE, 2, BLOCK, COPY, START + 4 * COPY),
        "tables": _pair_table(ref_layout),
        "logical": identities,
    }


class PayloadGuard(io.BytesIO):
    """Detect forbidden reads, including allocation gaps and COW extents."""

    def __init__(self, data: bytes, allowed: tuple[int, ...]) -> None:
        super().__init__(data)
        self.allowed = allowed

    def read(self, size: int = -1) -> bytes:
        pos = self.tell()
        if size < 0:
            raise AssertionError("unbounded read")
        if pos + size > DATA_A and not any(start <= pos <= pos + size <= start + BLOCK for start in self.allowed):
            raise AssertionError(f"off-scope read {pos}:{pos + size}")
        return super().read(size)


class FullCandidateGateTests(unittest.TestCase):
    def test_independent_slots_and_zero_extent(self) -> None:
        first, second = make_raw_super(), make_raw_super()
        self.assertEqual(first, second)
        result = compare_super(PayloadGuard(second, (DATA_A, DATA_B)), SIZE, _reference(),
                               LOGICAL, a_index=0, b_index=1)
        self.assertIs(result["metadata_pairs_match"], True)
        self.assertIs(result["all_required_regular_logical_match"], True)
        self.assertEqual(result["payload_bytes_read"], 2 * BLOCK)
        self.assertEqual(result["logical"]["system_a"]["logical_bytes"], 2 * BLOCK)
        self.assertIs(result["whole_super_exact"], False)

    def test_b_payload_tamper_detected(self) -> None:
        candidate = make_raw_super()
        candidate[DATA_B + 8] ^= 1
        result = compare_super(PayloadGuard(candidate, (DATA_A, DATA_B)), SIZE, _reference(),
                               LOGICAL, a_index=0, b_index=1)
        self.assertEqual(result["logical"]["system_a"]["status"], "equal_digest_and_length")
        self.assertEqual(result["logical"]["system_b"]["status"], "different_digest_or_length")
        self.assertIs(result["all_required_regular_logical_match"], False)
        self.assertIs(result["reviewed_regular_base_payloads_match"], False)

    def test_layout_change_rejected_before_any_payload_read(self) -> None:
        result = compare_super(PayloadGuard(make_raw_super(b_moved=True), ()), SIZE, _reference(),
                               LOGICAL, a_index=0, b_index=1)
        self.assertEqual(result["status"], "candidate_super_metadata_differs")
        self.assertEqual(result["payload_bytes_read"], 0)

    def test_corrupt_backup_checksum_fails_before_any_payload_read(self) -> None:
        candidate = make_raw_super()
        candidate[START + 3 * COPY + 128] ^= 1
        with self.assertRaisesRegex(ValueError, "tables SHA-256"):
            compare_super(PayloadGuard(candidate, ()), SIZE, _reference(), LOGICAL, a_index=0, b_index=1)

    def test_alias_is_not_independent_a_even_with_matching_reference_digest(self) -> None:
        result = compare_super(PayloadGuard(make_raw_super(alias=True), (DATA_A,)), SIZE,
                               _reference(alias=True), LOGICAL, a_index=0, b_index=1)
        self.assertEqual(result["logical"]["system_a"]["status"], "a_aliases_b_mapping_not_independent")
        self.assertIsNone(result["logical"]["system_a"]["digest"])
        self.assertEqual(result["a_aliased_bytes"], BLOCK)
        self.assertEqual(result["payload_bytes_read"], BLOCK)
        self.assertEqual(result["independent_a_diagnostic"], "physical_alias_in_capture")
        self.assertIs(result["reviewed_regular_base_payloads_match"], True)
        self.assertEqual(result["reviewed_regular_base_payloads_count"], 1)
        self.assertIs(result["whole_super_exact"], False)

    def test_empty_evidence_cannot_count_as_observed_match(self) -> None:
        reference = _reference(include_a=False)
        reference["logical"] = {}
        result = compare_super(PayloadGuard(make_raw_super(), ()), SIZE, reference,
                               LOGICAL, a_index=0, b_index=1)
        self.assertIs(result["reviewed_regular_base_payloads_match"], False)
        self.assertEqual(result["reviewed_regular_base_payloads_count"], 0)
        self.assertEqual(result["independent_a_diagnostic"], "independent_payloads_not_proven")
        self.assertEqual(result["payload_bytes_read"], 0)

    def test_cow_is_never_read_and_does_not_prove_runtime(self) -> None:
        result = compare_super(PayloadGuard(make_raw_super(cow=True), (DATA_A, DATA_B)), SIZE,
                               _reference(cow=True), LOGICAL, a_index=0, b_index=1)
        self.assertEqual(result["allocated_cow_not_read"], ["system_b-cow"])
        self.assertIs(result["whole_super_exact"], False)

    def test_unknown_a_digest_does_not_read_a(self) -> None:
        result = compare_super(PayloadGuard(make_raw_super(), (DATA_B,)), SIZE,
                               _reference(include_a=False), LOGICAL, a_index=0, b_index=1)
        self.assertEqual(result["logical"]["system_a"]["status"], "no_independently_reviewed_payload_digest")
        self.assertEqual(result["payload_bytes_read"], BLOCK)

    def test_readback_receipts_no_independent_a_and_twenty_physical(self) -> None:
        ref = _known_references()
        self.assertEqual(len(ref["physical"]), 20)
        self.assertTrue(all(label.endswith("_b") for label in ref["logical"]))
        self.assertIs(inspect_candidate(None)["reference_proves_independent_a"], False)

    def test_reject_outside_path(self) -> None:
        with self.assertRaisesRegex(ValueError, "below out/"):
            inspect_candidate("../../vrx_device_firmware_backup")

    def test_cli_no_candidate_reports_block_not_success(self) -> None:
        command = [sys.executable, "-B", str(Path(__file__).with_name("verify_full_offline_candidate.py"))]
        output = subprocess.run(command, capture_output=True, timeout=10, check=False)
        self.assertEqual(output.returncode, 1, output.stderr)
        result = json.loads(output.stdout)
        self.assertEqual(result["candidate"], "not_supplied")
        self.assertEqual(result["primary_acceptance"], "captured_physical_backup_equality")
        self.assertIs(result["captured_physical_backup_verified"], False)
        self.assertIs(result["full_scope_match"], False)
        self.assertIs(result["hardware_pass"], False)


if __name__ == "__main__":
    unittest.main()
