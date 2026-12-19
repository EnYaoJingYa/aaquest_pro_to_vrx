"""Independent invariants for the source-only SYSTEM_EXT_B assembly."""

from __future__ import annotations

import io
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_system_ext_b as writer


class LayoutTests(unittest.TestCase):
    def test_complete_tree_delta(self):
        info = writer.plan()
        data = json.loads((writer.ROOT / "tests/package_validation/system_tree_delta.lock.json").read_text("utf-8"))
        ext = data["partitions"]["system_ext_b"]
        delta = ext["diff"]
        names = set(delta["added"]) | set(delta["changed"])
        targets = {name for name in info["members"] if name.startswith("/")} | info["inplace"].keys()
        self.assertEqual(names - targets, {"/", "/app", "/lib64"})
        self.assertFalse(targets - names)
        self.assertEqual(len(targets), 69)
        self.assertEqual(ext["reference"]["sha256"], writer.TARGET)
        self.assertEqual(ext["reference"]["bytes"], writer.SIZE)
        self.assertEqual(len(info["members"]), 77)
        self.assertEqual(len(writer.OLD), 10)

    def test_allocations_do_not_overlap(self):
        info = writer.plan()
        placed = {info["lib64_expand"]} | writer.SHARED
        active = {}
        retired = set()
        for stage in info["history"]:
            for action in stage["operations"]:
                op, name = action.split("/", 1)
                name = "/" + name
                if op in ("r", "-"):
                    if name in active:
                        stage_key, pages = active.pop(name)
                        placed -= pages
                        if stage_key in writer.OLD:
                            retired.add(stage_key)
                    continue
                self.assertNotIn(name, active)
                if op == "~":
                    active[name] = (None, set())
                    continue
                key = op if op in writer.OLD else name
                runs = info["members"][key]["runs"]
                self.assertTrue(all(b > 0 and length > 0 and b + length <= 326237 for b, length in runs))
                pages = writer.points(runs)
                self.assertFalse(placed & pages, (name, stage["step"]))
                self.assertEqual(len(pages), sum(n for _, n in runs))
                active[name] = (key, pages)
                placed.update(pages)
        self.assertEqual(retired, writer.OLD.keys())
        self.assertEqual(set(active), set(info["members"]) - writer.OLD.keys())
        self.assertFalse(any(key != name for name, (key, _) in active.items()))

    def test_allocation_coalescing(self):
        self.assertEqual(list(writer.compact(set())), [])
        runs = list(writer.compact({17, 8, 7, 9, 12, 18}))
        self.assertEqual(runs, [(7, 3), (12, 1), (17, 2)])
        self.assertEqual(writer.points(runs), {7, 8, 9, 12, 17, 18})

    def test_no_shared_removal_on_wrong_source(self):
        volume = SimpleNamespace(block_size=4096, superblock=SimpleNamespace(
            s_feature_ro_compat=SimpleNamespace(value=0x4000)), inode_at=lambda path: SimpleNamespace(offset=0))
        with self.assertRaisesRegex(RuntimeError, "Updater extent"):
            writer.detach(io.BytesIO(bytes(256)), volume)

    def test_no_writes_on_length_mismatch(self):
        volume = SimpleNamespace(inode_at=lambda path: SimpleNamespace(i_size=10))
        with self.assertRaisesRegex(RuntimeError, "length differs"):
            writer.write_inplace(io.BytesIO(), volume, "/bin/mrsystemservice", b"short")

    def test_shared_block_guard(self):
        extent = SimpleNamespace(ee_block=0, ee_start=5497, len=1, is_initialized=True)
        inode = SimpleNamespace(i_size=3, open=lambda: io.BytesIO(b"old"), extents=[extent])
        volume = SimpleNamespace(inode_at=lambda path: inode)
        with self.assertRaisesRegex(RuntimeError, "Invalid in-place"):
            writer.write_inplace(io.BytesIO(), volume, "/bad", b"new")

    def test_reject_changed_plan(self):
        with patch.object(writer, "LAYOUT", "0" * 64):
            with self.assertRaisesRegex(RuntimeError, "Layout recipe changed"):
                writer.plan()

    def test_closed_retired_set(self):
        with patch.object(writer, "OLD", {}):
            with self.assertRaisesRegex(RuntimeError, "superseded"):
                writer.plan()


if __name__ == "__main__":
    unittest.main()
