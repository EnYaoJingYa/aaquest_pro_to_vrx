"""Synthetic safety and DEX-rule tests for the V152 services.jar recipe."""
from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path
import unittest
import zlib
from struct import unpack_from

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("services_jar_recipe", HERE / "build_services_jar.py")
assert SPEC and SPEC.loader
recipe = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(recipe)
PROJECT = HERE.parents[2]


class ServicesJarRecipeTests(unittest.TestCase):
    def test_reject_project_as_output(self):
        with self.assertRaisesRegex(RuntimeError, "fresh child"):
            recipe.verified_output(PROJECT)

    def test_reject_root_as_output(self):
        with self.assertRaisesRegex(RuntimeError, "fresh child"):
            recipe.verified_output(PROJECT / "out/system_services_jar")

    def test_reject_traversal(self):
        with self.assertRaisesRegex(RuntimeError, "escaped"):
            recipe.verified_output(PROJECT / "out/system_services_jar/../../../unsafe")

    def test_accept_fresh_output(self):
        path = PROJECT / "out/system_services_jar/unit_test_never_created"
        self.assertEqual(recipe.verified_output(path), path)

    def test_dex_rule_replaces_only_two_same_length_sites(self):
        data = bytearray(b"dex\n039\0" + bytes(0x3BD786 + len(recipe.WRITE_DISPATCH) - 8))
        data[recipe.QUERY_DISPATCH:recipe.QUERY_DISPATCH + len(recipe.UNSUPPORTED_DISPATCH)] = recipe.UNSUPPORTED_DISPATCH
        data[recipe.SIZE_WRITE_PATH:recipe.SIZE_WRITE_PATH + len(recipe.WRITE_DISPATCH)] = recipe.WRITE_DISPATCH
        updated = recipe.adapt_dex(bytes(data))
        self.assertEqual(
            updated[recipe.QUERY_DISPATCH:recipe.QUERY_DISPATCH + len(recipe.READ_DISPATCH)],
            recipe.READ_DISPATCH,
        )
        self.assertEqual(
            updated[recipe.SIZE_WRITE_PATH:recipe.SIZE_WRITE_PATH + len(recipe.REJECT_WRITE)],
            recipe.REJECT_WRITE,
        )
        self.assertEqual(unpack_from("<I", updated, 8)[0], zlib.adler32(updated[12:]))
        self.assertEqual(updated[12:32], hashlib.sha1(updated[32:]).digest())

    def test_dex_rule_rejects_wrong_magic(self):
        with self.assertRaisesRegex(RuntimeError, "DEX 039"):
            recipe.adapt_dex(b"not-a-dex")

    def test_replacement_lengths_are_exact(self):
        self.assertEqual(len(recipe.UNSUPPORTED_DISPATCH), len(recipe.READ_DISPATCH))
        self.assertEqual(len(recipe.WRITE_DISPATCH), len(recipe.REJECT_WRITE))

    def test_pin_missing_source_fails(self):
        with self.assertRaisesRegex(RuntimeError, "Missing input"):
            recipe.verify_pins(HERE / "missing.img", HERE, HERE)

    def test_require_fails_closed(self):
        with self.assertRaisesRegex(RuntimeError, "test failure"):
            recipe.require(False, "test failure")


if __name__ == "__main__":
    unittest.main(verbosity=2)
