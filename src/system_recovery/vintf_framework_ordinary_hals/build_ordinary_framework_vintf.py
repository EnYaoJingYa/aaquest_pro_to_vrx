"""Opt-in stock framework VINTF XML candidate; never a deployable image."""

import argparse
import hashlib
import json
import os
import re
import stat
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import BinaryIO

PROJECT = Path(__file__).resolve().parents[3]
STOCK_REL = Path("inputs/quest_pro_v74/partitions/quest_system_ext.img")
MEMBER = "/etc/vintf/manifest.xml"
STOCK_IMAGE_BYTES = 1_357_778_944
STOCK_XML_BYTES = 179
STOCK_XML_SHA = "f2e1fe9b09c16c8863845e5a82c7b4b8cc37bb9c93506e59f4d45fdb46995977"
BASE_XML_BYTES = 349
BASE_XML_SHA = "2f2e36d6cbd5ba944813d932add16a98bf695cab9575b73753fb78a07bf293dd"
PHYSICAL_CAP = 8 * 1024 * 1024
SENSORS = "vendor.oculus.hardware.sensors"
POWERSTATE = "vendor.oculus.hardware.sensors_java"
BASE_NAMES = (
    "@1.0::IControllerProvider/default",
    "@1.0::ICameraProvider/default",
    "@1.0::IImu/default",
)
IAD_NAME = "@1.0::IIad/default"
POWERSTATE_NAME = "@1.0::IPowerstate/default"
RUN_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,47}", re.ASCII)


class RecipeError(ValueError):
    """A controlled local recipe error with a safe message."""


