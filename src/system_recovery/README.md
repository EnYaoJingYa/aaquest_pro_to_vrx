# Space bridge: project-local candidate build

Run from the project root:

```powershell
python -B src/system_recovery/build_space_bridge_local.py --run-name space-bridge-<fresh-name>
```

This builds the existing `src/system` coordinate/head bridge without changing its source semantics. It uses locked project-local AOSP headers, the Android r27d compiler, API 32 CRT objects, and a stock libc++ link library. No image, manual readback, device data, calibration values or old compiled product is a build input. The full existing 1,630-file NDK inventory is checked before building. Python is the host prerequisite.

The original standalone script used static libc++; this candidate instead links AOSP libc++ dynamically. It is not claimed byte-identical to that standalone output or to a deployed V365 component. It is not inserted into any ROM. Runtime ABI and headset integration are unverified.

Two independent clean output directories, `out/system_recovery/space-bridge-local-fixed1` and `space-bridge-local-fixed2`, produced 26,656-byte ARM64 ELF64 shared libraries with SHA-256 `0d1f4c0429036836344fed335017ff38455faff434480eb23fbadeb218f68064`. The second receipt includes the full NDK inventory check. Dynamic dependencies are `libc++.so`, `libm.so`, `libdl.so`, and `libc.so`; SONAME is `libvrx_space_bridge.so`. Invalid/path-escaping run names are rejected, as are existing output directories.

The initial attempt failed because the already-copied compiler subset lacked `crtbegin_so.o` and `crtend_so.o`. Two unchanged public objects from the installed NDK r27d API 32 were copied into `toolchain/local/system-bridge-crt32` and locked by hash in the recipe. NDK notices are already retained in `toolchain/local/controller-r27d`; this recipe never reads the external SDK.

Do not describe this result as an entire SYSTEM/SYSTEM_EXT rebuild or physical acceptance. The historical V365 SYSTEM_EXT candidate folder was inaccessible to this run, so no claim of complete historical source coverage is made. `ReadStage` distinguishes a valid pose from `active_boundary`; a success result by itself does not establish a physical boundary.

## Host-only space contract

```powershell
pwsh -NoProfile -File src/system_recovery/build-host-space-contract.ps1 -SdkRoot '<existing local SDK folder>'
```

This compiles the actual `vrx_space_bridge.cpp` and `vrx_qvr_head.cpp` with assertions enabled, then runs synthetic OpenXR callbacks and an in-memory packet fixture. A valid pose does not assert active bounds; an unavailable query ignores even plausible returned dimensions. Invalid dimensions, missing tracking, and failed callbacks cannot report an active boundary. A synthetic stage-origin rotation checks the inversion/composition. The reference publisher invalidates across a changed generation or odometry ID, rebuilds its sample window, and does not report false motion for stationary samples. This tests the exposed epoch transition only, not whether the headset runtime signals recenter correctly; it does not execute a recenter or Guardian operation.

## Quest SYSTEM_EXT stock UI subset

```powershell
python -B -s src/system_recovery/build_stock_ui_subset.py build --run-name system-ext-stock-ui-new
python -B -s src/system_recovery/build_stock_ui_subset.py verify --run-name system-ext-stock-ui-new
```

`build` uses only the pinned original Quest Pro v74 `quest_system_ext.img` and the pinned host ext4 reader. It extracts three allowlisted APKs only and generates a deterministic local USTAR payload and `build.json`. This archive is a build fragment, not an installable or flashable image. It does not include unverified siblings, APK profile/oat dependencies, xattrs, security policies, userdata, or any signing changes. It doesn't replace or reinstall privileged apps.

`verify`, which is separate from building, opens only the validated `system_ext_b` base extents from the owner's manual readback. It reads the three allowlisted APKs, hashes them, and independently checks size, mode and UID/GID. It neither writes image bytes nor treats an old build as input. It does not inspect COW extents or claim to have the merged runtime. Both operations refuse unexpected run directories.

`system-ext-stock-ui-first` and `system-ext-stock-ui-second` produced the same 71,567,360-byte archive with SHA-256 `23d64df3c850a39be69ab9921cdacd5f587677ad580a06ec5b3cdea96a7710a2`. All three files matched the manual B base. This does not complete SYSTEM_EXT or SYSTEM.
