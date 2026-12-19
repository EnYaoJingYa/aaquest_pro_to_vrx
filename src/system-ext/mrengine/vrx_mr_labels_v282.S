// v74 DepthComputeCapability. x0=count, x1=mutable local online records,
// x2=count, x3=factory records. Only translate the four known VRX IDs.
// Leave all of the original comparison and distortion merge code intact.
.text
.global vrx_mr_labels
vrx_mr_labels:
    cmp x0,#4
    b.ne resume_merge
    cmp x2,#4
    b.ne resume_merge
    cbz x1,resume_merge
    cbz x3,resume_merge
    add x9,x1,#0xc8
    add x10,x3,#0xc8
    mov w11,#0
    mov w12,#0x6308
    movk w12,#0x6d61,lsl #16 // libc++ short size 4 followed by "cam"
validate_labels:
    ldr w13,[x10]
    cmp w13,w12
    b.ne resume_merge
    add w14,w11,#48
    ldrh w13,[x10,#4]
    cmp w13,w14
    b.ne resume_merge
    ldrh w13,[x9]
    mov w15,#2
    orr w15,w15,w14,lsl #8
    cmp w13,w15
    b.ne resume_merge
    ldrb w13,[x9,#2]
    cbnz w13,resume_merge
    add x9,x9,#0x188
    add x10,x10,#0x188
    add w11,w11,#1
    cmp w11,#4
    b.ne validate_labels

    add x9,x1,#0xc8
    mov w11,#48
translate_labels:
    str w12,[x9]
    strh w11,[x9,#4]
    add x9,x9,#0x188
    add w11,w11,#1
    cmp w11,#52
    b.ne translate_labels
resume_merge:
    b merge_labels
