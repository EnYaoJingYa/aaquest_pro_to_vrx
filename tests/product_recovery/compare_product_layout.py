"""Read-only PRODUCT byte-delta classifier; never patches or extracts an image."""
from __future__ import annotations
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import struct
import sys
from typing import BinaryIO

sys.dont_write_bytecode = True
PROJECT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT / 'tests' / 'package_validation'))
from measure_readback_b_base import (READBACK, EXPECTED_FILE_BYTES, _choose, _fingerprint,
                                    inspect_stock_metadata, _read_json, DEFAULT_RECEIPT,
                                    _slots, LIVE_TYPE, _regular_path)
SOURCE_SHA = '4752ae78d0cf103ad5a2849b26209879cefec362f22d663878832af079fc28da'
IMAGE_BYTES = 339931136
DEFAULT_CANDIDATE = 'out/product/deterministic_run1/product.candidate.img'


def require(ok: bool, message: str) -> None:
    if not ok:
        raise ValueError(message)


class LogicalView:
    """Seekable bounded view over approved linear/ZERO extents; no write method."""
    def __init__(self, backing: BinaryIO, extents: list[dict]):
        self.backing = backing
        self.extents = extents
        self.size = sum(e['bytes'] for e in extents)
        self.position = 0
        offset = 0
        for e in extents:
            require(e['logical_offset_bytes'] == offset and e['bytes'] > 0, 'Noncontiguous extents')
            require(e['type'] in ('linear', 'zero'), 'Unknown extent type')
            offset += e['bytes']

    def tell(self) -> int:
        return self.position

    def seek(self, offset: int, whence: int = 0) -> int:
        value = offset if whence == 0 else self.position + offset if whence == 1 else self.size + offset if whence == 2 else -1
        require(0 <= value <= self.size, 'Seek outside logical image')
        self.position = value
        return value

    def read(self, size: int = -1) -> bytes:
        left = self.size - self.position if size < 0 else min(size, self.size - self.position)
        result = []
        for e in self.extents:
            start, end = e['logical_offset_bytes'], e['logical_offset_bytes'] + e['bytes']
            if not left:
                break
            if not start <= self.position < end:
                continue
            count = min(left, end - self.position)
            if e['type'] == 'linear':
                self.backing.seek(e['physical_offset_bytes'] + self.position - start)
                value = self.backing.read(count)
                require(len(value) == count, 'Short physical read')
            else:
                value = bytes(count)
            result.append(value)
            self.position += count
            left -= count
        require(left == 0, 'Uncovered logical span')
        return b''.join(result)


def read_at(stream: BinaryIO, offset: int, count: int) -> bytes:
    stream.seek(offset)
    data = stream.read(count)
    require(len(data) == count, 'Short image read')
    return data


