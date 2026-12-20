"""Execute reviewed offline component builds in fresh, copied dependency roots.

This is an actual build driver, not a full-ROM recipe. No readback/old output is
accepted as input. Publication is intentionally unavailable: a component receipt
cannot establish complete-partition construction or independent acceptance.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import uuid
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CATALOG_PATH = "tests/offline_components/reviewed-inputs.json"
CATALOG_SHA256 = "985d3a3be917c0edcc6e4f5f4562292ea02baf663ccdb0ad19b00a959ca28871"
TARGETS = ("product", "clocks", "controller-session")
REPARSE_POINT = 0x400
ORIGINAL_IMAGES = {
    "inputs/quest_pro_v74/partitions/quest_product.img": "4752ae78d0cf103ad5a2849b26209879cefec362f22d663878832af079fc28da",
    "inputs/quest_pro_v74/partitions/quest_vendor.img": "9566f0befd444d8bfc591d5b40abdee7044fb005d3cd8c9e114ee14599b4fa84",
    "inputs/quest_pro_v74/partitions/quest_system.img": "9ccf2ad1f838e950c539c60f9a520f326d2d44f66fec2bf8628fd023251923bf",
    "inputs/quest_pro_v74/partitions/quest_odm.img": "cdd0593c60aa8a204a27ef3d9a7cdd1baf3e68942230cd8b95d924e638661a7e",
}
BUILDS = {
    "product": {
        "script": "recipes/images/product_b/build_product_b.py",
        "script_sha256": "97e29022c882c53b31afbf84afc7572804e292664ad8f4274ed099d98eb11653",
        "args": ["--source", "inputs/quest_pro_v74/partitions/quest_product.img", "--toolchain", "toolchain/local/ext4",
                 "--ext4-module", "toolchain/local/python-ext4", "--output", "out/product/driver"],
        "receipt": "out/product/driver/result.json", "artifact": "out/product/driver/product.candidate.img",
        "sha256": "6e612ed06b64bc69aaad4215d1fa92888ba2a1d599aecca652d83d37ab44c38d", "bytes": 339931136,
    },
    "clocks": {
        "script": "src/odm/clocks/build_clocks.py",
        "script_sha256": "2d476efb7353c91055e0142f761b59e01e1a133f32c9fa95ccc2683972cb8675",
        "args": ["--run-name", "clocks-local-driver"],
        "receipt": "out/odm/clocks-local-driver/verification.json", "artifact": "out/odm/clocks-local-driver/vrx-clocks-hal",
        "sha256": "49094ba24d4591cbb15a510437d00afa37baca4c7766b5bdcd19b6506857f710", "bytes": 73088,
    },
    "controller-session": {
        "script": "src/odm/controller_session/build_controller_session.py",
        "script_sha256": "25d0df2202cfad76cb9490c32a3ec1404b6329f55a0750026988d7314bb06a83",
        "args": ["--run-name", "controller-session-local-driver"],
        "receipt": "out/odm/controller-session-local-driver/verification.json",
        "artifact": "out/odm/controller-session-local-driver/vrx-controller-session",
        "sha256": "426104b6f468468ed39c135400e58085a0506c7700309117a92abee47cf14cab", "bytes": 593008,
    },
}
FULL_BLOCKERS = [
    "No reviewed complete system/system_ext/odm image recipes; PRODUCT and VENDOR are rebuilt but the other B-slot images are not.",
    "PRODUCT and VENDOR now reproduce their 2026-12-18 B bases, but SYSTEM, SYSTEM_EXT, ODM and the complete package are not yet rebuilt.",
    "No complete source closure for changed XR/APEX or camera modules.",
    "No all-nonuserdata physical partition and A/B/super reconstruction policy.",
    "No independently verified complete original-readback acceptance receipt; base B ranges are insufficient.",
    "Python host is a prerequisite, not a bundled hermetic toolchain.",
]


def digest(path: Path) -> str:
    """Calculate identity without loading an image into memory."""
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(2**20), b""):
            sha.update(chunk)
    return sha.hexdigest()


def relative_path(value: str) -> str:
    """Reject Windows and POSIX escapes, streams and ambiguous path aliases."""
    if not isinstance(value, str) or not value or "\\" in value or ":" in value:
        raise ValueError("Not a canonical project-relative path")
    for part in value.split("/"):
        if (part in ("", ".", "..") or part.endswith((".", " "))
                or re.fullmatch(r"(?i:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?", part)):
            raise ValueError("Ambiguous project-relative path")
    if Path(value).is_absolute():
        raise ValueError("Absolute path rejected")
    return value


def no_links(path: Path) -> None:
    """Reject symlinks/junctions on every existing ancestor, including the root."""
    for item in reversed([path, *path.parents]):
        try:
            info = item.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & REPARSE_POINT:
            raise ValueError(f"Linked path rejected: {item}")


def file_at(root: Path, relative: str) -> Path:
    """Return an existing regular nonlinked file beneath a known root."""
    path = root / relative_path(relative)
    no_links(path)
    if not path.is_file() or not path.resolve().is_relative_to(root.resolve()):
        raise ValueError(f"Missing or unsafe file: {relative}")
    return path


def identity(path: Path) -> dict[str, Any]:
    """Describe an artifact with its actual size and digest."""
    return {"bytes": path.stat().st_size, "sha256": digest(path)}


def write_json(path: Path, data: Any) -> None:
    """Create, never overwrite, one report in a fresh output directory."""
    no_links(path)
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(data, stream, indent=2, sort_keys=True)
        stream.write("\n")


def normalize_lines(data: bytes) -> bytes:
    """Remove only a uniform Git CRLF checkout transform, not mixed line endings."""
    lf = data.replace(b"\r\n", b"\n")
    if b"\r" in lf or (data != lf and data != lf.replace(b"\n", b"\r\n")):
        raise ValueError("Mixed or unsupported text line endings")
    return lf


def reviewed_text(relative: str) -> bool:
    """Allow newline pin recovery only for known, repo-managed recipe/source text."""
    parent, _, name = relative.rpartition("/")
    return parent in ("recipes/images/product_b", "src/odm/clocks", "src/odm/controller_session") and Path(name).suffix in (".py", ".cpp", ".h", ".json")


def stage_bytes(path: Path, row: dict[str, Any]) -> bytes | None:
    """If needed, recover exactly pinned LF/CRLF bytes for reviewed source text."""
    if not reviewed_text(row["path"]) or path.stat().st_size > 1_000_000:
        return None
    lf = normalize_lines(path.read_bytes())
    for candidate in (lf, lf.replace(b"\n", b"\r\n")):
        if len(candidate) == row["bytes"] and hashlib.sha256(candidate).hexdigest() == row["sha256"]:
            return candidate
    return None


def load_catalog(root: Path) -> dict[str, Any]:
    """Validate the reviewed exact copy list, not a caller-provided recipe."""
    path = file_at(root, CATALOG_PATH)
    data = normalize_lines(path.read_bytes())
    if hashlib.sha256(data).hexdigest() != CATALOG_SHA256:
        raise ValueError("Reviewed dependency catalog changed; review is required")
    catalog = json.loads(data.decode("utf-8"))
    if catalog.get("schema") != 1 or set(catalog.get("targets", {})) != set(TARGETS):
        raise ValueError("Invalid target catalog")
    for target, records in catalog["targets"].items():
        seen = set()
        for row in records:
            name = relative_path(row["path"])
            if name.casefold() in seen:
                raise ValueError("Duplicate catalog input")
            seen.add(name.casefold())
            if (not re.fullmatch("[0-9a-f]{64}", row["sha256"])
                    or type(row["bytes"]) is not int or row["bytes"] < 0):
                raise ValueError("Invalid pinned input identity")
            if name.endswith(".img") and ORIGINAL_IMAGES.get(name) != row["sha256"]:
                raise ValueError("Image is not an allowlisted original baseline")
        spec = BUILDS[target]
        script = next((r for r in records if r["path"] == spec["script"]), None)
        if script is None or script["sha256"] != spec["script_sha256"]:
            raise ValueError("Recipe not reviewed")
    return catalog


def make_run(root: Path, run_name: str) -> Path:
    """Create a fresh run only within this driver's assigned output root."""
    if not re.fullmatch(r"run-[a-z0-9-]{1,40}", run_name):
        raise ValueError("Run name must be run-<lowercase letters/digits/hyphens>")
    path = root / "out/independent_build" / run_name
    no_links(path)
    if path.exists():
        raise ValueError("Output exists; choose a fresh run, do not reuse artifacts")
    path.mkdir(parents=True, exist_ok=False)
    return path


