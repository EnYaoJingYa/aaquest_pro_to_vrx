"""Read-only V365 gate for pinned, per-image dependency declarations."""
from __future__ import annotations

import argparse
import json
import re
import stat
from pathlib import Path
from typing import Any

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_package_images import PARTITIONS, _hash_file, _unique_object, verify_images

ROOT = Path(__file__).resolve().parents[2]
ORIGINAL_ROOTS = {
    "quest_pro_v74_stock": "inputs/quest_pro_v74/partitions/",
    "vrx_1154_extracted": "inputs/vrx_1154/partitions/",
}
SOURCE_ROOTS = ("src/", "recipes/", "tools/")
SOURCE_EXTENSIONS = {
    ".aidl", ".asm", ".bp", ".c", ".cc", ".cfg", ".cmake", ".conf", ".cpp",
    ".cxx", ".diff", ".fbs", ".h", ".hpp", ".hxx", ".ini", ".java", ".json",
    ".kt", ".lds", ".mk", ".patch", ".proto", ".ps1", ".py", ".rc", ".rs",
    ".s", ".sh", ".toml", ".txt", ".xml", ".yaml", ".yml",
}
REPARSE_POINT = 0x400


def _document(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8-sig") as stream:
        value = json.load(stream, object_pairs_hook=_unique_object)
    if (not isinstance(value, dict) or type(value.get("schema")) is not int
            or value["schema"] != 1 or value.get("target") != "V365"):
        raise ValueError("Expected schema 1 and target V365")
    return value


def _relative(value: Any) -> str:
    """Restrict paths to project-relative canonical names on Windows and POSIX."""
    if not isinstance(value, str):
        raise ValueError("Path must be a relative string")
    for part in value.split("/"):
        if (not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", part)
                or part.endswith(".")
                or re.fullmatch(r"(?i:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])", part.split(".")[0])):
            raise ValueError(f"Non-canonical project path: {value!r}")
    return value


def _regular_path(root: Path, path: str) -> Path:
    """Reject linked files and parent junctions without following them."""
    here = root
    parts = _relative(path).split("/")
    for index, part in enumerate(parts):
        here = here / part
        item = here.lstat()
        if stat.S_ISLNK(item.st_mode) or getattr(item, "st_file_attributes", 0) & REPARSE_POINT:
            raise ValueError(f"Linked path not accepted: {path}")
        expect = stat.S_ISREG if index == len(parts) - 1 else stat.S_ISDIR
        if not expect(item.st_mode):
            raise ValueError(f"Non-regular dependency path: {path}")
    return here


def _identity(record: Any) -> tuple[str, int]:
    if not isinstance(record, dict):
        raise ValueError("Expected file identity object")
    digest, size = record.get("sha256"), record.get("bytes")
    if not isinstance(digest, str) or re.fullmatch(r"[0-9a-fA-F]{64}", digest) is None:
        raise ValueError("Invalid SHA-256")
    if type(size) is not int or size <= 0:
        raise ValueError("Invalid byte length")
    return digest.lower(), size


def _path_map(rows: Any, fields: set[str]) -> dict[str, dict[str, Any]]:
    if not isinstance(rows, list) or not rows:
        raise ValueError("Expected a nonempty file identity list")
    result: dict[str, dict[str, Any]] = {}
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != fields:
            raise ValueError(f"Expected fields: {sorted(fields)}")
        path = _relative(row["path"])
        _identity(row)
        if path.casefold() in seen:
            raise ValueError(f"Duplicate dependency path: {path}")
        seen.add(path.casefold())
        result[path] = row
    return result


def _image_map(doc: dict[str, Any]) -> dict[str, dict[str, Any]]:
    images = doc.get("images")
    if (not isinstance(images, dict) or set(images) != set(PARTITIONS)
            or any(not isinstance(record, dict) for record in images.values())):
        raise ValueError("Exactly five per-image records are required")
    return images


def _references(images_report: dict[str, Any]) -> set[str]:
    """Collect known historical image identities, even when outputs are missing."""
    refs = {row["expected_sha256"] for row in images_report["images"].values()}
    if len(images_report["images"]) != len(PARTITIONS):
        raise ValueError("Historical manifest invalid; cannot screen known V365 bytes")
    return refs


def _expected_dependencies(
    policy: dict[str, Any], lock: dict[str, Any], reference_hashes: set[str]
) -> dict[str, dict[str, tuple[str, int]]]:
    """Resolve the verifier-owned per-image policy against pinned inputs and sources."""
    if set(policy) != {"schema", "target", "images", "source_files"}:
        raise ValueError("Unexpected dependency policy fields")
    lock_rows = _path_map(lock.get("items"), {"path", "bytes", "sha256", "kind"})
    sources = _path_map(policy.get("source_files"), {"path", "bytes", "sha256"})
    for path in sources:
        if not path.startswith(SOURCE_ROOTS) or Path(path).suffix.lower() not in SOURCE_EXTENSIONS:
            raise ValueError(f"Not a permitted project source path: {path}")
    expected: dict[str, dict[str, tuple[str, int]]] = {}
    for name, requirement in _image_map(policy).items():
        if set(requirement) != {"originals", "sources", "tools"}:
            raise ValueError(f"{name}: originals, sources, tools required")
        expected[name] = {}
        seen: set[str] = set()
        for category, names in requirement.items():
            if not isinstance(names, list) or not names:
                raise ValueError(f"{name}: empty {category}")
            for value in names:
                path = _relative(value)
                if path.casefold() in seen:
                    raise ValueError(f"{name}: duplicate policy dependency {path}")
                seen.add(path.casefold())
                pinned = (sources if category == "sources" else lock_rows).get(path)
                if pinned is None:
                    raise ValueError(f"{name}: dependency not pinned: {path}")
                if category == "originals":
                    kind = pinned.get("kind")
                    prefix = ORIGINAL_ROOTS.get(kind) if isinstance(kind, str) else None
                    if prefix is None or not path.startswith(prefix) or not path.endswith(".img"):
                        raise ValueError(f"{name}: non-original dependency: {path}")
                elif category == "tools" and (
                    pinned.get("kind") != "offline_tool" or not path.startswith("toolchain/local/")
                ):
                    raise ValueError(f"{name}: non-tool dependency: {path}")
                identity = _identity(pinned)
                if identity[0] in reference_hashes:
                    raise ValueError(f"{name}: historical V365 bytes cannot be pinned as input: {path}")
                expected[name][path] = identity
    return expected


def verify_build_metadata(root: Path, build_metadata: Path, output_dir: Path) -> dict[str, Any]:
    """Validate an untrusted declaration against independent repo policy and actual file bytes."""
    root = root.resolve()
    images_report = verify_images(root / "manifests" / "images-v365.json", output_dir)
    result: dict[str, Any] = {
        "schema_version": 1,
        "target": "V365",
        "status": "rejected",
        "declared_dependency_metadata_verified": False,
        "historical_byte_match": images_report["historical_byte_match"],
        "fresh_source_build_verified": False,
        "factory_to_v365_install_verified": False,
        "on_device_state": "unknown_not_read",
        "complete_delivery_verified": False,
        "limitations": [
            "The lock, source pins, and required sets must be trusted independently of the build.",
            "This check validates declared dependencies, not what the builder actually read or executed.",
            "Undeclared inputs and a dishonest build script or receipt require independent process isolation/observation.",
        ],
        "artifact_check": images_report,
        "images": {},
        "errors": [],
    }
    try:
        references = _references(images_report)
        policy = _document(_regular_path(root, "manifests/dependencies-v365.json"))
        lock = _document(_regular_path(root, "manifests/local-inputs.lock.json"))
        expected = _expected_dependencies(policy, lock, references)
        document = _document(build_metadata)
        if set(document) != {"schema", "target", "images"}:
            raise ValueError("Unexpected build metadata fields")
        declared = _image_map(document)
    except (OSError, ValueError, TypeError) as exc:
        result["errors"].append(f"metadata_or_policy_invalid: {exc}")
        return result

    checked: dict[str, tuple[str, int, bool]] = {}
    for name in PARTITIONS:
        report: dict[str, Any] = {"pass": False, "checked_dependencies": 0, "errors": []}
        result["images"][name] = report
        try:
            record = declared[name]
            if set(record) != {"inputs", "output"}:
                raise ValueError("Exactly inputs and output are required")
            inputs = _path_map(record["inputs"], {"path", "bytes", "sha256"})
            # Screen hashes even when the path is outside the approved set.
            for path, item in inputs.items():
                if _identity(item)[0] in references:
                    raise ValueError(f"historical_v365_as_input: {path}")
            if set(inputs) != set(expected[name]):
                missing = sorted(set(expected[name]) - set(inputs))
                unexpected = sorted(set(inputs) - set(expected[name]))
                raise ValueError(f"dependency_set_mismatch: missing={missing}, unexpected={unexpected}")
            for path, item in inputs.items():
                wanted = expected[name][path]
                if _identity(item) != wanted:
                    raise ValueError(f"declared_pin_mismatch: {path}")
                if path not in checked:
                    checked[path] = _hash_file(_regular_path(root, path))
                digest, size, stable = checked[path]
                if not stable or (digest, size) != wanted:
                    raise ValueError(f"actual_pin_mismatch: {path}")
                report["checked_dependencies"] += 1
            output = record["output"]
            if not isinstance(output, dict) or set(output) != {"sha256", "bytes"}:
                raise ValueError("Expected output sha256 and bytes only")
            output_record = images_report["images"][name]
            actual = (output_record.get("actual_sha256"), output_record.get("actual_size_bytes"))
            if _identity(output) != actual or "file_changed_during_read" in output_record["errors"]:
                raise ValueError("missing_output_or_declared_output_mismatch")
        except (OSError, ValueError, TypeError) as exc:
            report["errors"].append(str(exc))
        report["pass"] = not report["errors"]

    passed = all(result["images"][name]["pass"] for name in PARTITIONS)
    result["declared_dependency_metadata_verified"] = passed
    if passed and result["historical_byte_match"]:
        result["status"] = "metadata_and_bytes_match_only"
    else:
        if not passed:
            result["errors"].append("one_or_more_dependency_metadata_checks_failed")
        if not result["historical_byte_match"]:
            result["errors"].append("one_or_more_historical_image_checks_failed")
    return result


def main(argv: list[str] | None = None) -> int:
    """Exit on the requested metadata-only or strict release check."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--metadata", type=Path, required=True)
    parser.add_argument("--images-dir", type=Path, required=True)
    parser.add_argument(
        "--require-release-verified",
        action="store_true",
        help="Fail unless both independent source-build and complete delivery verifications are true.",
    )
    args = parser.parse_args(argv)
    report = verify_build_metadata(ROOT, args.metadata, args.images_dir)
    passed = report["status"] == "metadata_and_bytes_match_only"
    if args.require_release_verified:
        requirements = ("fresh_source_build_verified", "complete_delivery_verified")
        unverified = [name for name in requirements if report.get(name) is not True]
        report["release_verification_required"] = True
        report["unverified_release_requirements"] = unverified
        passed = passed and not unverified
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
