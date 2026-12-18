# SYSTEM_B VNDK v30 input and staging

This single dependency is the existing packed, unmodified Android 12L GSI
APEX recorded in the earlier port work. Asset SHA-256 is
cd885a32f0f1975f7503f47b679db8036cd42a513f646ccc3bb737456ef3597a,
size 114774647. An authorized copy may be kept at
inputs/blobs/android_12l_gsi/gsi_vndk_v30.apex inside this project. Otherwise the
recipe uses the canonical pre-existing sibling ../inputs/gsi_vndk_v30.apex.
It rejects a present but invalid portable input; it does not fall back silently.
The original GSI ZIP was not authenticated this run and is not needed by this
recipe. The asset is not taken from the VRX readback or a ported image.

From the project root in Python 3.10 on Windows:

    python -I -B recipes/images/system_vndk/build_system_vndk.py build --run-name first
    python -I -B recipes/images/system_vndk/build_system_vndk.py build --run-name second
    python -I -B recipes/images/system_vndk/build_system_vndk.py verify --run-name first

Build checks the original Quest v74 system baseline and the unchanged VNDK
asset, emits a deterministic single-entry USTAR under out/system_vndk, and
reopens it before reporting. Verify alone opens the approved B-base readback
and compares the allowlisted /system/apex/com.android.vndk.v30.apex file.
Return codes: 0 bounded success, 1 mismatch, 2 missing or invalid input.
Each run directory and its receipts are fresh, not overwritten.

No generated system partition, installation, signing, mounting, or runtime
verification is implied. The archive is for offline staging only.
