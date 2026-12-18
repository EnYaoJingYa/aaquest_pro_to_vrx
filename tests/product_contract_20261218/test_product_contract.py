"""In-memory positive and adversarial tests for the selected PRODUCT contract."""
from __future__ import annotations

import io
from pathlib import Path
import stat
import struct
import sys
import unittest
import warnings
import zipfile

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_product_contract import (ASSETS, CAP_XML_DIR, EYES, FACE, MAX_XML, RETAINED, ContractError,
                                    capability, check_assets, check_capabilities, inspect_apk)


def xml(name: str, version: str | None = None) -> bytes:
    details = f' version="{version}"' if version else ""
    return f'<permissions><feature name="{name}"{details}/></permissions>'.encode()


def asset(manifest: bytes | None = None, *, duplicate: bool = False, omit: bool = False) -> bytes:
    body = manifest if manifest is not None else struct.pack("<HHI", 3, 8, 12) + b"root"
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_STORED) as archive:
        if not omit:
            archive.writestr("AndroidManifest.xml", body)
        archive.writestr("resources.arsc", b"res")
        if duplicate:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                archive.writestr("resources.arsc", b"dup")
    return stream.getvalue()


class FakeInode:
    def __init__(self, data: bytes, mode: int = stat.S_IFREG | 0o644) -> None:
        self.data = data
        self.i_size = len(data)
        self.i_mode = mode

    def open(self) -> io.BytesIO:
        return io.BytesIO(self.data)


class FakeVolume:
    def __init__(self, rows: dict[str, FakeInode]) -> None:
        self.rows = rows
        self.reads: list[str] = []

    def inode_at(self, path: str) -> FakeInode:
        self.reads.append(path)
        if path not in self.rows:
            raise FileNotFoundError(path)
        return self.rows[path]


def volumes() -> tuple[FakeVolume, FakeVolume]:
    kept = {CAP_XML_DIR + path + ".xml": FakeInode(xml(*name)) for path, name in RETAINED.items()}
    kept.update({path: FakeInode(asset()) for path in ASSETS})
    source = dict(kept)
    source.update({CAP_XML_DIR + name + ".xml": FakeInode(xml(name)) for name in (EYES, FACE)})
    return FakeVolume(source), FakeVolume(kept)


class FeatureTests(unittest.TestCase):
    def test_selected_declarations_match_and_scoped_reads(self) -> None:
        stock, candidate = volumes()
        contract = check_capabilities(stock, candidate)
        self.assertEqual(contract["preserved_selected_declarations"], 8)
        self.assertEqual(contract["withdrawn_paths_absent"], [EYES, FACE])
        self.assertTrue(all(p.startswith(CAP_XML_DIR) and p.endswith(".xml") for p in stock.reads + candidate.reads))

    def test_removed_declaration_reintroduced(self) -> None:
        stock, candidate = volumes()
        candidate.rows[CAP_XML_DIR + EYES + ".xml"] = FakeInode(xml(EYES))
        with self.assertRaisesRegex(ContractError, "Withdrawn feature"):
            check_capabilities(stock, candidate)

    def test_removed_symlink_reintroduced(self) -> None:
        stock, candidate = volumes()
        candidate.rows[CAP_XML_DIR + FACE + ".xml"] = FakeInode(b"elsewhere", stat.S_IFLNK)
        with self.assertRaisesRegex(ContractError, "Withdrawn feature"):
            check_capabilities(stock, candidate)

    def test_features_named_in_wrong_declaration(self) -> None:
        stock, candidate = volumes()
        candidate.rows[CAP_XML_DIR + "android.hardware.wifi.xml"] = FakeInode(xml(EYES))
        with self.assertRaisesRegex(ContractError, "Unexpected candidate feature"):
            check_capabilities(stock, candidate)

    def test_removed_vulkan_version_is_rejected(self) -> None:
        stock, candidate = volumes()
        candidate.rows[CAP_XML_DIR + "android.hardware.vulkan.version-1_1.xml"] = FakeInode(xml("android.hardware.vulkan.version"))
        with self.assertRaisesRegex(ContractError, "Unexpected candidate feature"):
            check_capabilities(stock, candidate)

    def test_required_feature_symlink(self) -> None:
        stock, candidate = volumes()
        candidate.rows[CAP_XML_DIR + "android.hardware.wifi.xml"] = FakeInode(b"elsewhere", stat.S_IFLNK)
        with self.assertRaisesRegex(ContractError, "Not a regular asset"):
            check_capabilities(stock, candidate)

    def test_untrusted_donor_missing_feature(self) -> None:
        stock, candidate = volumes()
        del stock.rows[CAP_XML_DIR + EYES + ".xml"]
        with self.assertRaisesRegex(ContractError, "Required asset missing"):
            check_capabilities(stock, candidate)

    def test_dtd_is_rejected(self) -> None:
        with self.assertRaisesRegex(ContractError, "Forbidden XML"):
            capability(b'<!DOCTYPE permissions [<!ENTITY f "x">]><permissions><feature name="&f;"/></permissions>')

    def test_nested_multiple_and_wrong_tag(self) -> None:
        for contents in (b'<permissions><group><feature name="x"/></group></permissions>',
                         b'<permissions><feature name="x"/><feature name="y"/></permissions>',
                         b'<permissions><unavailable-feature name="x"/></permissions>'):
            with self.subTest(contents=contents), self.assertRaises(ContractError):
                capability(contents)

    def test_xml_bound_and_bad_encoding(self) -> None:
        for contents in (b"x" * (MAX_XML + 1), b"\xff\xff", b"<not-closed"):
            with self.subTest(length=len(contents)), self.assertRaises(ContractError):
                capability(contents)


