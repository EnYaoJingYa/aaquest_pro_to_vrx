"""Build a local Quest v74 system image using the VRX standard display HAL."""

import argparse
import base64
import io
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
from xml.etree import ElementTree
from zipfile import ZipFile

from audit_boot import Volume, file_bytes, list_dir
from stage_xr_inputs import HERE, copy_extent, protobuf, sha256


MATRIX = "/system/etc/vintf/compatibility_matrix.device.xml"
STANDARD = "android.hardware.graphics.composer"
PRIVATE = "vendor.qti.hardware.display.composer"
VNDK_DEST = "/system/apex/com.android.vndk.v30.apex"
VNDK_TEMPLATE = "/system/apex/com.android.vndk.current.apex"
VRX_VNDK = "/apex/com.android.vndk.v30"
BUILD_PROP = "/system/build.prop"
ADB_KEYS = "/adb_keys"
ADB_KEYS_ATTRS = (0, 0, 0o100644, {"security.selinux": b"u:object_r:adb_keys_file:s0\0"})
SECONDARY_BUILD_PROP = "/etc/build.prop"
POLICY = "/system/etc/selinux/plat_sepolicy.cil"
ADBD_APEX = "/system/apex/com.android.adbd.apex"
OPEN_DEV_CIL = HERE.parents[2] / "src/system/adbd_open_dev.cil"
ORIGINAL_ADBD_NEVERALLOW = b"(neverallow adbd domain (process (dyntransition)))\n"
ADB_MODES = ("open-dev", "secure")


def adapt_matrix(data):
    parser = ElementTree.XMLParser(target=ElementTree.TreeBuilder(insert_comments=True))
    root = ElementTree.fromstring(data, parser=parser)
    private = [h for h in root.findall("hal") if h.findtext("name") == PRIVATE]
    if len(private) != 1 or private[0].findtext("version") != "3.0":
        raise ValueError("Expected the Quest v74 private Composer 3.0 contract")
    if private[0].get("optional") != "false":
        raise ValueError("Unexpected Composer requirement in input")
    if any(h.findtext("name") == STANDARD for h in root.findall("hal")):
        raise ValueError("Device matrix already declares the standard Composer")
    private[0].set("optional", "true")
    hal = ElementTree.SubElement(root, "hal", format="hidl", optional="false")
    ElementTree.SubElement(hal, "name").text = STANDARD
    ElementTree.SubElement(hal, "version").text = "2.3"
    iface = ElementTree.SubElement(hal, "interface")
    ElementTree.SubElement(iface, "name").text = "IComposer"
    ElementTree.SubElement(iface, "instance").text = "default"
    ElementTree.indent(root, space="    ")
    return ElementTree.tostring(root, encoding="utf-8", xml_declaration=True) + b"\n"


def metadata(inode):
    return inode.i_uid, inode.i_gid, inode.i_mode.value, dict(inode.xattrs)


def run(tool, work, *args):
    completed = subprocess.run([str(tool), *args], cwd=work, check=False,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               text=True, errors="replace")
    if completed.stdout:
        print(completed.stdout.rstrip(), flush=True)
    completed.check_returncode()


def install_commands(batch, source, dest, attrs):
    uid, gid, mode, xattrs = attrs
    location = PurePosixPath(dest)
    batch.extend([
        f"cd {location.parent}",
        f"write {source.name} {location.name}",
        f"set_inode_field {dest} uid {uid}",
        f"set_inode_field {dest} gid {gid}",
        f"set_inode_field {dest} mode 0{mode:o}",
    ])
    for key, value in sorted(xattrs.items()):
        if not re.fullmatch(r"[a-zA-Z0-9_.-]+", key):
            raise ValueError(f"Unsupported xattr {key}")
        sidecar = source.with_name(source.name + "." + key)
        sidecar.write_bytes(value)
        batch.append(f"ea_set -f {sidecar.name} {dest} {key}")


def verify_vndk(path, stock_system_ext):
    """Compare the archive's exposed VNDK library names against stock 1154."""
    with ZipFile(path) as package:
        if protobuf(package.read("apex_manifest.pb"))[1] != [b"com.android.vndk.v30"]:
            raise ValueError("Input package is not VNDK 30")
        if not {"apex_payload.img", "apex_pubkey"}.issubset(package.namelist()):
            raise ValueError("Expected a packaged VNDK APEX")
        with io.BufferedReader(io.BytesIO(package.read("apex_payload.img"))) as payload, \
                stock_system_ext.open("rb") as stock:
            source, expected = Volume(payload), Volume(stock)
            libraries = {}
            for arch in ("lib", "lib64"):
                stock_names = set(list_dir(expected, f"{VRX_VNDK}/{arch}"))
                added_names = set(list_dir(source, f"/{arch}"))
                libraries[arch] = {
                    "stock_entries": len(stock_names),
                    "candidate_entries": len(added_names),
                    "missing": sorted(stock_names - added_names),
                }
                if not stock_names or not added_names:
                    raise ValueError(f"Failed to locate expected VNDK {arch} directory")
    return libraries


