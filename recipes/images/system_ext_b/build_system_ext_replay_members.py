"""Generate members needed before their replacement or deletion in the SYSTEM_EXT replay."""

from __future__ import annotations

import argparse
import io
import json
import os
import subprocess
import sys
import tempfile
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "src/system_ext"
sys.path[:0] = [str(SRC / "config"), str(SRC / "mrengine")]
import build_system_ext_config as config
import build_system_ext_native as native
import build_mrengine as mr
from ext4 import Volume

PINS = {
    "V217": "16872ea2271268613766517358bb5a7ffd1fb14546c60c3cf7db3ed513bd273b",
    "V234": "9bb4d7f0c9ec714f182d79f6bc97f6809187ab8f20838113ff7aeae0e61a6435",
    "V275": "302e5c31146d5fbe053c557e7cc245099f7997ec8e58d468969918ee52fe85f0",
    "V282": "eca09af0e46b08e6d2641d7816af2861c87fb6cfc2d450627a6bb97cdc93580f",
    "V284": "361074f2ab3138fcffa3375c2f8c8e3cfded86f8f1b15775493dfa6e29fe29f6",
    "V289": "fe4c73d14a2ddb02f4726d1931097a7cfceda79c418896e98583349e4efffb2f",
}


def checked(version: str, data: bytes) -> bytes:
    if sha256(data).hexdigest() != PINS[version]:
        raise ValueError(f"Historical stage {version} mismatch: {len(data)} bytes, {sha256(data).hexdigest()}")
    return data


def charger(stock: bytes) -> bytes:
    """V275 used the original Quest display renderer until V332."""
    if sha256(stock).hexdigest() != "b6f2bd4ba642838e2b967f63e6e3844fa222e9152ed77163f7cbbd80c5a5906e":
        raise ValueError("Unexpected v74 renderer")
    if stock[0x29730:0x29738].hex() != "e8031f2a89008052":
        raise ValueError("Unknown rotation branch")
    return stock[:0x29734] + bytes.fromhex("e9031f2a") + stock[0x29738:]


def v289_source() -> bytes:
    """Recover the unsupported-command response before its later HIDL layout fix."""
    source = (native.HERE / "vrx_devicecert_unavailable.cpp").read_bytes()
    source = config.replace(source, b"#include <log/log.h>\n", b"#include <log/log.h>\n#include <utils/String16.h>\n")
    start = source.index(b"        if (code == 12) {")
    end = source.index(b"        const Status ok = Status::ok();", start)
    source = source[:start] + source[end:]
    marker = b"            default:\n                if (reply->writeInt32(kUnsupported)"
    old = b"""            case 12:  // createNonce
                if (reply->writeInt32(kUnsupported) != android::OK ||
                        reply->writeString16(android::String16("")) != android::OK) {
                    return android::UNKNOWN_ERROR;
                }
                return android::NO_ERROR;
"""
    source = config.replace(source, marker, old + marker)
    if sha256(source).hexdigest() != "d3fc30b129e9dbb803d9e30695fee67e266d4cc89fa8258995c9111515b1f3e5":
        raise ValueError("V289 source mismatch")
    return source


def unavailable(work: Path, inputs: dict[str, Path], clang: Path) -> bytes:
    """Compile the source with the V289 GSI headers and original platform dependencies."""
    native.extract_headers(inputs["aosp_vndk31_headers_2df3781.tar.gz"], work)
    with ZipFile(inputs["gsi_vndk_v30.apex"]) as archive:
        vndk = Volume(io.BufferedReader(io.BytesIO(archive.read("apex_payload.img"))))
        for name in ("libhidlbase.so", "libbase.so", "libcutils.so", "libutils.so", "libc++.so"):
            (work / name).write_bytes(vndk.inode_at("/lib64/" + name).open().read())
    for name in ("libhidltransport.so", "liblog.so"):
        (work / name).write_bytes(native.member(inputs["quest_system.img"], "/system/lib64/" + name))
    src = work / "vrx_devicecert_unavailable.cpp"
    src.write_bytes(v289_source())
    exe = work / "vrx-devicecert-unavailable"
    includes = [arg for entry in native.HEADERS for arg in ("-isystem", str(work / entry))]
    cmd = [clang, "--target=aarch64-linux-android32", "-std=c++20", "-O2", "-Wall", "-Wextra", "-Werror",
           "-fno-rtti", "-nostdinc++", "-nostdlib++", "-D_LIBCPP_SUPPORT_XLOCALE_POSIX_L_FALLBACK_H",
           *includes, "-L.", src, "-lhidltransport", "-lhidlbase", "-lbase", "-lcutils", "-lutils",
           "-l:libc++.so", "-llog", "-Wl,--strip-all", "-Wl,--no-undefined", "-o", exe]
    subprocess.run(cmd, cwd=work, check=True, env=dict(os.environ, TEMP=str(work), TMP=str(work)), timeout=300)
    return exe.read_bytes()


def members(sdk: Path, work: Path) -> dict[str, bytes]:
    """Rebuild historical stages in memory. Callers must remove the compiler workspace."""
    inputs = native.verify_inputs(sdk)
    images = {path.stem: path for path in inputs.values() if path.suffix == ".img"}
    lock = mr.load_lock()
    tools = {n: mr.verify_tool(sdk / native.CLANG / n, pin) for n, pin in lock["tool_pins"].items()}
    assembler = mr.Assembler(tools, work)
    library = native.member(images["quest_system_ext"], lock["stock_member"])
    return {
        "V217": checked("V217", (config.HERE / "vrx_controller_unavailable.rc").read_bytes()),
        "V234": checked("V234", config.USB),
        "V275": checked("V275", charger(native.member(images["quest_system"], "/system/bin/charger"))),
        "V282": checked("V282", mr.build_library(library, assembler, stop_at_v282=True)),
        "V284": checked("V284", config.policies(images, stop_at_v284=True)["etc/selinux/system_ext_sepolicy.cil"]),
        "V289": checked("V289", unavailable(work, inputs, sdk / native.CLANG / "clang++.exe")),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk-root", required=True, type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=ROOT / "out") as name:
        result = members(args.sdk_root.resolve(), Path(name))
    print(json.dumps({"historical_stages": {k: len(v) for k, v in result.items()},
                      "retained_outputs": [], "complete_image": False}))


if __name__ == "__main__":
    main()