class AssetTests(unittest.TestCase):
    def test_stock_container_metadata(self) -> None:
        stock, candidate = volumes()
        receipt = check_assets(stock, candidate)
        self.assertEqual(set(receipt), set(ASSETS))
        self.assertTrue(all(row["entries"] == 2 and row["manifest_bytes"] == 12 for row in receipt.values()))

    def test_manifest_absent(self) -> None:
        data = asset(omit=True)
        with self.assertRaisesRegex(ContractError, "manifest.xml missing|AndroidManifest.xml missing"):
            inspect_apk(io.BytesIO(data), len(data))

    def test_plaintext_manifest(self) -> None:
        data = asset(b"<manifest/>")
        with self.assertRaisesRegex(ContractError, "binary XML framing invalid"):
            inspect_apk(io.BytesIO(data), len(data))

    def test_bad_binary_manifest_size(self) -> None:
        data = asset(struct.pack("<HHI", 3, 8, 13) + b"root")
        with self.assertRaisesRegex(ContractError, "binary XML framing invalid"):
            inspect_apk(io.BytesIO(data), len(data))

    def test_duplicate_zip_member(self) -> None:
        data = asset(duplicate=True)
        with self.assertRaisesRegex(ContractError, "duplicate names"):
            inspect_apk(io.BytesIO(data), len(data))

    def test_same_size_different_manifest_checksum(self) -> None:
        stock, candidate = volumes()
        candidate.rows[ASSETS[0]] = FakeInode(asset(struct.pack("<HHI", 3, 8, 12) + b"root"[::-1]))
        with self.assertRaisesRegex(ContractError, "ZIP metadata changed"):
            check_assets(stock, candidate)

    def test_truncated_archive(self) -> None:
        data = asset()[:-10]
        with self.assertRaisesRegex(ContractError, "EOCD absent"):
            inspect_apk(io.BytesIO(data), len(data))

    def test_incorrect_central_size(self) -> None:
        data = bytearray(asset())
        struct.pack_into("<I", data, data.rfind(b"PK\x05\x06") + 12, 0x00FFFFFF)
        with self.assertRaisesRegex(ContractError, "ZIP bounds invalid"):
            inspect_apk(io.BytesIO(data), len(data))


if __name__ == "__main__":
    unittest.main()
