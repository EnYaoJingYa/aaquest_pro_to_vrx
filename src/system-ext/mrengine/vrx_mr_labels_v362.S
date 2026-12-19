// V362: normalize the online camera labels for the real Mixed Reality merge.
//
// v74's merge consumes min(online_count, factory_count) records. With the
// six-lens FromFile factory rig, high-frequency online calibration supplies
// the four tracking cameras (0..3), while the factory document contains
// cam0..cam5. The earlier V282/V360 bridges required equal counts, so 4 online
// vs 6 factory skipped translation and tripped fcal.cameraName ==
// ocal.cameraName. Accept (4,4), (4,6) and (6,6), validate every label before
// changing it, and leave all other shapes to the original merge.
.text
.global vrx_mr_labels_v362
vrx_mr_labels_v362:
    stp x29, x30, [sp, #-48]!
    stp x0, x1, [sp, #16]
    stp x2, x3, [sp, #32]

    // One diagnostic line proves the actual live contract without changing
    // the merge decision.
    mov w0, #4
    adrp x1, log_tag
    add x1, x1, :lo12:log_tag
    adrp x2, log_counts
    add x2, x2, :lo12:log_counts
    ldr x3, [sp, #16]
    ldr x4, [sp, #32]
    bl android_log_print

    ldr x9, [sp, #24]
    ldr x10, [sp, #40]
    cbz x9, labels_done
    cbz x10, labels_done
    mov w0, #4
    adrp x1, log_tag
    add x1, x1, :lo12:log_tag
    adrp x2, log_labels
    add x2, x2, :lo12:log_labels
    ldr w3, [x9, #0xc8]
    ldr w4, [x9, #0xcc]
    ldr w5, [x10, #0xc8]
    ldr w6, [x10, #0xcc]
    bl android_log_print

labels_done:
    ldp x0, x1, [sp, #16]
    ldp x2, x3, [sp, #32]
    ldp x29, x30, [sp], #48

    cbz x1, resume_merge
    cbz x3, resume_merge
    cmp x0, #4
    b.eq online_four
    cmp x0, #6
    b.ne resume_merge
    cmp x2, #6
    b.ne resume_merge
    b validate_labels

online_four:
    cmp x2, #4
    b.eq validate_labels
    cmp x2, #6
    b.ne resume_merge

validate_labels:
    // Factory records must be the exact cam0.. sequence for their count.
    add x10, x3, #0xc8
    mov w11, #0
    mov w12, #0x6308
    movk w12, #0x6d61, lsl #16  // libc++ short string: size 4 + "cam"
validate_factory:
    ldr w13, [x10]
    cmp w13, w12
    b.ne resume_merge
    add w14, w11, #48
    ldrh w13, [x10, #4]
    cmp w13, w14
    b.ne resume_merge
    add x10, x10, #0x188
    add w11, w11, #1
    cmp w11, w2
    b.ne validate_factory

    // Online records must be the exact numeric sequence 0.. for their count.
    add x9, x1, #0xc8
    mov w11, #0
validate_online:
    add w14, w11, #48
    ldrh w13, [x9]
    mov w15, #2
    orr w15, w15, w14, lsl #8
    cmp w13, w15
    b.ne resume_merge
    ldrb w13, [x9, #2]
    cbnz w13, resume_merge
    add x9, x9, #0x188
    add w11, w11, #1
    cmp w11, w0
    b.ne validate_online

    // Replace only the online labels. Factory records remain untouched.
    add x9, x1, #0xc8
    mov w11, #48
    add w14, w0, #48
translate_online:
    str w12, [x9]
    strh w11, [x9, #4]
    add x9, x9, #0x188
    add w11, w11, #1
    cmp w11, w14
    b.ne translate_online
    b merge_labels

resume_merge:
    b merge_labels

log_tag:
    .asciz "VrxMrLabels"
log_counts:
    .asciz "counts online=%llu factory=%llu"
log_labels:
    .asciz "online_first=%08x:%08x factory_first=%08x:%08x"
