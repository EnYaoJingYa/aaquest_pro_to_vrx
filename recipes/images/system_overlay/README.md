# System B two-file offline overlay

From two SHA-locked component recipes, this generates new deterministic USTAR
bytes with exactly the following regular targets, both mode 0644 UID/GID 0:

- system/apex/com.android.vndk.v30.apex
- system/etc/vintf/compatibility_matrix.device.xml

The graphics configuration is rebuilt in-process from the original Quest SYSTEM
and VRX vendor manifest, with equality of unrelated XML semantics checked. The
existing project-local Android 12L GSI VNDK asset is pinned by size and digest.
No previous staging archive, patched image or manual backup is used to build.

From the repo root:

    python -I -B recipes/images/system_overlay/build_system_overlay.py build --run-name first
    python -I -B recipes/images/system_overlay/build_system_overlay.py build --run-name second
    python -I -B recipes/images/system_overlay/build_system_overlay.py verify --run-name first

Outputs: out/system_overlay/<run>/system-b-ordinary-overlay.tar, manifest.json,
and (after explicit verify) compare-b-base.json. Two identical builds yield
the same archive and manifest. Build status system_b_ordinary_overlay_built.
Verification status allowlisted_system_b_overlay_matches or *_mismatch.
Exit 0 bounded success, 1 mismatch, 2 invalid input/evidence.

Only the verify stage accesses the approved manual B base in read-only mode.
It reopens the archive, checks its exact allowlist and its manifest, and
checks the two files against the separately scoped reference. No whole
partition, merged runtime, xattr coverage, signing, deployment or device
operations are implied. This archive is not flashable.
