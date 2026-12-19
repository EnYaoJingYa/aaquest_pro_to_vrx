#pragma once

#include <cstdint>
#include <memory>

struct AHardwareBuffer;

namespace vrx {

// Copies an acquired QXR YUV_420_888 buffer into an original Meta YUV buffer
// with the Adreno GL_EXT_YUV_target path. All EGL/GL state belongs to the
// calling worker thread: Begin() must run at thread start and End() before it
// exits. No CPU pixel access occurs in the QXR frame ownership window.
class VrxGpuYuvCopier {
public:
    VrxGpuYuvCopier();
    ~VrxGpuYuvCopier();
    VrxGpuYuvCopier(const VrxGpuYuvCopier&) = delete;
    VrxGpuYuvCopier& operator=(const VrxGpuYuvCopier&) = delete;

    // swap_chroma exchanges the Cb/Cr components while keeping the Y plane
    // and transport unchanged.
    int Begin(bool swap_chroma = false);
    void End();
    // destination_window is GraphicBuffer::getNativeBuffer() from the
    // original Meta ImageBuffer. time_us excludes one-time EGLImage setup.
    int Copy(const AHardwareBuffer* source,
             const void* destination_window, uint64_t& time_us);

private:
    struct State;
    std::unique_ptr<State> state_;
};

}  // namespace vrx
