"""Offline coverage and non-sensitive logical geometry rules for active-slot verification."""
from __future__ import annotations

import re
from typing import Any

REQUIRED_SYSTEM_FLOOR = {"system", "system_ext", "product", "vendor", "odm"}
EXCLUDED_MINIMUM = {"persist", "userdata", "metadata"}
EXCLUDED_KNOWN = EXCLUDED_MINIMUM | {
    "calibration", "device_identity", "devinfo", "efuse", "factory", "frp", "fsc",
    "fsg", "identity", "keystore", "modemst1", "modemst2", "oeminfo", "protect1",
    "protect2", "rpmb", "secdata", "ssd", "user_data",
}


def _name(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", value) is not None


def _length(value: Any, minimum: int = 1) -> bool:
    return type(value) is int and minimum <= value <= (2**63 - 1)


def validate_inventory(document: Any) -> dict[str, dict[str, str]]:
    """Require an independently chosen full-system allowlist, not the receipt's own scope."""
    if (not isinstance(document, dict)
            or set(document) != {"schema", "scope", "partitions", "excluded"}
            or type(document["schema"]) is not int or document["schema"] != 1
            or document["scope"] != "full_system_partitions"):
        raise ValueError("Independent inventory must declare schema 1 and full_system_partitions")
    excluded = document["excluded"]
    if (not isinstance(excluded, list) or not all(_name(name) for name in excluded)
            or len(set(excluded)) != len(excluded) or not EXCLUDED_MINIMUM <= set(excluded)):
        raise ValueError("Inventory must exclude at least persist, userdata and metadata")
    partitions = document["partitions"]
    if not isinstance(partitions, dict) or not REQUIRED_SYSTEM_FLOOR <= set(partitions):
        raise ValueError("Independent inventory omits one or more mandatory system partitions")
    for name, item in partitions.items():
        if not _name(name) or name.endswith(("_a", "_b")):
            raise ValueError(f"Invalid unsuffixed partition name: {name!r}")
        if name in EXCLUDED_KNOWN or name in excluded or name == "super":
            raise ValueError(f"Sensitive, explicitly excluded or geometry-only partition: {name}")
        if (not isinstance(item, dict) or set(item) != {"role", "slot_mode", "storage"}
                or item["role"] not in ("reconstruct", "byte_preserve")
                or item["slot_mode"] not in ("active", "shared")
                or item["storage"] not in ("super_logical", "direct")):
            raise ValueError(f"Invalid release role, slot mode, or storage classification: {name}")
        if name in REQUIRED_SYSTEM_FLOOR and (
            item["role"], item["slot_mode"], item["storage"]
        ) != ("reconstruct", "active", "super_logical"):
            raise ValueError(f"Expected an active reconstructed super logical partition: {name}")
    if any(name in partitions for name in excluded):
        raise ValueError("An excluded partition cannot also be within scope")
    return partitions


def partition_label(name: str, slot: str, classification: dict[str, str]) -> str:
    """Resolve the independently declared slotted or shared logical label."""
    return name + slot if classification["slot_mode"] == "active" else name


def validate_geometry(document: Any, logical_labels: set[str], slot: str) -> dict[str, Any]:
    """Validate comparable logical geometry; this schema carries no backing offsets."""
    expected = {"scope", "slot", "block_bytes", "metadata_slots",
                "backing_devices_bytes", "groups_max_bytes", "logical_partitions"}
    if (not isinstance(document, dict) or set(document) != expected
            or document["scope"] != "active_slot_logical_geometry" or document["slot"] != slot):
        raise ValueError("Super descriptor must declare current active-slot logical geometry")
    block, slots = document["block_bytes"], document["metadata_slots"]
    if not _length(block, 512) or block & (block - 1) or not _length(slots) or slots > 16:
        raise ValueError("Invalid super block size or metadata slot count")
    for field in ("backing_devices_bytes", "groups_max_bytes"):
        items = document[field]
        if not isinstance(items, dict) or not items or any(
            not _name(name) or not _length(size, 0 if field == "groups_max_bytes" else 1)
            or size % block for name, size in items.items()
        ):
            raise ValueError(f"Invalid super {field}")
    groups = document["groups_max_bytes"]
    logical = document["logical_partitions"]
    if not isinstance(logical, dict) or set(logical) != logical_labels:
        raise ValueError("Super logical partition coverage differs from independent inventory")
    usage = dict.fromkeys(groups, 0)
    for label, record in logical.items():
        if (not isinstance(record, dict) or set(record) != {"group", "bytes"}
                or not isinstance(record["group"], str) or record["group"] not in groups
                or not _length(record["bytes"]) or record["bytes"] % block):
            raise ValueError(f"Invalid logical partition geometry: {label}")
        usage[record["group"]] += record["bytes"]
    if any(groups[group] and used > groups[group] for group, used in usage.items()):
        raise ValueError("Logical group exceeds its declared capacity")
    return document
