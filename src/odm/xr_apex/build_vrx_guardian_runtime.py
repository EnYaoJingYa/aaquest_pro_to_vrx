"""Build an ODM candidate for Quest v74 Guardian's scene query dependencies."""

import argparse
import json
import shutil
import tempfile
from hashlib import sha256 as hash_bytes
from io import BufferedReader, BytesIO
from pathlib import Path
from struct import pack, pack_into, unpack_from
from zipfile import ZipFile

from audit_boot import Volume, file_bytes
from build_boot_probe import install_commands, run
from build_vrx_frame_trace import (
    APERTURE_STATE, END_FRAME, STAGE_CAPABILITY_CHECK, STAGE_PREVIEW_PROPERTY, WAIT_FRAME, trace_client,
)
from build_vrx_performance_profile import NDK, PAGE, PF_R, PF_X, PHDR, PROPERTY_GET_PLT, PT_LOAD, STRCMP_PLT, ProgramHeader, aligned
from build_vrx_quest_mesh import (
    APEX_MESH_LOCATION, APEX_MESH_PATH, CLIENT_FOV_DEFAULT, CLIENT_OPTICAL_INIT, HEADER,
    SERVER_FOV_DEFAULT, SERVER_OPTICAL_INIT, adapt_quest_default_fov, adapt_quest_mesh_positions,
    adapt_vrx_display_profile, calibrated_default_fov, factory_eye_texture_mesh, verified_mesh_offsets, write_branch,
)
from build_xr_odm_probe import APEX, _tree
from build_xr_runtime_rom import APK, AVB_TOOL, AVB_TOOL_SHA256, MIB, ROM_LIBRARY, grow_image, sign_apex, write_files
from stage_xr_inputs import HERE, sha256
from vrx_subsampled_shader import preview_sampled_rgb


def verified_odm(path):
    raise RuntimeError("Legacy ODM main path is disabled; use recipes/images/odm_b")


def single_partition_image(*args, **kwargs):
    raise RuntimeError("Device image flashing is not available in the APEX source library")

BASELINE = HERE / "probe_usb_vrx_qxr_pos_state"
SCENE_ROM = HERE / "probe_usb_vrx_guardian_scene_queries"
GUARDIAN_ROM = HERE / "probe_usb_vrx_guardian_controller_default"
QVR_ROM = HERE / "probe_usb_vrx_guardian_qvr_snapshot"
LENS_ROM = HERE / "probe_usb_vrx_v016_lens_mesh"
FRAME_TRACE_ROM = HERE / "probe_usb_vrx_frame_trace"
APERTURE_TRACE_ROM = HERE / "probe_usb_vrx_aperture_trace"
STAGE_PREVIEW_ROM = HERE / "probe_usb_vrx_stage_preview"
CLIENT = "libvrapiimpl.so"
CLIENT_PATH = str(Path(ROM_LIBRARY).with_name(CLIENT).as_posix())
DONOR_CLIENT_SHA256 = "600e0e01ac844e4981537cd72577af84046793e986f8f3a1e5345986c202f681"
APEX_PATH_CASE = 0x2EDCB0
RETURN_NATIVE_LIBRARY_DIR = 0x2EDE1C
VRX_CONTROLLER_MODEL_BRANCH = 0x3C26F4
JEDI_DEFAULT = 0x3C26B4
SCENE_PERMISSION = b"com.oculus.permission.USE_SCENE\0"
SCENE_QUERY_ROWS = {
    "XR_METAX1_spatial_entity_room_polygon": 0x6B86E0,
    "XR_META_spatial_entity_mesh": 0x6B8650,
}
FACE_EYE_PLUGIN = 0x69ACE4
FACE_EYE_PLUGIN_ABSENT = 0x69ADF4
FACE_EYE_RECEIVER_CALL = 0x350528
STAGE_DEVICE_FLAGS = 0x880518


