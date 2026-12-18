"""Rebuild and test the pure Java controller channel parser with no device access."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

SOURCES = {
    "ControllerChannels1154.java": "12d5a1d5f80f1d0948cc58942416749df986c112ecd6eee6cad1cd836595fca7",
    "ChannelHarness.java": "1e0a1e86bfa3b7c278a96badf288aee838116ca6fa0de75baca9ca5d6aeaf7e6",
}
PACKAGE = "local.vrx.bridge"
EXPECTED = "PASS 19 synthetic ownership/parser checks; no device or transport"


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def class_hashes(directory: Path) -> dict[str, str]:
    files = {
        path.relative_to(directory).as_posix(): sha(path)
        for path in sorted(directory.rglob("*.class"))
        if path.is_file()
    }
    if not files:
        raise ValueError("The compiler emitted no Java class files")
    return files


def verify() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jdk-bin", type=Path, required=True, help="JDK 17 bin directory")
    args = parser.parse_args()
    bin_dir = args.jdk_bin.resolve(strict=True)
    suffix = ".exe" if os.name == "nt" else ""
    javac, java = (bin_dir / (name + suffix) for name in ("javac", "java"))
    if not javac.is_file() or not java.is_file():
        raise FileNotFoundError("Expected both javac and java under --jdk-bin")
    here = Path(__file__).resolve().parent
    for name, expected in SOURCES.items():
        if sha(here / name) != expected:
            raise ValueError(f"Pinned source bytes changed: {name}")
    env = {key: value for key, value in os.environ.items() if key.upper() not in {
        "CLASSPATH", "_JAVA_OPTIONS", "JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS",
        "JDK_JAVAC_OPTIONS", "JAVA_HOME",
    }}
    env["JAVA_HOME"] = str(bin_dir.parent)
    result_path = Path(tempfile.mkdtemp(prefix="vrx-channel-core-"))
    try:
        version = subprocess.check_output(
            [javac, "-version"], env=env, cwd=result_path, text=True,
            stderr=subprocess.STDOUT, timeout=20,
        ).strip()
        if not re.fullmatch(r"javac 17(?:[.][\w.+-]+)?", version):
            raise ValueError(f"Expected JDK 17, found {version!r}")
        hashes = []
        for output_name in ("first", "second"):
            output = result_path / output_name
            output.mkdir()
            subprocess.run(
                [javac, "-encoding", "UTF-8", "--release", "8", "-proc:none",
                 "-classpath", output, "-d", output, *(here / name for name in SOURCES)],
                env=env, cwd=result_path, check=True, timeout=60,
            )
            outcome = subprocess.check_output(
                [java, "-cp", output, f"{PACKAGE}.ChannelHarness"],
                env=env, cwd=result_path, text=True, timeout=30,
            ).strip()
            if outcome != EXPECTED:
                raise ValueError(f"Unexpected test result: {outcome!r}")
            hashes.append(class_hashes(output))
        if hashes[0] != hashes[1]:
            raise ValueError("Independent builds did not produce identical class files")
        record = {
            "status": "offline_channel_parser_verified",
            "compiler": version,
            "independent_rebuild_equal": True,
            "synthetic_checks_passed": 19,
            "class_sha256": hashes[0],
            "source_sha256": SOURCES,
            "full_firmware": False,
            "result_directory": str(result_path),
        }
        result = json.dumps(record, indent=2)
        (result_path / "result.json").write_text(result + "\n", encoding="utf-8")
        print(result)
        return 0
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        print(f"Channel parser failed in {result_path}: {error}")
        return 1


if __name__ == "__main__":
    raise SystemExit(verify())