def _sha(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _encode(tree: ET.Element) -> bytes:
    return ET.tostring(tree, encoding="utf-8") + b"\n"


def _parse(content: bytes) -> ET.Element:
    """Reject external/untrusted markup before parsing a bounded local XML."""
    xml = content.decode("utf-8", "strict")
    if "\x00" in xml or re.search(r"<!\s*(?:DOCTYPE|ENTITY)|&[A-Za-z0-9#]+;", xml, re.I):
        raise RecipeError("unsafe XML markup")
    root = ET.fromstring(xml)
    if root.tag != "manifest" or root.get("type") != "framework" or sum(1 for _ in root.iter()) > 128:
        raise RecipeError("invalid framework manifest")
    return root


def _add_hidl(root: ET.Element, package: str, names: tuple[str, ...]) -> None:
    hal = ET.SubElement(root, "hal", {"format": "hidl"})
    ET.SubElement(hal, "name").text = package
    ET.SubElement(hal, "transport").text = "hwbinder"
    for name in names:
        ET.SubElement(hal, "fqname").text = name


def _validate_stock(content: bytes) -> ET.Element:
    if len(content) != STOCK_XML_BYTES or _sha(content) != STOCK_XML_SHA:
        raise RecipeError("stock XML identity mismatch")
    root = _parse(content)
    if root.findall("hal"):
        raise RecipeError("unexpected HAL in stock framework seed")
    return root


def _add_two_ordinary_declarations(content: bytes) -> bytes:
    """Accept exactly one known HAL shape, then append only IAD and Powerstate."""
    root = _parse(content)
    hals = root.findall("hal")
    if len(hals) != 1:
        raise RecipeError("expected a single existing sensors HAL")
    hal = hals[0]
    if (
        hal.attrib != {"format": "hidl"}
        or hal.findtext("name") != SENSORS
        or hal.findtext("transport") != "hwbinder"
        or [node.tag for node in hal] != ["name", "transport", "fqname", "fqname", "fqname"]
        or any(node.attrib or len(node) for node in hal)
        or tuple(hal.itertext())[2:] != BASE_NAMES
    ):
        raise RecipeError("existing HAL contract differs or duplicates an instance")
    ET.SubElement(hal, "fqname").text = IAD_NAME
    _add_hidl(root, POWERSTATE, (POWERSTATE_NAME,))
    return _encode(root)


def generate(content: bytes) -> bytes:
    """Build only the ordinary framework candidate from the pinned stock member."""
    root = _validate_stock(content)
    _add_hidl(root, SENSORS, BASE_NAMES)
    base = _encode(root)
    if len(base) != BASE_XML_BYTES or _sha(base) != BASE_XML_SHA:
        raise RecipeError("audited ordinary base identity mismatch")
    return _add_two_ordinary_declarations(base)


class _BoundedReader:
    def __init__(self, file: BinaryIO) -> None:
        self.file = file
        self.used = 0

    def read(self, size: int = -1) -> bytes:
        if size < 0 or size > PHYSICAL_CAP - self.used:
            raise RecipeError("stock member exceeded the physical read cap")
        value = self.file.read(size)
        self.used += len(value)
        return value

    def readinto(self, buffer: bytearray) -> int:
        value = self.read(len(buffer))
        buffer[: len(value)] = value
        return len(value)

    def peek(self, size: int = 0) -> bytes:
        position = self.tell()
        try:
            return self.read(size)
        finally:
            self.seek(position)

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        return self.file.seek(offset, whence)

    def tell(self) -> int:
        return self.file.tell()

    def readable(self) -> bool:
        return self.file.readable()

    def seekable(self) -> bool:
        return self.file.seekable()


def _stat_pin(s: os.stat_result) -> tuple[int, int, int, int]:
    return (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns)


def _is_link(s: os.stat_result) -> bool:
    return stat.S_ISLNK(s.st_mode) or bool(getattr(s, "st_file_attributes", 0) & 1024)


def _stock_member() -> tuple[bytes, int]:
    """Open exactly the project-local stock member without extracting it to disk."""
    if os.name != "nt":
        raise RecipeError("this recipe is opted in only on its pinned Windows checkout")
    source = PROJECT / STOCK_REL
    for directory in (source.parent, source.parent.parent, PROJECT / "inputs"):
        item = directory.lstat()
        if not stat.S_ISDIR(item.st_mode) or _is_link(item):
            raise RecipeError("stock input directory is not an ordinary local directory")
    info = source.lstat()
    if not stat.S_ISREG(info.st_mode) or _is_link(info) or info.st_size != STOCK_IMAGE_BYTES:
        raise RecipeError("stock image is not the expected local file")
    # Load only the checkout's existing pinned read-only ext4 implementation.
    sys.path.insert(0, str(PROJECT / "src/system_recovery"))
    from build_stock_ui_subset import load_ext4

    ext4 = load_ext4()
    with source.open("rb", buffering=0) as raw:
        if _stat_pin(os.fstat(raw.fileno())) != _stat_pin(info):
            raise RecipeError("stock image changed before member reading")
        limited = _BoundedReader(raw)
        entry = ext4.Volume(limited).inode_at(MEMBER)
        if not isinstance(entry, ext4.File) or int(entry.i_size) != STOCK_XML_BYTES:
            raise RecipeError("stock XML is not the pinned regular member")
        with entry.open() as member:
            data = member.read(STOCK_XML_BYTES)
        if _stat_pin(os.fstat(raw.fileno())) != _stat_pin(info) or _stat_pin(source.lstat()) != _stat_pin(info):
            raise RecipeError("stock image changed while member was read")
    return data, limited.used


def _ordinary_directory(path: Path) -> None:
    item = path.lstat()
    if not stat.S_ISDIR(item.st_mode) or _is_link(item):
        raise RecipeError("output ancestor is not an ordinary local directory")


def _ensure_output_root() -> Path:
    out = PROJECT / "out"
    _ordinary_directory(out)
    root = out / "vintf-framework-ordinary"
    try:
        root.mkdir()
    except FileExistsError:
        pass
    _ordinary_directory(root)
    return root


def _write_new(path: Path, data: bytes) -> None:
    with path.open("xb") as output:
        output.write(data)
    if path.read_bytes() != data:
        raise RecipeError("fresh output failed readback")


def main(argv: list[str] | None = None) -> int:
    """Create an independent ordinary XML and explicit non-release receipt."""
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--ordinary-only", action="store_true", required=True)
    parser.add_argument("--run-name", required=True)
    args = parser.parse_args(argv)
    if RUN_NAME.fullmatch(args.run_name) is None or args.run_name.endswith("-"):
        parser.error("run name must be lowercase alphanumeric/hyphen, up to 48 characters, and end in alphanumeric")
    try:
        stock_xml, physical_bytes = _stock_member()
        result = generate(stock_xml)
        out = _ensure_output_root() / args.run_name
        out.mkdir(exist_ok=False)
        _ordinary_directory(out)
        _write_new(out / "manifest.xml", result)
        receipt = {
            "scope": "ordinary_framework_vintf_xml_only",
            "changed_after_audited_baseline": ["iad", "powerstate"],
            "stock_member_bytes": STOCK_XML_BYTES,
            "stock_member_sha256": STOCK_XML_SHA,
            "physical_stock_bytes_read": physical_bytes,
            "result_bytes": len(result),
            "result_sha256": _sha(result),
            "verified_against_b": False,
            "cross_partition_vintf_verified": False,
            "release_ready": False,
        }
        _write_new(out / "receipt.json", (json.dumps(receipt, indent=2, sort_keys=True) + "\n").encode("utf-8"))
    except RecipeError as exc:
        print(f"ordinary VINTF XML stopped: {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError, RuntimeError, ET.ParseError, ImportError, EOFError, TypeError, AttributeError) as exc:
        print(f"ordinary VINTF XML stopped: {type(exc).__name__}", file=sys.stderr)
        return 1
    print(out.relative_to(PROJECT).as_posix())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
