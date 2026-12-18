"""Test the synthetic lifecycle contract and its JSON process exit codes."""

from __future__ import annotations

import copy
import json
from pathlib import Path
import subprocess
import sys
import unittest
from typing import Any

from app_lifecycle_fixture import APP, HOME, InvalidReceipt, validate

RUN = "fixture-run-01"
SESSION = "fixture-session-1"


def make_fixture(long_session: bool = False) -> dict[str, Any]:
    """Produce independent synthetic witness rows, not headset observations."""
    ordered = [
        (0, "launch", "driver", None, None),
        (20, "activity_resumed", "activity", None, None),
        (30, "xr_focused", "openxr", SESSION, None),
        (50, "app_presented", "frame_observer", SESSION, 1),
        (100, "pause", "driver", None, None),
        (120, "xr_unfocused", "openxr", SESSION, None),
        (140, "activity_paused", "activity", None, None),
        (200, "resume", "driver", None, None),
        (210, "xr_focused", "openxr", SESSION, None),
        (230, "activity_resumed", "activity", None, None),
        (250, "app_presented", "frame_observer", SESSION, 2),
    ]
    wait_ms = 0
    if long_session:
        wait_ms = 600_000
        ordered.extend(
            (250 + 10_000 * i, "app_presented", "frame_observer", SESSION, i + 2)
            for i in range(1, 61)
        )
    ordered.extend([
        (wait_ms + 300, "return_home", "driver", None, None),
        (wait_ms + 310, "home_focused", "shell", None, None),
        (wait_ms + 320, "activity_paused", "activity", None, None),
        (wait_ms + 340, "xr_unfocused", "openxr", SESSION, None),
        (wait_ms + 360, "home_presented", "frame_observer", None, 1),
    ])
    return {
        "schema": 1,
        "provenance": "synthetic_fixture_only",
        "fixture_run": RUN,
        "long_session": long_session,
        "events": [
            {"seq": i, "ms": ms, "run": RUN, "kind": kind, "producer": producer,
             "subject": HOME if kind.startswith("home_") else APP, "session": session, "frame": frame}
            for i, (ms, kind, producer, session, frame) in enumerate(ordered, 1)
        ],
    }


def dismiss_event(receipt: dict[str, Any], index: int) -> None:
    """Remove a row without producing an accidental sequence failure."""
    receipt["events"].pop(index)
    for seq, row in enumerate(receipt["events"], 1):
        row["seq"] = seq