def read_adb_public_key(path):
    fields = path.read_bytes().strip().split()
    if not fields or len(base64.b64decode(fields[0], validate=True)) != 524:
        raise ValueError("Expected an Android ADB RSA public key")
    return fields[0] + b" vrx-usb-test\n"


def enable_usb_adb(properties):
    current = b"\npersist.sys.usb.config=none\n"
    if properties.count(current) != 1:
        raise ValueError("Expected the Quest USB default to be none")
    return properties.replace(current, b"\npersist.sys.usb.config=adb\n")


def open_dev_build_prop(original):
    """Enable userdebug identity, unauthenticated USB ADB and root adbd by default."""
    updated = original
    for key, old, new in (
        (b"ro.build.type", b"user", b"userdebug"),
        (b"ro.debuggable", b"0", b"1"),
        (b"ro.adb.secure", b"1", b"0"),
    ):
        pattern = rb"(?m)^" + re.escape(key) + rb"=(.*)$"
        if re.findall(pattern, updated) != [old]:
            raise ValueError("Unexpected original " + key.decode())
        updated = re.sub(pattern, key + b"=" + new, updated, count=1)
    if re.findall(rb"(?m)^ro\.secure=(.*)$", updated) != [b"1"]:
        raise ValueError("Open-dev must keep ro.secure=1")
    if re.search(rb"(?m)^service\.adb\.root=", updated):
        raise ValueError("Unexpected pre-existing service.adb.root")
    return updated.rstrip(b"\n") + b"\nservice.adb.root=1\n"


def open_dev_policy(original):
    fragment = OPEN_DEV_CIL.read_bytes()
    if not fragment.endswith(b"\n") or b"(typepermissive su)" not in fragment:
        raise ValueError("Invalid open-dev adbd SELinux fragment")
    if original.count(ORIGINAL_ADBD_NEVERALLOW) != 1:
        raise ValueError("Unexpected original adbd dyntransition rule")
    for marker in (
        b"(typeattribute vrx_adbd_dyntransition_targets)",
        b"(allow adbd self (process (setcurrent)))",
        b"(allow adbd su (process (dyntransition)))",
        b"(typepermissive su)",
    ):
        if marker in original:
            raise ValueError("Open-dev SELinux delta already present")
    return original.replace(ORIGINAL_ADBD_NEVERALLOW, fragment)


def verify_adbd_apex(volume):
    apex = file_bytes(volume, ADBD_APEX)
    with ZipFile(io.BytesIO(apex)) as archive:
        payload = archive.read("apex_payload.img")
    with io.BufferedReader(io.BytesIO(payload)) as stream:
        init = Volume(stream).inode_at("/etc/init.rc").open().read()
    block = (
        b"service adbd /apex/com.android.adbd/bin/adbd --root_seclabel=u:r:su:s0\n"
        b"    class core\n"
        b"    socket adbd seqpacket 660 system system\n"
        b"    disabled\n"
        b"    override\n"
        b"    seclabel u:r:adbd:s0\n"
    )
    if block not in init:
        raise ValueError("Quest ADBD APEX cannot enter the su domain")
    return {"root_seclabel": "u:r:su:s0", "service_override": True}


def build_secondary(inputs, output, tools, records, name):
    record = records["quest"][name]
    source = inputs / record["image"]
    if sha256(source) != record["sha256"]:
        raise ValueError(f"Quest source {name} does not match its staged hash")
    with source.open("rb") as stream:
        volume = Volume(stream)
        properties = enable_usb_adb(file_bytes(volume, SECONDARY_BUILD_PROP))
        attrs = metadata(volume.inode_at(SECONDARY_BUILD_PROP))
        stream.seek(0)
        image = output / f"{name}.img"
        with image.open("xb") as target:
            copy_extent(stream, target, 0, record["bytes"])
    prop = output / f"{name}_build.prop"
    prop.write_bytes(properties)
    commands = [f"rm {SECONDARY_BUILD_PROP}"]
    install_commands(commands, prop, SECONDARY_BUILD_PROP, attrs)
    script = output / f"debugfs_{name}.txt"
    script.write_text("\n".join(commands) + "\n", encoding="ascii")
    run(tools / "debugfs.exe", output, "-w", "-f", script.name, image.name)
    run(tools / "e2fsck.exe", output, "-fn", image.name)
    with image.open("rb") as stream:
        volume = Volume(stream)
        if (file_bytes(volume, SECONDARY_BUILD_PROP) != properties
                or metadata(volume.inode_at(SECONDARY_BUILD_PROP)) != attrs):
            raise ValueError(f"{name} USB properties failed verification")
    return {"image": image.name, "bytes": image.stat().st_size, "sha256": sha256(image)}


