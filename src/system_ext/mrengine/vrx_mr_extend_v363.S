// V363: keep both factory colour cameras after a 4-lens online calibration
// update is merged into the 6-lens FromFile rig.
//
// The v74 renderer merges min(online_count, factory_count) records.  Quest's
// high-frequency online calibration contains the four tracking cameras while
// the factory JSON also contains cameras 4/5 for passthrough.  V362 normalised
// the labels so the 4/6 merge completed, but the following geometry builder
// still received count=4, so colour geometries disappeared.  These wrappers
// create a temporary six-record view (4 updated online + factory 4/5), invoke
// the original geometry builder, and then restore the caller's stack frame.
.text
.global vrx_mr_v363_labels
.global vrx_mr_v363_extend_22
.global vrx_mr_v363_extend_19

vrx_mr_v363_labels:
    stp x29, x30, [sp, #-48]!
    stp x0, x1, [sp, #16]
    stp x2, x3, [sp, #32]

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
    adrp x2, log_first
    add x2, x2, :lo12:log_first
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
    movk w12, #0x6d61, lsl #16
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

    // Replace only the online labels. Factory records stay untouched.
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

// x0 = online count, x1 = online records, w2/w3/w4 = caller arguments,
// x22 = owner object for the 0x190 factory vector.
vrx_mr_v363_extend_22:
    add x17, x22, #0x190
    b extend_common

// Same wrapper for the second update path; x19 owns the 0x220 factory vector.
vrx_mr_v363_extend_19:
    add x17, x19, #0x220

extend_common:
    sub sp, sp, #0x960
    str x30, [sp, #0x930]
    cbz x17, extend_fallback
    cmp x0, #4
    b.ne extend_fallback
    cbz x1, extend_fallback
    ldr x9, [x17]
    ldr x10, [x17, #8]
    cbz x9, extend_fallback
    sub x10, x10, x9
    cmp x10, #0x930
    b.ne extend_fallback

    // Preserve the caller's remaining builder arguments across the copy.
    str x2, [sp, #0x938]
    str x3, [sp, #0x940]
    str x4, [sp, #0x948]

    // Copy four updated online records (1568 bytes = 98 x 16).
    mov x11, x1
    mov x12, sp
    mov x13, #98
copy_online:
    ldp x14, x15, [x11], #16
    stp x14, x15, [x12], #16
    subs x13, x13, #1
    b.ne copy_online

    // Append untouched factory colour cameras 4 and 5 (784 bytes = 49 x 16).
    ldr x11, [x17]
    add x11, x11, #0x620
    add x12, sp, #0x620
    mov x13, #49
copy_colour:
    ldp x14, x15, [x11], #16
    stp x14, x15, [x12], #16
    subs x13, x13, #1
    b.ne copy_colour

    mov w0, #4
    adrp x1, log_tag
    add x1, x1, :lo12:log_tag
    adrp x2, log_extended
    add x2, x2, :lo12:log_extended
    bl android_log_print

    mov x0, #6
    mov x1, sp
    ldr x2, [sp, #0x938]
    ldr x3, [sp, #0x940]
    ldr x4, [sp, #0x948]
    bl build_geometries

    str w0, [sp, #0x950]
    ldr x30, [sp, #0x930]
    ldr w0, [sp, #0x950]
    add sp, sp, #0x960
    ret

extend_fallback:
    ldr x30, [sp, #0x930]
    add sp, sp, #0x960
    b build_geometries

log_tag:
    .asciz "VrxMrLabels"
log_counts:
    .asciz "counts online=%llu factory=%llu"
log_first:
    .asciz "online_first=%08x:%08x factory_first=%08x:%08x"
log_extended:
    .asciz "V363 preserved factory colour cameras 4/5 for 4-online/6-factory merge"
