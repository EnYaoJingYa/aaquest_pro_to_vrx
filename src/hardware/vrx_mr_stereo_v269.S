// VRX 1154, pinned four-camera provider. Only adapt the monochrome pair.
// Leave the original camera models, validation, feature flags and frame data intact.
.text
.global vrx_mr
vrx_mr:
    b update_pair
    b rig_ids
    b verify_rig
    b detector

// 0x2ce740 is the only caller of 0x2ce4c0. w9 retains the parsed type
// before its fallback to type 2. x22 points to the calibration vector.
// This call supplies the two grayscale IDs only. Color still uses 0x2ce570.
update_pair:
    cmp w9, #15
    b.ne original_pair
    cmp w0, #2
    b.ne original_pair
    ldp x10, x11, [x22]
    cbz x10, original_pair
    sub x11, x11, x10
    cmp x11, #(4 * 0x188)
    b.ne original_pair
    mov x0, #0x100000000
    ret
original_pair:
    b get_pair

// 0x5f3b20 calls this with x20 = vector<shared_ptr<Geometry>>.
// Preserve the other layouts, including both original RGB variants.
rig_ids:
    cmp w0, #15
    b.ne original_ids
    ldp x9, x10, [x20]
    cbz x9, original_ids
    sub x10, x10, x9
    cmp x10, #(4 * 16)
    b.ne original_ids
    mov x9, #0x100000000
    mov x10, #-1
    stp x9, x10, [x8]
    str w10, [x8, #16]
    ret
original_ids:
    b get_ids

// Fail at createMrRuntime's existing invalid-rig path (-5), which owns
// cleanup of all shared_ptrs. Never build a detector with a null lens.
verify_rig:
    cbz w8, failed
    cmp w25, #7
    b.ne accepted
    ldr x9, [sp, #0x400]
    cbnz x9, center
    ldr x9, [sp, #0x3c0]
    ldr x10, [sp, #0x3d0]
    cbz x9, failed
    cbz x10, failed
    cmp x9, x10
    b.eq failed
    ldr x10, [x10]
    cbz x10, failed
center:
    ldr x9, [x9]
    cbz x9, failed
accepted:
    b rig_ok
failed:
    b rig_failed

// v74 checks hasStereoCamera XOR hasCenterCamera and selects its own
// 640x480 external-texture shader for the stereo constructor.
detector:
    cmp w1, #7
    b.ne original_detector
    ldr x9, [x0, #0x40]
    cbnz x9, original_detector
    mov w1, #2
original_detector:
    b make_detector
