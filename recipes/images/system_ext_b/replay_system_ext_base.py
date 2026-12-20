"""Reproduce V2, V3 and V4 in one disposable workspace from the two factory partitions."""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
TOOLS = ROOT / "toolchain/local/ext4"
READER = ROOT / "toolchain/local/python-ext4"
QUEST = ROOT / "inputs/quest_pro_v74/partitions/quest_system_ext.img"
VRX = ROOT / "inputs/vrx_1154/partitions/vrx_system_ext_b.img"
QUEST_SHA = "ff249729db14b2014688ee3431df3289028ffaef16ed1a74d557926cb80eea4b"
sys.path[:0] = [str(HERE.parent / "system_base"), str(READER)]
import build_system_base as base
from ext4 import Volume

MANIFEST = "/etc/vintf/manifest.xml"
CAC = b"    setprop ro.surface_flinger.has_writeback_dpu_cac "
VNDK30 = b"    <vendor-ndk>\n        <version>30</version>\n    </vendor-ndk>\n"


@dataclass(frozen=True)
class Stage:
    version: str
    path: str
    file: str
    epoch: int
    command_sha: str
    member_sha: str
    image_sha: str


# The historical close time equals the new inode time in each of these three builds.
STAGES = (
    Stage("V2", "/etc/build.prop", "system_ext_build.prop", 1794838212,
          "780c96f93f16967ad2381a4c90f6232b708b8da91ccddbec820556681014e437",
          "9b6c1ca0b86c02c2502952d3227c71d0ee3bdd8e3d258ddff4ccede346334375",
          "f4fd9e5cd7ea97a7b540520d56a966db3e5005667a4ae9456b3f4d4b9b8b6172"),
    Stage("V3", "/etc/init/vendor.oculus.hardware.composer-service.rc", "composer.rc", 1794838604,
          "efa563e57fcea8b0e3af35aa4ef2c9f6acef566bab59fbb0b22db21b583e7f4e",
          "4302a84149ca59d880af9de87be15ef5e25c1a2a1350e7f58ab488ab2c596cd0",
          "d83c78883252b372d89ccffe34391cc09f95e125270b7a6778a22f11ab4f93df"),
    Stage("V4", MANIFEST, "manifest.xml", 1794838819,
          "76da58df3dde0f831ee9d3a8381b0ffbef6b68494bd2ab7fe0c9532ca7b81d92",
          "9ee3fa81b1bebf5c7370071be3c08c03c0b014bc1bcee2d52586e199babd8f5e",
          "0a08731fc7317ff6b3b2c2f243cf60fe47764a35380e9c55387bbee5e588b525"),
)


def patch(stage: Stage, source: bytes, declaration: bytes) -> bytes:
    """Apply only the one operation authorized by the original script and build receipt."""
    if stage.version == "V2":
        before, after = b"\npersist.sys.usb.config=none\n", b"\npersist.sys.usb.config=adb\n"
    elif stage.version == "V3":
        before, after = CAC + b"1\n", CAC + b"0\n"
    elif stage.version == "V4":
        base.require(declaration.count(VNDK30) == 1 and VNDK30 not in source, "VNDK 30 source")
        start = declaration.index(VNDK30)
        before = b"</manifest>\n"
        after = declaration[start:start + len(VNDK30)] + before
    else:
        raise ValueError("Unknown base operation")
    base.require(source.count(before) == 1, "Unexpected factory file " + stage.path)
    data = source.replace(before, after)
    base.require(hashlib.sha256(data).hexdigest() == stage.member_sha, "Wrong base member " + stage.path)
    return data


def commands(stage: Stage, attrs: tuple) -> str:
    uid, gid, mode, labels = attrs
    base.require(labels == {"security.selinux": b"u:object_r:system_file:s0\0"}, "Wrong label")
    parent, filename = stage.path.rsplit("/", 1)
    lines = [
        "rm " + stage.path, "cd " + parent, f"write {stage.file} {filename}",
        f"set_inode_field {stage.path} uid {uid}", f"set_inode_field {stage.path} gid {gid}",
        f"set_inode_field {stage.path} mode 0{mode:o}",
        f"ea_set -f {stage.file}.security.selinux {stage.path} security.selinux",
    ]
    text = "\n".join(lines) + "\n"
    base.require(hashlib.sha256(text.encode()).hexdigest() == stage.command_sha, "Debugfs operation drift")
    clock = datetime.fromtimestamp(stage.epoch, timezone.utc).strftime("%Y%m%d%H%M%S")
    return f"set_current_time {clock}\n" + text


def replay(work: Path) -> tuple[Path, list[dict]]:
    """Only the working partition survives between stages. Never read an earlier build."""
    for name, digest in base.TOOLS.items():
        base.require(base.sha256(TOOLS / name) == digest, "Unverified tool " + name)
    base.require(base.ext4_fingerprint(READER) == base.EXT4_PY_SHA, "Wrong ext4 reader")
    base.require(base.sha256(QUEST) == QUEST_SHA, "Unexpected Quest SYSTEM_EXT")
    base.require(base.sha256(VRX) == base.VRX_SYSTEM_EXT_SHA, "Unexpected VRX SYSTEM_EXT")
    with VRX.open("rb") as f:
        manifest = Volume(f).inode_at(MANIFEST).open().read()
    image = work / "system_ext.img"
    with QUEST.open("rb") as src, image.open("xb") as dst:
        shutil.copyfileobj(src, dst, 4 << 20)
    results = []
    for stage in STAGES:
        with image.open("rb") as f:
            volume = Volume(f)
            data = patch(stage, volume.inode_at(stage.path).open().read(), manifest)
            attrs = base.inode_attrs(volume, stage.path)
        with tempfile.TemporaryDirectory(dir=work) as name:
            tmp = Path(name)
            (tmp / stage.file).write_bytes(data)
            (tmp / (stage.file + ".security.selinux")).write_bytes(attrs[3]["security.selinux"])
            (tmp / "debugfs.txt").write_text(commands(stage, attrs), encoding="ascii")
            rc = base.run_tool([str(TOOLS / "debugfs.exe"), "-w", "-f", "debugfs.txt", "../" + image.name],
                               tmp / "write.log", cwd=tmp)
            base.require(rc == 0, "debugfs failed")
            fsck = base.run_tool([str(TOOLS / "e2fsck.exe"), "-fn", "../" + image.name], tmp / "check.log", cwd=tmp)
            base.require(fsck == 0, f"Filesystem check failed at {stage.version}: {fsck}")
        digest = base.sha256(image)
        base.require(digest == stage.image_sha, f"Image mismatch at {stage.version}: {digest}")
        results.append({"version": stage.version, "sha256": digest, "debugfs": rc, "e2fsck": fsck})
    return image, results


def main() -> None:
    with tempfile.TemporaryDirectory(dir=ROOT / "out") as name:
        _, stages = replay(Path(name))
    print(json.dumps({"stages": stages, "complete_image": False, "retained_outputs": []}))


if __name__ == "__main__":
    main()
