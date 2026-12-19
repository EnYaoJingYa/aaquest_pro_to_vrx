"""Verify only historical pure input-vector decoding and local transform."""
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
EXCERPT = HERE / "LenovoControllerPrediction.pure.java.inc"
EXCERPT_SHA = "21832029275565028b5bc04febacd4e2eb518109ff7c3f12859ac65df0e9f2d4"
EXCERPT_START_LINE_ONE_BASED = 89
SOURCE_SHA = "ecc4e34ac9de8b37646b86db823400670218a329ae9663b11abfed6f8bba912a"
SHELL = """package local.vrx.bridge;
public final class LenovoControllerPrediction {
    private LenovoControllerPrediction() { throw new AssertionError("synthetic-only shell"); }
    static PoseSample syntheticSample(long target, float[] raw, LocalPoseOffset grip, LocalPoseOffset aim) {
        return new PoseSample(target, raw, grip, aim);
    }
"""
EXPECTED = {
    "LenovoControllerPrediction$1.class": "c63cd06ecdfdffaf4ed2536357c27c7b0d0a20763d12d9952a0e76fbdc362f62",
    "LenovoControllerPrediction$CalibratedPose.class": "5a367ec0e9b79a4443eb96f3b62576a406d28f4da1116f29e3bd68b0ff6b4ca2",
    "LenovoControllerPrediction$LocalPoseOffset.class": "22d6a5c9e26d5f201c1fbd750787d767904e52b29d96f23f9d7388cdf6e3dfb1",
    "LenovoControllerPrediction$PoseSample.class": "530e680d001a6bd195653b41ed7a4c96d14f74e99f1ad16452358a9acaadbf07",
}
FIXTURE = """package local.vrx.bridge;
import local.vrx.bridge.LenovoControllerPrediction.LocalPoseOffset;
import local.vrx.bridge.LenovoControllerPrediction.PoseSample;
final class InputVectorHarness {
    static int n;
    static void check(boolean value) { if (!value) throw new AssertionError(n + 1); n++; }
    static boolean close(float a, float b) { return Math.abs(a-b) < 1e-5f; }
    static boolean vec(float[] a, float... b) {
        if(a.length != b.length) return false;
        for(int i=0;i<a.length;i++) if(!close(a[i],b[i])) return false;
        return true;
    }
    public static void main(String[] ignore) {
        float[] positionOffset={1,0,0}, raw={0,0,0,2, 7,8,9, 1,2,3, 4,5,6, 7,8,9, 10,11,12, 0.75f};
        float half=(float)Math.sqrt(0.5);
        LocalPoseOffset grip=new LocalPoseOffset(new float[]{0,0,90},positionOffset);
        LocalPoseOffset aim=new LocalPoseOffset(new float[]{0,0,0},new float[]{0,1,0});
        positionOffset[0]=99;
        PoseSample sample=LenovoControllerPrediction.syntheticSample(234,raw,grip,aim);
        check(sample.targetNs==234 && sample.quality==0.75f);
        check(vec(sample.orientationXyzw,0,0,0,2));
        check(vec(sample.positionMeters,7,8,9));
        check(vec(sample.linearVelocity,1,2,3));
        check(vec(sample.angularVelocity,4,5,6));
        check(vec(sample.linearAcceleration,7,8,9));
        check(vec(sample.angularAcceleration,10,11,12));
        check(vec(sample.grip.positionMeters,8,8,9) && vec(sample.aim.positionMeters,7,9,9));
        check(vec(sample.grip.orientationXyzw,0,0,half,half));
        check(vec(sample.aim.orientationXyzw,0,0,0,1));
        raw[2]=half;raw[3]=half;raw[4]=0;raw[5]=0;raw[6]=0;
        sample=LenovoControllerPrediction.syntheticSample(299,raw,grip,aim);
        check(vec(sample.grip.positionMeters,0,1,0) && vec(sample.aim.positionMeters,-1,0,0));
        check(vec(sample.grip.orientationXyzw,0,0,1,0));
        LocalPoseOffset twoAxes=new LocalPoseOffset(new float[]{90,90,0},new float[]{0,0,0});
        check(vec(twoAxes.apply(new float[]{0,0,0,1},new float[]{0,0,0}).orientationXyzw,0.5f,0.5f,0.5f,0.5f));
        check(sample.targetNs==299 && vec(sample.orientationXyzw,0,0,half,half));
        System.out.println("PASS " + n + " synthetic vector decode/transform checks");
    }
}
"""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_excerpt() -> str:
    """Load only the bundled reviewed value-types excerpt at its original lines."""
    for path in (*reversed(EXCERPT.parents), EXCERPT):
        attrs = path.lstat()
        require(not stat.S_ISLNK(attrs.st_mode) and not getattr(attrs, "st_file_attributes", 0) & 0x400,
                "Linked source path is not allowed")
    require(EXCERPT.is_file(), "Bundled excerpt is not a regular local file")
    raw = EXCERPT.read_bytes()
    require(digest(raw) == EXCERPT_SHA, "Unexpected bundled source excerpt digest")
    block = "\n".join(raw.decode("utf-8").splitlines())
    require(block.startswith("    public static final class CalibratedPose {") and
            "    public static final class PoseSample {" in block and
            "    static final class LocalPoseOffset {" in block and
            not re.search(r"\b(?:android|System|LenovoControllerHost|native|SharedMemory|LocalSocket)\b", block),
            "Invalid or non-local pose excerpt")
    # Preserve original line numbers for historical class LineNumberTable equality.
    padding = EXCERPT_START_LINE_ONE_BASED - 1 - SHELL.count("\n")
    require(padding >= 0, "Invalid original source line placement")
    return SHELL + "\n" * padding + block + "\n}\n"


