"""Read firmware inputs directly from pinned ext4 images."""

from __future__ import annotations

import hashlib
import json
from contextlib import ExitStack
from pathlib import Path

import verify_factory_inputs as factory
from ext4 import Volume

ROOT = factory.ROOT
PRO = "quest_pro_v74"
BOARD = "vrx_1154"
VNDK_HEADERS = "dependencies/toolchains/aosp_vndk31_headers_2df3781.tar.gz"
Q2 = "quest2_v74"
Q3 = "quest3_v74"


def machine() -> dict:
    """Return the single board definition shared by inspection and assembly."""
    config = json.loads((ROOT / "device/vrx.json").read_bytes(), object_pairs_hook=factory.unique_fields)
    if (config["platform"], config["board"], config["slot"]) != (PRO, BOARD, "b"):
        raise ValueError("Unsupported target")
    if config["controller"]["firmware"] != "lenovo_existing_only":
        raise ValueError("Changing controller firmware is outside this target")
    return config


class Sources(ExitStack):
    """Validate each input once and keep its descriptor open for all consumers."""

    def __init__(self) -> None:
        super().__init__()
        self.pins, originals, apex = factory.all_pins()
        self.pins[factory.APEX] = apex
        self.pins.update(originals)
        self.pins.update({f"{BOARD}/partitions/{name}.img": pin
                          for name, pin in factory.stock_firmware().items()})
        self.pins[VNDK_HEADERS] = {
            "bytes": 6261357, "sha256": "0e8fd006ebc7ef474954a16554e04070dd8159c5ed50f4a8d3b2f78e8239e8ab",
        }
        self.paths = {}
        self.volumes = {}
        self.evidence = {}

    def source(self, name: str) -> Path:
        """Verify a project-local source against its input lock."""
        path = factory.BLOBS / name
        if name not in self.paths:
            self.paths[name] = factory.verify_file(path, self.pins[name])
        if factory.stamp(path) != self.paths[name]:
            raise ValueError(f"Input changed: {name}")
        return path

    def image(self, system: str, partition: str) -> Path:
        """Resolve only known source partition names."""
        if system == BOARD:
            return self.source(f"{system}/partitions/vrx_{partition}_b.img")
        return self.source(factory.quest_partition(system, partition))

    def volume(self, system: str, partition: str) -> Volume:
        """Open a checked read-only image."""
        key = system, partition
        if key not in self.volumes:
            path = self.image(*key)
            self.volumes[key] = Volume(self.enter_context(path.open("rb")))
        return self.volumes[key]

    def read(self, system: str, partition: str, path: str) -> bytes:
        """Read an original file and retain its exact provenance."""
        with self.volume(system, partition).inode_at(path).open() as stream:
            data = stream.read()
        self.evidence[f"{system}/{partition}{path}"] = hashlib.sha256(data).hexdigest()
        return data

    def report(self) -> dict:
        """Fail if any source was replaced while preparing the result."""
        for name in self.paths:
            self.source(name)
        return {"source_sha256": {k: self.pins[k]["sha256"] for k in self.paths},
                "member_sha256": self.evidence}