def adapt_stage_capability(server: bytes, staging: Path) -> bytes:
    """Register native stage-space support on the Lenovo VRX device profile."""
    expected = (0x5104150B, 0xB2780149, 0x7100217F, 0xF9000669)
    if unpack_from("<4I", server, STAGE_DEVICE_FLAGS) != expected:
        raise ValueError("Unexpected v74 device capability initializer")
    (table,) = unpack_from("<Q", server, 32)
    segment = table + 4 * PHDR.size
    header = ProgramHeader(*PHDR.unpack_from(server, segment))
    if (header.kind != PT_LOAD or header.flags != PF_R | PF_X or header.offset != table
            or header.size != header.memory or header.offset + header.size != len(server)):
        raise ValueError("Unexpected VRX runtime executable segment")
    offset = aligned(len(server), 16)
    entry = header.address + offset - header.offset
    run(NDK / "clang.exe", staging, "--target=aarch64-linux-android32", "-c",
        str(HERE / "vrx_stage_capability.S"), "-o", "stage_capability.o")
    run(NDK / "ld.lld.exe", staging, f"--Ttext={entry:#x}", "--entry=vrx_stage_capability", "--no-relax",
        f"--defsym=quest_property_get={PROPERTY_GET_PLT:#x}", f"--defsym=quest_strcmp={STRCMP_PLT:#x}",
        f"--defsym=quest_device_capability_resume={STAGE_DEVICE_FLAGS + 4:#x}",
        "-o", "stage_capability.elf", "stage_capability.o")
    run(NDK / "llvm-objcopy.exe", staging, "-O", "binary", "--only-section=.text",
        "stage_capability.elf", "stage_capability.bin")
    stub = (staging / "stage_capability.bin").read_bytes()
    size = offset + len(stub) - header.offset
    distance = entry - STAGE_DEVICE_FLAGS
    if not stub or size > PAGE or distance % 4 or not -(1 << 27) <= distance < (1 << 27):
        raise ValueError("Device capability code does not fit in the VRX executable segment")
    updated = bytearray(server)
    updated.extend(bytes(offset - len(updated)))
    updated.extend(stub)
    PHDR.pack_into(updated, segment, *header._replace(size=size, memory=size))
    pack_into("<I", updated, STAGE_DEVICE_FLAGS, 0x14000000 | ((distance // 4) & 0x03FFFFFF))
    return bytes(updated)


def adapt_scene_queries(donor: bytes) -> bytes:
    """Retain both scene query handlers and their permission checks on VRX."""
    if hash_bytes(donor).hexdigest() != DONOR_CLIENT_SHA256:
        raise ValueError("Unexpected v74 client library")
    adapted = bytearray(donor)
    for extension, row in SCENE_QUERY_ROWS.items():
        (name_offset,) = unpack_from("<Q", donor, row)
        (permission_offset,) = unpack_from("<Q", donor, row + 0x28)
        (device_requirement,) = unpack_from("<I", donor, row + 0x3C)
        if (not donor.startswith(extension.encode("ascii") + b"\0", name_offset)
                or not donor.startswith(SCENE_PERMISSION, permission_offset)
                or device_requirement != 9):
            raise ValueError(f"Unexpected scene query registration for {extension}")
        # 9 tests the original device-generation enum, independently of available scene data.
        pack_into("<I", adapted, row + 0x3C, 0)
    return bytes(adapted)


def use_external_client(server: bytes) -> bytes:
    """Return VrDriver's installed native-library directory in the APEX case."""
    if unpack_from("<I", server, APEX_PATH_CASE)[0] != 0x39400268:
        raise ValueError("Unexpected GetRuntimeSOPath APEX branch")
    updated = bytearray(server)
    branch = 0x14000000 | ((RETURN_NATIVE_LIBRARY_DIR - APEX_PATH_CASE) // 4)
    pack_into("<I", updated, APEX_PATH_CASE, branch)
    return bytes(updated)


INDEX_SELECT = 0x34014C
INDEX_ON_TRIGGER = 0x3404BC


def assemble_controller_index(client: bytes, address: int, work: Path) -> bytes:
    """Check the input layout, model dispatch and both original destinations."""
    block = client[0x34000c:0x340160] + client[INDEX_ON_TRIGGER:INDEX_ON_TRIGGER + 12]
    if hash_bytes(block).hexdigest() != "c8b1bdc741cae2c47b6f08b455659bad8f1e0efa38a1c170b2dad8b00f3f8966":
        raise ValueError("Unexpected v74 controller finger solver input")
    run(NDK / "clang.exe", work, "--target=aarch64-linux-android32", "-c",
        str(HERE / "vrx_controller_index.S"), "-o", "controller_index.o")
    run(NDK / "ld.lld.exe", work, f"--Ttext={address:#x}", "--entry=vrx_controller_index",
        "--no-relax", f"--defsym=quest_index_state={INDEX_SELECT + 4:#x}",
        f"--defsym=quest_index_on_trigger={INDEX_ON_TRIGGER:#x}",
        "-o", "controller_index.elf", "controller_index.o")
    run(NDK / "llvm-objcopy.exe", work, "-O", "binary", "--only-section=.text",
        "controller_index.elf", "controller_index.bin")
    code = (work / "controller_index.bin").read_bytes()
    if not code or len(code) % 4:
        raise ValueError("Invalid VRX controller finger adapter")
    return code


def adapt_controller_frames(client: bytes, work: Path):
    """Set local grip and aim in the v74 Touch profile constructors on VRX.

    The provider supplies the tracked S1154 body. At 0x4bb398 OATS copies
    the seven floats at x4 into the action. The pose bindings at 0x4beb18
    and 0x4beb64 are grip and aim respectively. Keep the original profile
    selection, hand association, controls, tracking flags and timestamps.
    """
    from vrx_controller_geometry import controller_frames

    frames = controller_frames()
    blob = b"".join(pack("<7f", *frames[k]) for k in ("grip", "aim"))
    table, = unpack_from("<Q", client, 32)
    segment = table + 4 * PHDR.size
    header = ProgramHeader(*PHDR.unpack_from(client, segment))
    entry = header.address + header.size
    index = assemble_controller_index(client, entry, work)
    size = header.size + len(index) + len(blob)
    if (header.kind != PT_LOAD or header.flags != PF_R | PF_X or header.address % PAGE
            or header.offset != table or header.size != header.memory or header.size % 4
            or header.offset + header.size != len(client) or size > PAGE):
        raise ValueError("Unexpected v74 VRX client optical segment")
    output = bytearray(client)
    write_branch(output, INDEX_SELECT, 0x2F00E400, entry)
    output.extend(index)
    output.extend(blob)
    PHDR.pack_into(output, segment, *header._replace(size=size, memory=size))
    # Replace only the two instructions selecting the identical left/right
    # anchors. The Plus and Pro paths preserve the pointer across a call.
    for reg, grip, aim, first, second in (
        (4,  0x4c5540, 0x4c55bc, "1f01096ac4028a9a", "1f01096a44018b9a"),  # Touch / Quest 2
        (21, 0x4c67ec, 0x4c6870, "1f19007135018a9a", "1f19007135018a9a"),  # Touch Plus
        (23, 0x4c7cf4, 0x4c7d78, "1f21007137018a9a", "1f21007137018a9a"),  # Touch Pro
    ):
        for i, (pc, expected) in enumerate(((grip, first), (aim, second))):
            if client[pc:pc+8] != bytes.fromhex(expected):
                raise ValueError(f"Unknown v74 controller selector at {pc:#x}")
            target = entry + len(index) + 28 * i
            pages = (target >> 12) - (pc >> 12)
            if not 0 <= pages < 1 << 20:
                raise ValueError("Controller frame outside client ADRP range")
            adrp = 0x90000000 | (pages & 3) << 29 | (pages >> 2) << 5 | reg
            add = 0x91000000 | (target & 0xfff) << 10 | reg << 5 | reg
            pack_into("<II", output, pc, adrp, add)
    return bytes(output), frames


def select_vrx_ring_model(client: bytes) -> bytes:
    """Match the VRX CMS JEDI class when v74 has no last-seen ID for this hand.

    Keep the nonzero-ID return, all Meta headset cases and the explicit
    no-model case. In the VRX build the unrecognised headset branch goes
    to Hollywood's existing 6000 return. The stock render selector at
    0x2b10cc maps that family to asset row 2. This never creates a pose.
    """
    if (unpack_from("<I", client, 0x3C2684)[0] != 0x350003C0
            or unpack_from("<2I", client, JEDI_DEFAULT) != (0x5282EE00, 0x14000011)
            or unpack_from("<2I", client, VRX_CONTROLLER_MODEL_BRANCH) != (0x540000A2, 0x2A1F03E0)
            or client[0x2B10CC:0x2B10E4].hex() != "e8ed82120800080b1fa10f71a20000544000805214000014"):
        raise ValueError("Unexpected v74 controller model selection")
    updated = bytearray(client)
    displacement = (JEDI_DEFAULT - VRX_CONTROLLER_MODEL_BRANCH) // 4
    pack_into("<I", updated, VRX_CONTROLLER_MODEL_BRANCH, 0x54000002 | ((displacement & 0x7FFFF) << 5))
    return bytes(updated)


def disable_face_eye_hardware(server: bytes) -> bytes:
    """Use the donor's no-FaceEye path and omit the FaceEye-only receiver."""
    if (unpack_from("<4I", server, FACE_EYE_PLUGIN - 4) != (0x71000B1F, 0x54000880, 0x71001F1F, 0x54000840)
            or unpack_from("<3I", server, FACE_EYE_PLUGIN_ABSENT) != (0xF9433A74, 0xF9433E68, 0xEB08029F)
            or unpack_from("<3I", server, FACE_EYE_RECEIVER_CALL - 4) != (0x2A1403E3, 0x9400017C, 0xB4000176)):
        raise ValueError("Unexpected Quest v74 FaceEye initialization code")
    updated = bytearray(server)
    relative_branch = (FACE_EYE_PLUGIN_ABSENT - FACE_EYE_PLUGIN) // 4
    pack_into("<I", updated, FACE_EYE_PLUGIN, 0x14000000 | relative_branch)
    pack_into("<I", updated, FACE_EYE_RECEIVER_CALL, 0xD503201F)
    return bytes(updated)


def main() -> None:
    """Build and verify the client and route as a single signed APEX change."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    changes = parser.add_mutually_exclusive_group()
    changes.add_argument("--vrx-ring-model", action="store_true",
                         help="Select the v74 JEDI ring model on VRX before the first observed model ID")
    changes.add_argument("--vrx-lens-mesh", type=Path, help="Bundle the VRX mesh in the Quest runtime")
    changes.add_argument("--no-face-eye-hardware", action="store_true",
                         help="Disable FaceEye initialization for VRX 1154 on the passive QVR baseline")
    changes.add_argument("--frame-trace", action="store_true",
                         help="Log OpenXR frame submission on the VRX lens baseline when enabled")
    changes.add_argument("--stage-preview", action="store_true",
                         help="Build a reversible display experiment using Quest's unlocalized stage path")
    changes.add_argument("--sampled-rgb-preview", action="store_true",
                         help="Use the donor showAlpha switch to inspect untransformed layer-zero RGB")
    changes.add_argument("--vrx-stage-from", type=Path,
                         help="Expose the original stage space on the verified VRX head-publishing ROM")
    changes.add_argument("--vrx-projection-from", type=Path,
                         help="Use the installed VRX mesh's FOV as the native projection default")
    changes.add_argument("--vrx-display-from", type=Path,
                         help="Use one VRX display profile for the compositor and client")
    parser.add_argument("--trace-aperture-state", action="store_true",
                        help="Log the original aperture map during the frame trace")
    parser.add_argument("--vrx-persist", type=Path, help="Original persist.img used to build the mesh")
    parser.add_argument("--lens-base", type=Path, help="Verified ODM build to use for the lens mesh")
    args = parser.parse_args()
    frame_trace = args.frame_trace or args.stage_preview
    aperture_trace = args.trace_aperture_state or args.stage_preview
    output = args.output.resolve()
    if not output.is_relative_to(HERE) or output.exists():
        parser.error("Specify a new directory inside the ROM project")

    if bool(args.vrx_lens_mesh or args.vrx_projection_from or args.vrx_display_from) != bool(args.vrx_persist):
        parser.error("Lens, projection and display builds require --vrx-persist")
    if aperture_trace and not frame_trace:
        parser.error("--trace-aperture-state requires --frame-trace")
    if args.lens_base is not None:
        args.lens_base = args.lens_base.resolve()
        if args.vrx_lens_mesh is None or not args.lens_base.is_relative_to(HERE):
            parser.error("--lens-base requires a lens build and an ODM directory inside the ROM project")
    baseline_directory = BASELINE
    if args.vrx_lens_mesh:
        baseline_directory = args.lens_base or GUARDIAN_ROM
    elif args.vrx_ring_model:
        baseline_directory = SCENE_ROM
    elif args.no_face_eye_hardware:
        baseline_directory = QVR_ROM
    elif args.sampled_rgb_preview:
        baseline_directory = STAGE_PREVIEW_ROM
    elif frame_trace:
        baseline_directory = LENS_ROM
    elif args.vrx_stage_from or args.vrx_projection_from or args.vrx_display_from:
        baseline_directory = (args.vrx_stage_from or args.vrx_projection_from or args.vrx_display_from).resolve()
        if not baseline_directory.is_relative_to(HERE):
            parser.error("The ODM baseline must be inside the ROM project")
    baseline = verified_odm(baseline_directory)
    record = json.loads((baseline_directory / "build.json").read_text(encoding="utf-8"))
    if sha256(AVB_TOOL) != AVB_TOOL_SHA256:
        raise ValueError("Unexpected AVB tool")
    with baseline.open("rb") as stream:
        odm = Volume(stream)
        expected_odm = _tree(odm)
        original_apex = file_bytes(odm, APEX)
    if hash_bytes(original_apex).hexdigest() != record["apex_sha256"]:
        raise ValueError("Unexpected original APEX")
    with ZipFile(BytesIO(original_apex)) as package:
        payload_data = package.read("apex_payload.img")
    payload = Volume(BufferedReader(BytesIO(payload_data)))
    expected_payload = _tree(payload)
    filesystem_size = payload.superblock.s_blocks_count_lo * payload.block_size
    server = file_bytes(payload, ROM_LIBRARY)
    if hash_bytes(server).hexdigest() != record["vrdriver_external_arm64_sha256"]:
        raise ValueError("Unexpected original runtime service library")
    filesystem_growth = 0
    if args.vrx_lens_mesh:
        if APEX_MESH_PATH in expected_payload:
            raise ValueError("The baseline already includes the display mesh")
        mesh = args.vrx_lens_mesh.read_bytes()
        offsets = verified_mesh_offsets(mesh, args.vrx_persist)
        replacements = {APEX_MESH_PATH: mesh}
    elif args.no_face_eye_hardware:
        single_partition_image(baseline_directory, record, "odm", rollback=True)
        replacements = {ROM_LIBRARY: disable_face_eye_hardware(server)}
    elif args.sampled_rgb_preview:
        single_partition_image(baseline_directory, record, "odm", rollback=True)
        preview, sampled_rgb = preview_sampled_rgb(server)
        replacements = {ROM_LIBRARY: preview}
    elif args.vrx_stage_from:
        single_partition_image(baseline_directory, record, "odm", rollback=True)
        if record["status"] != "vrx_qvr_meta_head_publisher":
            raise ValueError("Expected the verified VRX head-publishing baseline")
        replacements = {}
    elif frame_trace:
        client = file_bytes(payload, CLIENT_PATH)
        replacements = {}
        if aperture_trace:
            rollback = verified_odm(FRAME_TRACE_ROM)
            rollback_record = json.loads((FRAME_TRACE_ROM / "build.json").read_text(encoding="utf-8"))
            if (rollback_record["previous_sha256"] != record["sha256"]
                    or rollback_record["bytes"] != record["bytes"]):
                raise ValueError("Aperture trace rollback must match the verified V019 base")
            if args.stage_preview:
                aperture_base = verified_odm(APERTURE_TRACE_ROM)
                aperture_record = json.loads((APERTURE_TRACE_ROM / "build.json").read_text(encoding="utf-8"))
                if single_partition_image(APERTURE_TRACE_ROM, aperture_record, "odm", rollback=True) != rollback:
                    raise ValueError("STAGE experiment rollback must match the verified V020 base")
                rollback, rollback_record = aperture_base, aperture_record
    elif args.vrx_projection_from or args.vrx_display_from:
        mesh = file_bytes(payload, APEX_MESH_PATH)
        calibration = record["vrx_distortion_mesh"]
        if (sha256(args.vrx_persist) != calibration["persist_sha256"]
                or hash_bytes(mesh).hexdigest() != calibration["sha256"]):
            raise ValueError("Unexpected original VRX calibration or bundled mesh")
        client = file_bytes(payload, CLIENT_PATH)
        if hash_bytes(client).hexdigest() != record["guardian_client_sha256"]:
            raise ValueError("Unexpected original runtime client library")
        if args.vrx_display_from:
            if record["status"] != "vrx_calibrated_projection_defaults":
                raise ValueError("Expected the validated VRX calibrated projection build")
            new_mesh = factory_eye_texture_mesh(mesh, args.vrx_persist)
            replacements = {
                APEX_MESH_PATH: new_mesh,
                ROM_LIBRARY: adapt_vrx_display_profile(server, SERVER_OPTICAL_INIT, SERVER_FOV_DEFAULT[0], mesh, new_mesh),
                CLIENT_PATH: adapt_vrx_display_profile(client, CLIENT_OPTICAL_INIT, CLIENT_FOV_DEFAULT[0], mesh, new_mesh),
            }
        else:
            verified_mesh_offsets(mesh, args.vrx_persist)
            fov = calibrated_default_fov(mesh)
            replacements = {}
    elif args.vrx_ring_model:
        client = file_bytes(payload, CLIENT_PATH)
        if hash_bytes(client).hexdigest() != record["guardian_client_sha256"]:
            raise ValueError("Unexpected original runtime client library")
        replacements = {CLIENT_PATH: select_vrx_ring_model(client)}
    else:
        if CLIENT_PATH in expected_payload:
            raise ValueError("Expected original runtime client in the APK")
        with ZipFile(BytesIO(file_bytes(payload, APK))) as apk:
            client = adapt_scene_queries(apk.read(f"lib/arm64-v8a/{CLIENT}"))
        replacements = {ROM_LIBRARY: use_external_client(server), CLIENT_PATH: client}
        filesystem_growth = 4 * MIB

    with tempfile.TemporaryDirectory(prefix="vrx_guardian_", dir=output.parent) as directory:
        staging = Path(directory)
        if args.vrx_lens_mesh:
            replacements[ROM_LIBRARY] = adapt_quest_mesh_positions(server, mesh, offsets, staging, bundled=True)
        elif args.vrx_projection_from:
            replacements[ROM_LIBRARY] = adapt_quest_default_fov(
                server, SERVER_FOV_DEFAULT, SERVER_OPTICAL_INIT, mesh, staging, require_mesh=True,
            )
            replacements[CLIENT_PATH] = adapt_quest_default_fov(
                client, CLIENT_FOV_DEFAULT, CLIENT_OPTICAL_INIT, mesh, staging,
            )
        elif args.vrx_stage_from:
            replacements[ROM_LIBRARY] = adapt_stage_capability(server, staging)
        elif frame_trace:
            replacements[CLIENT_PATH] = trace_client(client, staging, aperture_state=aperture_trace,
                                                     stage_preview=args.stage_preview)
        ext4 = staging / "apex_payload.img"
        new_filesystem_size = filesystem_size + filesystem_growth
        if filesystem_growth:
            grow_image(payload_data[:filesystem_size], ext4, new_filesystem_size)
        else:
            ext4.write_bytes(payload_data[:filesystem_size])
        commands = []
        for path, data in replacements.items():
            source_attributes = path if path in expected_payload else (
                "/etc/scads_init.rc" if path == APEX_MESH_PATH else ROM_LIBRARY
            )
            attributes = expected_payload[source_attributes][1]
            if path in expected_payload:
                commands.append(f"rm {path}")
            local = staging / Path(path).name
            local.write_bytes(data)
            install_commands(commands, local, path, attributes)
            expected_payload[path] = ("file", attributes, sha256(local))
        write_files(ext4, commands)
        with ext4.open("rb") as stream:
            if _tree(Volume(stream)) != expected_payload:
                raise ValueError("Unexpected change inside VRDriver APEX")
        signed = sign_apex(original_apex, ext4, staging, HERE / "runtime_rom_dev_keys",
                           partition_size=new_filesystem_size + MIB)

        image = staging / "odm.img"
        shutil.copyfile(baseline, image)
        commands = [f"rm {APEX}"]
        apex_attributes = expected_odm[APEX][1]
        install_commands(commands, signed, APEX, apex_attributes)
        write_files(image, commands)
        expected_odm[APEX] = ("file", apex_attributes, sha256(signed))
        with image.open("rb") as stream:
            if image.stat().st_size != record["bytes"] or _tree(Volume(stream)) != expected_odm:
                raise ValueError("Unexpected ODM size or contents")
        manifest = {
            **record,
            "status": "vrx_guardian_scene_queries",
            "sha256": sha256(image),
            "previous_image": str(baseline.relative_to(HERE)),
            "previous_sha256": record["sha256"],
            "previous_bytes": record["bytes"],
            "apex_sha256": sha256(signed),
            "vrdriver_external_arm64_sha256": expected_payload[ROM_LIBRARY][2],
            "guardian_client_sha256": expected_payload[CLIENT_PATH][2],
            "guardian_scene_queries": {name: hex(row + 0x3C) for name, row in SCENE_QUERY_ROWS.items()},
        }
        if args.vrx_ring_model:
            manifest["status"] = "vrx_guardian_jedi_ring_model"
            manifest["vrx_controller_model_branch"] = hex(VRX_CONTROLLER_MODEL_BRANCH)
        if args.sampled_rgb_preview:
            manifest["status"] = "vrx_sampled_rgb_preview"
            manifest["sampled_rgb_preview"] = sampled_rgb
        if args.vrx_stage_from:
            manifest["status"] = "vrx_native_stage_capability"
            manifest["stage_device_flags"] = hex(STAGE_DEVICE_FLAGS)
        if frame_trace:
            manifest["status"] = "vrx_openxr_frame_trace"
            manifest["frame_trace"] = {
                "property": "debug.vrx.frame_trace",
                "xrWaitFrame": hex(WAIT_FRAME),
                "xrEndFrame": hex(END_FRAME),
            }
            if aperture_trace:
                manifest.update({
                    "status": "vrx_openxr_aperture_trace",
                    "previous_image": str(rollback.relative_to(HERE)),
                    "previous_sha256": rollback_record["sha256"],
                    "previous_bytes": rollback_record["bytes"],
                })
                manifest["frame_trace"]["aperture_state"] = hex(APERTURE_STATE)
            if args.stage_preview:
                manifest["status"] = "vrx_openxr_stage_display_preview"
                manifest["stage_preview"] = {
                    "property": STAGE_PREVIEW_PROPERTY,
                    "capability_check": hex(STAGE_CAPABILITY_CHECK),
                }
        if args.no_face_eye_hardware:
            manifest.update({
                "status": "vrx_runtime_without_face_eye_hardware",
                "baseline_image": str(baseline.relative_to(HERE)),
                "baseline_sha256": record["sha256"],
                "previous_image": record["previous_image"],
                "previous_sha256": record["previous_sha256"],
                "previous_bytes": record["previous_bytes"],
                "face_eye_hardware": {
                    "performance_plugin_branch": hex(FACE_EYE_PLUGIN),
                    "receiver_call": hex(FACE_EYE_RECEIVER_CALL),
                },
            })
        if args.vrx_lens_mesh:
            manifest["status"] = "vrx_guardian_display_mesh"
            (_, _, device_model, headset_model, columns, rows, separation, offset,
             width, height, pw, ph, ew, eh, *fov) = HEADER.unpack_from(mesh)
            manifest["vrx_distortion_mesh"] = {
                "path": APEX_MESH_LOCATION,
                "sha256": expected_payload[APEX_MESH_PATH][2],
                "persist_sha256": sha256(args.vrx_persist),
                "draw_offsets": offsets,
                "device_model": device_model,
                "headset_model": headset_model,
                "grid_size": [columns + 1, rows + 1],
                "physical_scanout_pixels": [pw, ph],
                "eye_texture_pixels": [ew, eh],
                "logical_panel_meters": [width, height],
                "lens_separation_meters": separation,
                "horizontal_offset_meters": offset,
                "eye_fov_degrees_up_down_left_right": [fov[:4], fov[4:]],
            }
        if args.vrx_projection_from or args.vrx_display_from:
            manifest["changed_paths"] = [APEX]
            manifest["changed_apex_paths"] = sorted(replacements)
            if args.vrx_display_from:
                manifest["status"] = "vrx_factory_display_profile"
                new_sha256 = expected_payload[APEX_MESH_PATH][2]
                manifest["vrx_distortion_mesh"] = {
                    **calibration,
                    "sha256": new_sha256,
                    "eye_texture_pixels": HEADER.unpack_from(new_mesh)[12:14],
                }
                manifest["projection_defaults"] = {**record["projection_defaults"], "mesh_sha256": new_sha256}
                manifest.pop("offline_validation", None)
            else:
                manifest["status"] = "vrx_calibrated_projection_defaults"
                manifest["projection_defaults"] = {
                    "mesh_sha256": calibration["sha256"],
                    "right_eye_fov_degrees_left_right_up_down": fov,
                    "server_initializer_load": hex(SERVER_FOV_DEFAULT[0]),
                    "client_initializer_load": hex(CLIENT_FOV_DEFAULT[0]),
                    "platform_property": "ro.product.odm.model",
                    "required_model": "VRX",
                    "invalid_model_or_required_mesh": "native fatal error",
                }
            manifest.pop("live_validation", None)
            manifest.pop("source_snapshots", None)
            manifest["preflight_validation"] = {
                "status": "pending",
                "reason": "Reconfirm the wired test device, rollback, and APEX compatibility before flashing.",
            }
            sources = staging / "sources"
            sources.mkdir()
            for name in (Path(__file__).name, "build_vrx_quest_mesh.py"):
                shutil.copyfile(HERE / name, sources / name)
        (staging / "build.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        staging.rename(output)


if __name__ == "__main__":
    main()