def run_round(
    out: Path, source: str, java: Path, javac: Path, env: dict[str, str],
) -> dict[str, str]:
    out.mkdir()
    java_source = out / "LenovoControllerPrediction.java"
    fixture = out / "InputVectorHarness.java"
    java_source.write_text(source, encoding="utf-8", newline="\n")
    fixture.write_text(FIXTURE, encoding="utf-8", newline="\n")
    classes = out / "classes"
    classes.mkdir()
    subprocess.run(
        [javac, "-encoding", "UTF-8", "--release", "8", "-proc:none", "-classpath",
         classes, "-d", classes, java_source, fixture],
        cwd=out, env=env, check=True, timeout=60,
    )
    result = subprocess.check_output(
        [java, "-cp", classes, "local.vrx.bridge.InputVectorHarness"],
        cwd=out, env=env, text=True, timeout=30,
    ).strip()
    require(result == "PASS 14 synthetic vector decode/transform checks", f"Unexpected result: {result}")
    package = classes / "local/vrx/bridge"
    classes_seen = {
        path.name: digest(path.read_bytes()) for path in package.glob("LenovoControllerPrediction$*.class")
    }
    require(classes_seen == EXPECTED, "Nested pure-Java class hashes do not match the historical pins")
    return classes_seen


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jdk-bin", type=Path, required=True, help="Local JDK 17 bin directory")
    args = parser.parse_args()
    try:
        jdk = args.jdk_bin.resolve(strict=True)
        suffix = ".exe" if os.name == "nt" else ""
        java, javac = (jdk / (name + suffix) for name in ("java", "javac"))
        require(java.is_file() and javac.is_file(), "Expected java and javac executables")
        env = {key: value for key, value in os.environ.items() if key.upper() not in {
            "CLASSPATH", "JAVA_HOME", "_JAVA_OPTIONS", "JAVA_TOOL_OPTIONS",
            "JDK_JAVA_OPTIONS", "JDK_JAVAC_OPTIONS",
        }}
        env["JAVA_HOME"] = str(jdk.parent)
        wrapper = load_excerpt()
        out = Path(tempfile.mkdtemp(prefix="vrx-pose-vector-test-only-"))
        version = subprocess.check_output(
            [javac, "-version"], env=env, cwd=out, text=True,
            stderr=subprocess.STDOUT, timeout=20,
        ).strip()
        require(bool(re.fullmatch(r"javac 17(?:[.][\w.+-]+)?", version)), f"Expected JDK 17, got {version}")
        first, second = (run_round(out / part, wrapper, java, javac, env)
                         for part in ("first", "second"))
        require(first == second, "Independent builds disagree")
        result = {
            "status": "offline_pose_vector_verified",
            "compiler": version,
            "historical_full_source_sha256": SOURCE_SHA,
            "bundled_excerpt_sha256": EXCERPT_SHA,
            "bundled_excerpt_source_lines_one_based": [89, 173],
            "requires_project_external_source": False,
            "test_only": True,
            "checks_per_round": 14,
            "builds_equal": True,
            "nested_class_sha256_equal_to_history": first,
            "old_artifacts_used_as_build_input": False,
            "runtime_or_full_image_built": False,
            "result_dir": str(out),
        }
        receipt = json.dumps(result, indent=2) + "\n"
        (out / "result.json").write_text(receipt, encoding="utf-8")
        print(receipt, end="")
        return 0
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"Pure pose vector validation failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
