"""Replay local S1154 ControllerProbe records through the production ARM64 gate."""
import argparse
import json
from pathlib import Path
import re
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from test_controller_registration import compile_probe, execute


def replay(elf, path):
    streams = [[], []]
    with path.open(encoding="utf-8-sig") as source:
        for line in source:
            if "stream=sample hand=" not in line:
                continue
            text = line.split("stream=sample ", 1)[1]
            data = {k: json.loads(v) for k, v in re.findall(r"(\w+)=([^\s]+)", text)}
            if data["hand"] not in (0, 1):
                raise ValueError("Unrecognized hand")
            streams[data["hand"]].append(data)
    report = {}
    for hand, stream in enumerate(streams):
        if not stream:
            continue
        # The emulator has a fixed scratch area. Never silently split a continuous session.
        if len(stream) > 650:
            raise ValueError("Use a shorter probe session (up to 650 samples per hand)")
        poses = []
        base = stream[0]["measured"] - 1_000_000
        for data in stream:
            t, capture = ((data[key] - base) // 1000 for key in ("t", "measured"))
            if not 0 < capture <= t or t >= 2**32:
                raise ValueError("Invalid timestamps")
            poses.append((*data["q"], *data["body"]))
            poses.append((t, capture, 0, 0, *data["v"]))
        poses.extend((0, 0, 0, 1, *data["w"]) for data in stream)
        status, _, counts = execute(elf, poses, t0=len(stream), flags=1 << 36)
        row = {key: (counts >> (i*16)) & 65535 for i, key in
               enumerate(("accepted", "confirming", "jump", "stale"))}
        if status or sum(row.values()) != len(stream):
            raise RuntimeError("ARM64 replay incomplete")
        report[hand] = row
    if not report:
        raise ValueError("No samples found")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("logs", nargs="+", type=Path)
    args = parser.parse_args()
    (ROOT / "out").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT / "out") as work:
        binary = compile_probe(Path(work), True)
        print(json.dumps({str(p): replay(binary, p) for p in args.logs}, indent=2))
