# SYSTEM_B Composer compatibility input

The only emitted file is system/etc/vintf/compatibility_matrix.device.xml.
The source declaration comes from the locked Quest v74 SYSTEM baseline. The
specific standard Composer 2.3 / IComposer/default must independently be
declared in the locked Lenovo VRX 1154 original vendor manifest fragment.
Reapplies only the historical graphics declaration update from
build_boot_probe.py's adapt_matrix (source digest recorded in build.json).
The old source file is not executed or required; no old image or readback is
used as a build input. A semantic check rejects other XML content changes.

From the project root in Windows Python 3.10:

    python -I -B recipes/images/system_composer/build_system_composer.py build --run-name first
    python -I -B recipes/images/system_composer/build_system_composer.py build --run-name second
    python -I -B recipes/images/system_composer/build_system_composer.py verify --run-name first

Outputs under out/system_composer/first (or second):
- compatibility_matrix.device.xml, one staged hardware declaration
- build.json, source identities and staged digest
- compare-b-base.json, only after separate explicit verification against the
  approved manual B base file; this is not live/merged or partition evidence.

Build status is system_b_stock_composer_config_built. Verification status is
allowlisted_system_b_composer_matches or allowlisted_system_b_composer_mismatch.
Exit 0 is bounded component success, 1 mismatch, 2 invalid inputs or evidence.
No partition, signing, flashing, policy changes, or runtime claims.
