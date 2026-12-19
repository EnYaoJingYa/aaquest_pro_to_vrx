#!/usr/bin/env python3
"""Compare the six approved stock/capture GPT headers without reading identities or tables."""

import argparse
import json
import os
from pathlib import Path
import struct
import sys
from typing import NamedTuple


LUNS = tuple(range(6))
SECTOR_BYTES = 4096
GPT_SIGNATURE = int.from_bytes(b"EFI PART", "little")
# Byte windows relative to the beginning of a known, split GPT header.
SAFE_FIELDS = ((0, "<Q"), (8, "<II"), (20, "<I"), (24, "<QQQQ"), (72, "<QII"))
GPT_LAYOUTS = {"main": (24576, SECTOR_BYTES), "backup": (20480, 4 * SECTOR_BYTES)}
STOCK = Path("GeekFlashTool_Readback_20261116195558772")
CAPTURE = Path("vrx_to_quest_Readback", "GeekFlashTool_Readback_20261218033102366")
RECEIPT = Path("tests", "vendor", "v365_manual_readback_geometry_receipt.json")


class VerificationError(Exception):
    """The scoped evidence or its preconditions did not hold."""


class Header(NamedTuple):
    """Only ordinary geometry fields, never GUIDs or CRCs."""

    revision: int
    size: int
    reserved: int
    self_lba: int
    alternate_lba: int
    first_usable: int
    last_usable: int
    entry_lba: int
    entry_count: int
    entry_size: int


def require(condition: bool, reason: str) -> None:
    """Fail with a bounded diagnostic that does not contain raw header data."""
    if not condition:
        raise VerificationError(reason)


def read_header(directory: Path, kind: str, lun: int, capacity: int) -> Header:
    """Read only the fixed, approved byte windows from one existing GPT header."""
    require(lun in LUNS, "LUN outside the approved scope")
    length, start = GPT_LAYOUTS[kind]
    path = directory / f"gpt_{kind}{lun}.bin"
    require(path.resolve(strict=True) == path and not path.is_symlink(),
            "an approved GPT file resolves to a different file")
    # Disable buffering so a read cannot prefetch excluded bytes.
    with path.open("rb", buffering=0) as stream:
        before = os.fstat(stream.fileno())
        require(before.st_size == length, "unexpected split GPT header file length")

        def read_field(field: tuple[int, str]) -> tuple[int, ...]:
            require(field in SAFE_FIELDS, "out-of-scope GPT byte range")
            offset, fmt = field
            count = struct.calcsize(fmt)
            target = start + offset
            require(stream.seek(target) == target, "could not seek to approved GPT header field")
            raw = stream.read(count)
            require(len(raw) == count, "short read of approved GPT header field")
            return struct.unpack(fmt, raw)

        require(read_field(SAFE_FIELDS[0]) == (GPT_SIGNATURE,),
                "standard GPT signature absent at the approved header offset")
        fields = tuple(value for field in SAFE_FIELDS[1:] for value in read_field(field))
        after = os.fstat(stream.fileno())
        observed = path.stat()
        require(len({(info.st_size, info.st_mtime_ns) for info in (before, after, observed)}) == 1,
                "GPT header file changed during verification")

    header = Header(*fields)
    require(92 <= header.size <= SECTOR_BYTES and header.revision > 0 and header.reserved == 0,
            "invalid GPT header schema")
    require(1 <= header.self_lba < capacity and 1 <= header.alternate_lba < capacity
            and header.self_lba != header.alternate_lba, "invalid GPT header pointer")
    require(2 <= header.first_usable <= header.last_usable < capacity, "invalid GPT usable range")
    require(header.entry_count > 0 and header.entry_size >= 128 and header.entry_size % 8 == 0,
            "invalid GPT entry geometry")
    return header


