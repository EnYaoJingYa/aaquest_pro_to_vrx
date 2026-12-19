"""Validate synthetic Quest app lifecycle receipts, never hardware acceptance."""

from __future__ import annotations

import json
import sys
from typing import Any

MAX_INPUT = 512 * 1024
MAX_EVENTS = 4096
PHASE_TIMEOUT_MS = 5_000
LONG_RUN_MS = 600_000
MAX_RENDER_GAP_MS = 15_000
PROVENANCE = "synthetic_fixture_only"
APP = "fixture.openxr.sample"
HOME = "fixture.quest.home"

# Independent producers are modeled explicitly. In particular, foreground
# callbacks cannot substitute for XR focus or a displayed app/home frame.
PRODUCER = {
    "launch": "driver",
    "pause": "driver",
    "resume": "driver",
    "return_home": "driver",
    "activity_resumed": "activity",
    "activity_paused": "activity",
    "xr_focused": "openxr",
    "xr_unfocused": "openxr",
    "app_presented": "frame_observer",
    "home_presented": "frame_observer",
    "home_focused": "shell",
    "app_failed": "activity",
    "xr_session_lost": "openxr",
}
RECEIPT_KEYS = {"schema", "provenance", "fixture_run", "long_session", "events"}
EVENT_KEYS = {"seq", "ms", "run", "kind", "producer", "subject", "session", "frame"}

NOT_PROVEN = (
    "real_activity_lifecycle_and_resident_runtime",
    "physical_display_or_per_eye_frames",
    "real_audio_tracking_controllers_or_passthrough",
    "real_game_launch_resume_home_or_stability",
)


class InvalidReceipt(ValueError):
    """The input is not an admissible synthetic receipt or did not meet the fixture contract."""


def require(ok: bool, message: str) -> None:
    """Reject incomplete or contradictory evidence."""
    if not ok:
        raise InvalidReceipt(message)


