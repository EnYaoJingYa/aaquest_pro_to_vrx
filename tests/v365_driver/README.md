# Actual offline build driver (bounded components, NOT a flash package)

Run from the project root, with the installed Windows x64 Python 3.10:

```powershell
python -I -B tools/build_v365_offline.py --mode components
```

This really copies pinned original inputs, reviewed sources and local tools into
fresh **distinct** project roots under `out/independent_build/run-<id>/`, then
executes the reviewed PRODUCT, clocks and controller-session recipes. It does
not reuse old artifacts. Each lane has stdout/stderr logs, the exact staged-input
list, fresh artifact and original recipe receipt. The overall `result.json`
contains the actual child exit codes and independently rehashed output files.
No user/device readback image or old release is staged or accepted as input.
The input catalog is SHA-256 pinned in the driver; changing content requires
review. Standard Git LF/CRLF checkouts of the catalog and reviewed repository
source are accepted only when canonicalization restores the exact pin. Original
images and tools are never normalized.
Only the three hardcoded reviewed recipes can run. There is no arbitrary recipe,
reference-image, device, install, deploy, flash or publication option.

## Exit codes and scope

- `--mode components`: exit 0 means **only** the selected component builds passed.
- Default `--mode full`: actually performs those builds, then exits **2**, because
  reviewed full partition recipes and independent full-scope acceptance are not
  available. It never relabels component success as complete-ROM success.
- Exit 1: one or more actual component builds failed; inspect each lane's logs.
- Exit 3: input/catalog, platform, path or output precondition was rejected.

`--targets product clocks controller-session` selects any nonduplicated subset;
it narrows what is built, never the full-release gate. `--run-name run-example`
selects a fresh named run. Existing directories are rejected, not overwritten.
The currently expected PRODUCT candidate intentionally differs from V365;
its unchanged security/USB properties are not "fixed" by this driver. The two
ELFs match known historical component digests, not a complete device image.

## What this does not prove

Source copying is dependency isolation, **not an OS security sandbox**. Python
3.10 x64 is an external host prerequisite; a fully bundled hermetic toolchain is
not claimed. No binary is installed or executed on a headset. Android ELF
components are compiled and inspected only. The synthetic host bridge fixture
has its own existing approved runner; it is not silently substituted for image
construction in this command.

The driver writes **build evidence**, not an independent acceptance receipt.
Publishing stays unavailable even if any existing verifier JSON says "pass".
Before publishing can be implemented, all required non-userdata partition
recipes and A/B/super reconstruction rules must be reviewed and executed,
then a separate trusted verifier must compare the fresh outputs against the
complete user-approved readback scope. An unsigned caller-supplied report or
five B-base hashes cannot grant release approval. No full package is made now.

## Synthetic regression tests

The tests do not execute firmware or read private/device data:

```powershell
python -I -B tests/v365_driver/test_driver.py
```

They exercise path escape/reparse protections, fresh-output enforcement,
source mutation, missing/invalid artifacts, exact catalog identity, stripped
compiler/Python injection environment, and false-success/publication rejection.
