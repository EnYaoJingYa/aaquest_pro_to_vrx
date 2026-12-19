# SYSTEM_EXT 早期组件预检

此页只记录早期预检器的输入和行为。正式装配使用[当前流程](SYSTEM_EXT_B_USAGE.md)，整图结果见[验收记录](B_SLOT_VERIFICATION_STATUS.md)。

Read-only audit from the project root:

    python -I -B tools/validate_system_ext_b_staging.py
    python -I -B tests/system_ext_b_staging_validator/test_validator.py

Exit 1 means the staging plan is incomplete (expected with the current manifest);
exit 2 means the manifest could not be parsed safely. The audit never creates a
destination, writes an image, runs a builder, opens a device or accesses a
private calibrated output by default. It reports counts and reason codes without locators.

The validator rejects unsafe relative final paths, collisions and unresolved
stock-relative operations. It checks the stock identity declaration against the
project lock without opening the original image. For the known ordinary IMU and controller lanes
it binds the exact same-run source receipt and artifact identity to the expected
B-slot byte count and SHA-256 and rejects historical binaries or readback used as
a build input. A missing receipt pin is a blocker even if the available ordinary
artifact matches. Controller mode is verified as reported B reference evidence,
not read from host permissions or applied to any file. For the standalone IMU service, both the
fresh source-build receipt and the separate direct B member receipt are required
and pinned. The source-only receipt is not treated as a direct readback test. The IMU init RC uses the same dual-evidence rule:
a pinned same-run ordinary emitter receipt plus a separate pinned direct B
single-file proof. The audit rehashes the small artifact without showing its text,
executing init, or applying filesystem metadata. Private calibrated backend and host require a separately
authorized owner-only binding; do not place locators in this manifest.

This is not the raw readback comparison or the ext4 tools preflight. It is a
necessary source-staging evidence check, not writer authorization. A reviewed
stock-to-target operation proof consumer, private binding, filesystem metadata
and normal integrity proof remain separate prerequisites.

## Explicit local camera binding

Only with approval, pass the owner-only Windows root and the two separately
authorized fresh run directory names at invocation, not in the ordinary manifest:

    python -I -B tools/validate_system_ext_b_staging.py --bind-private-camera $approvedRoot $backendRun $serviceRun

Root ACL must be protected with only the current owner allowed. The two run
directories, same-run receipts and exact regular artifacts must also be
owner-only; they are checked before and after reading. Each receipt must prove
its specific fresh exact-B outcome, and the matching artifact is rehashed in
place. Private paths, contents and calibration values are neither reported nor
recorded in the project. This never permits an image writer, changes permissions,
copies a private payload or relaxes the complete stock-tree proof requirement.

The separate camera profile needs just its independently approved owner-only
run directory. Its proof and fresh file are checked in place, without reopening
the B reference or exposing any private identity:

    python -I -B tools/validate_system_ext_b_staging.py --bind-private-camera-profile $approvedProfileRunDir

Both local options can be supplied together if both scopes are approved. The
profile is never opened by the default audit.


## Bounded size and inode precheck

This six-component baseline covers the original six regular-file additions
whose exact leaf paths are absent from locked Quest stock. It does not include
the separately bound camera profile. The table budgets their data at
4 KiB per block, assuming separately allocated data without inline storage,
sparse holes or deduplication.

| Addition | Bytes | Rounded data blocks |
| --- | ---: | ---: |
| `lib64/libvrx_meta_imu.so` | 226,560 | 56 |
| `bin/vrx-controller-scaffold` | 266,336 | 66 |
| `lib64/libvrx_meta_camera_backend.so` | 601,824 | 147 |
| `bin/vrx-meta-camera-service` | 102,448 | 26 |
| `bin/vrx-meta-imu-service` | 85,904 | 21 |
| `etc/init/vrx-meta-imu-service.rc` | 461 | 1 |
| **Total** | **1,283,533** | **317** |

The rounded data amount is **1,298,432 bytes**. Six independently created
regular files would use six inode slots. The original superblock records 986
free blocks and 46 free inode slots; subtracting only these six data/inode
budgets leaves 669 blocks and 40 slots on paper. The B-base observations of
1,169 free blocks and 13 free inode slots describe the reference, not additional
budget available to the stock-to-target build. This six-item subtotal does not
include the separately verified camera profile or the required PoseGateway APK.
The APK was absent on stock: it must be added and provides no reclaim credit.

The stored leaf-absence receipts do not establish that all three destination
parents (`/bin`, `/lib64`, `/etc/init`) are already present as ordinary
directories; verify that separately if required. The current target does not
authorize dropping the PoseGateway APK, its parent or any other entry.

This is not a fit or writer proof. The calculation excludes any new directory,
extent-tree or attribute allocation and any shared-block expansion. If the
normal writer requires separate backing blocks, an authorized producer must
bind a complete ordinary extent-reference receipt to the exact stock digest,
grouped by unique inode rather than by file name. Sum the excess references
over each occupied physical allocation unit to get the copy-data floor. A
separate verified allocator and inode budget must include metadata overhead
and fit the locked filesystem boundary. No imagery, policy values or private
artifact paths are needed in this staging note.



## Exact existing PoseGateway prebuilt

The current target has no APK omission. Only the separate local prebuilt whose
verified size is 1,213,002 bytes and whose SHA-256 is pinned in the identity
receipt is eligible. The ordinary preflight validates that identity receipt
without reopening the APK or the B reference. It reports the prebuilt separately
from rebuilt sources and does not stage either.

To confirm the current local file without copying it, pass its absolute, direct
local Windows path in the existing audit invocation (substitute your selected
historical producer file for the placeholder):

~~~powershell
python -I -B tools/validate_system_ext_b_staging.py --bind-existing-pose-prebuilt "$existingPosePrebuilt"
~~~

The only accepted source suffix is
~~~text
offline_vrx_controller_pose_gateway_v32_20261217/candidate.v32-ring-window/pose-gateway.apk
~~~
The audit rejects missing, nonregular, linked, reparse, unstable, wrong-length
and wrong-hash inputs, and does not report the local path. A valid selection makes
pose_gateway_prebuilt_live_binding_verified true and increments
authorized_existing_prebuilts_bound, not all_source_artifacts_bound.
A separate, pinned B stat receipt now verifies the expected APK target metadata:
regular file, mode 0644, UID 0, GID 0, one hard link. This reads no B or APK body
during the preflight and sets pose_gateway_prebuilt_target_file_metadata_bound
independently of the opt-in local prebuilt binding. The future image must still
be checked against these attributes; neither receipt enables the writer or waives
any integrity or full-tree check.

The stock-absent `app/VrxPoseGatewayV7` directory is required at mode 0755,
UID/GID 0:0, with exactly the existing APK as the expected child. The older
parent receipt is still evidence of the stock and B directory observations,
not approval of its superseded empty-directory target. The separate APK budgets
297 additional 4 KiB data blocks and one regular-file inode; the parent adds a
directory inode and metadata allocation. These are not full writer or fit
proofs. No rebuild, re-sign, patch, B-readback sourcing, release or flash is
authorized by this rule.