def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Reject duplicate JSON fields rather than allowing silent overrides."""
    result: dict[str, Any] = {}
    for key, value in pairs:
        require(key not in result, f"duplicate field: {key}")
        result[key] = value
    return result


def validate(value: object) -> dict[str, Any]:
    """Validate one synthetic run with independently tagged witnesses."""
    require(isinstance(value, dict) and set(value) == RECEIPT_KEYS, "unexpected receipt schema")
    assert isinstance(value, dict)
    require(type(value["schema"]) is int and value["schema"] == 1, "unknown schema")
    require(value["provenance"] == PROVENANCE, "only synthetic fixtures are admissible")
    run = value["fixture_run"]
    require(isinstance(run, str) and run.startswith("fixture-") and 9 <= len(run) <= 64, "invalid fixture run")
    require(type(value["long_session"]) is bool, "long_session must be boolean")
    events = value["events"]
    require(isinstance(events, list) and 1 <= len(events) <= MAX_EVENTS, "invalid event count")

    last_ms = last_app_frame = -1
    last_home_frame = -1
    phase = "new"
    started_ms = 0
    app_witnesses: set[str] = set()
    home_witnesses: set[str] = set()
    app_session: str | None = None
    sample_first: int | None = None
    sample_last: int | None = None
    sample_count = 0
    required = {
        "launching": {"activity_resumed", "xr_focused"},
        "pausing": {"activity_paused", "xr_unfocused"},
        "resuming": {"activity_resumed", "xr_focused"},
        "going_home": {"activity_paused", "xr_unfocused"},
    }

    for seq, row in enumerate(events, 1):
        require(isinstance(row, dict) and set(row) == EVENT_KEYS, f"event {seq}: unexpected schema")
        kind, source, subject = row["kind"], row["producer"], row["subject"]
        ts, frame, session = row["ms"], row["frame"], row["session"]
        require(type(row["seq"]) is int and row["seq"] == seq, f"event {seq}: sequence mismatch")
        require(type(ts) is int and 0 <= ts <= 86_400_000 and ts > last_ms,
                f"event {seq}: non-increasing fixture clock")
        require(row["run"] == run, f"event {seq}: mixed fixture runs")
        require(isinstance(kind, str) and kind in PRODUCER and source == PRODUCER[kind],
                f"event {seq}: wrong witness producer")
        require(kind not in {"app_failed", "xr_session_lost"}, f"event {seq}: {kind}")
        last_ms = ts

        is_home = kind in {"home_focused", "home_presented"}
        require(subject == (HOME if is_home else APP), f"event {seq}: wrong subject")
        if is_home or source == "driver" or source == "activity":
            require(session is None, f"event {seq}: extra session identifier")
        else:
            require(isinstance(session, str) and session.startswith("fixture-session-")
                    and 17 <= len(session) <= 64, f"event {seq}: missing synthetic XR session")
            if app_session is None:
                require(kind == "xr_focused", f"event {seq}: XR session not established")
                app_session = session
            require(session == app_session, f"event {seq}: session changed")

        if kind in {"app_presented", "home_presented"}:
            require(type(frame) is int and frame > 0, f"event {seq}: missing frame id")
            if is_home:
                require(frame > last_home_frame, f"event {seq}: duplicate home frame")
                last_home_frame = frame
            else:
                require(frame > last_app_frame, f"event {seq}: stale app frame")
                last_app_frame = frame
        else:
            require(frame is None, f"event {seq}: extra frame id")

        if phase in required:
            require(ts - started_ms <= PHASE_TIMEOUT_MS, f"event {seq}: {phase} timed out")

        driver_transitions = {
            "launch": ("new", "launching"),
            "pause": ("launched", "pausing"),
            "resume": ("paused", "resuming"),
            "return_home": ("resumed", "going_home"),
        }
        if kind in driver_transitions:
            before, after = driver_transitions[kind]
            require(phase == before, f"event {seq}: {kind} out of order")
            if kind == "return_home" and value["long_session"]:
                require(sample_first is not None and sample_last is not None
                        and sample_last - sample_first >= LONG_RUN_MS, "long session window too short")
                require(ts - sample_last <= MAX_RENDER_GAP_MS, "long session tail gap")
            phase, started_ms = after, ts
            app_witnesses.clear()
            continue

        if phase in required and kind in required[phase]:
            require(kind not in app_witnesses, f"event {seq}: duplicate {kind}")
            app_witnesses.add(kind)
            if phase == "pausing" and app_witnesses == required[phase]:
                phase = "paused"
            continue

        if kind == "app_presented":
            require(phase in {"launching", "launched", "resuming", "resumed"},
                    f"event {seq}: app frame outside an approved foreground phase")
            if phase in {"launching", "resuming"}:
                require(app_witnesses == required[phase], f"event {seq}: app frame before focus witnesses")
                phase = "launched" if phase == "launching" else "resumed"
            if phase == "resumed" and value["long_session"]:
                if sample_last is not None:
                    require(ts - sample_last <= MAX_RENDER_GAP_MS, f"event {seq}: long session sample gap")
                sample_first = ts if sample_first is None else sample_first
                sample_last = ts
                sample_count += 1
            continue

        if kind == "home_focused":
            require(phase == "going_home" and not home_witnesses, f"event {seq}: unexpected home focus")
            home_witnesses.add(kind)
            continue
        if kind == "home_presented":
            require(phase == "going_home" and home_witnesses == {"home_focused"}
                    and app_witnesses == required[phase], f"event {seq}: incomplete return-to-home evidence")
            phase = "finished"
            continue

        raise InvalidReceipt(f"event {seq}: unexpected {kind} in phase {phase}")

    require(phase == "finished", f"incomplete fixture: {phase}")
    return {
        "schema": 1,
        "status": "synthetic_lifecycle_validated",
        "hardware_pass": False,
        "release_ready": False,
        "checks": {
            "launch": "fixture_validated",
            "pause": "fixture_validated",
            "resume": "fixture_validated",
            "return_home": "fixture_validated",
            "long_session": "fixture_validated" if value["long_session"] else "not_requested",
        },
        "sampled_foreground_ms": sample_last - sample_first
        if sample_first is not None and sample_last is not None else None,
        "sampled_app_frames": sample_count,
        "not_proven": NOT_PROVEN,
    }


def main() -> int:
    """Read bounded fixture JSON from stdin and write one JSON result."""
    try:
        raw = sys.stdin.buffer.read(MAX_INPUT + 1)
        require(0 < len(raw) <= MAX_INPUT, "fixture input empty or too large")
        receipt = json.loads(raw, object_pairs_hook=unique_object)
        result = validate(receipt)
    except (ValueError, UnicodeError, RecursionError, OverflowError) as error:
        print(json.dumps({"schema": 1, "status": "fixture_rejected", "error": str(error),
                          "hardware_pass": False, "release_ready": False}))
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
