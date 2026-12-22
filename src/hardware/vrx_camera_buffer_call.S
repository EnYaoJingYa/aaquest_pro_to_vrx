// v74 ImageBuffer::Create returns a unique_ptr in x8. Avoid inventing the
// original C++ object layout and pass the verified argument registers directly.
// Inputs: factory, result, ID, width, height, format, usage, optional-window.
.text
.p2align 2
.global VrxCallImageBufferFactory
.hidden VrxCallImageBufferFactory
.type VrxCallImageBufferFactory, %function
VrxCallImageBufferFactory:
    mov x9, x0
    mov x8, x1
    mov w0, w2
    mov w1, w3
    mov w2, w4
    mov w3, w5
    mov x4, x6
    mov x5, x7
    br x9
.size VrxCallImageBufferFactory, .-VrxCallImageBufferFactory
.section .note.GNU-stack,"",%progbits