def metadata_regions(stream: BinaryIO, image_bytes: int) -> tuple[dict, list[tuple[int, int, str]]]:
    """Classify only a conservative subset, not all ext4 metadata or file payload."""
    sb = read_at(stream, 1024, 1024)
    u32 = lambda o: struct.unpack_from('<I', sb, o)[0]
    u16 = lambda o: struct.unpack_from('<H', sb, o)[0]
    require(u16(56) == 0xEF53, 'Not raw ext4')
    require(u32(24) <= 6, 'Unsupported block size')
    block = 1024 << u32(24)
    incompat = u32(96)
    require(not incompat & 0x10, 'META_BG needs a separate parser')
    blocks = u32(4) | ((u32(336) << 32) if incompat & 0x80 else 0)
    fs_bytes = blocks * block
    first, per_group, inodes_per, inode_size = u32(20), u32(32), u32(40), u16(88)
    require(0 < fs_bytes <= image_bytes and first < blocks and per_group > 0 and inodes_per > 0, 'Invalid ext4 geometry')
    require(inode_size >= 128 and inode_size <= block and inode_size % 4 == 0, 'Invalid inode size')
    groups = (blocks - first + per_group - 1) // per_group
    require(0 < groups <= 65536, 'Unsupported group count')
    desc_size = max(32, u16(254)) if incompat & 0x80 else 32
    require(desc_size in (32, 64), 'Unsupported descriptor size')
    gdt = (1024 // block + 1) * block
    raw = read_at(stream, gdt, groups * desc_size)
    regions = [(1024, 2048, 'primary_superblock'), (gdt, gdt + len(raw), 'primary_group_descriptors')]
    geometry = {'block_bytes': block, 'filesystem_bytes': fs_bytes, 'groups': groups,
                'inode_bytes': inode_size, 'inodes_per_group': inodes_per, 'locations': []}
    for index in range(groups):
        d = raw[index * desc_size:(index + 1) * desc_size]
        values = []
        for offset in (0, 4, 8):
            low = struct.unpack_from('<I', d, offset)[0]
            high = struct.unpack_from('<I', d, offset + 32)[0] if incompat & 0x80 else 0
            values.append((high << 32) | low)
        geometry['locations'].append(values)
        for start, count, label in ((values[0]*block, block, 'block_bitmap'),
                                    (values[1]*block, block, 'inode_bitmap'),
                                    (values[2]*block, inodes_per*inode_size, 'inode_table')):
            require(0 <= start < start + count <= fs_bytes, 'Metadata region outside filesystem')
            regions.append((start, start + count, label))
    cursor = 0
    completed = []
    for start, end, label in sorted(regions):
        require(start >= cursor, 'Overlapping metadata classifications')
        if cursor < start:
            completed.append((cursor, start, 'unclassified_filesystem_bytes'))
        completed.append((start, end, label))
        cursor = end
    if cursor < fs_bytes:
        completed.append((cursor, fs_bytes, 'unclassified_filesystem_bytes'))
    if fs_bytes < image_bytes:
        completed.append((fs_bytes, image_bytes, 'image_tail'))
    return geometry, completed


def compare_streams(left: BinaryIO, right: BinaryIO, size: int, regions: list[tuple[int, int, str]]) -> dict:
    """Hash and compare every byte without revealing byte values or changing input."""
    lh, rh = hashlib.sha256(), hashlib.sha256()
    counts = {}
    cursor = 0
    for start, end, label in regions:
        require(start == cursor and start < end <= size, 'Incomplete classification coverage')
        row = counts.setdefault(label, {'covered_bytes': 0, 'differing_bytes': 0})
        left.seek(start); right.seek(start)
        remaining = end - start
        while remaining:
            count = min(1024*1024, remaining)
            a, b = left.read(count), right.read(count)
            require(len(a) == count and len(b) == count, 'Short comparison read')
            lh.update(a); rh.update(b)
            row['covered_bytes'] += count
            if a != b:
                row['differing_bytes'] += sum(x != y for x, y in zip(a, b))
            remaining -= count
        cursor = end
    require(cursor == size, 'Comparison does not cover full image')
    different = sum(v['differing_bytes'] for v in counts.values())
    return {'left_sha256': lh.hexdigest(), 'right_sha256': rh.hexdigest(), 'image_bytes': size,
            'differing_bytes': different, 'bytes_equal': different == 0, 'regions': counts}


def inspect(candidate_relative: str, approved_table: str) -> dict:
    require(candidate_relative.startswith('out/product/') or candidate_relative.startswith('out/independent_build/'), 'Candidate must be a project output')
    source = _regular_path(PROJECT, 'inputs/quest_pro_v74/partitions/quest_product.img')
    candidate = _regular_path(PROJECT, candidate_relative)
    target = _regular_path(PROJECT, READBACK)
    paths = (source, candidate, target)
    anchors = [_fingerprint(p.lstat()) for p in paths]
    require([p.stat().st_size for p in paths] == [IMAGE_BYTES, IMAGE_BYTES, EXPECTED_FILE_BYTES], 'Unexpected input lengths')
    receipt = _read_json(DEFAULT_RECEIPT)['live']
    require(receipt['evidence_type'] == LIVE_TYPE and receipt['active_slot'] == '_b', 'Missing independent B size receipt')
    with source.open('rb') as sf, candidate.open('rb') as cf, target.open('rb') as tf:
        for f, anchor in zip((sf, cf, tf), anchors):
            require(_fingerprint(os.fstat(f.fileno())) == anchor, 'Input changed before open')
        metadata = inspect_stock_metadata(tf, EXPECTED_FILE_BYTES)
        selected, cows = _choose(metadata, approved_table, _slots(receipt['partition_size_bytes'], '_b'))
        table = next(row for row in metadata['layouts_by_metadata_index'] if row['metadata_index'] == 1)
        product_ranges = [(e['physical_offset_bytes'], e['physical_offset_bytes'] + e['bytes'])
                          for e in selected['product_b'] if e['type'] == 'linear']
        for partition in table['logical_partitions']:
            if partition['name'] == 'product_b':
                continue
            for extent in partition['extents']:
                if extent['type'] == 'linear':
                    start = extent['physical_offset_bytes']
                    end = start + extent['bytes']
                    require(not any(start < b and a < end for a, b in product_ranges),
                            'PRODUCT base overlaps another logical partition or COW')
        view = LogicalView(tf, selected['product_b'])
        require(view.size == IMAGE_BYTES, 'Unexpected logical product length')
        cg, cr = metadata_regions(cf, IMAGE_BYTES)
        tg, tr = metadata_regions(view, IMAGE_BYTES)
        sg, sr = metadata_regions(sf, IMAGE_BYTES)
        require(cg == tg == sg and cr == tr == sr, 'Different geometry needs separate classification')
        candidate_result = compare_streams(cf, view, IMAGE_BYTES, cr)
        stock_result = compare_streams(sf, view, IMAGE_BYTES, sr)
        require(stock_result['left_sha256'] == SOURCE_SHA, 'Not pinned stock PRODUCT input')
        require(stock_result['right_sha256'] == candidate_result['right_sha256'], 'Readback payload changed')
        for f, anchor in zip((sf, cf, tf), anchors):
            require(_fingerprint(os.fstat(f.fileno())) == anchor, 'Input changed during measurement')
    require([_fingerprint(p.lstat()) for p in paths] == anchors, 'Input path changed during measurement')
    return {'schema': 1, 'scope': 'PRODUCT B base only; not COW/merged runtime or A slot',
            'comparison_only': True, 'images_written': False, 'payload_values_disclosed': False,
            'release_accepted': False, 'approved_b_tables_sha256': approved_table,
            'candidate': candidate_relative, 'readback_product_cow_excluded': 'product_b-cow' in cows,
            'geometry_equal': True, 'candidate_vs_manual_b_base': candidate_result,
            'stock_vs_manual_b_base': stock_result}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--candidate', default=DEFAULT_CANDIDATE)
    parser.add_argument('--reviewed-b-table-sha256', required=True)
    args = parser.parse_args(argv)
    try:
        result = inspect(args.candidate, args.reviewed_b_table_sha256)
    except (ValueError, OSError, KeyError, TypeError) as exc:
        print(json.dumps({'status': 'rejected', 'error': str(exc)}))
        return 2
    print(json.dumps(result, indent=2))
    return 0 if result['candidate_vs_manual_b_base']['bytes_equal'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
