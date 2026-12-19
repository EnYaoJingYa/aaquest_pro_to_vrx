"""Read the pinned original VRX liblp fields from independent project JSON only."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import struct
import sys
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "vendor"))
from check_vendor_partition_scope import inspect_stock_metadata

FORMAT = "project_pinned_ordinary_liblp_v1"
INPUTS = HERE / "inputs"
BASELINE_NAME = "vrx1154-original-ordinary-liblp.json"
PROOF_NAME = "verified-metadata-only-proof.json"
BASELINE_SHA256 = "10ae2eb96cd88e189c658940955604de2c61b8e813a038168f91d1426dbebada"
PROOF_SHA256 = "f828cfd533c60301a09ff5d3fc4840e4463b6a74a089edae73ec0d6f5ee3702b"
MAX_DOCUMENT_BYTES = 65536
VIRTUAL_STOCK_BYTES = 6442450944


GEOM=struct.Struct("<II32sIII")
ROSTER=("partitions","extents","groups","devices")
FORMATS=(struct.Struct("<36sIIII"),struct.Struct("<QIQI"),struct.Struct("<36sIQ"),struct.Struct("<QIIQ36sI"))
NAMES={0:0,2:0,3:4}
PARTS={root+"_"+slot for root in ("odm","product","system","system_ext","vendor") for slot in ("a","b")}
PARTS|={"odm_b-cow","product_b-cow","system_b-cow"}
GROUPS={"default","qti_dynamic_partitions_a","qti_dynamic_partitions_b","qti_dynamic_partitions","cow"}
NAME_ALLOW={0:PARTS,2:GROUPS,3:{"super"}}
GEOMETRY_WINDOWS=(4096,8192)
PROJECT_ORDINARY_BYTES=6208
METADATA_START=12288
HEADER_MEANINGFUL=132
HEADER_TOTAL=256
sha=lambda data: hashlib.sha256(data).digest()

class ScopedError(ValueError):
    pass

def demand(ok,msg):
    if not ok: raise ScopedError(msg)

def encode_table(i,rows):
    encoded=[]
    for row in rows:
        values=list(row)
        if i in NAMES:
            demand(isinstance(values[NAMES[i]],str) and values[NAMES[i]] in NAME_ALLOW[i],
                   "name outside the reviewed structure")
            values[NAMES[i]]=values[NAMES[i]].encode('ascii')
        if i==0:demand(type(values[1]) is int and values[1]&~0x0f==0,"unreviewed partition attribute")
        if i==2:demand(type(values[1]) is int and values[1]&~1==0,"unreviewed group flag")
        if i==3:demand(type(values[-1]) is int and values[-1]&~1==0,"unreviewed block device flag")
        if i==1:demand(type(values[1]) is int and values[1] in (0,1),"unreviewed extent type")
        demand(all(type(x) is int or isinstance(x,bytes) for x in values),"noncanonical field type")
        encoded.append(FORMATS[i].pack(*values))
    return b"".join(encoded)

def make_geometry(doc):
    demand(set(doc)=={"copy_bytes","slots","block_bytes"} and all(type(x) is int for x in doc.values()),
           "invalid structured geometry")
    empty=GEOM.pack(0x616c4467,52,bytes(32),doc["copy_bytes"],doc["slots"],doc["block_bytes"])
    return empty[:8]+sha(empty)+empty[40:]

def make_record(doc):
    demand(set(doc)=={"flags",*ROSTER} and type(doc["flags"]) is int and doc["flags"]&~1==0,
           "unreviewed header flags or structured fields")
    tables=[encode_table(i,doc[k]) for i,k in enumerate(ROSTER)]
    all_data=b"".join(tables)
    h=bytearray(HEADER_TOTAL) # AOSP normative zero bytes, never copied from any source padding.
    struct.pack_into("<IHHI",h,0,0x414c5030,10,2,HEADER_TOTAL)
    struct.pack_into("<I",h,44,len(all_data));h[48:80]=sha(all_data)
    at=0
    for i,blob in enumerate(tables):
        length=FORMATS[i].size
        struct.pack_into("<III",h,80+12*i,at,len(blob)//length,length)
        at+=len(blob)
    struct.pack_into("<I",h,128,doc["flags"])
    h[12:44]=sha(h)
    return bytes(h),all_data

class Segments:
    """Read only an explicit sequence of available windows; never fill gaps."""
    def __init__(self,m):self.m=dict(m);self.at=0;self.count=0
    def seek(self,n):self.at=n;return n
    def read(self,n):
        for pivot,v in self.m.items():
            if 0<=n and pivot<=self.at<=self.at+n<=pivot+len(v):
                i=self.at-pivot;self.at+=n;self.count+=n
                return v[i:i+n]
        raise ScopedError("no approved physical window for read")



def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        demand(key not in result, "duplicate structured input key")
        result[key] = value
    return result


def _checked_document(directory: Path, name: str, expected_sha: str, *, text_receipt: bool = False) -> dict:
    """Open a distinctly pinned, small input and reject links and read races."""
    file = directory / name
    for path in (directory, file):
        info = path.lstat()
        demand(not stat.S_ISLNK(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400,
               "structured stock input cannot use symlinks or junctions")
    before = file.lstat()
    demand(stat.S_ISREG(before.st_mode) and 0 < before.st_size <= MAX_DOCUMENT_BYTES,
           "structured stock input is not a small ordinary file")
    signature = lambda st: (st.st_size, st.st_mtime_ns, st.st_ino, st.st_dev)
    with file.open("rb", buffering=0) as stream:
        demand(signature(os.fstat(stream.fileno())) == signature(before), "structured input changed before open")
        data = stream.read(MAX_DOCUMENT_BYTES + 1)
        demand(signature(os.fstat(stream.fileno())) == signature(before) and
               signature(file.lstat()) == signature(before), "structured input changed during read")
    if text_receipt:
        data = data.replace(b"\r\n", b"\n")
    demand(len(data) <= MAX_DOCUMENT_BYTES and sha(data).hex() == expected_sha,
           "structured stock input SHA-256 pin mismatch")
    document = json.loads(data.decode("ascii"), object_pairs_hook=_unique_keys)
    demand(isinstance(document, dict), "structured input must be a JSON object")
    return document


def decode_structured(doc: dict, expected_pins: dict[int, tuple[int, str]]) -> tuple[dict, bytes]:
    """Parse canonical ordinary stock A/B/A metadata without any physical image."""
    demand(set(doc) == {"schema", "ordinary_liblp_geometry", "virtual_super_bytes", "independent_records"}
           and type(doc["schema"]) is int and doc["schema"] == 1 and type(doc["virtual_super_bytes"]) is int
           and doc["virtual_super_bytes"] > 0, "unknown structured input envelope")
    g = doc["ordinary_liblp_geometry"]
    demand(g["slots"] == 3 and g["block_bytes"] == 4096 and g["copy_bytes"] in (4096, 65536),
           "unsupported structured geometry")
    records = doc["independent_records"]
    demand(isinstance(records, list) and len(records) == 6, "all separate primary/backup records required")
    windows = {offset: make_geometry(g) for offset in GEOMETRY_WINDOWS}
    segregated = {offset: (len(blob), sha(blob).hex()) for offset, blob in windows.items()}
    b_header = b""
    for index, fields in enumerate(records):
        h, tables = make_record(fields)
        start = METADATA_START + g["copy_bytes"] * index
        demand(len(h) + len(tables) <= g["copy_bytes"], "structured record exceeds metadata slot")
        # Padding is newly synthesized from the public liblp format, not imported from any image.
        windows[start] = h + tables
        segregated[start] = (HEADER_MEANINGFUL, sha(h[:HEADER_MEANINGFUL]).hex())
        segregated[start + HEADER_TOTAL] = (len(tables), sha(tables).hex())
        if index == 1:
            b_header = h
    demand(segregated == expected_pins, "independent ordinary layout-window SHA-256 mismatch")
    info = inspect_stock_metadata(Segments(windows), doc["virtual_super_bytes"])
    labels = [[row["name"] for row in d["logical_partitions"]] for d in info["layouts_by_metadata_index"]]
    demand(any(name.endswith("_a") for name in labels[0]) and any(name.endswith("_a") for name in labels[2])
           and any(name.endswith("_b") for name in labels[1]), "original A layout is not supplied separately from B")
    return info, b_header


def load_project_stock() -> tuple[dict, bytes]:
    """Load the exact project-local ordinary layout and independently pinned window proof."""
    doc = _checked_document(INPUTS, BASELINE_NAME, BASELINE_SHA256)
    proof = _checked_document(INPUTS, PROOF_NAME, PROOF_SHA256, text_receipt=True)
    demand(doc["virtual_super_bytes"] == VIRTUAL_STOCK_BYTES
           and doc["ordinary_liblp_geometry"] == {"block_bytes": 4096, "copy_bytes": 65536, "slots": 3},
           "wrong VRX 1154 stock layout geometry")
    demand(proof["baseline_sha256"] == BASELINE_SHA256 and proof["metadata_only_provenance"] is True
           and proof["proof_independent_of_manual_readback"] is True
           and proof["no_original_reserved_padding_stored_or_read"] is True
           and proof["original_a_record_present_separately"] is True
           and proof["whole_original_source_hash_independently_verified"] is False,
           "expected ordinary stock metadata-only provenance")
    items = proof["original_geometry_and_primary_backup_segments"]
    pins = {}
    for row in items:
        demand(set(row) == {"original_seek_offset", "ordinary_bytes", "ordinary_sha256"}
               and type(row["original_seek_offset"]) is int and row["original_seek_offset"] not in pins
               and type(row["ordinary_bytes"]) is int and row["ordinary_bytes"] > 0
               and isinstance(row["ordinary_sha256"], str) and re.fullmatch(r"[0-9a-f]{64}", row["ordinary_sha256"]),
               "invalid reviewed layout-window commitment")
        pins[row["original_seek_offset"]] = (row["ordinary_bytes"], row["ordinary_sha256"])
    demand(len(pins) == 14 and sum(value[0] for value in pins.values()) == PROJECT_ORDINARY_BYTES,
           "unexpected count or size of the approved ordinary layout windows")
    return decode_structured(doc, pins)
