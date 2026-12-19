"""Test only the historical in-memory event cursor, not its runtime adapter."""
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
import tempfile

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parents[2].parent / "LenovoControllerInput.java"
SOURCE_SHA = "a2dac7fbdfbddc359d65f3a704634346bd75850599f168f4d8258fcb072cd956"
FIXTURE_SHA = "8ebd97bcdad5eda451c0d277ec287fc0ed2290ffe1b8f6001d932ef160d77482"
START = "    public enum Control {"
SAFE_SHELL = """package local.vrx.bridge;

import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;

public final class LenovoControllerInput {
    private LenovoControllerInput() { throw new AssertionError("Offline fixture only"); }
"""
EXPECTED = {
    "LenovoControllerInput$1.class": "860e2609e3b2d7f7067a4fb78589d2638e222ca5cb0eeaa31047e3fb427faccc",
    "LenovoControllerInput$Control.class": "60c8daf9e161497bdf84f7c988e7e0850ee3b09b6aaa1df4dd5ed2fb333c06f2",
    "LenovoControllerInput$Cursor.class": "5a6f8496a790abb580d8e85b36abb3de71223c3770b323e58d0a86347a22ee2b",
    "LenovoControllerInput$Event.class": "960e1bf111a4da7a3614aef7d916c7807903ae56c9542f695b9198c1261a5f16",
}


def read_bytes(path: Path) -> bytes:
    """Reject links in this narrowly scoped checkout and input path."""
    for candidate in (*reversed(path.parents), path):
        info = candidate.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError(f"Linked input forbidden: {candidate}")
    if not path.is_file():
        raise ValueError(f"Not a regular file: {path}")
    return path.read_bytes()


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def excerpt(raw: bytes) -> str:
    """Select only the three pinned pure in-memory declarations."""
    if digest(raw) != SOURCE_SHA:
        raise ValueError("Original source digest does not match the v32 build record")
    source = raw.decode("utf-8").splitlines()
    marks = [index for index, line in enumerate(source) if line == START]
    if len(marks) != 1:
        raise ValueError("Pure cursor declaration not found")
    begin = marks[0]
    tail = "\n".join(source[begin:]) + "\n"
    if (
        "    public static final class Event {" not in tail
        or "    static final class Cursor {" not in tail
        or tail.rstrip()[-1:] != "}"
        or re.search(r"\b(?:android|SharedMemory|RemoteException|LenovoControllerHost|native|LocalSocket)\b", tail)
    ):
        raise ValueError("Unsafe or incomplete cursor excerpt")
    # Keep original line numbers so the nested class LineNumberTable is comparable.
    padding = begin - SAFE_SHELL.count("\n")
    if padding < 0:
        raise ValueError("Unexpected source line geometry")
    return SAFE_SHELL + "\n" * padding + tail


def run_round(
    out: Path, source: str, fixture: bytes, javac: Path, java: Path, env: dict[str, str],
) -> dict[str, str]:
    """Compile and test the inert shell and parser in a fresh directory."""
    out.mkdir()
    classes = out / "classes"
    classes.mkdir()
    wrapper = out / "LenovoControllerInput.java"
    test = out / "InputHarness.java"
    wrapper.write_text(source, encoding="utf-8", newline="\n")
    test.write_bytes(fixture)
    subprocess.run(
        [javac, "-encoding", "UTF-8", "--release", "8", "-proc:none", "-classpath", classes,
         "-d", classes, wrapper, test],
        env=env, cwd=out, check=True, timeout=60,
    )
    output = subprocess.check_output(
        [java, "-cp", classes, "local.vrx.bridge.InputHarness"], env=env, cwd=out, text=True, timeout=30,
    ).strip()
    if output != "PASS 13 synthetic event-cursor checks":
        raise ValueError(f"Unexpected fixture output: {output!r}")
    package = classes / "local/vrx/bridge"
    nested = {item.name: digest(item.read_bytes()) for item in package.glob("LenovoControllerInput$*.class")}
    if nested != EXPECTED:
        raise ValueError(f"Scoped nested classes do not match the historical hashes: {nested}")
    return nested


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jdk-bin", type=Path, required=True)
    args = parser.parse_args()
    try:
        bin_dir = args.jdk_bin.resolve(strict=True)
        suffix = ".exe" if os.name == "nt" else ""
        javac, java = (bin_dir / (name + suffix) for name in ("javac", "java"))
        env = {key: value for key, value in os.environ.items() if key.upper() not in {
            "CLASSPATH", "_JAVA_OPTIONS", "JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS",
            "JDK_JAVAC_OPTIONS", "JAVA_HOME",
        }}
        env["JAVA_HOME"] = str(bin_dir.parent)
        version = subprocess.check_output(
            [javac, "-version"], env=env, cwd=HERE, text=True,
            stderr=subprocess.STDOUT, timeout=20,
        ).strip()
        if not re.fullmatch(r"javac 17(?:[.][\w.+-]+)?", version):
            raise ValueError(f"Expected JDK 17, found {version!r}")
        wrapped = excerpt(read_bytes(SOURCE))
        fixture = read_bytes(HERE / "fixtures/InputHarness.java")
        if digest(fixture) != FIXTURE_SHA:
            raise ValueError("Unexpected synthetic fixture hash")
        out = Path(tempfile.mkdtemp(prefix="vrx-cursor-test-only-"))
        first, second = (run_round(out / part, wrapped, fixture, javac, java, env)
                         for part in ("first", "second"))
        if first != second:
            raise ValueError("Independent nested-class hashes differ")
        report = {
            "status": "offline_event_cursor_verified",
            "compiler": version,
            "test_only": True,
            "checks_per_round": 13,
            "runs_match_each_other": True,
            "nested_class_sha256_matches_history": first,
            "historical_source_sha256": SOURCE_SHA,
            "real_outer_class_not_rebuilt": True,
            "device_or_runtime_access": False,
            "dex_or_apk_built": False,
            "result_dir": str(out),
        }
        receipt = json.dumps(report, indent=2) + "\n"
        (out / "result.json").write_text(receipt, encoding="utf-8")
        print(receipt, end="")
        return 0
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"Offline event cursor verification failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
