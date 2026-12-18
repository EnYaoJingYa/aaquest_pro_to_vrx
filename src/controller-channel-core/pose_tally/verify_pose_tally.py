"""Rebuild the historical ordinary pose tally against a synthetic value record."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

PINS = {
    "ControllerPoseTally.java": "a2620c155c91622b483d4f72c5b446ee007b82f313977ad1f29dbbd1c88d7da5",
    "fixtures/LenovoControllerPoseBridge.java": "a5ab43c691d2e052b0d37206a93f2c71d2e9980a5b685b506ec5806c6c83dcda",
    "fixtures/TallyHarness.java": "295d4a5ca2d42ca6c35d33f5d983f5ebffe25dc7332958a31844f2d39fa305a3",
}
EXPECTED_CLASS = "local/vrx/bridge/ControllerPoseTally.class"
HISTORIC_CLASS_SHA = "0d864a29d0a3ff54a3992cd0aad85cf194db99dbb543b15c09b4e68ce13cfa2f"
SUCCESS = "PASS 12 synthetic aggregate evidence checks"


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def compile_and_test(
    output: Path, inputs: list[Path], javac: Path, java: Path, env: dict[str, str],
) -> dict[str, str]:
    """One build in a clean directory, with no access to previous classes."""
    output.mkdir()
    subprocess.run(
        [javac, "-encoding", "UTF-8", "--release", "8", "-proc:none",
         "-classpath", output, "-d", output, *inputs],
        env=env, cwd=output, check=True, timeout=60,
    )
    test = subprocess.check_output(
        [java, "-cp", output, "local.vrx.bridge.TallyHarness"],
        env=env, cwd=output, text=True, timeout=30,
    ).strip()
    if test != SUCCESS:
        raise ValueError(f"Unexpected fixture response: {test!r}")
    classes = {
        item.relative_to(output).as_posix(): sha(item)
        for item in sorted(output.rglob("*.class"))
        if item.is_file()
    }
    if classes.get(EXPECTED_CLASS) != HISTORIC_CLASS_SHA:
        raise ValueError("Fresh production tally class does not match the historical hash")
    return classes


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jdk-bin", required=True, type=Path, help="JDK 17 bin directory")
    args = parser.parse_args()
    output = Path(tempfile.mkdtemp(prefix="vrx-pose-tally-rebuild-"))
    try:
        bin_dir = args.jdk_bin.resolve(strict=True)
        suffix = ".exe" if os.name == "nt" else ""
        javac, java = (bin_dir / (name + suffix) for name in ("javac", "java"))
        env = {name: value for name, value in os.environ.items() if name.upper() not in {
            "CLASSPATH", "_JAVA_OPTIONS", "JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS",
            "JDK_JAVAC_OPTIONS", "JAVA_HOME",
        }}
        env["JAVA_HOME"] = str(bin_dir.parent)
        version = subprocess.check_output(
            [javac, "-version"], env=env, cwd=output, text=True,
            stderr=subprocess.STDOUT, timeout=20,
        ).strip()
        if not re.fullmatch(r"javac 17(?:[.][\w.+-]+)?", version):
            raise ValueError(f"Expected JDK 17, found {version!r}")
        here = Path(__file__).resolve().parent
        inputs = [here / name for name in PINS]
        for relative, path in zip(PINS, inputs):
            if sha(path) != PINS[relative]:
                raise ValueError(f"Pinned source bytes changed: {relative}")
        first, second = (
            compile_and_test(output / name, inputs, javac, java, env)
            for name in ("first", "second")
        )
        if first != second:
            raise ValueError("Independent builds differ")
        receipt = json.dumps({
            "status": "offline_pose_tally_verified",
            "compiler": version,
            "synthetic_checks_per_build": 12,
            "builds_equal": True,
            "class_sha256": first[EXPECTED_CLASS],
            "historical_class_hash_match": True,
            "compared_class_count": len(first),
            "source_sha256": PINS["ControllerPoseTally.java"],
            "synthetic_input_not_runtime": True,
            "full_firmware": False,
            "result_directory": str(output),
        }, indent=2)
        (output / "result.json").write_text(receipt + "\n", encoding="utf-8")
        print(receipt)
        return 0
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        print(f"Pose tally verification failed in {output}: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
