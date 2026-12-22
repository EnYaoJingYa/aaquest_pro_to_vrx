"""Offline allocation of unsigned VRX B filesystems inside the stock B extents."""
from partition_formats import DYNAMIC, SECTOR


def _union(ranges, start: int, end: int) -> list[tuple[int, int]]:
    """Reject overlaps before coalescing touching physical byte ranges."""
    merged = []
    for offset, length in sorted(ranges):
        if offset < start or length <= 0 or offset + length > end or offset % 4096 or length % 4096:
            raise ValueError("Invalid S1154 physical extent")
        if merged and offset < merged[-1][1]:
            raise ValueError("Overlapping S1154 physical extents")
        if merged and offset == merged[-1][1]:
            merged[-1] = (merged[-1][0], offset + length)
        else:
            merged.append((offset, offset + length))
    return merged


def plan_b(layout: dict, sizes: dict[str, int]) -> dict:
    """Preserve logical prefixes. Only lend tails actually released by the five filesystems."""
    if layout["alignment"] != 4096 or layout["alignment_offset"]:
        raise ValueError("Unexpected S1154 device alignment")
    start, end = layout["first_sector"] * SECTOR, layout["bytes"]
    group = "qti_dynamic_partitions_b"
    limit = layout["groups"][group]
    parts = layout["partitions"]
    members = {name for name, entry in parts.items() if entry["group"] == group}
    if set(sizes) != members or members != {part + "_b" for part in DYNAMIC}:
        raise ValueError("Expected exactly the five S1154 B base partitions")
    if any(size <= 0 or size % 4096 for size in sizes.values()) or sum(sizes.values()) > limit:
        raise ValueError("Invalid or oversized VRX B filesystems")
    reserved, stock = [], []
    for name, entry in parts.items():
        if sum(length for _, length in entry["extents"]) != entry["bytes"]:
            raise ValueError("Invalid logical size for " + name)
        for offset, length in entry["extents"]:
            if offset is None:
                if name in members:
                    raise ValueError("Nonlinear factory extent in " + name)
                continue
            (stock if name in members else reserved).append((offset, length))
    _union(stock + reserved, start, end)

    planned = {name: [] for name in sizes}
    released = []
    need = {}
    for name, size in sizes.items():
        remaining = size
        for offset, length in parts[name]["extents"]:
            keep = min(remaining, length)
            if keep:
                planned[name].append((offset, keep))
                remaining -= keep
            if keep < length:
                released.append((offset + keep, length - keep, name))
        if remaining:
            need[name] = remaining
    # Use larger holes first. Keep each donation attributable to one
    # source partition, even across physically adjacent logical ranges.
    transfers = []
    for target, amount in sorted(need.items(), key=lambda item: (-item[1], item[0])):
        while amount:
            if not released:
                raise ValueError("Insufficient space inside the original five B base partitions")
            released.sort(key=lambda item: (item[1], -item[0]))
            offset, length, owner = released.pop()
            take = min(amount, length)
            planned[target].append((offset, take))
            transfers.append({"source": owner, "target": target, "offset": offset, "bytes": take})
            if take < length:
                released.append((offset + take, length - take, owner))
            amount -= take

    used = [extent for extents in planned.values() for extent in extents]
    free = [(offset, length) for offset, length, _ in released]
    _union(used + reserved, start, end)
    if _union(used + free, start, end) != _union(stock, start, end):
        raise ValueError("B allocation changed its physical footprint")
    if any(sum(length for _, length in planned[name]) != size for name, size in sizes.items()):
        raise ValueError("Incomplete logical partition allocation")
    return {
        "scope": "stock B base extents only, unsigned filesystems, no metadata or device writes",
        "block_bytes": 4096, "stock_base_bytes": sum(length for _, length in stock),
        "unused_base_bytes": sum(length for _, length in free),
        "excluded_physical_bytes": sum(length for _, length in reserved),
        "group_headroom_bytes": limit - sum(sizes.values()),
        "excluded_partitions": sorted(set(parts) - members),
        "extents_bytes": planned,
        "transfers": transfers, "avb_included": False, "snapshot_compatibility_verified": False,
    }
