.text
.p2align 2
.global vrx_broker_reader_trace
.type vrx_broker_reader_trace, %function

// Called at the original dup() after Broker authorization.
// The caller holds the MemoryBroker in x21.
vrx_broker_reader_trace:
    stp     x19, x20, [sp, #-48]!
    str     x30, [sp, #16]
    bl      broker_dup
    mov     w19, w0
    tbnz    w19, #31, .Lreturn
    ldr     w8, [x21, #0x1c]
    cmp     w8, #2
    b.ne    .Lreturn

    bl      broker_errno
    str     x0, [sp, #24]
    ldr     w8, [x0]
    str     w8, [sp, #32]
    bl      broker_ipc_self
    mov     x20, x0
    bl      broker_calling_pid
    str     w0, [sp, #36]
    mov     x0, x20
    bl      broker_calling_uid
    mov     w5, w0
    ldr     w4, [sp, #36]
    mov     w6, w19
    adr     x2, .Ltag
    adr     x3, .Lmessage
    mov     w0, #0
    mov     w1, #4
    bl      broker_log
    ldr     x0, [sp, #24]
    ldr     w8, [sp, #32]
    str     w8, [x0]
.Lreturn:
    mov     w0, w19
    ldr     x30, [sp, #16]
    ldp     x19, x20, [sp], #48
    ret
.size vrx_broker_reader_trace, . - vrx_broker_reader_trace

.Ltag:     .asciz "VrxHeadRegion"
.Lmessage: .asciz "HEAD_TRACKER duplicate: pid=%d uid=%u fd=%d"
.p2align 2
