"""Timed, optional VRX diagnostics. Never clear logcat, change tracking or reboot."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import time

ROOT = Path(__file__).resolve().parents[1]
TAG = "log.tag.VrxCompat"
INPUT_FILTER = ("VrxCompat:D", "vrx-controller-scaffold:I", "ControllerPoseGateway:I", "*:S")
HAND_FILTER = ("TrackingFidelityService:I", "TrackingService:D", "HandTracker:I",
               "VrxMetaCameraStream:D", "VrxMetaCameraProvider:I", "ControllerNotifications:I",
               "ClientInputSettings:I", "ClientInputInterface:I", "InputDeviceManager:D",
               "ServiceInputManager:D", "InputSystemSettingsHelper:D", "XRINPUT:D",
               "ModalityTransitionsPolicyManager:D", "ControllerHandsTransitionObserver:D",
               "PinchObserver:I", "OpenXR_Hands:I", "Tracking:I", "AndroidRuntime:E", "*:S")
FILTER = ("VrxCompat:D", "SCTRL_CLIENT:D",
          "vrx-controller-scaffold:I", "ControllerPoseGateway:I", "VrxControllerHeads:I",
          "VrxControllerPrediction:I", "QVRServiceTrackerNative:E", "VrxControllerQvrHead:I",
          "MRSS:I", "UsbDeviceManager:E",
          "ControllerManagement:D", "HandShankService:I", "VrxMetaCameraPlatform:I",
          "VrxDisplay:I", "CompositorVR:I", "SCTRL:I", "GuardianTelemetry:I",
          "GuardianMapMgr:I", "AutoStationaryHelper:I", "GuardianSystem:I",
          "SetFloorHeightChildStateMachine:I", "GuardianMapDataMgr:I",
          "GuardianGatekeeperAndSysPropMgr:I", "SafetyBoundMgr:I", "DisplaySurface:I",
          "Telemetry:W", "[CT]:W", "Tracking:I", "VrxMetaCameraSource:I",
          "VrxMetaColorStream:I", "VrxQvrCamera:W", "VrxMetaImu:I", "VrxDirectImu:W", "VrApi:I", "SurfaceFlinger:E",
          "GuardianPassthroughMgr:I", "GuardianRender:I", "VrGuardianService:I",
          "VrSensors-HidlWrapper:W", "libsensortelemetry:E", "AndroidRuntime:E", "libc:F", "*:S")


def optical_hand_state(raw):
    """Read the v74 hand engine, never export hand size, landmarks or telemetry."""
    start, end = "HandTrackingState Begin", "HandTrackingState End"
    if raw.count(start) != 1 or raw.count(end) != 1:
        return None
    payload, marker, _ = raw.partition(start)[2].partition(end)
    if not marker:
        return None
    try:
        data = json.loads(payload)
    except (ValueError, RecursionError):
        return None
    state = data.get("hand_tracking_state") if isinstance(data, dict) else None
    if not isinstance(state, dict):
        return None
    result = {}
    stage = state.get("state_translator")
    if stage in ("CREATED", "INITIALIZED", "STARTED", "RUNNING", "STOPPED", "SUSPENDED", "PAUSED"):
        result["state"] = stage
    if type(state.get("running_assets_initialized")) is bool:
        result["assets_ready"] = state["running_assets_initialized"]
    for name in ("camera_fps", "process_fps"):
        value = state.get(name)
        if type(value) in (int, float) and 0 <= value <= 1000 and math.isfinite(value):
            result[name] = value
    poses = state.get("valid_hand_poses")
    if (isinstance(poses, list) and len(poses) == 2
            and all(type(n) is int and n >= 0 for n in poses)):
        result["valid_hand_poses"] = poses
    return result or None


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
    levels = {}
    for line in raw.splitlines():
        if "Controller SharedMemory" in line:
            match = re.search(r":\s+(Left|Right)\b", line)
            side = match[1].lower() if match else None
            levels = {}
        elif side and "Triggers:" in line:
            # The tr(...) fields above this line are counters, not travel.
            pair = re.fullmatch(r"\s*Triggers:\s+fore\s+(\d+\.\d+)\s+grip:\s+(\d+\.\d+)\s*", line)
            levels = {}
            if pair and all(0 <= float(v) <= 1 for v in pair.groups()):
                levels = {"trigger": float(pair[1]), "squeeze": float(pair[2])}
        elif side and "READ AS POSE" in line:
            stamp = re.search(r"Time:\s*(\d+(?:\.\d+)?)", line)
            if stamp and head_time:
                hands[side] = {"relative_age_ms": round(1000*(float(head_time[1])-float(stamp[1]))),
                               "reported_valid": bool(re.search(r"\bValid:\s*Yes\b", line)), **levels}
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
            "bare_hands": optical_hand_state(raw),
            "sample_time": time.time(), "progress": progress}


BOOT = "/proc/sys/kernel/random/boot_id"


def restore_tag(shell, session, original):
    """Handle a transient USB outage without crossing a reboot or changing another override."""
    # The USB gadget can disappear for over a minute while Android retries
    # adb,xrsp. Keep checking the selected serial and original boot only.
    attempts = 46
    for attempt in range(attempts):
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
        if attempt + 1 < attempts:
            time.sleep(2)
    raise RuntimeError("USB unavailable or log tag restore failed. Check log.tag.VrxCompat.")


def guidebook_service(shell):
    """Query the exact component named by v74 Settings without launching it."""
    package = "com.oculus.guidebook"
    short = package + "/.DirectTouchNuxService"
    full = package + "/" + package + ".DirectTouchNuxService"
    try:
        result = shell("cmd", "package", "query-services", "--components", "--user", "current", "-n", full)
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    if any(line.strip() in (short, full) for line in result.splitlines()):
        return "resolved"
    if result.strip() == "No services found":
        return "not_resolved"
    return "unknown"


def record(adb, seconds, folder, *, hands=False, controller_input=False):
    if hands and controller_input:
        raise ValueError("Select one capture mode")
    read_only = hands or controller_input
    tags = INPUT_FILTER if controller_input else HAND_FILTER if hands else FILTER

    def shell(*args):
        return subprocess.check_output([*adb, "shell", *args], text=True, encoding="utf8",
                                       errors="replace", timeout=12).strip()

    if (shell("getprop", "ro.product.vendor.model") != "VRX" or
            shell("getprop", "init.svc.vrx-controller-scaffold") != "running"):
        raise RuntimeError("Select the hybrid VRX with the controller service running")
    session = shell("cat", BOOT)
    if not session:
        raise RuntimeError("Cannot identify boot session")
    guidebook = guidebook_service(shell) if hands else None
    original = "" if read_only else shell("getprop", TAG)
    if not re.fullmatch(r"[a-zA-Z0-9_.-]*", original):
        raise ValueError("Unexpected original log tag")
    folder.mkdir(parents=True, exist_ok=False)
    with (folder / "device.log").open("xb") as output, (folder / "tracking.jsonl").open(
            "x", encoding="utf8") as rows:
        def follow():
            return subprocess.Popen([*adb, "logcat", "-b", "main,system,crash,tracking",
                                     "-T", "1", "-v", "epoch", *tags],
                                    stdout=output)

        def sample_once():
            before = shell("dumpsys", "--pid", "TrackingService")
            worn = shell("getprop", "sys.hmt.mounted")
            sample = snapshot(shell("dumpsys", "TrackingService"), shell("dumpsys", "power"))
            after = shell("dumpsys", "--pid", "TrackingService")
            if shell("cat", BOOT) != session:
                raise RuntimeError("Boot changed during tracking capture")
            if hands:
                sample["guidebook_at_start"] = guidebook
            if worn in ("0", "1"):
                sample["mounted"] = worn == "1"
            sample["session"] = before if before.isdecimal() and before == after else None
            return sample

        process = follow()
        try:
            if not read_only:
                shell("setprop", TAG, "D")
                if shell("getprop", TAG) != "D":
                    raise RuntimeError("Cannot enable VRX diagnostics")
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                try:
                    if process.poll() is not None:
                        if shell("cat", BOOT) != session:
                            raise RuntimeError("Boot changed during tracking capture")
                        process = follow()
                    sample = sample_once()
                    if process.poll() is not None:
                        raise OSError("ADB log stream stopped")
                except (OSError, subprocess.SubprocessError):
                    # A USB mode change terminates logcat. Never interpolate
                    # head progress across this gap or mix two boot sessions.
                    sample = {"h": "", "events": [], "controllers": {}, "session": None,
                              "sample_time": time.time(), "transport_gap": True}
                # Local digest correlates reboots without storing the boot identifier.
                sample["boot_id"] = hashlib.sha256(session.encode()).hexdigest()[:16]
                rows.write(json.dumps(sample) + "\n")
                rows.flush()
                time.sleep(max(0, min(0.25 if controller_input else 2, end - time.monotonic())))
        finally:
            try:
                if not read_only:
                    restore_tag(shell, session, original)
            finally:
                process.terminate()
                process.wait(timeout=5)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serial", required=True, help="USB hybrid VRX serial")
    parser.add_argument("--seconds", type=int, default=30)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--hands", action="store_true",
                      help="Read existing Quest hands and camera logs without changing log tags")
    mode.add_argument("--controller-input", action="store_true",
                      help="Read trigger and squeeze levels without changing log tags")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", args.serial) or not 1 <= args.seconds <= 300:
        parser.error("Use a USB serial and a duration of 1 to 300 seconds")
    target = ROOT / "out" / "diagnostics" / ("compat-" + str(time.time_ns()))
    print(target, flush=True)
    record(["adb", "-s", args.serial], args.seconds, target, hands=args.hands,
           controller_input=args.controller_input)
