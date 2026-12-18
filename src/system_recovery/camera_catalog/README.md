# Camera world-tracking catalog recovery

This component reconstructs the ordinary camera layout catalog from the locked
stock Quest Pro v74 ODM image. It reads only `/etc/cameramuxmode/configv2.json`
after checking the original image hash and the JSON file's type, length, and
digest. It does not access a headset, camera library, calibration, or readback.

From the repository root:

    python -B src/system_recovery/camera_catalog/build_catalog.py --run-id camera-catalog-first
    python -B -m unittest discover -s src/system_recovery/camera_catalog

The fresh run under `out/system_recovery/camera_catalog/` contains the catalog,
a C++ include with its exact JSON text, and a receipt. The catalog must match
the 751-byte historical V365 build2 artifact digest. This digest serves only
as an acceptance value; the historical file is not a build input. The historical
transform is documented by `read_v74_iot_mux_contract` in the original camera
backend build source. The catalog match does not prove deployment on the
current headset, multi-camera capabilities, permission, or a flashable ROM.
