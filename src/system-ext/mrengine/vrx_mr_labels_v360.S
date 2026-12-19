// Extend V282's online camera-label normalization to the six-lens
// FromFile rig used for color passthrough.
//
// The v74 MR calibration merge receives:
//   x0 = online record count, x1 = mutable online records,
//   x2 = factory record count, x3 = factory records.
// VRX supplies numeric online labels 0..5 while the factory document uses
// cam0..cam5. Only translate those exact known labels; every other shape goes
// through the original checks unchanged.
.text
.global vrx_mr_six_labels
vrx_mr_six_labels:
    cmp x0, #6
    b.ne labels_v282
    cmp x2, #6
    b.ne labels_v282
    cbz x1, labels_v282
    cbz x3, labels_v282

    add x9, x1, #0xc8
    add x10, x3, #0xc8
    mov w11, #0
    mov w12, #0x6308
    movk w12, #0x6d61, lsl #16  // libc++ short string: size 4 + "cam"

validate_six:
    ldr w13, [x10]
    cmp w13, w12
    b.ne resume_merge
    add w14, w11, #48
    ldrh w13, [x10, #4]
    cmp w13, w14
    b.ne resume_merge
    ldrh w13, [x9]
    mov w15, #2
    orr w15, w15, w14, lsl #8
    cmp w13, w15
    b.ne resume_merge
    ldrb w13, [x9, #2]
    cbnz w13, resume_merge
    add x9, x9, #0x188
    add x10, x10, #0x188
    add w11, w11, #1
    cmp w11, #6
    b.ne validate_six

    add x9, x1, #0xc8
    mov w11, #48
translate_six:
    str w12, [x9]
    strh w11, [x9, #4]
    add x9, x9, #0x188
    add w11, w11, #1
    cmp w11, #54
    b.ne translate_six
    b merge_labels

// Preserve the existing four-lens translator and pass all other shapes
// through the original merge routine without changing them.
labels_v282:
    b labels_v282_entry

resume_merge:
    b merge_labels
