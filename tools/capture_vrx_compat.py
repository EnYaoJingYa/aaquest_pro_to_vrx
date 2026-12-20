"""Timed, optional VRX diagnostics. Never clear logcat, change tracking or reboot."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import time

ROOT = Path(__file__).resolve().parents[1]
TAG = "log.tag.VrxCompat"
FILTER = ("vrx-controller-scaffold:I", "ControllerPoseGateway:I", "VrxControllerHeads:I",
          "VrxDisplay:I", "CompositorVR:I", "SCTRL:I", "GuardianTelemetry:I",
          "GuardianMapMgr:I", "AutoStationaryHelper:I", "GuardianSystem:I",
          "SetFloorHeightChildStateMachine:I", "GuardianMapDataMgr:I",
          "GuardianGatekeeperAndSysPropMgr:I", "SafetyBoundMgr:I", "DisplaySurface:I",
          "Telemetry:W", "[CT]:W", "Tracking:W", "VrxMetaCameraSource:I", "*:S")


def snapshot(raw, power):
    """Retain head validity and timing, never room IDs, maps or anchor coordinates."""
    head = next((line.strip() for line in raw.splitlines()
                 if "Tracking Level:" in line and "READ AS POSE" not in line
                 and "InHand:" not in line), "")
    # Shared memory can retain Valid: Yes for many minutes after sleep.
    # Record relative age, never addresses, serial numbers or world coordinates.
    head_time = re.search(r"Time:\s*(\d+(?:\.\d+)?)", head)
    hands = {}
    side = None
    for line in raw.splitlines():
        if "Controller SharedMemory" in line:
            match = re.search(r":\s+(Left|Right)\b", line)
            side = match[1].lower() if match else None
        elif side and "READ AS POSE" in line:
            stamp = re.search(r"Time:\s*(\d+(?:\.\d+)?)", line)
            if stamp and head_time:
                hands[side] = {"relative_age_ms": round(1000*(float(head_time[1])-float(stamp[1]))),
                               "reported_valid": bool(re.search(r"\bValid:\s*Yes\b", line))}
            side = None
    wake = next((line.strip() for line in power.splitlines() if "mWakefulness=" in line), "")
    events = []
    for line in raw.splitlines():
        if not line.lstrip().startswith("{") or '"messages"' not in line:
            continue
        try:
            messages = json.loads(line).get("messages", [])
        except json.JSONDecodeError:
            continue
        for item in messages:
            name = item.get("event")
            if name not in ("LocalizationAttempt", "HMD-Tracking Level Update", "Camera Data Issue"):
                continue
            data = item.get("additional_data") or {}
            if not isinstance(item.get("ts"), (float, int)):
                continue
            fields = ("engine_state", "new_level", "old_level", "loc_success", "capture_timestamp_issue")
            events.append({"ts": item["ts"], "event": name,
                           "additional_data": {key: data[key] for key in fields if key in data}})
    # Store only numeric counters. Never persist a service dump or room IDs.
    def value(pattern, cast):
        match = re.search(pattern, raw, re.M)
        return cast(match[1]) if match else None
    progress = {
        "device_s": value(r"^\s*Dump Timestamp:\s*(\d+(?:\.\d+)?)", float),
        "head_s": float(head_time[1]) if head_time else None,
        "frames": value(r"Total Frame Count:\s*(\d+)", int),
        "imu": value(r"Total Sample Count:\s*(\d+)", int),
        "engine": value(r"^\s*\* Engine State:\s*(\w+)", str),
    }
    return {"h": wake + "\n" + head, "events": events, "controllers": hands,
            "sample_time": time.time(), "progress": progress}


BOOT = "/proc/sys/kernel/random/boot_id"


def restore_tag(shell, session, original):
    """Handle a transient USB outage without crossing a reboot or changing another override."""
    for attempt in range(6):
        try:
            if shell("cat", BOOT) != session:
                return  # Non-persistent log.tag.* vanished on reboot.
            current = shell("getprop", TAG)
            if current != "D" or current == original:
                return
            shell("setprop", TAG, original or "''")
            if shell("getprop", TAG) == original:
                return
        except (subprocess.SubprocessError, OSError):
            pass
        if attempt < 5:
            time.sleep(2)
    raise RuntimeError("USB unavailable or log tag restore failed. Check log.tag.VrxCompat.")


def record(adb, seconds, folder):
    def shell(*args):
        return subprocess.check_output([*adb, "shell", *args], text=True, encoding="utf8",
                                       errors="replace", timeout=12).strip()

    if (shell("getprop", "ro.product.vendor.model") != "VRX" or
            shell("getprop", "init.svc.vrx-controller-scaffold") != "running"):
        raise RuntimeError("Select the hybrid VRX with the controller service running")
    session = shell("cat", BOOT)
    if not session:
        raise RuntimeError("Cannot identify boot session")
    original = shell("getprop", TAG)
    if not re.fullmatch(r"[a-zA-Z0-9_.-]*", original):
        raise ValueError("Unexpected original log tag")
    folder.mkdir(parents=True, exist_ok=False)
    with (folder / "device.log").open("xb") as output, (folder / "tracking.jsonl").open(
            "x", encoding="utf8") as rows:
        process = subprocess.Popen([*adb, "logcat", "-T", "1", "-v", "epoch", *FILTER], stdout=output)
        try:
            shell("setprop", TAG, "D")
            if shell("getprop", TAG) != "D":
                raise RuntimeError("Cannot enable VRX diagnostics")
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                if process.poll() is not None:
                    raise RuntimeError("ADB log stream stopped")
                before = shell("getprop", "init.svc_debug_pid.trackingservice")
                worn = shell("getprop", "sys.hmt.mounted")
                sample = snapshot(shell("dumpsys", "TrackingService"), shell("dumpsys", "power"))
                after = shell("getprop", "init.svc_debug_pid.trackingservice")
                if shell("cat", BOOT) != session:
                    raise RuntimeError("Boot changed during tracking capture")
                if worn in ("0", "1"):
                    sample["mounted"] = worn == "1"
                if before.isdecimal() and before == after:
                    sample["session"] = before
                else:
                    sample["session"] = None
                # Local digest correlates reboots without storing the boot identifier.
                sample["boot_id"] = hashlib.sha256(session.encode()).hexdigest()[:16]
                rows.write(json.dumps(sample) + "\n")
                rows.flush()
                time.sleep(max(0, min(2, end - time.monotonic())))
        finally:
            try:
                restore_tag(shell, session, original)
            finally:
                process.terminate()
                process.wait(timeout=5)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serial", required=True, help="USB hybrid VRX serial")
    parser.add_argument("--seconds", type=int, default=30)
    args = parser.parse_args()
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", args.serial) or not 1 <= args.seconds <= 300:
        parser.error("Use a USB serial and a duration of 1 to 300 seconds")
    target = ROOT / "out" / "diagnostics" / ("compat-" + str(time.time_ns()))
    print(target, flush=True)
    record(["adb", "-s", args.serial], args.seconds, target)
