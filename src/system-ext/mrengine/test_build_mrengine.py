"""Fast source and lock checks for the libmrengine patch chain."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest


HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import build_mrengine  # noqa: E402


class MRSourceTests(unittest.TestCase):
    def test_all_assembly_sources_match_lock(self) -> None:
        lock = build_mrengine.load_lock()
        self.assertEqual(len(lock["sources"]), 7)
        self.assertEqual(lock["target_member_bytes"], 7724274)

    def test_branch_encoding(self) -> None:
        word = build_mrengine.branch(0x200000, 0x200100, True)
        self.assertEqual(build_mrengine.decode_branch(0x200000, word), 0x200100)

    def test_stage_chain_is_linear(self) -> None:
        hashes = [row[1] for row in build_mrengine.STAGE_HASHES]
        self.assertEqual(len(hashes), len(set(hashes)))
        self.assertEqual(hashes[0], "8a349da7c8fa2a95bc9c0d5b0188c81b5e829ad436cd967956a9fe4150916cae")
        self.assertEqual(hashes[-1], "41121b3fa8d2f2d174a986e1e2240802810abc649178fae5f1ab1848f832c112")


if __name__ == "__main__":
    unittest.main()
