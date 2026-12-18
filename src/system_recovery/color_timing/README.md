# Dual-color camera timing leaf

This directory contains a pinned extract of the V365 build2 `VrxColorClock`
algorithm. It accepts caller-supplied clock samples, shutter metadata and
numeric corrections. It does not open a camera, access image memory, read
calibration, contact a provider, or grant permission.

From the project root on Windows:

    python -B src/system_recovery/color_timing/build_color_clock.py --run-id color-clock-1

Optionally add `--sdk-root` pointing to the existing pinned MSVC/Windows SDK
tree to compile and run the synthetic host cases. Each run stages verified
public Android headers in a new output directory and checks that two AArch64
objects are byte-identical. Outputs and the verification receipt appear under
`out/system_recovery/color_timing/`. This is not a deployable camera backend
and does not verify physical timing or passthrough.

The original class bytes, rather than a rewritten implementation, are
preserved between the wrapper's preamble and last brace. Provenance and
checksums are in `source-lock.json`.