class AppLifecycleFixtureTest(unittest.TestCase):
    """Check success, individual false-positive paths, and CLI signaling."""

    def test_short_cycle(self) -> None:
        result = validate(make_fixture())
        self.assertEqual(result["status"], "synthetic_lifecycle_validated")
        self.assertEqual(result["checks"], {
            "launch": "fixture_validated", "pause": "fixture_validated", "resume": "fixture_validated",
            "return_home": "fixture_validated", "long_session": "not_requested",
        })
        self.assertIs(result["hardware_pass"], False)
        self.assertIs(result["release_ready"], False)

    def test_long_cycle(self) -> None:
        result = validate(make_fixture(long_session=True))
        self.assertEqual(result["checks"]["long_session"], "fixture_validated")
        self.assertEqual(result["sampled_foreground_ms"], 600_000)
        self.assertEqual(result["sampled_app_frames"], 61)
        self.assertIs(result["hardware_pass"], False)

    def test_no_hardware_or_release_claim_can_be_ingested(self) -> None:
        receipt = make_fixture()
        receipt["provenance"] = "actual_headset"
        with self.assertRaisesRegex(InvalidReceipt, "only synthetic"):
            validate(receipt)
        receipt = make_fixture()
        receipt["hardware_pass"] = True
        with self.assertRaisesRegex(InvalidReceipt, "unexpected receipt schema"):
            validate(receipt)

    def test_launch_callback_alone_is_insufficient(self) -> None:
        receipt = make_fixture()
        dismiss_event(receipt, 2)
        with self.assertRaisesRegex(InvalidReceipt, "session not established"):
            validate(receipt)

    def test_foreground_callback_cannot_replace_frame(self) -> None:
        receipt = make_fixture()
        dismiss_event(receipt, 3)
        with self.assertRaisesRegex(InvalidReceipt, "pause out of order"):
            validate(receipt)

    def test_late_launch_witness_fails(self) -> None:
        receipt = make_fixture()
        for event in receipt["events"][1:]:
            event["ms"] += 6_000
        with self.assertRaisesRegex(InvalidReceipt, "launching timed out"):
            validate(receipt)

    def test_missing_pause_witness(self) -> None:
        receipt = make_fixture()
        dismiss_event(receipt, 5)
        with self.assertRaisesRegex(InvalidReceipt, "resume out of order"):
            validate(receipt)

    def test_missing_resume_focus(self) -> None:
        receipt = make_fixture()
        dismiss_event(receipt, 8)
        with self.assertRaisesRegex(InvalidReceipt, "frame before focus witnesses"):
            validate(receipt)

    def test_replayed_frame_fails(self) -> None:
        receipt = make_fixture()
        receipt["events"][10]["frame"] = 1
        with self.assertRaisesRegex(InvalidReceipt, "stale app frame"):
            validate(receipt)

    def test_mixed_sessions_and_runs_fail(self) -> None:
        receipt = make_fixture()
        receipt["events"][8]["session"] = "fixture-session-2"
        with self.assertRaisesRegex(InvalidReceipt, "session changed"):
            validate(receipt)
        receipt = make_fixture()
        receipt["events"][8]["run"] = "fixture-other-run"
        with self.assertRaisesRegex(InvalidReceipt, "mixed fixture runs"):
            validate(receipt)

    def test_home_activity_without_frame_is_incomplete(self) -> None:
        receipt = make_fixture()
        dismiss_event(receipt, -1)
        with self.assertRaisesRegex(InvalidReceipt, "incomplete fixture"):
            validate(receipt)

    def test_home_frame_without_shell_witness_is_incomplete(self) -> None:
        receipt = make_fixture()
        dismiss_event(receipt, 12)
        with self.assertRaisesRegex(InvalidReceipt, "incomplete return-to-home evidence"):
            validate(receipt)

    def test_wrong_producer_not_allowed_to_backfill(self) -> None:
        receipt = make_fixture()
        receipt["events"][2]["producer"] = "activity"
        with self.assertRaisesRegex(InvalidReceipt, "wrong witness producer"):
            validate(receipt)

    def test_wrong_subject_and_duplicate_timestamp_fail(self) -> None:
        receipt = make_fixture()
        receipt["events"][3]["subject"] = HOME
        with self.assertRaisesRegex(InvalidReceipt, "wrong subject"):
            validate(receipt)
        receipt = make_fixture()
        receipt["events"][3]["ms"] = receipt["events"][2]["ms"]
        with self.assertRaisesRegex(InvalidReceipt, "non-increasing"):
            validate(receipt)

    def test_duplicate_sequence_fails(self) -> None:
        receipt = make_fixture()
        receipt["events"][4]["seq"] -= 1
        with self.assertRaisesRegex(InvalidReceipt, "sequence mismatch"):
            validate(receipt)

    def test_crash_or_session_loss_never_validates(self) -> None:
        for kind, producer in (("app_failed", "activity"), ("xr_session_lost", "openxr")):
            with self.subTest(kind=kind):
                receipt = copy.deepcopy(make_fixture())
                receipt["events"][8].update(kind=kind, producer=producer)
                with self.assertRaisesRegex(InvalidReceipt, kind):
                    validate(receipt)

    def test_long_session_gap_is_not_hidden_by_elapsed_time(self) -> None:
        receipt = make_fixture(long_session=True)
        dismiss_event(receipt, 15)
        with self.assertRaisesRegex(InvalidReceipt, "long session sample gap"):
            validate(receipt)

    def test_short_trace_cannot_claim_long_session(self) -> None:
        receipt = make_fixture()
        receipt["long_session"] = True
        with self.assertRaisesRegex(InvalidReceipt, "long session window too short"):
            validate(receipt)

    def test_cli(self) -> None:
        executable = Path(__file__).with_name("app_lifecycle_fixture.py")
        for raw, expected in (
            (json.dumps(make_fixture()), 0),
            ('{"provenance":"real","provenance":"synthetic_fixture_only"}', 1),
            ('{"events":' + "[" * 1100 + "0" + "]" * 1100 + "}", 1),
            ("x" * (512 * 1024 + 1), 1),
        ):
            with self.subTest(raw_length=len(raw)):
                result = subprocess.run(
                    [sys.executable, "-B", str(executable)], input=raw.encode(),
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10, check=False,
                )
                self.assertEqual(result.returncode, expected, result.stderr)
                self.assertEqual(result.stderr, b"")
                self.assertFalse(json.loads(result.stdout)["hardware_pass"])


if __name__ == "__main__":
    unittest.main()