def build(inputs, output, tools, vndk, adb_public_key, adb_mode="open-dev"):
    records = json.loads((inputs / "inputs.json").read_text(encoding="utf-8"))
    side = "ab"[records["slot_metadata"]]
    source = inputs / records["quest"]["system"]["image"]
    if sha256(source) != records["quest"]["system"]["sha256"]:
        raise ValueError("Quest source system does not match the staged hash")
    with (inputs / records["quest"]["vendor"]["image"]).open("rb") as stream:
        donor_vendor = file_bytes(Volume(stream), "/build.prop")
    apex_mode = b"ro.apex.updatable=true"
    if apex_mode not in donor_vendor.splitlines():
        raise ValueError("Expected the donor to use packaged APEX modules")
    with source.open("rb") as stream:
        volume = Volume(stream)
        fs_length = volume.superblock.s_blocks_count_lo * volume.block_size
        if fs_length <= 0 or fs_length > source.stat().st_size:
            raise ValueError("Unexpected ext4 filesystem length")
        matrix = adapt_matrix(file_bytes(volume, MATRIX))
        matrix_attrs = metadata(volume.inode_at(MATRIX))
        vndk_attrs = metadata(volume.inode_at(VNDK_TEMPLATE))
        build_prop = file_bytes(volume, BUILD_PROP)
        if re.search(rb"(?m)^ro\.apex\.updatable=", build_prop):
            raise ValueError("Unexpected existing APEX mode in the donor system")
        build_prop = build_prop.rstrip(b"\n") + b"\n" + apex_mode + b"\n"
        build_prop_attrs = metadata(volume.inode_at(BUILD_PROP))
        policy = None
        policy_attrs = None
        if adb_mode == "open-dev":
            if adb_public_key is not None:
                raise ValueError("open-dev mode does not install a host public key")
            build_prop = enable_usb_adb(build_prop)
            build_prop = open_dev_build_prop(build_prop)
            policy = open_dev_policy(file_bytes(volume, POLICY))
            policy_attrs = metadata(volume.inode_at(POLICY))
            verify_adbd_apex(volume)
            authorized_key = None
        elif adb_mode == "secure":
            if adb_public_key is None:
                raise ValueError("secure mode requires --adb-public-key")
            if b"ro.adb.secure=1" not in build_prop.splitlines():
                raise ValueError("Expected ADB authentication to be enabled")
            build_prop = enable_usb_adb(build_prop)
            authorized_key = read_adb_public_key(adb_public_key)
        else:
            raise ValueError("Unknown ADB mode")
    libraries = None
    if vndk:
        original = inputs / records["vrx"]["system_ext"]["image"]
        libraries = verify_vndk(vndk, original)
        if any(items["missing"] for items in libraries.values()):
            print("VNDK 30 candidate lacks some stock entries", flush=True)
    image = output / "system.img"
    with source.open("rb") as stream, image.open("xb") as target:
        copy_extent(stream, target, 0, fs_length)
    run(tools / "e2fsck.exe", output, "-fn", image.name)
    if vndk:
        length = (fs_length + vndk.stat().st_size + 16 * 1024**2 + 4095) // 4096 * 4096
        if length > records["layout"]["partitions"][f"system_{side}"]["bytes"]:
            raise ValueError("Expanded system would exceed its VRX logical partition")
        with image.open("r+b") as target:
            target.truncate(length)
        run(tools / "resize2fs.exe", output, image.name)
    matrix_file = output / "matrix.xml"
    matrix_file.write_bytes(matrix)
    commands = [f"rm {MATRIX}"]
    install_commands(commands, matrix_file, MATRIX, matrix_attrs)
    properties = output / "system_build.prop"
    properties.write_bytes(build_prop)
    commands.append(f"rm {BUILD_PROP}")
    install_commands(commands, properties, BUILD_PROP, build_prop_attrs)
    if policy is not None:
        local_policy = output / "plat_sepolicy.cil"
        local_policy.write_bytes(policy)
        commands.append(f"rm {POLICY}")
        install_commands(commands, local_policy, POLICY, policy_attrs)
    if authorized_key is not None:
        key = output / "usb_adbkey.pub"
        key.write_bytes(authorized_key)
        install_commands(commands, key, ADB_KEYS, ADB_KEYS_ATTRS)
    if vndk:
        local = output / "vndk_v30.apex"
        with vndk.open("rb") as stream, local.open("xb") as target:
            copy_extent(stream, target, 0, vndk.stat().st_size)
        install_commands(commands, local, VNDK_DEST, vndk_attrs)
    (output / "debugfs.txt").write_text("\n".join(commands) + "\n", encoding="ascii")
    run(tools / "debugfs.exe", output, "-w", "-f", "debugfs.txt", image.name)
    run(tools / "e2fsck.exe", output, "-fn", image.name)
    with image.open("rb") as stream:
        volume = Volume(stream)
        if file_bytes(volume, MATRIX) != matrix or metadata(volume.inode_at(MATRIX)) != matrix_attrs:
            raise ValueError("Patched matrix or its metadata failed verification")
        if vndk and (metadata(volume.inode_at(VNDK_DEST)) != vndk_attrs or
                     file_bytes(volume, VNDK_DEST) != vndk.read_bytes()):
            raise ValueError("Installed VNDK or its metadata failed verification")
        if (file_bytes(volume, BUILD_PROP) != build_prop
                or metadata(volume.inode_at(BUILD_PROP)) != build_prop_attrs):
            raise ValueError("System build properties failed verification")
        if adb_mode == "open-dev":
            if (file_bytes(volume, BUILD_PROP) != build_prop
                    or metadata(volume.inode_at(BUILD_PROP)) != build_prop_attrs
                    or file_bytes(volume, POLICY) != policy
                    or metadata(volume.inode_at(POLICY)) != policy_attrs):
                raise ValueError("Open-dev properties or SELinux policy failed verification")
            try:
                volume.inode_at(ADB_KEYS)
            except FileNotFoundError:
                pass
            else:
                raise ValueError("Open-dev image must not contain /adb_keys")
        if authorized_key is not None and (
            file_bytes(volume, ADB_KEYS) != authorized_key
            or metadata(volume.inode_at(ADB_KEYS)) != ADB_KEYS_ATTRS
        ):
            raise ValueError("USB ADB test settings failed verification")
    secondary = {
        name: build_secondary(inputs, output, tools, records, name)
        for name in ("system_ext", "product")
    }
    report = {
        "status": "local_system_probe",
        "source_system_sha256": records["quest"]["system"]["sha256"],
        "system_image_bytes": image.stat().st_size,
        "system_image_sha256": sha256(image),
        "display": "Require IComposer/default 2.3 for this probe; private 3.0 remains optional",
        "vndk_source": str(vndk) if vndk else None,
        "vndk_sha256": sha256(vndk) if vndk else None,
        "vndk_library_inventory": libraries,
        "apex_mode": apex_mode.decode("ascii"),
        "adb_mode": adb_mode,
        "usb_adb": "Enabled on system, system_ext and product; "
                   + ("no host-key authentication, default root" if adb_mode == "open-dev"
                      else "one provisioned host public key"),
        "secondary_images": secondary,
        "pending": [
            *([] if vndk else ["Packaged VNDK 30"]),
            *(["Resolve missing stock VNDK library entries"]
              if libraries and any(items["missing"] for items in libraries.values()) else []),
            "VINTF compatibility in both directions",
            "VRX logical product allocation",
            "Boot test with Quest userspace and verified recovery",
            "Meta VR runtime and hardware services",
        ],
    }
    (output / "build.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--tools", type=Path, default=HERE / "toolchain")
    parser.add_argument("--vndk-apex", type=Path)
    parser.add_argument("--adb-public-key", type=Path)
    parser.add_argument("--adb-mode", choices=ADB_MODES, default="open-dev")
    args = parser.parse_args()
    inputs, output = args.inputs.resolve(), args.output.resolve()
    if not inputs.is_relative_to(HERE) or not output.is_relative_to(HERE):
        parser.error("Use paths under the ROM project directory")
    if output.exists():
        parser.error("Specify a new output directory")
    output.mkdir()
    build(inputs, output, args.tools.resolve(),
          args.vndk_apex.resolve() if args.vndk_apex else None,
          args.adb_public_key.resolve() if args.adb_public_key else None,
          args.adb_mode)


if __name__ == "__main__":
    main()
