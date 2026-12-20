"""Check selected non-security PRODUCT capability and stock-asset contracts offline."""
from __future__ import annotations

import argparse
import io
import json
import os
from pathlib import Path
import stat
import struct
import sys
from typing import Protocol, Any
from xml.etree import ElementTree as ET
import zipfile

sys.dont_write_bytecode = True
PROJECT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT / "tests" / "package_validation"))
sys.path.insert(0, str(PROJECT / "recipes" / "images" / "product_b"))
from build_product_b import CRC_EXTENSION_SHA, EXT4_PY_SHA, ext4_fingerprint, sha256
from verify_build_metadata import _regular_path

DEFAULT_CANDIDATE = (
    "out/independent_build/run-product-reset/product/project/"
    "out/product/driver/product.candidate.img"
)
STOCK = "inputs/quest_pro_v74/partitions/quest_product.img"
PRODUCT_IMAGE_BYTES = 339931136
CAP_XML_DIR = "/etc/permissions/"
MAX_XML = 8192
MAX_ARCHIVE_CENTRAL = 4 * 1024 * 1024
MAX_ARCHIVE_ENTRIES = 4096
MAX_MANIFEST = 128 * 1024
EYES = "oculus.hardware.vr.eyetracking"
FACE = "oculus.hardware.vr.facetracking"
WITHDRAWN = (EYES, FACE)
RETAINED = {
    "android.hardware.bluetooth_le": ("android.hardware.bluetooth_le", None),
    "android.hardware.wifi": ("android.hardware.wifi", None),
    "android.hardware.vulkan.version-1_1": ("android.hardware.vulkan.version", "4198400"),
    "oculus.hardware.graphics.gralloc_mipmap_support": ("oculus.hardware.graphics.gralloc_mipmap_support", None),
    "oculus.hardware.user_detection": ("oculus.hardware.user_detection", None),
    "oculus.software.handtracking": ("oculus.software.handtracking", None),
    "oculus.software.passthrough_capture": ("oculus.software.passthrough_capture", None),
    "oculus_line_frequency_detection": ("oculus.software.camera.line_frequency_detection", None),
}
ASSETS = (
    "/app/SystemWebView/SystemWebView.apk",
    "/overlay/PlatformRRO.apk",
    "/overlay/SettingsRRO.apk",
)
EOCD = struct.Struct("<4s4H2IH")


class ContractError(ValueError):
    """An offline candidate does not meet the expected contract."""


class VolumeLike(Protocol):
    """Subset of ext4.Volume used by the contract."""

    def inode_at(self, path: str) -> Any: ...


def check(condition: bool, message: str) -> None:
    if not condition:
        raise ContractError(message)


def capability(data: bytes) -> tuple[str, str | None]:
    """Parse a single expected capability declaration, not arbitrary config."""
    check(0 < len(data) <= MAX_XML, "Capability XML outside size bounds")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeError as exc:
        raise ContractError("Capability XML must be UTF-8") from exc
    upper = text.upper()
    check("<!DOCTYPE" not in upper and "<!ENTITY" not in upper, "Forbidden XML declaration")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise ContractError("Capability XML malformed") from exc
    check(root.tag == "permissions" and not root.attrib and len(root) == 1,
          "Capability XML must have exactly one permissions declaration")
    node = root[0]
    check(node.tag == "feature" and "name" in node.attrib and set(node.attrib) <= {"name", "version"}
          and not len(node) and not (node.text or "").strip() and not (node.tail or "").strip()
          and not (root.text or "").strip(), "Capability XML has unexpected feature structure")
    return node.attrib["name"], node.get("version")


def _mode(inode: Any) -> int:
    return int(getattr(inode.i_mode, "value", inode.i_mode))


def _regular(volume: VolumeLike, path: str) -> Any:
    try:
        inode = volume.inode_at(path)
    except FileNotFoundError as exc:
        raise ContractError(f"Required asset missing: {path}") from exc
    check(stat.S_ISREG(_mode(inode)), f"Not a regular asset: {path}")
    return inode


def _capability_at(volume: VolumeLike, path: str) -> tuple[str, str | None]:
    inode = _regular(volume, path)
    length = int(inode.i_size)
    check(0 < length <= MAX_XML, f"Capability XML outside size bounds: {path}")
    with inode.open() as stream:
        data = stream.read(length + 1)
    check(len(data) == length, f"Capability XML incomplete: {path}")
    return capability(data)


def check_capabilities(stock: VolumeLike, candidate: VolumeLike) -> dict[str, Any]:
    """Confirm withdrawn paths are removed and selected feature semantics remain."""
    for name in WITHDRAWN:
        path = CAP_XML_DIR + name + ".xml"
        check(_capability_at(stock, path) == (name, None), f"Unexpected donor feature: {path}")
        try:
            candidate.inode_at(path)
        except FileNotFoundError:
            continue
        raise ContractError(f"Withdrawn feature path still present (any inode type): {path}")
    for basename, expected in RETAINED.items():
        path = CAP_XML_DIR + basename + ".xml"
        check(_capability_at(stock, path) == expected, f"Unexpected donor feature: {path}")
        check(_capability_at(candidate, path) == expected, f"Unexpected candidate feature: {path}")
    return {"withdrawn_paths_absent": list(WITHDRAWN), "preserved_selected_declarations": len(RETAINED)}


