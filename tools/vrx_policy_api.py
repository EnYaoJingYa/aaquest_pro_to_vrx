"""Assemble the v74 public policy and the Android 11 API required by the S1154 BSP."""
from __future__ import annotations

import hashlib
import re

from vrx_sources import BOARD, PRO, Sources

BASE = "/etc/selinux/"
PUBLIC = BASE + "plat_pub_versioned.cil"
VERSION = BASE + "plat_sepolicy_vers.txt"
CURRENT_MAP = BASE + "mapping/32.0.cil"
MAPPING = BASE + "mapping/30.0.cil"
COUNTS = {"system_ext": 30, "product": 4}


def parse_types(mapping: bytes, partition: str) -> list[str]:
    """Accept only exact version-to-type aliases and their corresponding expansion declarations."""
    expanded, mapped = set(), set()
    for line in mapping.decode("ascii").splitlines():
        match = re.fullmatch(r"\(expandtypeattribute \((vendor_[\w-]+)_30_0\) true\)", line)
        if match and match[1] not in expanded:
            expanded.add(match[1])
            continue
        match = re.fullmatch(r"\(typeattributeset (vendor_[\w-]+)_30_0 \(\1\)\)", line)
        if not match or match[1] in mapped:
            raise ValueError("Unsupported board mapping statement")
        mapped.add(match[1])
    if expanded != mapped or len(mapped) != COUNTS[partition]:
        raise ValueError("Incomplete S1154 mapping: " + partition)
    return sorted(mapped)


def declarations(text: str, kind: str) -> set[str]:
    return set(re.findall(r"(?m)^\(" + kind + r" ([\w-]+)\)$", text))


def names(line: str) -> set[str]:
    return set(re.findall(r"[a-zA-Z_][\w-]*", line))


def platform_api(sources: Sources, platform: str, extension: str) -> tuple[bytes, dict]:
    """Use one complete platform API, including its assertions and versioned public types.

    init selects the two original 32.0 identity maps in system and system_ext.
    Board aliases are carried in the vendor partition only.
    """
    if (sources.read(PRO, "vendor", VERSION).strip() != b"32.0" or
            sources.read(BOARD, "vendor", VERSION).strip() != b"30.0"):
        raise ValueError("Unexpected platform or vendor API")
    public = sources.read(PRO, "vendor", PUBLIC)
    maps = (sources.read(PRO, "system", "/system" + CURRENT_MAP),
            sources.read(PRO, "system_ext", CURRENT_MAP))
    text = public.decode()
    types = declarations(text, "type")
    mapped = set()
    for data in maps:
        mapping = data.decode().strip()
        aliases = re.findall(r"(?m)^\(typeattributeset ([\w-]+)_32_0 \(\1\)\)$", mapping)
        if (mapped.intersection(aliases) or len(set(aliases)) != len(aliases)
                or set(a + "_32_0" for a in aliases) != declarations(mapping, "typeattribute")
                or 3 * len(aliases) != len(mapping.splitlines())):
            raise ValueError("Expected disjoint v74 identity mappings")
        mapped.update(aliases)
    assertions = sum(l.startswith("(neverallow") for l in text.splitlines())
    if (types != mapped or len(types) != 1555 or assertions != 1849
            or types - declarations(platform + extension, "type")):
        raise ValueError("Platform policy and public API disagree")
    # Preserve the complete public file byte for byte, without rewriting any rule.
    result = public if public.endswith(b"\n") else public + b"\n"
    return result, {"platform": "32.0", "vendor": "32.0", "source_vendor": "30.0", "platform_types": len(types),
                    "platform_public_assertions": assertions,
                    "platform_public_sha256": hashlib.sha256(public).hexdigest()}


def exported_properties(public: str, mapping: str) -> tuple[bytes, dict]:
    """Restore owners only on old property types, never on their new 32.0 alias targets."""
    obsolete = {key for key in declarations(mapping, "type") if key.endswith("_prop")}
    groups = {}
    for kind in ("property_type", "system_property_type", "system_public_property_type",
                 "system_restricted_property_type"):
        lists = re.findall(r"(?m)^\(typeattributeset " + kind + r" \(([^()]+)\)\)$", public)
        members = {name for line in lists for name in line.split()}
        groups[kind] = sorted(key for key in obsolete if key + "_30_0" in members)
    if (len(obsolete) != 17 or groups["property_type"] != sorted(obsolete)
            or groups["system_property_type"] != sorted(obsolete)
            or sorted(groups["system_public_property_type"] + groups["system_restricted_property_type"])
            != sorted(obsolete)):
        raise ValueError("Missing or ambiguous public property ownership")
    content = "".join(f"(typeattributeset {kind} ({' '.join(group)}))\n" for kind, group in groups.items())
    return content.encode(), groups


