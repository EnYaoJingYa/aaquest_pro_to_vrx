# V365 camera build boundary

The build2 GPU YUV copy translation unit is staged and compiles to an AArch64 object. It is not the complete camera backend.

The build2 compiler recipe calls stage_camera_calibration from build_vrx_qvr_pose_probe.py before linking the backend. It generates vrx_qvr_camera_factory_calibration.h from original factory unit calibration and tracking data. That generated header is absent from the source snapshot. This workspace does not collect the unit calibration, identifier, generated private header, or a substituted calibration. An exact full camera backend rebuild is not established.

The camera-service recipe also generates the factory-head header and mux catalog separately; generating a catalog alone does not satisfy the backend calibration requirement. No headset access or runtime acceptance was performed.