def inspect_apk(stream: io.BufferedIOBase, length: int) -> tuple[tuple[Any, ...], int]:
    """Validate bounded ZIP metadata and Android binary XML manifest framing."""
    check(length > EOCD.size, "APK is too small")
    stream.seek(0)
    check(stream.read(4) == b"PK\x03\x04", "APK ZIP signature missing")
    end_size = min(length, EOCD.size + 65535)
    stream.seek(length - end_size)
    tail = stream.read(end_size)
    end = tail.rfind(b"PK\x05\x06")
    check(0 <= end <= len(tail) - EOCD.size, "APK EOCD absent")
    _, disk, central_disk, disk_count, count, central_size, central_offset, comment = EOCD.unpack_from(tail, end)
    check(disk == central_disk == 0 and disk_count == count and 0 < count <= MAX_ARCHIVE_ENTRIES,
          "APK ZIP record count unsupported")
    check(end + EOCD.size + comment == len(tail) and 0 < central_size <= MAX_ARCHIVE_CENTRAL
          and central_offset + central_size == length - end_size + end, "APK ZIP bounds invalid")
    try:
        with zipfile.ZipFile(stream) as archive:
            files = archive.infolist()
            check(len(files) == count, "APK ZIP entry count disagrees with EOCD")
            names = {item.filename for item in files}
            check(len(names) == count, "APK ZIP contains duplicate names")
            check("AndroidManifest.xml" in names, "APK AndroidManifest.xml missing")
            manifest = archive.getinfo("AndroidManifest.xml")
            check(not manifest.flag_bits & 1 and 8 <= manifest.file_size <= MAX_MANIFEST
                  and 0 < manifest.compress_size <= MAX_MANIFEST, "APK manifest encoding or size unsupported")
            with archive.open(manifest) as f:
                body = f.read(MAX_MANIFEST + 1)
            check(len(body) == manifest.file_size, "APK manifest length mismatch")
            kind, header, xml_size = struct.unpack_from("<HHI", body)
            check(kind == 3 and header == 8 and len(body) == xml_size and len(body) > header,
                  "APK manifest Android binary XML framing invalid")
            records = tuple(sorted((f.filename, f.file_size, f.CRC, f.compress_type) for f in files))
            return records, len(body)
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError, OSError, EOFError, struct.error) as exc:
        raise ContractError("APK container or manifest unreadable") from exc


def check_assets(stock: VolumeLike, candidate: VolumeLike) -> dict[str, Any]:
    """Check selected stock APKs as containers, without executing any payload."""
    receipts = {}
    for path in ASSETS:
        left, right = _regular(stock, path), _regular(candidate, path)
        length = int(left.i_size)
        check(length == int(right.i_size), f"APK size changed: {path}")
        with left.open() as before, right.open() as after:
            prior, prior_manifest = inspect_apk(before, length)
            current, manifest = inspect_apk(after, length)
        check(current == prior and manifest == prior_manifest, f"APK ZIP metadata changed: {path}")
        receipts[path] = {"entries": len(current), "manifest_bytes": manifest}
    return receipts


def _anchor(state: os.stat_result) -> tuple[int, int, int, int]:
    return state.st_dev, state.st_ino, state.st_size, state.st_mtime_ns


def inspect_images(candidate_relative: str) -> dict[str, Any]:
    """Open a fixed stock and a regular generated candidate, check only selected paths."""
    check(candidate_relative.startswith(("out/product/", "out/independent_build/")),
          "Candidate must be under a project output directory")
    source, candidate = _regular_path(PROJECT, STOCK), _regular_path(PROJECT, candidate_relative)
    paths = (source, candidate)
    expected = [_anchor(p.lstat()) for p in paths]
    check(all(row[2] == PRODUCT_IMAGE_BYTES for row in expected), "Unexpected image size")
    toolchain = PROJECT / "toolchain" / "local" / "python-ext4"
    check(ext4_fingerprint(toolchain) == EXT4_PY_SHA, "Python ext4 reader fingerprint mismatch")
    check(sha256(toolchain / "crcmod/_crcfunext.cp310-win_amd64.pyd") == CRC_EXTENSION_SHA,
          "Python ext4 CRC extension fingerprint mismatch")
    sys.path.insert(0, str(toolchain))
    from ext4 import Volume

    with source.open("rb") as left, candidate.open("rb") as right:
        files = (left, right)
        check([_anchor(os.fstat(f.fileno())) for f in files] == expected, "Images changed before open")
        stock, generated = (Volume(f) for f in files)
        features = check_capabilities(stock, generated)
        assets = check_assets(stock, generated)
        check([_anchor(os.fstat(f.fileno())) for f in files] == expected, "Images changed while reading")
    check([_anchor(p.lstat()) for p in paths] == expected, "Images changed after reading")
    return {"schema": 1, "result": "selected_product_offline_contract_passed", "candidate": candidate_relative,
            "scope": "selected PRODUCT capability declarations and stock APK container structure only",
            "features": features, "assets": assets, "hardware_test": False, "package_accepted": False,
            "build_prop_read": False, "manual_readback_read": False, "device_access": False}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate", default=DEFAULT_CANDIDATE)
    args = parser.parse_args(argv)
    try:
        result = inspect_images(args.candidate)
    except (ContractError, ValueError, OSError, KeyError, TypeError) as exc:
        print(json.dumps({"result": "selected_product_contract_rejected", "error": str(exc)}))
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
