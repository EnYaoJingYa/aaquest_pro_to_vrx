"""Regression coverage for running/standby transitions and frame stalls."""
import json
import sys
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from audit_tracking_sessions import audit
from capture_vrx_compat import guidebook_service, record, restore_tag, snapshot


class TrackingReport(unittest.TestCase):
    def test_controller_travel_is_not_click_count_or_rendered_curl(self):
        raw = ("Time: 5.00 Tracking Level: 6DOF Valid: Yes\n"
               "Controller SharedMemory (ossdk): Left Id: private-id\n"
               "Buttons: tr(00036)\nTouch: tr(00000)\nProximity: tr(00000)\n"
               "Triggers:  fore 0.00  grip: 1.00 \n"
               "READ AS POSE Time: 5.00 Tracking Level: 6DOF Valid: Yes\n"
               "Controller SharedMemory (ossdk): Right Id: private-id\n"
               "Triggers:  fore 1.00  grip: 0.00 \n"
               "READ AS POSE Time: 5.01 Tracking Level: 6DOF Valid: Yes")
        data = dict(snapshot(raw, "mWakefulness=Awake"), session="1", mounted=True)
        self.assertNotIn("private-id", str(data))
        self.assertEqual(data["controllers"]["left"]["trigger"], 0)
        self.assertEqual(data["controllers"]["right"]["trigger"], 1)
        rows = [json.dumps(dict(data, **extra)) for extra in (
            {}, {"mounted": False}, {"session": None}, {"transport_gap": True}, {"h": "mWakefulness=Dozing"})]
        for replacement in ("", "Triggers: fore nan grip: 0.00", "Triggers: fore 1.50 grip: 0.00"):
            broken = snapshot(raw.replace("Triggers:  fore 1.00  grip: 0.00", replacement), "")
            self.assertNotIn("trigger", broken["controllers"]["right"])
        stale = snapshot(raw.replace("Time: 5.01", "Time: 3.01"), "mWakefulness=Awake")
        rows.append(json.dumps(dict(stale, session="1", mounted=True)))
        line = "1.00 VrxCompat input hand=1 pid=1 ns=20 clicks=0 trigger=0.500 squeeze=0.000 wake=0"
        report = audit([line, line, line.replace("wake=0", "wake=-1")], rows)["controller_travel"]
        self.assertFalse(report["rendered_finger_verified"])
        self.assertEqual(report["fmq_changes"]["right"]["observations"], 1)
        self.assertEqual(report["fmq_changes"]["right"]["peak_trigger"], 0.5)
        self.assertIsNone(report["fmq_changes"]["left"]["peak_trigger"])
        tracking = report["mounted_tracking_snapshots"]
        self.assertEqual(tracking["right"]["trigger_full_without_squeeze"], 1)
        self.assertEqual(tracking["left"]["squeeze_full_without_trigger"], 2)
        self.assertEqual(tracking["left"]["peak_trigger"], 0)

    def test_controller_input_snapshot_does_not_write_settings(self):
        root = Path(__file__).resolve().parents[1] / "out"
        root.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=root) as tmp, \
                patch("capture_vrx_compat.subprocess.check_output") as shell, \
                patch("capture_vrx_compat.subprocess.Popen") as popen, \
                patch("capture_vrx_compat.time.monotonic", side_effect=[0, 0, 2, 2]):
            shell.side_effect = ["VRX", "running", "boot", "42", "1", "", "mWakefulness=Awake", "42", "boot"]
            popen.return_value.poll.return_value = None
            record(["adb", "-s", "usb"], 1, Path(tmp) / "input", controller_input=True)
            self.assertTrue(all(call.args[0][4] in ("getprop", "cat", "dumpsys")
                                for call in shell.call_args_list))
            self.assertIn("vrx-controller-scaffold:I", popen.call_args.args[0])
            self.assertTrue(json.loads((Path(tmp) / "input/tracking.jsonl").read_text())["mounted"])
            popen.return_value.terminate.assert_called_once()

    def test_engine_dump_is_independent_of_controller_hold_and_cached_poses(self):
        raw = ("Time: 30.00 Tracking Level: 6DOF (PT=1, PV=1, OT=1, OV=1) Valid: Yes\n"
               "Controller SharedMemory (ossdk): Left Id: private-id\n"
               "READ AS POSE Time: 30.00 Tracking Level: 6DOF InHand: Yes Valid: Yes\n"
               "Controller SharedMemory (ossdk): Right Id: private-id\n"
               "READ AS POSE Time: 20.00 Tracking Level: 6DOF InHand: Yes Valid: Yes\n"
               "Using CT In-Hand Status: 0\n"
               "Device:private-id (Handedness: 1), Controller In Hand: 0, Confident: 1, Last Active Signal: ---\n"
               "Device:private-id (Handedness: 2), Controller In Hand: 0, Confident: 1, Last Active Signal: ---\n"
               "HandTrackingState Begin\n"
               '{"hand_tracking_state":{"camera_fps":0.0,"process_fps":0.0, "state_translator":"CREATED",'
               '"running_assets_initialized":false,"valid_hand_poses":[0,0],"hand_size":0.091},'
               '"last_populated_telemetry":{"id":"private-id"}}\n'
               "HandTrackingState End\nhand Glue Status\n  Power state: Running\n")
        idle = snapshot(raw, "mWakefulness=Awake")
        self.assertNotIn("private-id", str(idle))
        self.assertNotIn("hand_size", str(idle))
        self.assertEqual(idle["bare_hands"]["state"], "CREATED")
        live = snapshot(raw.replace("CREATED", "RUNNING").replace("false", "true")
                        .replace("fps\":0.0", "fps\":29.9").replace("[0,0]", "[4,3]")
                        .replace("In Hand: 0", "In Hand: 1"), "mWakefulness=Awake")
        rows = [idle, live, dict(live, mounted=False), dict(live, session=None)]
        hands = audit([], [json.dumps(row) for row in rows])["bare_hands"]
        self.assertEqual(hands["snapshot_counts"], {
            "engine_reports": 2, "assets_not_ready": 1,
            "camera_rate_positive": 1, "processing_rate_positive": 1,
            "interrupted": 1, "not_observed_awake": 1})
        self.assertEqual(hands["snapshots"][-1]["engine"]["valid_hand_poses"], [4, 3])
        self.assertFalse(hands["pointing_and_pinch_verified"])

    def test_native_manual_request_is_distinct_from_selection_and_controller_presence(self):
        prefix = "InputSystemSettingsHelper: [HANDTRACKING] Input preference "
        records = ["1 " + prefix + "'HandTrackingAutoTransition' changed from true to false",
                   "2 TrackingService: [HANDTRACKING] Controller private-id in hand: N, valid: Y",
                   "3 " + prefix + "'ManualHandTrackingRequestSignal' was toggled",
                   "4 " + prefix + "'HandTrackingEnabled' changed from 0 to 1"]
        first = audit(records, [])["bare_hands"]
        self.assertEqual(first["counts"], {"preference_change": 2, "manual_request": 1})
        self.assertFalse(first["recent"][0]["enabled"])
        self.assertTrue(first["recent"][2]["enabled"])
        self.assertNotIn("private-id", str(first))
        records.extend(["5 HANDTRACKING: Switching to Hands only mode",
                        "6 HANDTRACKING: Switching to Tracked Remotes only",
                        "7 Hands Pinch while in Controllers_Only mode. This should not be happening!"])
        result = audit(records, [])["bare_hands"]
        self.assertEqual(result["counts"]["hands_selected"], 1)
        self.assertEqual(result["counts"]["controllers_selected"], 1)
        self.assertEqual(result["counts"]["pinch_during_controller_mode"], 1)
        self.assertFalse(result["pointing_and_pinch_verified"])

    def test_incomplete_hand_state_is_not_a_negative_observation(self):
        for payload in ("", "HandTrackingState Begin\n{}", "HandTrackingState Begin\n[]\nHandTrackingState End",
                        "HandTrackingState Begin\nbad\nHandTrackingState End",
                        'HandTrackingState Begin\n{"hand_tracking_state":{"camera_fps":NaN,'
                        '"state_translator":"private-id","process_fps":true,'
                        '"valid_hand_poses":[-1,0]}}\nHandTrackingState End'):
            captured = snapshot(payload, "mWakefulness=Awake")
            self.assertIsNone(captured["bare_hands"])
            self.assertEqual(audit([], [json.dumps(captured)])["bare_hands"]["snapshots"], [])

    def test_hands_require_separate_stream_input_and_interaction_evidence(self):
        request = "TrackingFidelityService: Request(s)={iobt:0,hands:0,keyboard:0,scene_reconstruction:0,constellation:0,}"
        stream = "VrxMetaCameraStream: streamControl command=0 result=0 outstanding=0 purpose="
        returned = "4 VrxMetaCameraStream: hand recycled=120 outstanding=2"
        logs = [f"1 {request}, Mux mode idx=1, name=, score=-2147483648",
                f"2 {request}, Mux mode idx=0, name=handTracking, score=50",
                f"3 {stream}iot pid=40", f"3.2 {stream}hand pid=40", returned, returned,
                "4.2 TrackingService: [HANDTRACKING] Controller hidden-id in hand: Y, valid: Y",
                "4.3 ClientInputSettings: HANDTRACKING: enabled input settings, setting hand mode control settings to ControllersOnly",
                "4.4 ControllerNotifications: (mHandTrackingEnabled?: false, mMultimodalityEnabled?: false)",
                "4.5 VrxMetaCameraStream: return worker stopped result=-32 outstanding=2 purpose=hand\n"]
        result = audit(logs, [])["bare_hands"]
        self.assertEqual(result["counts"], {"invalid_mux": 1, "mux_selection": 1, "stream_start": 1,
                                           "frame_return": 1, "notification_setting": 1, "return_error": 1})
        self.assertNotIn("hidden-id", str(result))
        self.assertFalse(result["pointing_and_pinch_verified"])
        status = audit(["5 HANDTRACKING hand 0 status set to Tracked",
                        "6 HANDTRACKING hand 1 status set to TooDarkFMM",
                        "7 HANDTRACKING: Switching to Hands only mode",
                        "8 HANDTRACKING: Switching to Tracked Remotes only"], [])["bare_hands"]
        self.assertEqual(status["counts"], dict(hand_status=2, hands_selected=1, controllers_selected=1))
        self.assertEqual(status["recent"][1]["status"], "TooDarkFMM")
        self.assertFalse(status["pointing_and_pinch_verified"])

    def test_guidebook_query_distinguishes_unresolved_and_unknown(self):
        full = "com.oculus.guidebook/com.oculus.guidebook.DirectTouchNuxService"
        for result, expected in [(full, "resolved"), ("com.oculus.guidebook/.DirectTouchNuxService", "resolved"),
                                 ("No services found", "not_resolved"), ("", "unknown"),
                                 ("Permission Denial: " + full, "unknown")]:
            query = Mock(return_value=result)
            observed = guidebook_service(query)
            query.assert_called_once_with("cmd", "package", "query-services", "--components",
                                          "--user", "current", "-n", full)
            self.assertEqual(observed, expected)
            row = json.dumps(dict(guidebook_at_start=observed, events=[], h=""))
            self.assertEqual(audit([], [row, row])["bare_hands"]["guidebook_at_start"], [expected])
        self.assertEqual(guidebook_service(Mock(side_effect=OSError())), "unknown")

    def test_hands_capture_does_not_write_settings_or_log_tags(self):
        root = Path(__file__).resolve().parents[1]
        (root / "out").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=root / "out") as directory, \
                patch("capture_vrx_compat.subprocess.check_output") as shell, \
                patch("capture_vrx_compat.subprocess.Popen") as popen:
            shell.side_effect = ["VRX", "running", "boot", "No services found", RuntimeError("snapshot failed")]
            popen.return_value.poll.return_value = None
            with self.assertRaisesRegex(RuntimeError, "snapshot failed"):
                record(["adb", "-s", "usb"], 1, Path(directory) / "hands", hands=True)
            self.assertTrue(all(call.args[0][4] in ("getprop", "cat", "dumpsys") or
                                call.args[0][4:7] == ["cmd", "package", "query-services"]
                                for call in shell.call_args_list))
            self.assertIn("TrackingFidelityService:I", popen.call_args.args[0])
            self.assertIn("VrxMetaCameraStream:D", popen.call_args.args[0])
            popen.return_value.terminate.assert_called_once()

    def test_progress_uses_source_time_and_fences_sessions(self):
        def row(t, pose=74.76, session=1, wake="Awake"):
            data = snapshot(f"Dump Timestamp: {t}\n * Engine State: Running\n"
                            f"Time: {pose} Tracking Level: 6DOF (PT=1, PV=1, OT=1, OV=1) Valid: Yes\n"
                            f"Total Frame Count: {t*30}\nTotal Sample Count: {t*1000}", "mWakefulness=" + wake)
            return json.dumps(dict(data, session=session))
        progress = audit([], [row(75 + 2*i) for i in range(18)])["head_progress"]
        self.assertEqual(progress["observations"], {"baseline": 1, "unchanged": 1, "frozen": 16})
        moving = [row(90, 90), row(92, 92), row(94, wake="Dozing"), row(96),
                  row(98, session=2), row(100, 1, 2), row(110, 1, 2)]
        self.assertEqual(audit([], moving)["head_progress"]["observations"], {"baseline": 5, "advancing": 1})

    def test_imu_stop_and_tracking_pair_diagnostics(self):
        row = "1.0 VrxMetaImu: stop complete prior_error=-75 worker_result=-75 idle=1"
        report = audit([row, row, "1.1 Stop imu stream command failed with result: 1",
                        "1.2 native read stopped stream=ctrl-tracking result=-5",
                        "1.3 tracking center skew_ns=939875 rejected=1"], [])
        self.assertEqual([r["stage"] for r in report["imu_events"]],
                         ["stopped_after_error", "stop_rejected"])
        self.assertEqual(report["imu_events"][0]["worker_result"], -75)
        self.assertEqual(report["camera_events"][0]["status"], -5)
        self.assertEqual(report["camera_events"][1]["skew_ns"], 939875)

    def test_camera_reopen_is_not_proof_of_tracking(self):
        row = "1.033 3523 8355 native read stopped stream=tracking result=-22"
        result = audit([
            "0.5 VrApi : FPS=90/90,Tear=45,Stale=45,Stale2/5/10/max=0",
            "0.6 native capture fault=-5 reopen=1 result=0 retained=0",
            row, row, row.replace("8355", "8360"),
            "1.040 native read stopped stream=color result=-22",
            "1.045 native capture fault=-22 reopen=0 result=-22 retained=0",
            "1.751 VIPER: Loss of 6DoF due to lack of image data",
            "2.0 VrApi : FPS=89/90,Tear=45,Stale=44,",
            "3.0 VrApi : FPS=20/90,Tear=45,Stale=5,",
            "4.0 native tracking stage=acquire raw=-22 status=-5",
            "4.2 head session reset reason=service_changed",
        ], [])
        self.assertEqual(result["image_losses"], [{"time": 1.751, "tracking_stops_prior_2s": 2}])
        self.assertEqual(result["to_3dof"], [])
        self.assertEqual(result["camera_events"][-1]["raw"], -22)
        self.assertEqual(result["camera_events"][-1]["status"], -5)
        self.assertEqual(result["events"]["head_session_reset"], 1)
        self.assertEqual(result["vrapi_stale_histogram_89_91_of_90"],
                         {"before_stop": {45: 1}, "from_stop": {44: 1}})

    def test_standby_is_distinct_from_running(self):
        def transition(t, engine):
            return {"ts": t, "event": "HMD-Tracking Level Update",
                    "additional_data": {"new_level": "3dof", "engine_state": engine}}

        record = json.dumps({
            "h": "mWakefulness=Awake\nTracking Level: 6DOF (PT=1, PV=1, OT=1, OV=1) Valid: Yes",
            "events": [transition(3100000, "Running"), transition(3100001, "Running"),
                       transition(8800000, "Standby"),
                       {"event": "HMD-Tracking Level Update", "additional_data": None}],
        })
        result = audit([f"2.31 31 {tid} return worker stopped result=-5" for tid in [1, 2, 3, 3]], [record])
        self.assertEqual(result["reported_6dof_samples"], 1)
        self.assertEqual([(x["engine"], x["recycle_exits_prior_2s"]) for x in result["to_3dof"]],
                         [("Running", 3), ("Standby", 0)])

    def test_capture_redacts_map_and_restores_tag_after_error(self):
        raw = json.dumps({"messages": [{"ts": 100, "event": "LocalizationAttempt",
                          "additional_data": {"loc_success": True, "map": "private-map"}}]})
        result = snapshot(raw, "mWakefulness=Awake")
        self.assertNotIn("private-map", str(result))
        self.assertTrue(result["events"][0]["additional_data"]["loc_success"])
        root = Path(__file__).resolve().parents[1]
        (root / "out").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=root / "out") as directory, \
                patch("capture_vrx_compat.subprocess.check_output") as run, \
                patch("capture_vrx_compat.subprocess.Popen") as popen:
            run.side_effect = ["VRX", "running", "boot", "I", "", "D", RuntimeError("snapshot failed"),
                               "boot", "D", "", "I"]
            popen.return_value.poll.return_value = None
            with self.assertRaisesRegex(RuntimeError, "snapshot failed"):
                record(["adb", "-s", "usb"], 1, Path(directory) / "test")
            filters = popen.call_args.args[0]
            for tag in ("VrxCompat:D", "SCTRL_CLIENT:D"):
                self.assertIn(tag, filters)
            self.assertEqual(filters[-1], "*:S")
            self.assertEqual(run.call_args_list[-2].args[0][-3:], ["setprop", "log.tag.VrxCompat", "I"])
            popen.return_value.terminate.assert_called_once()

    def test_reconnect_marks_gap_and_uses_live_service_pid(self):
        root = Path(__file__).resolve().parents[1]
        (root / "out").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=root / "out") as directory, \
                patch("capture_vrx_compat.subprocess.check_output") as run, \
                patch("capture_vrx_compat.subprocess.Popen") as popen, \
                patch("capture_vrx_compat.time.sleep"), \
                patch("capture_vrx_compat.time.monotonic", side_effect=[0, 0, .1, 1, 1.1, 4]):
            folder = Path(directory) / "gap"
            old, new = Mock(), Mock()
            old.poll.return_value = 1
            new.poll.return_value = None
            popen.side_effect = [old, new]
            run.side_effect = ["VRX", "running", "boot", "", "", "D", OSError("USB lost"),
                               "boot", "7495", "1", "Dump Timestamp: 10", "mWakefulness=Awake",
                               "7495", "boot", "boot", "D", "", ""]
            record(["adb", "-s", "usb"], 3, folder)
            rows = (folder / "tracking.jsonl").read_text("utf8").splitlines()
            self.assertEqual(audit([], rows)["events"]["transport_gap"], 1)
            self.assertEqual(json.loads(rows[1])["session"], "7495")
            self.assertEqual(run.call_args_list[8].args[0][-3:], ["dumpsys", "--pid", "TrackingService"])
            new.terminate.assert_called_once()

    def test_cached_pose_is_distinct_from_fresh_tracking(self):
        raw = ("Time: 259.47 Tracking Level: 6DOF (PT=1, PV=1, OT=1, OV=1) Valid: Yes\n"
               "Controller SharedMemory (ossdk):    Right Id: sensitive\n"
               "-------READ AS POSE-------- Time: 182.97 Tracking Level: 6DOF InHand: Yes Valid: Yes\n"
               "Controller SharedMemory (ossdk):    Left Id: sensitive\n"
               "-------READ AS POSE-------- Time: 259.43 Tracking Level: 6DOF InHand: Yes Valid: Yes")
        samples = [snapshot(raw, "mWakefulness=" + state) for state in ("Awake", "Dozing")]
        self.assertNotIn("sensitive", str(samples))
        self.assertEqual(samples[0]["controllers"]["left"]["relative_age_ms"], 40)
        report = audit([], [json.dumps(item) for item in samples])
        self.assertEqual(report["awake_cached_controller_samples"], {"right": 1})
        self.assertEqual(report["reported_6dof_samples"], 1)

    def test_log_restore_only_same_session(self):
        with patch("capture_vrx_compat.time.sleep"):
            shell = Mock(side_effect=[OSError("disconnected"), "same", "D", "", ""])
            restore_tag(shell, "same", "")
            self.assertEqual(shell.call_args_list[-2].args, ("setprop", "log.tag.VrxCompat", "''"))
            for values in (["rebooted"], ["same", "V"]):
                shell = Mock(side_effect=values)
                restore_tag(shell, "same", "I")
                self.assertFalse(any(call.args[0] == "setprop" for call in shell.call_args_list))
            with self.assertRaises(RuntimeError):
                restore_tag(Mock(side_effect=OSError()), "same", "")

    def test_interactive_floor_and_automatic_stationary_are_distinct(self):
        logs = ["1.1 Attempting to bypass setup and directly create a new active Anchorless Stationary",
                "1.2 Completed AutoStationary Setup with floor height: -0.88",
                "2.0 [SetFloorHeight] Resetting Floor Height...-0.88",
                "2.6 [SetFloorHeight] Set manual floor height to -1.60."]
        result = audit(logs, [])
        self.assertEqual(result["events"], dict(stationary_bypass=1, stationary_automatic=1,
                                                reset_floor=1, manual_floor=1))
        self.assertFalse(result["boundary_verified"])

    def test_boundary_timeout_during_trigger_hold_is_not_a_completed_outline(self):
        step = "eventName[oculus_boundary_set_up_events_{}] boundary_set_up_session_id[4]"
        logs = ["1 " + step.format("enter_draw_step"),
                "1.05 Updating user-preferred floor height from NONE to -0.868806",
                "1.1 Flags changed: A to A,SYSTEM_SHOULD_USE_GUARDIAN_RAY",
                "1.2 VrxCompat input hand=1 trigger=1.000",
                "1.3 ControllerPosePrediction: Extrapolation time horizon (...",
                "1.4 pose_timeout hand=1", "1.5 VrxCompat input hand=1 trigger=0.000",
                "2 " + step.format("redraw") + " dialog_name[BOUNDARY_SETUP_FAILED]"]
        session, = audit(logs, [])["boundary_sessions"]
        ray, = session["ray_windows"]
        self.assertTrue(ray["pose_timeouts"][0]["last_trigger_above_half"])
        self.assertEqual(ray["prediction_warnings"], 1)
        self.assertTrue(session["steps"][-1]["failed_dialog"])
        self.assertTrue(session["floor_preference_updates"][0]["present"])

    def test_boundary_ray_window_and_trigger_evidence(self):
        def step(ts, name):
            return f"{ts} eventName[oculus_boundary_set_up_events_{name}] boundary_set_up_session_id[-1]"
        flag = "SYSTEM_SHOULD_USE_GUARDIAN_RAY"
        logs = ["0.9 carryover floor height -1.67", step(1, "set_floor_height"),
                "1.5 pose_timeout hand=1", step(2, "enter_draw_step"),
                f"2.01 Flags changed: A to A,{flag}", "2.2 VrxCompat input hand=1 trigger=0.986",
                "2.2 VrxCompat input hand=1 trigger=0.986", step(4, "switch_to_stationary"),
                f"4.01 Flags changed: A,{flag} to A", "4.2 VrxCompat input hand=0 trigger=1",
                step(5, "complete_stationary"), "5.1 pose_timeout hand=0"]
        report = audit(logs, [])
        session, = report["boundary_sessions"]
        self.assertEqual(session["timeouts"], [0, 1])
        self.assertEqual(session["mode"], "stationary_preset")
        self.assertFalse(session["floor_events"])
        window, = session["ray_windows"]
        self.assertEqual(window["seconds"], 2)
        self.assertEqual(window["peak_trigger"], [None, 0.986])
        self.assertEqual(window["trigger_samples"], [0, 1])
        self.assertEqual(report["guardian"][0]["floor_m"], -1.67)
        self.assertFalse(report["boundary_verified"])

    def test_ray_replay_requires_confirmed_floor_and_fresh_pressed_sample(self):
        events = [
            "1 eventName[oculus_boundary_set_up_events_set_floor_height] boundary_set_up_session_id[2]",
            "1.1 [SetFloorHeight] Set manual floor height to -0.8.",
            "1.2 Flags changed: A to A,SYSTEM_SHOULD_USE_GUARDIAN_RAY",
            "1.3 VrxCompat input hand=1 trigger=1",
        ]
        ray = " VrxCompat floor_ray hand=1 target=200000000 capture=180000000 epoch=2 origin=1,0,2 dir=0,-0.8,-0.6"
        report = audit(events + ["1.4"+ray, "1.5"+ray.replace("180000000", "100000000"),
                                 "1.6 VrxCompat input hand=1 trigger=0", "1.7"+ray], [])
        window = report["boundary_sessions"][0]["ray_windows"][0]
        point, = window["estimated_floor_hits"]
        self.assertEqual(point["xz_m"], [1, 1.4])
        self.assertFalse(report["boundary_verified"])

    def test_sctrl_gap_is_separate_from_loss_and_color_start(self):
        gap = "17.528 W SCTRL : Image delta time is abnormal: 0.966607"
        report = audit(["1.0 ControllerPoseGateway: HandShank client active=true", gap, gap,
                        "17.566 OEM pose resumed hand=1 gapMs=962 captureDeltaNs=999931904",
                        "17.893 VrxMetaColorStream: started color=rgb rate=30",
                        "23.728 SCTRL : ctrlr det: no ctrlr",
                        "24.814 OEM pose resumed hand=1 gapMs=1092"], [])
        self.assertEqual(report["sctrl_image_gaps"], [
            {"time": 17.528, "ms": 966.607, "next_rgb_start_ms": 365}])
        self.assertEqual([r["gap_ms"] for r in report["oem_pose_resumptions"]], [962, 1092])
        self.assertEqual(report["events"]["sctrl_no_detection_reports"], 1)
        self.assertEqual(report["events"]["handshank_registered"], 1)

    def test_guardian_canvas_is_measured_separately_from_bridge_rays(self):
        step = "eventName[oculus_boundary_set_up_events_{}] boundary_set_up_session_id[4]"
        brush = " VrxCompat boundary event={} slot=57 ink=1 plane_mm=-1077 hit_mm=-1077"
        result = audit(["1.0 " + step.format("set_floor_height"),
                        "1.1 [SetFloorHeight] Set manual floor height to -1.07748.",
                        "1.2 " + step.format("enter_draw_step"),
                        "1.3" + brush.format("stroke_start"),
                        "1.4" + brush.format("stroke_gap"),
                        "1.5" + brush.format("rejoin"),
                        "1.6 " + step.format("system_doff_or_suspend"),
                        "1.7" + brush.format("stroke_start")], [])
        events = result["boundary_sessions"][0]["brush_events"]
        self.assertEqual([e["event"] for e in events], ["stroke_start", "stroke_gap", "rejoin"])
        self.assertEqual(events[0]["minus_confirmed_mm"], 0)
        self.assertEqual(events[0]["hand"], 1)
        self.assertNotIn("hit_mm", events[1])
        self.assertFalse(result["boundary_verified"])

    def test_floor_retry_and_reused_session_id_forget_previous_measurement(self):
        step = " eventName[oculus_boundary_set_up_events_{}] boundary_set_up_session_id[4]"
        brush = " VrxCompat boundary event=stroke_start slot=1 ink=1 plane_mm=-1077 hit_mm=-1077"
        ray = " VrxCompat floor_ray hand=0 target={} capture={} epoch=1 origin=1,0,2 dir=0,-1,0"
        report = audit([
            "1" + step.format("set_floor_height"),
            "1.1 [SetFloorHeight] Set manual floor height to -0.082888.",
            "1.2 Flags changed: A to A,SYSTEM_SHOULD_USE_GUARDIAN_RAY",
            "1.3 VrxCompat input hand=0 trigger=1",
            "1.4" + step.format("set_floor_height"),
            "1.5" + brush, "1.6" + ray.format(20, 10),
            "1.7 [SetFloorHeight] Set manual floor height to -1.077480.",
            "1.8" + ray.format(30, 20),
            "1.85 VrxCompat boundary event=plane_conflict slot=1 ink=0 plane_mm=0 hit_mm=-83",
            "1.9" + brush,
            "2.0 VrxCompat input hand=0 trigger=1", "2.1" + ray.format(40, 30),
            "2.2" + step.format("system_doff_or_suspend"),
            "2.3" + step.format("enter_draw_step"), "2.4" + brush,
        ], [])
        session, = report["boundary_sessions"]
        events = session["brush_events"]
        self.assertEqual([e.get("minus_confirmed_mm") for e in events], [None, None, 0, None])
        self.assertEqual(events[1]["hit_minus_confirmed_mm"], 994)
        self.assertNotIn("plane_mm", events[1])
        self.assertEqual([e["time"] for e in session["ray_windows"][0]["estimated_floor_hits"]], [2.1])

    def test_ray_cannot_reuse_trigger_after_loss_or_rebind(self):
        ray = (" VrxCompat floor_ray hand=0 target={} capture={} epoch={}"
               " origin=1,0,2 dir=0,-1,0")
        lines = [
            "1.0 eventName[oculus_boundary_set_up_events_set_floor_height] boundary_set_up_session_id[2]",
            "1.1 [SetFloorHeight] Set manual floor height to -0.8.",
            "1.2 Flags changed: A to A,SYSTEM_SHOULD_USE_GUARDIAN_RAY",
            "1.3 VrxCompat input hand=0 trigger=1",
            "1.4"+ray.format(40, 30, 1), "1.5"+ray.format(38, 28, 1),
            "1.6 pose_timeout hand=0", "1.7"+ray.format(60, 50, 1),
            "1.8 VrxCompat input hand=0 trigger=1", "1.9"+ray.format(80, 70, 2),
            "2.0 VrxCompat input hand=0 trigger=1", "2.1"+ray.format(90, 80, 2),
            "2.2 Updating user-preferred floor height from -0.8 to NONE",
            "2.3"+ray.format(99, 92, 2)]
        window = audit(lines, [])["boundary_sessions"][0]["ray_windows"][0]
        self.assertEqual([p["time"] for p in window["estimated_floor_hits"]], [1.4, 2.1])

    def test_button_guard_and_new_request_do_not_inherit_frames(self):
        report = audit([
            "1.0 MR button pressed, but currently not allowed",
            "1.1 frames=2 native=0 committed=1",
            "1.2 MR button pressed to enable",
            "1.3 RequestPassthroughWithTriggerStatusAndMethod status: 2 and method: 6",
            "1.4 streamControl command=0 result=0 purpose=mr_monochrome",
            "1.5 frames=2 native=0 committed=1",
            "1.6 RequestPassthroughWithTriggerStatusAndMethod status: 2 and method: 5",
            "1.7 frames=2 native=0 committed=1"], [])
        self.assertEqual([r["stage"] for r in report["passthrough_attempts"]],
                         ["denied", "pair_committed", "enable_requested"])
        self.assertFalse(report["passthrough_visible_verified"])

    def test_room_localization_does_not_prove_boundary(self):
        sample = json.dumps({"h": "", "events": [{"event": "LocalizationAttempt",
                            "ts": 1234000, "additional_data": {"loc_success": True}}]})
        report = audit(["1.90 [OpenXR_Anchor] component enabled cannot be changed; 4",
                        "1.91 [OpenXR_Anchor] component enabled cannot be changed; 1000269000",
                        "1.92 [OpenXR_Anchor] component enabled cannot be changed; 40",
                        "2.00 Skipping invalid anchorHandle",
                        "2.01 Kicked off bulk re-registration of 1 slam anchors.",
                        "2.11 ANCHOR_QUERY_FAILED", "2.11 ANCHOR_QUERY_FAILED",
                        "2.12 Using default floor height (-1.22) recentered on HMD: -0.84"],
                       [sample, sample])
        self.assertEqual(report["immutable_component_requests"], {"bounded_3d": 1, "triangle_mesh": 1})
        self.assertEqual(report["events"]["slam_anchor_reregistration"], 1)
        self.assertEqual(report["events"]["anchor_query_failed"], 1)
        self.assertEqual(report["events"]["invalid_anchor_handle"], 1)
        self.assertEqual(report["guardian"][-1]["floor_m"], -0.84)
        self.assertEqual(report["localizations"], [{"time": 1.23, "success": True}])
        self.assertFalse(report["boundary_verified"])

    def test_panel_does_not_count_as_button(self):
        tag = "GuardianPassthroughMgr::RequestPassthroughWithTriggerStatusAndMethod"
        events = audit([f"1.01 {tag} status: 2 and method: 5",
                        f"1.02 {tag} status: 1 and method: 6",
                        f"1.02 {tag} status: 1 and method: 6",
                        "2.0 MR button pressed, but currently not allowed"], [])["events"]
        self.assertEqual(events, {"mr_panel_enable": 1, "mr_button_disable": 1, "mr_button_denied": 1})

    def test_invalid_color_is_distinct_from_mono_stall(self):
        result = audit([
            "1.0 streamControl command=0 result=0 outstanding=0 purpose=mr_monochrome",
            "2.0 frames=2 native=2,0 committed=1",
            "2.1 frames=2 native=5,0 committed=0",
            "2.2 color pair frame=6 consume=0 release=-1",
            "2.3 WatchdogProbe: Frame Color delayed for 1250ms",
            "3.0 streamControl command=1 result=0 outstanding=0 purpose=mr_monochrome",
            "4.0 streamControl command=0 result=0 outstanding=8 purpose=mr_monochrome",
        ], [])
        self.assertEqual([s["commits"] for s in result["monochrome_sessions"]], [1, 0])
        self.assertEqual(result["events"]["rgb_release_failed"], 1)
        self.assertEqual(result["max_watchdog_delay_ms"], {"Color": 1250, "Grayscale": 0})
        self.assertTrue(result["user_validation_required"])
