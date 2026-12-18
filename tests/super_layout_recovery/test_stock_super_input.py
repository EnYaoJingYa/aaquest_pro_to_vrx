"""Test project-local metadata input without firmware, devices or historical payloads."""

from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import hashlib
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

import stock_super_input as inputs
import replay_stock_super_metadata as replay


def synthetic_stock():
    geometry = {"copy_bytes": 4096, "slots": 3, "block_bytes": 4096}
    virtual_bytes = 16 * 1024 * 1024
    start = 65536
    data = {"schema": 1, "ordinary_liblp_geometry": geometry, "virtual_super_bytes": virtual_bytes,
            "independent_records": []}
    stock_geom = inputs.make_geometry(geometry)
    ordinary = {offset: stock_geom for offset in inputs.GEOMETRY_WINDOWS}
    for index in range(6):
        slot = "b" if index % 3 == 1 else "a"
        logical_first = start + (4096 if slot == "b" else 0)
        row = {"flags": 1, "partitions": [["system_"+slot, 1, 0, 1, 0]],
               "extents": [[8, 0, logical_first//512, 0]], "groups": [["default", 0, 16384]],
               "devices": [[start//512, 4096, 0, virtual_bytes, "super", 0]]}
        data["independent_records"].append(row)
        header, table = inputs.make_record(row)
        offset = inputs.METADATA_START + index*4096
        ordinary[offset] = header[:inputs.HEADER_MEANINGFUL]
        ordinary[offset+inputs.HEADER_TOTAL] = table
    pins = {offset: (len(value), hashlib.sha256(value).hexdigest()) for offset, value in ordinary.items()}
    return data, pins


class StructuredStockTests(unittest.TestCase):
    def test_separate_a_b_a_are_loaded_from_only_structured_records(self):
        doc, pins = synthetic_stock()
        parsed, b = inputs.decode_structured(doc, pins)
        labels = [x["logical_partitions"][0]["name"] for x in parsed["layouts_by_metadata_index"]]
        self.assertEqual(labels, ["system_a", "system_b", "system_a"])
        self.assertEqual(b[:12], struct.pack("<IHHI", 0x414c5030, 10, 2, 256))
        self.assertEqual(len(pins), 14)
        self.assertLess(sum(length for length, _ in pins.values()), 7208)

    def test_missing_a_backup_fails(self):
        doc, pins = synthetic_stock()
        doc["independent_records"].pop(5)
        with self.assertRaisesRegex(ValueError, "separate primary/backup records"):
            inputs.decode_structured(doc, pins)

    def test_valid_matching_b_primary_and_backup_cannot_replace_a(self):
        doc, pins = synthetic_stock()
        bad = deepcopy(doc)
        for i in (0, 2, 3, 5):
            bad["independent_records"][i] = deepcopy(doc["independent_records"][1])
        with self.assertRaisesRegex(ValueError, "layout-window SHA-256 mismatch"):
            inputs.decode_structured(bad, pins)

    def test_valid_document_with_tampered_window_pin_fails(self):
        doc, pins = synthetic_stock()
        first_offset = min(pins)
        pins[first_offset] = (pins[first_offset][0], "0" * 64)
        with self.assertRaisesRegex(ValueError, "layout-window SHA-256 mismatch"):
            inputs.decode_structured(doc, pins)

    def test_missing_and_corrupt_project_inputs_fail_without_whole_image_fallback(self):
        with tempfile.TemporaryDirectory(prefix="synthetic_stock_inputs_", dir=Path(__file__).parent) as temp:
            path = Path(temp)
            with patch.object(inputs, "INPUTS", path), patch.object(replay, "build") as external:
                for bad_fixture in (None, b'{"claims":"valid-stub"}'):
                    if bad_fixture is not None:
                        (path / inputs.BASELINE_NAME).write_bytes(bad_fixture)
                    raw = StringIO()
                    with redirect_stdout(raw), patch("sys.argv", ["stock-layout"]):
                        status = replay.main()
                    report = json.loads(raw.getvalue())
                    self.assertEqual(status, 2)
                    self.assertEqual(report["status"], "stock_metadata_build_failed")
                    self.assertFalse(report["release_ready"])
                external.assert_not_called()

    def test_existing_project_source_reproduces_metadata_not_a_release(self):
        with patch.object(replay, "build", side_effect=AssertionError("whole original super must not be opened")):
            got = replay.build_project_layout()
        self.assertEqual(got["stock_input"], inputs.FORMAT)
        self.assertEqual(got["stock_metadata_bytes_read"], 0)
        self.assertEqual(got["stock_source_ordinary_bytes_verified"], 6208)
        self.assertEqual(got["stock_source_windows_verified"], 14)
        self.assertEqual(got["metadata"]["record_bytes"], 1168)
        self.assertEqual(got["metadata"]["header_sha256"], "9e82351bf07f720b687bad5bfce2ff2b615df46c6aacd1904984c8d9d7b480a9")
        self.assertEqual(got["metadata"]["tables_sha256"], "b2f19c047c4154dcd116553a39cb38d5650361fddaa9ec68049785620883fbbb")
        self.assertTrue(got["metadata_only_provenance"])
        for key in ("reference_input_read", "partition_payload_read", "whole_stock_image_opened",
                    "independent_device_a_payload_proven", "whole_super_image_generated", "release_ready"):
            self.assertIs(got[key], False)


if __name__ == "__main__":
    unittest.main()
