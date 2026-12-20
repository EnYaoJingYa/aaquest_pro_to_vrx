"""Offline synthetic tests. No factory images or device needed."""
import base64
import hashlib
import io
import json
from pathlib import Path
import stat
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).absolute().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import materialize_quest_ota as ota


def pin(data):
    return {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def varint(n):
    return bytes([n]) if n < 128 else bytes([128 | n & 127]) + varint(n >> 7)


def field(n, value):
    if isinstance(value, int):
        return varint(n << 3) + varint(value)
    return varint(n << 3 | 2) + varint(len(value)) + value


def fake_payload(names):
    manifest = bytearray()
    blocks = bytearray()
    images = {}
    for name in names:
        data = name.encode().ljust(4096, b"\0")
        images[name] = data
        digest = hashlib.sha256(data).digest()
        info = field(1, len(data)) + field(2, digest)
        extent = field(1, 0) + field(2, 1)
        op = (field(1, 0) + field(2, len(blocks)) + field(3, len(data))
              + field(6, extent) + field(8, digest))
        manifest.extend(field(13, field(1, name.encode()) + field(7, info) + field(8, op)))
        blocks.extend(data)
    metadata = struct.pack(">4sQQI", b"CrAU", 2, len(manifest), 0) + manifest
    payload = metadata + blocks
    props = {}
    for key, data in (("FILE", payload), ("METADATA", metadata)):
        props[key + "_SIZE"] = str(len(data))
        props[key + "_HASH"] = base64.b64encode(hashlib.sha256(data).digest()).decode()
    return payload, props, images


class SafetyTests(unittest.TestCase):
    def test_exact_zip_inventory(self):
        def entries(name):
            return [zipfile.ZipInfo(s) for s in (*ota.MEMBERS[:-1], name)]

        ota.check_members(entries("payload.bin"))
        for name in ("../payload.bin", "/payload.bin", "C:/payload.bin", "payload.bin:ads",
                     "payload.bin\0extra", "PAYLOAD.BIN", ota.META, "a\\payload.bin", "extra"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                ota.check_members(entries(name))
        for attr, value in (("external_attr", stat.S_IFLNK << 16), ("external_attr", 0x400),
                            ("flag_bits", 1), ("compress_type", 99), ("file_size", 1 << 32)):
            items = entries("payload.bin")
            setattr(items[0], attr, value)
            with self.subTest(attr=attr), self.assertRaises(ValueError):
                ota.check_members(items)

    def test_manifest_inventory_and_hash(self):
        names = [*ota.raw.DYNAMIC, *sorted(ota.FIRMWARE[ota.Q3])]
        for invalid in (names[:-1], names + [names[-1]], names + ["../extra"], names + [names[0]]):
            payload, props, _ = fake_payload(invalid)
            with self.assertRaises(ValueError):
                ota.plan(io.BytesIO(payload), ota.Q3, props)
        payload, props, _ = fake_payload(names)
        props["METADATA_HASH"] = "AAAA"
        with self.assertRaisesRegex(ValueError, "Bad metadata"):
            ota.plan(io.BytesIO(payload), ota.Q3, props)


class CollectionTests(unittest.TestCase):
    def setUp(self):
        capture = patch("sys.stdout", new_callable=io.StringIO)
        capture.start()
        self.addCleanup(capture.stop)
        ota.mkdir(ota.LOCAL)
        tmp = tempfile.TemporaryDirectory(dir=ota.LOCAL, prefix="quest-test-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.blobs = self.root / "inputs"
        for obj, key, path in ((ota, "LOCAL", self.root / "reference/local"),
                               (ota.factory, "BLOBS", self.blobs)):
            change = patch.object(obj, key, path)
            change.start()
            self.addCleanup(change.stop)

    def test_publish_no_clobber_or_partial_output(self):
        path = ota.LOCAL / "test"
        for size, digest in ((1, None), (5, None), (3, "0" * 64)):
            with self.assertRaises(ValueError):
                ota.publish(path, [b"abc"], size, digest)
            self.assertEqual(list(ota.LOCAL.iterdir()), [])
        before, digest = ota.publish(path, [b"abc"], 3)
        self.assertEqual(ota.publish(path, [b"abc"], 3), (before, digest))
        with self.assertRaises(ValueError):
            ota.publish(path, [b"xyz"], 3)
        self.assertEqual(path.read_bytes(), b"abc")

    def test_linked_directory(self):
        linked = self.root / "linked"
        linked.mkdir()
        real = Path.lstat

        def reparse(path):
            info = real(path)
            if path == linked:
                return type("Reparse", (), {"st_mode": stat.S_IFDIR, "st_file_attributes": 0x400})()
            return info

        with patch.object(Path, "lstat", reparse), self.assertRaises(ValueError):
            ota.publish(linked / "child" / "file", [b"x"], 1)
        self.assertEqual(list(linked.iterdir()), [])

    def fixture(self, group):
        device, version, archive = ota.factory.QUEST[group]
        payload, props, images = fake_payload([*ota.raw.DYNAMIC, *sorted(ota.FIRMWARE[group])])
        folder = self.blobs / group / "original"
        ota.mkdir(self.blobs / group / "partitions")
        ota.mkdir(folder)
        source = folder / archive
        entries = dict.fromkeys(ota.MEMBERS, b"")
        entries[ota.META] = f"pre-device={device}\npost-build-incremental={version}\nota-type=AB\n".encode()
        entries[ota.PROPS] = "".join(f"{k}={v}\n" for k, v in props.items()).encode()
        entries[ota.PAYLOAD] = payload
        with zipfile.ZipFile(source, "x") as z:
            for name, data in entries.items():
                z.writestr(name, data)
        lock = {"originals": {group + "/original/" + archive: pin(source.read_bytes())},
                "quest3_partitions": {n: pin(images[n]) for n in ota.raw.DYNAMIC}}
        pins = {f"{group}/partitions/quest_{n}.img": pin(images[n]) for n in ota.raw.DYNAMIC}
        return lock, pins, images

    def test_both_systems_and_rerun(self):
        for group in (ota.Q3, ota.PRO):
            lock, pins, images = self.fixture(group)
            if group == ota.PRO:
                for name in ota.raw.DYNAMIC:
                    (self.blobs / group / "partitions" / f"quest_{name}.img").write_bytes(images[name])
            states = {}
            doc = ota.collect(group, lock, pins, states)
            self.assertEqual(len(doc["members"]), 7)
            self.assertEqual(len(doc["partitions"]), 29 if group == ota.Q3 else 26)
            for row in doc["partitions"]:
                name = row["name"]
                self.assertEqual(row["binding_only"], group == ota.PRO and name in ota.raw.DYNAMIC)
                if name in ota.raw.DYNAMIC:
                    prefix = "quest3_" if group == ota.Q3 else "quest_"
                    path = self.blobs / group / "partitions" / (prefix + name + ".img")
                else:
                    path = self.blobs / group / "partitions" / (name + ".img")
                self.assertEqual(row["path"], ota.relative(path))
                self.assertEqual(path.read_bytes(), images[name])
                self.assertEqual(row["sha256"], pin(images[name])["sha256"])
            again = {}
            self.assertEqual(ota.collect(group, lock, pins, again), doc)
            self.assertEqual(states, again)

    def test_pro_missing_is_not_restored(self):
        lock, pins, _ = self.fixture(ota.PRO)
        with self.assertRaises(FileNotFoundError):
            ota.collect(ota.PRO, lock, pins, {})
        self.assertFalse((self.blobs / ota.PRO / "partitions" / "quest_system.img").exists())

    def test_manifest_inventory_and_conflict(self):
        lock, _, _ = self.fixture(ota.Q3)
        pro, pins, images = self.fixture(ota.PRO)
        lock["originals"].update(pro["originals"])
        for name in ota.raw.DYNAMIC:
            (self.blobs / ota.PRO / "partitions" / f"quest_{name}.img").write_bytes(images[name])
        with patch.object(ota.factory, "factory_lock", return_value=lock), \
                patch.object(ota.factory, "partition_pins", return_value=pins):
            ota.main()
            manifest = ota.LOCAL / "quest-ota-manifest.json"
            doc = json.loads(manifest.read_bytes())
            rows = [row for group in doc["systems"].values()
                    for row in [group["archive"], *group["members"], *group["partitions"]]]
            self.assertEqual(len({row["path"] for row in rows}), 71)
            for row in rows:
                self.assertEqual(pin((ROOT / row["path"]).read_bytes()),
                                 {"sha256": row["sha256"], "bytes": row["bytes"]})
            manifest.write_bytes(b"existing test fixture")
            with self.assertRaises(ValueError):
                ota.main()
            self.assertEqual(manifest.read_bytes(), b"existing test fixture")

    def test_bad_archive_and_dynamic_locks(self):
        lock, pins, _ = self.fixture(ota.Q3)
        archive_pin = next(iter(lock["originals"].values()))
        with patch.dict(archive_pin, sha256="0" * 64):
            with self.assertRaises(ValueError):
                ota.collect(ota.Q3, lock, pins, {})
        self.assertFalse(ota.LOCAL.exists())
        lock["quest3_partitions"]["system"]["sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "lock mismatch"):
            ota.collect(ota.Q3, lock, pins, {})
        self.assertFalse((self.blobs / ota.Q3 / "partitions" / "quest3_system.img").exists())


if __name__ == "__main__":
    unittest.main()