def board_api(sources: Sources) -> tuple[bytes, dict]:
    """Import board declarations and classes. Only the active platform defines platform rules."""
    public = sources.read(BOARD, "vendor", PUBLIC).decode()
    vendor = sources.read(BOARD, "vendor", BASE + "vendor_sepolicy.cil").decode()
    platform = sources.read(PRO, "system", "/system" + BASE + "plat_sepolicy.cil").decode()
    extension = sources.read(PRO, "system_ext", BASE + "system_ext_sepolicy.cil").decode()
    base, report = platform_api(sources, platform, extension)
    compat = sources.read(PRO, "system", "/system" + BASE + "mapping/30.0.cil").decode()
    # The compatibility file itself owns retired AOSP types such as cgroup_bpf.
    known = platform + extension + compat + base.decode()
    local = declarations(public, "type") - declarations(known, "type")
    attrs = declarations(public, "typeattribute") - declarations(known, "typeattribute")
    legacy = {t + "_30_0" for t in local}
    if len(local) != 42 or not legacy <= attrs:
        raise ValueError("Unexpected S1154-specific exported types")

    # Preserve every generated expression referenced by vendor policy. Numbers
    # assigned to base_typeattr are local to the original compiler invocation.
    helpers = {x for x in attrs if x.startswith("base_typeattr_")}
    used = names(vendor) & helpers
    if len(used) != 7:
        raise ValueError("Review S1154 references to public set expressions")
    keep = (attrs - helpers) | used
    board_names = local | legacy | {x for x in keep if not x.endswith("_30_0")}
    rows = []
    roles = set()
    classes = set()
    resolved = set()
    for line in public.splitlines():
        parts = line.split()
        kind, key = parts[0], parts[1].rstrip(")")
        if (kind == "(type" and key in local) or (kind == "(typeattribute" and key in keep):
            rows.append(line)
        elif kind == "(roletype" and names(line) & legacy:
            roles.update(names(line) & legacy)
            rows.append(line)
        elif kind == "(typeattributeset" and key in used:
            if (names(line) & helpers) != {key}:
                raise ValueError("Nested S1154 public set expression")
            resolved.add(key)
            rows.append(line)
        elif kind == "(typeattributeset" and names(line) & legacy:
            if not re.fullmatch(r"\(typeattributeset [\w-]+ \([\w -]+\)\)", line):
                raise ValueError("Non-list S1154 type classification")
            members = sorted(names(line) & legacy)
            classes.add(key)
            rows.append(f"(typeattributeset {key} ({' '.join(members)}))")
        elif kind in ("(allow", "(allowx", "(neverallow", "(neverallowx", "(auditallow", "(dontaudit"):
            if names(line) & board_names:
                raise ValueError("Board-specific rule in legacy public API requires review")
    if roles != legacy or len(classes) != 19 or resolved != used or len(keep) != 1321:
        raise ValueError("Incomplete board API")
    # The board still uses its original type names. Rebind them to the Pro
    # platform using the official mapping, never to a second platform policy.
    original = sources.read(BOARD, "system", "/system" + MAPPING)
    if original != compat.encode():
        raise ValueError("The two 30.0 compatibility maps disagree")
    legacy_maps = [original]
    mappings = {}
    for part in COUNTS:
        fragment = sources.read(BOARD, part, MAPPING)
        mappings[part] = parse_types(fragment, part)
        legacy_maps.append(fragment)
    properties, groups = exported_properties(public, compat)
    if any(not f.startswith((b"(type ", b"(typeattribute ", b"(typeattributeset ", b"(expandtypeattribute "))
           for data in legacy_maps for f in data.splitlines()):
        raise ValueError("Non-mapping rule in board compatibility types")
    result = base + ("\n".join(rows) + "\n").encode() + b"\n".join(legacy_maps) + b"\n" + properties
    report.update(legacy_type_maps=mappings, legacy_property_owners=groups)
    rules = (b"(allow", b"(neverallow", b"(auditallow", b"(dontaudit")
    if [line for line in result.splitlines() if line.startswith(rules)] != [
            line for line in base.splitlines() if line.startswith(rules)]:
        raise ValueError("Board declarations changed public platform rules")
    report.update(board_public_types=sorted(local), board_classes=sorted(classes),
                  board_public_expressions=sorted(used), board_attribute_count=len(keep),
                  installed_sha256=hashlib.sha256(result).hexdigest())
    return result, report
