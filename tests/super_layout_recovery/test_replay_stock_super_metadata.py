"""Test the bounded liblp replay without any firmware binaries or device."""

from copy import deepcopy
import hashlib
import struct
import sys
import unittest

sys.dont_write_bytecode = True
from replay_stock_super_metadata import COW, encode_record, replay_layout
from verify_stock_super_metadata import payload_hashes, reviewed_index_hashes, verify

B = 4096
OPS = (("system_b", B), ("system_ext_b", 2 * B), ("product_b", 3 * B), ("odm_b", 2 * B))


def stock_layout() -> dict:
    placements = [
        ("odm_b", 4, 1), ("product_b", 5, 1), ("system_b", 6, 3), ("system_ext_b", 9, 3),
        ("vendor_b", 12, 1), ("odm_b-cow", 13, 1), ("product_b-cow", 14, 1), ("system_b-cow", 15, 2),
    ]
    parts = [
        {"name": name, "bytes": size * B, "attributes_raw": 0 if name in COW else 5,
         "group": "cow" if name in COW else "regular", "extents": [
             {"logical_offset_bytes": 0, "bytes": size * B, "type": "linear", "backing_device": "super",
              "physical_offset_bytes": offset * B}]}
        for name, offset, size in placements
    ]
    return {
        "logical_partitions": parts,
        "groups": [
            {"name": "regular", "maximum_bytes": 13 * B, "used_bytes": 9 * B, "flags_raw": 0},
            {"name": "cow", "maximum_bytes": 0, "used_bytes": 4 * B, "flags_raw": 0}],
        "backing_devices": [{"name": "super", "bytes": 17 * B, "first_logical_sector": 32,
                             "alignment_bytes": B, "alignment_offset_bytes": 0, "flags_raw": 0}],
    }


def header_template() -> bytes:
    template = bytearray(256)
    struct.pack_into("<IHHI", template, 0, 0x414C5030, 10, 2, 256)
    return bytes(template)


def fixture_receipt(record: bytes) -> dict:
    h, t = (hashlib.sha256(record[:256]).hexdigest(), hashlib.sha256(record[256:]).hexdigest())
    return {
        "schema": 1, "kind": "stock_only_liblp_metadata_record_not_a_flash_image",
        "partition_payload_read": False, "reference_input_read": False,
        "whole_super_image_generated": False, "release_ready": False,
        "metadata": {
            "active_record_indices": [0, 1], "record_hex": record.hex(), "record_bytes": len(record),
            "header_sha256": h, "tables_sha256": t,
            "index2_retained_stock": {"header_sha256": "c" * 64, "tables_sha256": "d" * 64}},
    }


class ReplayTests(unittest.TestCase):
    def test_exact_first_fit_and_original_protection(self):
        before = stock_layout()
        working = replay_layout(before, B, OPS)
        self.assertEqual(before, stock_layout())
        by_name = {p["name"]: p for p in working["logical_partitions"]}
        self.assertEqual(by_name["product_b"]["extents"][1]["physical_offset_bytes"], 7 * B)
        self.assertEqual(by_name["product_b"]["extents"][1]["bytes"], 2 * B)
        self.assertEqual(by_name["odm_b"]["extents"][1]["physical_offset_bytes"], 11 * B)
        self.assertEqual(by_name["system_ext_b"]["bytes"], 2 * B)
        for row in before["logical_partitions"]:
            name = row["name"]
            if name in COW:
                self.assertEqual(by_name[name], row)
            else:
                self.assertEqual(by_name[name]["attributes_raw"], 1)

    def test_grow_first_rejected(self):
        with self.assertRaisesRegex(ValueError, "insufficient physical capacity"):
            replay_layout(stock_layout(), B, (OPS[2], *OPS[:2], OPS[3]))

    def test_growth_cannot_claim_cow(self):
        with self.assertRaisesRegex(ValueError, "insufficient physical capacity"):
            replay_layout(stock_layout(), B, OPS + (("odm_b", 3 * B),))

    def test_alignment_unknown_partition_and_missing_original_flags_rejected(self):
        for bad in [("odm_b-cow", B), ("product_b", 100)]:
            with self.assertRaisesRegex(ValueError, "Unexpected resize record"):
                replay_layout(stock_layout(), B, (bad,))
        baseline = stock_layout()
        baseline["logical_partitions"][0]["attributes_raw"] = 7
        with self.assertRaisesRegex(ValueError, "unexpected original partition flags"):
            replay_layout(baseline, B, OPS)

    def test_record_determinism_and_internal_checks(self):
        x = encode_record(replay_layout(stock_layout(), B, OPS), header_template(), 4096)
        y = encode_record(replay_layout(stock_layout(), B, OPS), header_template(), 4096)
        self.assertEqual(x, y)
        self.assertEqual(payload_hashes(x), {
            "header_sha256": hashlib.sha256(x[:256]).hexdigest(),
            "tables_sha256": hashlib.sha256(x[256:]).hexdigest()})
        with self.assertRaisesRegex(ValueError, "reservation"):
            encode_record(replay_layout(stock_layout(), B, OPS), header_template(), 256)
        tampered = bytearray(x)
        tampered[-1] ^= 1
        with self.assertRaisesRegex(ValueError, "checksum"):
            payload_hashes(bytes(tampered))

    def test_metadata_verification_is_not_full_pass(self):
        record = encode_record(replay_layout(stock_layout(), B, OPS), header_template(), 4096)
        candidate, active = fixture_receipt(record), payload_hashes(record)
        ref = {0: active, 1: active, 2: candidate["metadata"]["index2_retained_stock"]}
        result = verify(candidate, ref)
        self.assertTrue(result["index0_1_active_record_matches"])
        self.assertTrue(result["index2_original_stock_hash_matches"])
        for field in ("whole_super_exact", "full_scope_match", "hardware_pass", "release_ready"):
            self.assertFalse(result[field])
        wrong = deepcopy(ref)
        wrong[0]["tables_sha256"] = "0" * 64
        self.assertFalse(verify(candidate, wrong)["index0_1_active_record_matches"])
        wrong = deepcopy(ref)
        wrong[2]["tables_sha256"] = "0" * 64
        self.assertFalse(verify(candidate, wrong)["index2_original_stock_hash_matches"])
        bad_candidate = deepcopy(candidate)
        bad_candidate["metadata"]["tables_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "does not match the byte content"):
            verify(bad_candidate, ref)

    def test_reference_pin_shape(self):
        ref = reviewed_index_hashes()
        self.assertEqual(set(ref), {0, 1, 2})
        self.assertEqual(ref[0], ref[1])
        self.assertNotEqual(ref[0], ref[2])


if __name__ == "__main__":
    unittest.main()
