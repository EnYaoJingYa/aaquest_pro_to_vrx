"""Read and verify staged V365 inputs without building or touching a device."""
import hashlib
import json
from pathlib import Path, PurePosixPath
import sys

PARTITIONS = ("product", "system", "system_ext", "vendor", "odm")
DLLS = (
    "cygblkid-1.dll", "cygcom_err-2.dll", "cyge2p-2.dll",
    "cygext2fs-2.dll", "cyggcc_s-seh-1.dll", "cygiconv-2.dll",
    "cygintl-8.dll", "cygss-2.dll", "cyguuid-1.dll", "cygwin1.dll",
)
EXES = ("debugfs.exe", "e2fsck.exe", "mke2fs.exe", "resize2fs.exe")
EXPECTED = {
    **{f"inputs/quest_pro_v74/partitions/quest_{name}.img": "quest_pro_v74_stock"
       for name in PARTITIONS},
    **{f"inputs/vrx_1154/partitions/vrx_{name}_b.img": "vrx_1154_extracted"
       for name in PARTITIONS},
    **{f"toolchain/local/ext4/{name}": "offline_tool" for name in DLLS + EXES},
}


def verify_schema(doc):
    if doc.get("schema") != 1 or doc.get("target") != "V365":
        raise ValueError("Wrong input manifest schema or release.")
    rows = doc.get("items")
    if not isinstance(rows, list) or len(rows) != len(EXPECTED):
        raise ValueError("Input inventory is incomplete.")
    seen = set()
    for row in rows:
        name = row.get("path")
        if name not in EXPECTED or name in seen or row.get("kind") != EXPECTED[name]:
            raise ValueError("Unexpected, duplicated, or misclassified input.")
        if type(row.get("bytes")) is not int or row["bytes"] <= 0:
            raise ValueError("Invalid file size.")
        data = row.get("sha256")
        if (not isinstance(data, str) or len(data) != 64
                or any(c not in "0123456789abcdef" for c in data)):
            raise ValueError("Invalid digest.")
        seen.add(name)
    return rows


def local_file(root, name):
    path = root
    for item in PurePosixPath(name).parts:
        path = path / item
        attributes = getattr(path.lstat(), "st_file_attributes", 0)
        if path.is_symlink() or attributes & 0x400:
            raise ValueError(f"Linked input rejected: {name}")
    if not path.is_file():
        raise ValueError(f"Not a regular input file: {name}")
    return path


def sha256(path):
    h = hashlib.sha256()
    with path.open("rb") as src:
        for chunk in iter(lambda: src.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def self_test():
    rows = [{"path": p, "kind": k, "bytes": 1, "sha256": "a" * 64}
            for p, k in EXPECTED.items()]
    base = {"schema": 1, "target": "V365", "items": rows}
    if len(verify_schema(base)) != len(EXPECTED):
        raise AssertionError("Positive manifest test failed.")
    bad = [
        {**base, "items": rows[:-1]},
        {**base, "items": rows[:-1] + [rows[0]]},
        {**base, "items": [{**rows[0], "path": "../old.img"}] + rows[1:]},
        {**base, "items": [{**rows[0], "sha256": "wrong"}] + rows[1:]},
    ]
    for example in bad:
        try:
            verify_schema(example)
        except ValueError:
            continue
        raise AssertionError("Rejected manifest test passed unexpectedly.")
    print("5 checks passed: schema, missing, duplicate, outside path, bad hash.")
    return 0


def main():
    if sys.argv[1:] == ["--self-test"]:
        return self_test()
    if sys.argv[1:]:
        return 2
    root = Path(__file__).resolve().parents[1]
    try:
        lock = local_file(root, "manifests/local-inputs.lock.json")
        rows = verify_schema(json.loads(lock.read_text(encoding="utf-8")))
        for row in rows:
            p = local_file(root, row["path"])
            if p.stat().st_size != row["bytes"] or sha256(p) != row["sha256"]:
                raise ValueError(f"Size or hash mismatch: {row['path']}")
            print(f"OK {row['path']}", flush=True)
    except (OSError, ValueError, TypeError, AttributeError) as err:
        print(f"INPUTS NOT VERIFIED: {err}", file=sys.stderr)
        return 1
    print("Staged inputs verified only. This is not a ROM build or device test.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