def stage_inputs(root: Path, project: Path, records: list[dict[str, Any]]) -> None:
    """Copy pinned inputs into a distinct tree, checking originals and copies."""
    no_links(project)
    project.mkdir(parents=True, exist_ok=False)
    for row in records:
        source = file_at(root, row["path"])
        expected = {"bytes": row["bytes"], "sha256": row["sha256"]}
        source_before = identity(source)
        normalized = stage_bytes(source, row) if source_before != expected else None
        if source_before != expected and normalized is None:
            raise ValueError(f"Original input changed: {row['path']}")
        target = project / row["path"]
        no_links(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as dst:
            if normalized is not None:
                dst.write(normalized)
            else:
                with source.open("rb") as src:
                    for chunk in iter(lambda: src.read(2**20), b""):
                        dst.write(chunk)
        if identity(target) != expected or identity(source) != source_before:
            raise ValueError(f"Input changed during staging: {row['path']}")


def clean_environment(temp: Path) -> dict[str, str]:
    """Keep OS necessities, not compiler/Python/proxy injection variables."""
    temp.mkdir(exist_ok=False)
    env = {key: os.environ[key] for key in ("SystemRoot", "WINDIR", "COMSPEC", "SYSTEMDRIVE") if key in os.environ}
    system = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
    env.update(PATH=str(system), TMP=str(temp), TEMP=str(temp), USERPROFILE=str(temp), HOME=str(temp),
               PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
    return env


def validate_result(project: Path, target: str) -> dict[str, Any]:
    """Require both real artifact bytes and a narrowly scoped recipe receipt."""
    spec = BUILDS[target]
    artifact = file_at(project, spec["artifact"])
    actual = identity(artifact)
    if actual["bytes"] != spec["bytes"] or (target != "product" and actual["sha256"] != spec["sha256"]):
        raise ValueError("Fresh output does not match the reviewed component")
    receipt_path = file_at(project, spec["receipt"])
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    if target == "product":
        valid = (receipt.get("status") == "bounded_recipe_passed_not_v365_release"
                 and receipt.get("candidate_sha256") == actual["sha256"]
                 and receipt.get("reference_compared") is False
                 and receipt.get("originals_unchanged") is True
                 and receipt.get("deployable") is False
                 and receipt.get("exact_v365_match_claimed") is False
                 and receipt.get("e2fsck_exit") == 0)
    else:
        valid = (receipt.get("status") == "byte_exact" and receipt.get("device_run") is False
                 and receipt.get("sha256") == actual["sha256"] and receipt.get("bytes") == actual["bytes"])
    if not valid:
        raise ValueError("Invalid or overclaiming component receipt")
    return {"artifact": spec["artifact"], **actual, "recipe_receipt": spec["receipt"],
            "receipt_sha256": digest(receipt_path), "full_partition_verified": False,
            "independent_acceptance": False}


def build_target(root: Path, run: Path, target: str, records: list[dict[str, Any]]) -> dict[str, Any]:
    """Stage and execute one fixed reviewed recipe; never reuse existing output."""
    lane = run / target
    project = lane / "project"
    result: dict[str, Any] = {"target": target, "status": "failed", "full_partition_verified": False}
    try:
        stage_inputs(root, project, records)
        write_json(lane / "staged-inputs.json", {"inputs": records})
        spec = BUILDS[target]
        command = [sys.executable, "-I", "-B", "-u", str(project / spec["script"]), *spec["args"]]
        result["command"] = command
        environment = clean_environment(lane / "temp")
        with (lane / "stdout.log").open("xb") as out, (lane / "stderr.log").open("xb") as err:
            process = subprocess.run(command, cwd=project, env=environment, stdin=subprocess.DEVNULL,
                                     stdout=out, stderr=err, check=False, timeout=900)
        result["exit_code"] = process.returncode
        if process.returncode != 0:
            raise RuntimeError(f"Recipe returned {process.returncode}; see stderr.log")
        for row in records:
            if identity(file_at(project, row["path"])) != {"sha256": row["sha256"], "bytes": row["bytes"]}:
                raise ValueError(f"Staged input mutated: {row['path']}")
        result.update(validate_result(project, target))
        result["status"] = "component_build_passed_not_release"
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    lane.mkdir(parents=True, exist_ok=True)
    write_json(lane / "driver-result.json", result)
    return result


def outcome(mode: str, results: list[dict[str, Any]]) -> tuple[str, int]:
    """Never promote component success to full-image/release acceptance."""
    if not results or any(row["status"] != "component_build_passed_not_release" for row in results):
        return "component_build_failed", 1
    return ("components_built_full_build_blocked", 2) if mode == "full" else ("components_built_not_release", 0)


def main(argv: list[str] | None = None) -> int:
    """Run the build entry point; default mode truthfully fails the full target."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("full", "components"), default="full")
    parser.add_argument("--targets", nargs="+", choices=TARGETS, default=list(TARGETS))
    parser.add_argument("--run-name", default="run-" + uuid.uuid4().hex[:12])
    args = parser.parse_args(argv)
    try:
        if len(args.targets) != len(set(args.targets)):
            raise ValueError("Duplicate targets rejected")
        if sys.version_info[:2] != (3, 10) or sys.platform != "win32" or sys.maxsize <= 2**32:
            raise ValueError("Reviewed component tools require Windows x64 Python 3.10")
        no_links(ROOT)
        catalog = load_catalog(ROOT)
        run = make_run(ROOT, args.run_name)
        results = [build_target(ROOT, run, name, catalog["targets"][name]) for name in args.targets]
        status, code = outcome(args.mode, results)
        report = {"schema": 1, "status": status, "mode": args.mode, "exit_code": code,
                  "results": results, "build_driver_sha256": digest(Path(__file__)),
                  "reviewed_catalog_sha256": CATALOG_SHA256,
                  "host_python": {"version": sys.version, **identity(Path(sys.executable))},
                  "source_dependency_isolation": "copied_allowlist_into_fresh_distinct_roots",
                  "os_sandbox_enforced_by_driver": False, "readback_used_as_build_input": False,
                  "full_build_blockers": FULL_BLOCKERS, "full_release_ready": False,
                  "publish_supported": False, "independent_acceptance": False,
                  "package_created": False, "device_access": False}
        write_json(run / "result.json", report)
        print(json.dumps({"status": status, "receipt": str(run / "result.json"),
                          "full_release_ready": False, "exit_code": code}))
        return code
    except (OSError, ValueError) as exc:
        print(json.dumps({"status": "driver_rejected", "error": str(exc), "full_release_ready": False}))
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
