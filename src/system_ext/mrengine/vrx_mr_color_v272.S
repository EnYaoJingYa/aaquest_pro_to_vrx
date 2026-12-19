// Separate build for the VRX provider with ordered cam0..cam5.
// Reuse V269's detector and the four-lens path without changing V269.
.text
.global vrx_color
vrx_color:
    b select_update
    b select_geometry
    b verify_rig
    b detector
#include "vrx_mr_stereo_v269.S"

// At 0x2ce794 w9 is the parsed class, w1 is v74's fallback type.
// Only change the four output indices and retain the original type byte.
// The original function can leave a stale color pair on six -> four.
select_update:
    cmp w9, #15
    b.ne other_update
    cmp w1, #2
    b.ne other_update
    ldp x10, x11, [x22]
    cbz x10, invalid_update
    sub x11, x11, x10
    mov x12, #0x100000000
    mov x13, #-1
    cmp x11, #(4 * 0x188)
    b.eq store_update
    cmp x11, #(6 * 0x188)
    b.ne invalid_update
    mov x13, #4
    movk x13, #5, lsl #32
store_update:
    strb w1, [x0, #0x248]
    str x12, [x0, #0x238]
    str x13, [x0, #0x240]
    ret
invalid_update:
    mov x12, #-1
    mov x13, #-1
    b store_update
other_update:
    b update_original

// Reject incomplete or aliased stereo pairs before v74 takes references.
// All-invalid indices use its existing null result and V269's -5 path.
select_geometry:
    cmp w0, #15
    b.ne original_ids
    ldp x9, x10, [x20]
    cbz x9, invalid_geometry
    sub x10, x10, x9
    cmp x10, #(4 * 16)
    b.eq rig_ids
    cmp x10, #(6 * 16)
    b.ne invalid_geometry
    ldr x10, [x9]
    ldr x11, [x9, #16]
    ldr x12, [x9, #64]
    ldr x13, [x9, #80]
    cbz x10, invalid_geometry
    cbz x11, invalid_geometry
    cbz x12, invalid_geometry
    cbz x13, invalid_geometry
    cmp x10, x11
    ccmp x12, x13, #4, ne
    ccmp x10, x12, #4, ne
    ccmp x10, x13, #4, ne
    ccmp x11, x12, #4, ne
    ccmp x11, x13, #4, ne
    b.eq invalid_geometry
    ldr x12, [x12]
    ldr x13, [x13]
    cbz x12, invalid_geometry
    cbz x13, invalid_geometry
    cmp x12, x13
    b.eq invalid_geometry
    mov x9, #0x100000000
    mov x10, #4
    movk x10, #5, lsl #32
    b output_ids
invalid_geometry:
    mov x9, #-1
    mov x10, #-1
output_ids:
    mov w11, #-1
    stp x9, x10, [x8]
    str w11, [x8, #16]
    ret
