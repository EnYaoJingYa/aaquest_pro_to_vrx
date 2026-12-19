"""Export one read-only services.jar from an already-authorized USB VRX.

No ADB CLI operation that could launch a server or initiate authentication is
used. Requests go to the existing local ADB server, on fixed services only.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import stat
import struct
import subprocess
import sys
from typing import BinaryIO

PROJECT = Path(__file__).resolve().parents[1]
REMOTE = b"/system/framework/services.jar"
SERVER = ("127.0.0.1", 5037)
TIMEOUT = 20
MAX_FILE = 128 * 1024 * 1024
MAX_CONTROL = 16 * 1024
IDENTITY_COMMANDS = (
    "id -u",
    "getprop ro.product.model",
    "getprop ro.product.vendor.manufacturer",
    "getprop ro.product.vendor.model",
    "getprop ro.product.odm.model",
    "getprop ro.product.cpu.abi",
    "getprop ro.build.version.sdk",
)
FILE_COMMANDS = (
    "stat -c %F /system/framework/services.jar",
    "stat -c %s /system/framework/services.jar",
    "sha256sum /system/framework/services.jar",
)


class ExportError(ValueError):
    """Failed a bounded local-server, identity, file or output check."""


def check(ok: bool, message: str) -> None:
    """Fail closed with a fixed, non-identifying message."""
    if not ok:
        raise ExportError(message)


def no_reparse(path: Path) -> None:
    """Reject links and junctions below the canonical project or SDK path."""
    for part in (path, *path.parents):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        check(not stat.S_ISLNK(info.st_mode)
              and not getattr(info, "st_file_attributes", 0) & 0x400,
              "An input or output path passes through a link.")


def receive(stream: socket.socket, length: int) -> bytes:
    """Read an exact bounded binary protocol record."""
    received = bytearray()
    while len(received) < length:
        block = stream.recv(length - len(received))
        check(bool(block), "Local ADB server returned an incomplete record.")
        received.extend(block)
    return bytes(received)


def request(stream: socket.socket, service: str) -> None:
    """Send one caller-independent ADB client request, without server startup."""
    data = service.encode("ascii")
    check(0 < len(data) < 256, "Unapproved ADB request size.")
    stream.sendall(f"{len(data):04x}".encode("ascii") + data)
    check(receive(stream, 4) == b"OKAY", "The existing ADB server refused a fixed request.")


def host_payload(service: str) -> bytes:
    """Read one bounded response from the existing loopback ADB server."""
    check(service in {"host:version", "host:devices-l"}, "Unapproved ADB host request.")
    with socket.create_connection(SERVER, TIMEOUT) as stream:
        request(stream, service)
        prefix = receive(stream, 4)
        check(re.fullmatch(rb"[a-fA-F0-9]{4}", prefix) is not None, "Invalid ADB host length.")
        size = int(prefix, 16)
        check(size <= MAX_CONTROL, "ADB host response is too large.")
        return receive(stream, size)


def select_usb(payload: bytes) -> int:
    """Select exactly one authorized USB transport, without returning its serial."""
    matches = []
    for row in payload.splitlines():
        fields = row.split()
        if len(fields) < 3 or fields[1] != b"device":
            continue
        usb = [field for field in fields[2:] if field.startswith(b"usb:") and len(field) > 4]
        ids = [field[13:] for field in fields[2:] if field.startswith(b"transport_id:")]
        if usb:
            check(len(usb) == len(ids) == 1 and re.fullmatch(rb"[1-9][0-9]{0,9}", ids[0]) is not None,
                  "An authorized USB entry has invalid transport metadata.")
            matches.append(int(ids[0]))
    check(len(matches) == 1, "Exactly one already-authorized USB transport is required.")
    return matches[0]


def open_transport(transport: int, service: str) -> socket.socket:
    """Bind an ephemeral connection to the known USB transport only."""
    check(type(transport) is int and 0 < transport <= 9_999_999_999, "Invalid USB transport.")
    check(service == "sync:" or service in {
        f"shell,v2,raw:{cmd}" for cmd in (*IDENTITY_COMMANDS, *FILE_COMMANDS)
    }, "Unapproved transport service.")
    stream = socket.create_connection(SERVER, TIMEOUT)
    try:
        request(stream, f"host:transport-id:{transport}")
        request(stream, service)
        return stream
    except BaseException:
        stream.close()
        raise


def shell(stream: socket.socket) -> str:
    """Decode a bounded shell-v2 response and require an explicit successful exit."""
    output = bytearray()
    for _ in range(128):
        channel, size = struct.unpack("<BI", receive(stream, 5))
        check(size <= MAX_CONTROL and len(output) + size <= MAX_CONTROL, "Shell output is too large.")
        data = receive(stream, size)
        if channel == 1:
            output.extend(data)
        elif channel == 3:
            check(data == b"\0", "A fixed read-only command did not succeed.")
            try:
                return output.decode("ascii").strip()
            except UnicodeError as error:
                raise ExportError("A fixed read-only response was not ASCII.") from error
        else:
            raise ExportError("A fixed read-only command produced an unexpected response.")
    raise ExportError("Shell response did not contain a successful exit.")


def read_value(transport: int, command: str) -> str:
    """Run only one of the explicitly enumerated read-only shell commands."""
    check(command in (*IDENTITY_COMMANDS, *FILE_COMMANDS), "Unapproved shell command.")
    with open_transport(transport, f"shell,v2,raw:{command}") as stream:
        return shell(stream)


def require_identity(values: tuple[str, ...]) -> None:
    """Accept Quest Pro userspace on Lenovo VRX, running regular shell UID 2000."""
    uid, model, maker, vendor_model, odm_model, abi, sdk = values
    vrx_model = any(re.search(r"(?<![a-z0-9])vrx(?![a-z0-9])", field, re.I)
                    is not None for field in (vendor_model, odm_model))
    check(uid == "2000" and model.replace("_", " ").casefold() == "quest pro"
          and maker.casefold() == "lenovo" and vrx_model and abi == "arm64-v8a" and sdk == "32",
          "Authorized USB transport did not match the Lenovo VRX/Quest Pro identity.")


def parse_file(values: tuple[str, ...]) -> tuple[int, str]:
    """Parse only the fixed regular-file size and matching SHA-256 receipt."""
    kind, length, line = values
    match = re.fullmatch(r"([a-fA-F0-9]{64})[ \t]+\*?" + re.escape(REMOTE.decode("ascii")), line)
    check(kind == "regular file" and re.fullmatch(r"[1-9][0-9]{0,9}", length) is not None
          and int(length) <= MAX_FILE and match is not None, "Invalid services.jar read-only metadata.")
    return int(length), match.group(1).lower()


def receive_jar(stream: socket.socket, output: BinaryIO, expected: int) -> None:
    """Accept only SYNC RECV data for the single bounded fixed file."""
    stream.sendall(struct.pack("<4sI", b"RECV", len(REMOTE)) + REMOTE)
    count = 0
    while True:
        packet, length = struct.unpack("<4sI", receive(stream, 8))
        if packet == b"DONE":
            check(length == 0 and count == expected, "ADB transfer length differs from preflight.")
            return
        check(packet == b"DATA" and 0 < length <= 65536 and count + length <= expected,
              "The fixed-file transfer returned an unexpected ADB packet.")
        output.write(receive(stream, length))
        count += length


def offline_version(adb: Path) -> None:
    """Verify the explicit SDK binary's offline version command only."""
    no_reparse(adb)
    check(adb.name.casefold() == "adb.exe" and adb.is_file(), "Provide an existing SDK adb.exe.")
    env = {name: os.environ[name] for name in ("SystemRoot", "WINDIR", "TEMP", "TMP")
           if name in os.environ}
    result = subprocess.run([str(adb), "version"], cwd=adb.parent, env=env, timeout=10,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    check(result.returncode == 0 and re.search(rb"(?m)^Android Debug Bridge version 1\.0\.41\b",
                                              result.stdout) is not None,
          "The specified platform-tools binary did not identify a supported offline version.")


def output_dir(name: str) -> Path:
    """Permit exactly one fresh project-local output directory."""
    check(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", name) is not None, "Invalid fresh run name.")
    out = PROJECT / "out"
    dest = out / f"reference-services-{name}"
    no_reparse(dest)
    check(out.is_dir() and not dest.exists(), "Project out is missing or the run directory already exists.")
    return dest


def local_sha(path: Path) -> str:
    """Hash the newly created local export, independent of the transport."""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def export(adb: Path, name: str) -> dict:
    """Produce one verified reference copy and never change the source device."""
    check(os.name == "nt", "Use this reference helper on the Windows project computer.")
    destination = output_dir(name)
    no_reparse(adb)
    check(adb.name.casefold() == "adb.exe" and adb.is_file(), "Provide an existing SDK adb.exe.")
    protocol = host_payload("host:version")
    check(re.fullmatch(rb"[a-fA-F0-9]{4}", protocol) is not None, "No compatible local ADB server.")
    offline_version(adb)
    transport = select_usb(host_payload("host:devices-l"))
    identity = tuple(read_value(transport, command) for command in IDENTITY_COMMANDS)
    require_identity(identity)
    expected = parse_file(tuple(read_value(transport, command) for command in FILE_COMMANDS))
    destination.mkdir(exist_ok=False)
    part = destination / "services.jar.part"
    final = destination / "services.jar"
    created = False
    try:
        with part.open("xb") as output:
            created = True
            with open_transport(transport, "sync:") as stream:
                receive_jar(stream, output, expected[0])
        check((part.stat().st_size, local_sha(part)) == expected, "Copied file failed size/SHA-256 verification.")
        check(select_usb(host_payload("host:devices-l")) == transport
              and tuple(read_value(transport, command) for command in IDENTITY_COMMANDS) == identity
              and parse_file(tuple(read_value(transport, command) for command in FILE_COMMANDS)) == expected,
              "Device or services.jar changed during the export.")
        part.rename(final)  # On Windows, the final name must not already exist.
        created = False
    finally:
        if created:
            part.unlink(missing_ok=True)
    return {
        "status": "services_jar_reference_exported",
        "file": final.relative_to(PROJECT).as_posix(),
        "bytes": expected[0],
        "sha256": expected[1],
        "reference_only": True,
    }


def main() -> int:
    """CLI entry point; emit no transport identifiers or raw device properties."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb", required=True, type=Path, help="Explicit SDK adb.exe path; only version is run.")
    parser.add_argument("--run-name", required=True, help="Unique label under the project out directory.")
    args = parser.parse_args()
    try:
        result = export(Path(os.path.abspath(args.adb)), args.run_name)
    except ExportError as error:
        print(str(error), file=sys.stderr)
        return 2
    except (OSError, subprocess.SubprocessError):
        print("The local ADB server, SDK validation, or output I/O was unavailable.", file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
