"""Synthetic only: the stock image and the readback are never opened here."""

import contextlib
import hashlib
import io
import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_ordinary_framework_vintf as recipe


class OrdinaryFrameworkVintfTests(unittest.TestCase):
    """Exercise the explicit source gates without fetching any real file."""

    def make_seed(self) -> bytes:
        return b'<manifest version="1.0" type="framework"><xmlfile name="example" /></manifest>\n'

    def make_base(self) -> bytes:
        root = recipe._parse(self.make_seed())
        recipe._add_hidl(root, recipe.SENSORS, recipe.BASE_NAMES)
        return recipe._encode(root)

    def run_synthetic(self, stock: bytes, base: bytes) -> bytes:
        with (
            patch.object(recipe, "STOCK_XML_BYTES", len(stock)),
            patch.object(recipe, "STOCK_XML_SHA", hashlib.sha256(stock).hexdigest()),
            patch.object(recipe, "BASE_XML_BYTES", len(base)),
            patch.object(recipe, "BASE_XML_SHA", hashlib.sha256(base).hexdigest()),
        ):
            return recipe.generate(stock)

    def test_real_stock_pin_rejects_other_input(self) -> None:
        with self.assertRaisesRegex(ValueError, "stock XML identity mismatch"):
            recipe.generate(self.make_seed())
        with self.assertRaisesRegex(ValueError, "stock XML identity mismatch"):
            recipe.generate(b"x" * recipe.STOCK_XML_BYTES)

    def test_synthetic_two_ordinary_additions_and_preserved_base(self) -> None:
        stock, base = self.make_seed(), self.make_base()
        result = recipe._parse(self.run_synthetic(stock, base))
        self.assertEqual(len(result.findall("hal")), 2)
        self.assertEqual(result.find("xmlfile").get("name"), "example")
        found = {h.findtext("name"): tuple(x.text for x in h.findall("fqname")) for h in result.findall("hal")}
        self.assertEqual(found[recipe.SENSORS], recipe.BASE_NAMES + (recipe.IAD_NAME,))
        self.assertEqual(found[recipe.POWERSTATE], (recipe.POWERSTATE_NAME,))

    def test_same_synthetic_inputs_are_deterministic(self) -> None:
        stock, base = self.make_seed(), self.make_base()
        self.assertEqual(self.run_synthetic(stock, base), self.run_synthetic(stock, base))

    def test_composition_is_not_reentrant_on_extended_manifest(self) -> None:
        result = recipe._add_two_ordinary_declarations(self.make_base())
        with self.assertRaisesRegex(ValueError, "single existing sensors HAL"):
            recipe._add_two_ordinary_declarations(result)

    def test_reject_duplicate_instance(self) -> None:
        root = recipe._parse(self.make_base())
        hal = root.find("hal")
        ET.SubElement(hal, "fqname").text = recipe.BASE_NAMES[0]
        with self.assertRaisesRegex(ValueError, "duplicates"):
            recipe._add_two_ordinary_declarations(recipe._encode(root))

    def test_reject_unknown_hal(self) -> None:
        root = recipe._parse(self.make_base())
        recipe._add_hidl(root, "example.synthetic.unreviewed", ("@1.0::IExample/default",))
        with self.assertRaisesRegex(ValueError, "single existing sensors HAL"):
            recipe._add_two_ordinary_declarations(recipe._encode(root))

    def test_reject_changed_transport(self) -> None:
        root = recipe._parse(self.make_base())
        root.find("hal/transport").text = "passthrough"
        with self.assertRaisesRegex(ValueError, "contract differs"):
            recipe._add_two_ordinary_declarations(recipe._encode(root))

    def test_reject_external_declaration_or_entities(self) -> None:
        for payload in (
            b'<!DOCTYPE manifest [<!ENTITY example "x">]><manifest type="framework"/>',
            b'<manifest type="framework"><xmlfile name="&example;" /></manifest>',
        ):
            with self.subTest(payload=payload), self.assertRaisesRegex(ValueError, "unsafe XML markup"):
                recipe._parse(payload)

    def test_existing_unknown_hal_is_rejected_even_under_synthetic_pin(self) -> None:
        root = recipe._parse(self.make_seed())
        recipe._add_hidl(root, "example.synthetic.unreviewed", ("@1.0::IExample/default",))
        other = recipe._encode(root)
        with self.assertRaisesRegex(ValueError, "unexpected HAL"):
            self.run_synthetic(other, self.make_base())

    def test_invalid_cli_never_enters_image_reader(self) -> None:
        with (
            patch.object(recipe, "_stock_member", side_effect=AssertionError("must not read anything")),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            with self.assertRaises(SystemExit):
                recipe.main(["--run-name", "demo"])
            with self.assertRaises(SystemExit):
                recipe.main(["--ordinary-only", "--run-name", "../production"])


if __name__ == "__main__":
    unittest.main()
