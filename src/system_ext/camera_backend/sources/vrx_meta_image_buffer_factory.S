// v74 ImageBuffer::Create returns a unique_ptr (one word via x8).
// Avoid declaring an invented C++ ImageWindow or ImageBuffer class layout.
// Inputs: factory, result, ID, width, height, format, usage, optional-window.
.text
.p2align 2
.global VrxCallOriginalImageBufferFactory
.hidden VrxCallOriginalImageBufferFactory
.type VrxCallOriginalImageBufferFactory, %function
VrxCallOriginalImageBufferFactory:
    mov x9, x0
    mov x8, x1
    mov w0, w2
    mov w1, w3
    mov w2, w4
    mov w3, w5
    mov x4, x6
    mov x5, x7
    br x9
.size VrxCallOriginalImageBufferFactory, .-VrxCallOriginalImageBufferFactory
.section .note.GNU-stack,"",%progbits