def reciprocal(primary: Header, backup: Header, lun_geometry: dict[str, int]) -> bool:
    """Check both header pointers and common geometry without reading table entries."""
    table_bytes = primary.entry_count * primary.entry_size
    table_sectors = (table_bytes + SECTOR_BYTES - 1) // SECTOR_BYTES
    return (
        primary[:3] == backup[:3]
        and primary.self_lba == 1
        and primary.alternate_lba == lun_geometry["capacity_lbas"] - 1
        and (primary.self_lba, primary.alternate_lba) == (backup.alternate_lba, backup.self_lba)
        and primary[5:7] == backup[5:7] == (
            lun_geometry["first_usable_lba"], lun_geometry["last_usable_lba"]
        )
        and primary[8:] == backup[8:]
        and primary.self_lba < primary.entry_lba
        and primary.entry_lba + table_sectors <= primary.first_usable
        and backup.last_usable < backup.entry_lba
        and backup.entry_lba + table_sectors <= backup.self_lba
    )


def compare() -> list[dict[str, bool | int]]:
    """Return only aggregate flags and LUN indices from the approved local sources."""
    repo = Path(__file__).resolve().parents[2]
    require(repo.name == "aaquest_pro_to_vrx", "run the verifier in its approved checkout")
    receipt = json.loads((repo / RECEIPT).read_text(encoding="utf-8-sig"))
    prior_luns = receipt["gpt"]["luns"]
    prior_lengths = {
        item["name"]: item["bytes"] for item in receipt["source"]["metadata_source_files"]
        if item["name"].startswith("gpt_")
    }
    require(sorted(row["lun_index"] for row in prior_luns) == list(LUNS), "prior LUN inventory disagrees")
    expected_lengths = {
        f"gpt_{kind}{i}.bin": layout[0] for kind, layout in GPT_LAYOUTS.items() for i in LUNS
    }
    require(prior_lengths == expected_lengths, "prior GPT file sizes disagree")

    folder = repo.parents[2] / "vrx_device_firmware_backup"
    stock, capture = folder / STOCK, folder / CAPTURE
    compare_results = []
    for geometry in sorted(prior_luns, key=lambda row: row["lun_index"]):
        lun, capacity = geometry["lun_index"], geometry["capacity_lbas"]
        require(geometry["sector_bytes"] == SECTOR_BYTES and capacity > 2
                and geometry["primary_backup_headers_and_entry_array_crc32_checked"] is True,
                "prior GPT audit preconditions are missing")
        stock_main = read_header(stock, "main", lun, capacity)
        stock_backup = read_header(stock, "backup", lun, capacity)
        capture_main = read_header(capture, "main", lun, capacity)
        capture_backup = read_header(capture, "backup", lun, capacity)
        compare_results.append({
            "lun": lun,
            "primary_ordinary_header_fields_equal": stock_main == capture_main,
            "backup_ordinary_header_fields_equal": stock_backup == capture_backup,
            "stock_primary_backup_reciprocal_and_geometry_consistent": reciprocal(stock_main, stock_backup, geometry),
            "captured_primary_backup_reciprocal_and_geometry_consistent": reciprocal(capture_main, capture_backup, geometry),
        })
    return compare_results


def main() -> int:
    """Run only the fixed comparison and emit a sanitized pass/fail result."""
    argparse.ArgumentParser(description=__doc__).parse_args()
    try:
        luns = compare()
    except VerificationError as error:
        print(json.dumps({"scope_passed": False, "error": str(error)}), file=sys.stderr)
        return 1
    except (OSError, ValueError, TypeError, KeyError, struct.error) as error:
        # OSError can contain a private path; use the class name only.
        print(json.dumps({"scope_passed": False, "error_type": type(error).__name__}), file=sys.stderr)
        return 1
    scope_passed = all(value is True for row in luns for key, value in row.items() if key != "lun")
    files = len(luns) * 4
    print(json.dumps({
        "scope_passed": scope_passed,
        "read_only": True,
        "ordinary_header_bytes_read": files * sum(struct.calcsize(fmt) for _, fmt in SAFE_FIELDS),
        "header_files": files,
        "disk_ids_crc_and_partition_entries_not_read": True,
        "hardware_touched": False,
        "luns": luns,
    }, indent=2))
    return 0 if scope_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
