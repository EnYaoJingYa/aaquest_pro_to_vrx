"""Keep one successful output per build target. Never discover victims by age."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


# Only directories produced by the driver. Paths never come from a receipt.
OUTPUTS = {
    "firmware": "firmware/{}",
    "super": "firmware/{}",
    "product-b": "product/source-{}",
    "vendor-b": "vendor_b/source-{}",
    "system-b": "system_b/source-{}",
    "system-ext-b": "system_ext_b/source-{}",
    "odm-b": "odm_b/source-{}",
    "system-base": "system_base/source-{}",
    "system-services-jar": "system_services_jar/source-{}",
    "system-art": "system_art/source-{}",
    "odm-xr-apex": "odm_apex/source-{}",
    "odm-clocks": "odm/clocks-local-{}",
    "odm-controller-session": "odm/controller-session-local-{}",
    "odm-head-helper": "odm/head-{}",
    "controller-registered": "system_ext/controller-aligned-{}",
    "camera-from-persist": "camera/aaquest_camera_{}",
    "camera-core": "camera_core_recovery/core-{}",
    "camera-catalog": "system_recovery/camera_catalog/catalog-{}",
    "camera-backend-independent": "camera_backend/independent-{}",
    "display-check": "system_vendor_rebuild/display-check-{}",
    "space-bridge-local": "system_recovery/space-bridge-{}",
    "imu-library": "system_recovery/imu/lib-{}",
    "imu-service": "system_recovery/imu/service-{}",
    "imu-rc": "system_recovery/imu_service_rc/rc-{}",
    "system-vndk": "system_vndk/{}",
    "system-composer": "system_composer/{}",
    "system-overlay": "system_overlay/{}",
    "vendor-multimedia": "vendor-multimedia-{}",
}


def slots(lanes: list[str], image: str | None) -> set[str]:
    """Unify full/stock builds and A/B aliases for single logical exports."""
    names = {"firmware-stock": "firmware", "super-a": "super", "super-b": "super"}
    result = {names.get(lane, lane) for lane in lanes}
    if image:
        if not re.fullmatch(r"[a-z0-9_-]+\.img", image):
            raise ValueError("Invalid image name")
        result.add("image:" + re.sub(r"^(system|system_ext|vendor|product|odm)_[ab]\.img$", r"\1.img", image))
    return result


def directories(out: Path, runs: dict[str, str]) -> set[Path]:
    """Recompute the allowed locations and retain the current SYSTEM_EXT dependencies."""
    paths = set()
    for lane, tag in runs.items():
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,20}", tag) or Path(tag).is_reserved():
            raise ValueError("Invalid build tag")
        paths.add(out / "source_build" / tag)
        if lane in OUTPUTS:
            paths.add(out / OUTPUTS[lane].format(tag))
        if lane.startswith("image:"):
            paths.add(out / "images" / tag)
        if lane == "camera-from-persist":
            paths.add(out / "camera" / ("stage-aaquest_camera_" + tag))
        if lane == "system-ext-b":
            for dep in ("system-art", "camera-from-persist", "controller-registered",
                        "imu-library", "imu-service", "imu-rc"):
                paths.add(out / OUTPUTS[dep].format(tag))
        if lane == "odm-b":
            dest = out / OUTPUTS[lane].format(tag)
            token = hashlib.sha256(str(dest).encode("utf-8")).hexdigest()[:10]
            paths.add(out / "odm_apex" / ("odm-b-" + token))
            for name in ("odm-clocks", "odm-controller-session", "odm-head-helper"):
                paths.add(out / OUTPUTS[name].format("b-" + token))
    return paths


def check_path(out: Path, path: Path) -> None:
    """Check each ancestor before touching it, including Windows junctions."""
    current = out
    for part in ("", *path.relative_to(out).parts):
        current = current / part
        if os.path.lexists(current):
            info = current.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                raise ValueError(f"Linked build path refused: {current}")
    if path.resolve() != path:
        raise ValueError(f"Non-canonical output: {path}")


def retire(out: Path, old: dict[str, str], live: dict[str, str]) -> None:
    """Remove only superseded driver-owned directories, never an entire out tree."""
    for path in sorted(directories(out, old) - directories(out, live)):
        check_path(out, path)
        if not path.exists():
            continue
        if not path.is_dir() or path == out:
            raise ValueError(f"Invalid build directory: {path}")
        for parent, dirs, files in os.walk(path):
            for name in dirs + files:
                entry = Path(parent) / name
                if entry.is_symlink() or getattr(entry.lstat(), "st_file_attributes", 0) & 0x400:
                    raise ValueError(f"Linked output refused: {entry}")
        shutil.rmtree(path)


def save(index: Path, current: dict[str, str], retiring: dict[str, str]) -> None:
    """Replace the publication record atomically, including unfinished cleanup."""
    with tempfile.NamedTemporaryFile(dir=index.parent, mode="w", delete=False) as stream:
        json.dump({"latest": current, "retiring": retiring}, stream, indent=2, sort_keys=True)
    os.replace(stream.name, index)


@contextmanager
def exclusive(out: Path) -> Iterator[None]:
    lock = out / ".build.lock"
    check_path(out, lock)
    out.mkdir(exist_ok=True)
    with lock.open("a+b") as stream:
        if os.name == "nt":
            import msvcrt
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


@contextmanager
def publication(root: Path, tag: str, lanes: list[str], image: str | None) -> Iterator[None]:
    """Publish only after all recipes, exports and the receipt succeed."""
    out = root / "out"
    index = out / "latest.json"
    new = dict.fromkeys(slots(lanes, image), tag)
    with exclusive(out):
        check_path(out, index)
        state = json.loads(index.read_bytes()) if index.exists() else {"latest": {}, "retiring": {}}
        old = state["latest"]
        retire(out, state["retiring"], old)
        for path in directories(out, new):
            check_path(out, path)
            if path.exists():
                raise ValueError(f"Build output already exists: {path}")
        save(index, old, new)
        try:
            yield
            current = old | new
            for lane in ("product-b", "system-b", "system-ext-b", "vendor-b", "odm-b"):
                export = "image:" + lane[:-2].replace("-", "_") + ".img"
                if lane in new and export not in new:
                    current.pop(export, None)
            save(index, current, old)
        except BaseException:
            retire(out, new, old)
            save(index, old, {})
            raise
        retire(out, old, current)
        save(index, current, {})
