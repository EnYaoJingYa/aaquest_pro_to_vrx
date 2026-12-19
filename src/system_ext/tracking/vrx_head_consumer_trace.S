.arch armv8.1-a
.text
.p2align 2
.global vrx_head_consumer_trace
.type vrx_head_consumer_trace, %function

// Preserve getLatestState's result. Report each outcome at most once per process.
vrx_head_consumer_trace:
    stp     x19, x20, [sp, #-48]!
    stp     x21, x22, [sp, #16]
    str     x30, [sp, #32]
    mov     x19, x1
    mov     x20, x2
    bl      head_get_latest
    mov     w21, w0
    mov     w22, wzr
    cbz     w21, .Lrecord
    mov     x0, x19
    bl      head_validate
    and     w22, w0, #1
.Lrecord:
    add     w8, w21, w22
    mov     w9, #1
    lsl     w9, w9, w8
    adr     x8, head_trace_outcomes
    ldsetal w9, w10, [x8]
    tst     w9, w10
    b.ne    .Lreturn
    mov     w3, w21
    mov     w4, w22
    ldr     w5, [x20]
    ldr     w6, [x19, #4]
    ldr     x7, [x19, #0x60]
    mov     w0, #4
    adr     x1, .Ltag
    adr     x2, .Lmessage
    bl      head_log
.Lreturn:
    mov     w0, w21
    ldr     x30, [sp, #32]
    ldp     x21, x22, [sp, #16]
    ldp     x19, x20, [sp], #48
    ret
.size vrx_head_consumer_trace, . - vrx_head_consumer_trace

.Ltag:     .asciz "VrxHeadConsumer"
.Lmessage: .asciz "HEAD_TRACKER latest=%u valid=%u mode=%u flags=%#x capture_ns=%lld"
.p2align 2
