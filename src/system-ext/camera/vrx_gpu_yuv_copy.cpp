#include "vrx_gpu_yuv_copy.h"

#include <EGL/egl.h>
#include <EGL/eglext.h>
#include <GLES3/gl3.h>
#include <GLES2/gl2ext.h>
#include <android/hardware_buffer.h>
#include <android/log.h>
#include <dlfcn.h>

#include <cerrno>
#include <chrono>
#include <compare>
#include <map>
#include <new>
#include <tuple>

namespace vrx {
namespace {
constexpr char tag[] = "VrxGpuYuvCopy";
constexpr uint32_t kWidth = 2460;
constexpr uint32_t kHeight = 2460;
constexpr size_t kMaxCachedImages = 128;

GLuint Compile(GLenum kind, const char* source) {
    const GLuint shader = glCreateShader(kind);
    glShaderSource(shader, 1, &source, nullptr);
    glCompileShader(shader);
    GLint ok = 0;
    glGetShaderiv(shader, GL_COMPILE_STATUS, &ok);
    if (!ok) {
        char log[1024]{};
        glGetShaderInfoLog(shader, sizeof(log), nullptr, log);
        __android_log_print(ANDROID_LOG_ERROR, tag,
                            "shader compile failed: %s", log);
        glDeleteShader(shader);
        return 0;
    }
    return shader;
}
}  // namespace

struct VrxGpuYuvCopier::State {
    using ToNativeWindowBuffer =
        const void* (*)(const AHardwareBuffer*);
    struct Key {
        bool target;
        uint64_t id;
        auto operator<=>(const Key&) const = default;
    };
    struct Entry {
        EGLImageKHR image = EGL_NO_IMAGE_KHR;
        GLuint texture = 0;
    };

    EGLDisplay display = EGL_NO_DISPLAY;
    EGLContext context = EGL_NO_CONTEXT;
    PFNEGLCREATEIMAGEKHRPROC create_image = nullptr;
    PFNEGLDESTROYIMAGEKHRPROC destroy_image = nullptr;
    PFNGLEGLIMAGETARGETTEXTURE2DOESPROC target_texture = nullptr;
    ToNativeWindowBuffer to_native_window_buffer = nullptr;
    GLuint program = 0;
    GLuint vertex_shader = 0;
    GLuint fragment_shader = 0;
    GLuint framebuffer = 0;
    GLuint vertex_array = 0;
    GLuint vertex_buffer = 0;
    std::map<Key, Entry> entries;
    bool context_current = false;

    void ClearImages() {
        for (auto& [key, entry] : entries) {
            (void)key;
            if (entry.texture) glDeleteTextures(1, &entry.texture);
            if (entry.image != EGL_NO_IMAGE_KHR && destroy_image)
                destroy_image(display, entry.image);
        }
        entries.clear();
    }

    int Initialize(bool swap_chroma) {
        display = eglGetDisplay(EGL_DEFAULT_DISPLAY);
        EGLint major = 0, minor = 0;
        if (display == EGL_NO_DISPLAY ||
                !eglInitialize(display, &major, &minor) ||
                !eglBindAPI(EGL_OPENGL_ES_API)) {
            return -ENODEV;
        }
        const EGLint config_attrs[] = {
            EGL_SURFACE_TYPE, EGL_DONT_CARE,
            EGL_RENDERABLE_TYPE, EGL_OPENGL_ES2_BIT,
            EGL_COLOR_BUFFER_TYPE, EGL_YUV_BUFFER_EXT,
            EGL_YUV_ORDER_EXT, EGL_YUV_ORDER_YUV_EXT,
            EGL_YUV_NUMBER_OF_PLANES_EXT, 2,
            EGL_YUV_SUBSAMPLE_EXT, EGL_YUV_SUBSAMPLE_4_2_0_EXT,
            EGL_YUV_DEPTH_RANGE_EXT, EGL_YUV_DEPTH_RANGE_LIMITED_EXT,
            EGL_YUV_CSC_STANDARD_EXT, EGL_YUV_CSC_STANDARD_709_EXT,
            EGL_YUV_PLANE_BPP_EXT, EGL_YUV_PLANE_BPP_8_EXT,
            EGL_NONE
        };
        EGLConfig config{};
        EGLint count = 0;
        if (!eglChooseConfig(display, config_attrs, &config, 1, &count) || !count) {
            __android_log_print(ANDROID_LOG_ERROR, tag,
                                "EGL YUV config unavailable error=0x%x", eglGetError());
            return -ENOTSUP;
        }
        const EGLint context_attrs[] = {
            EGL_CONTEXT_CLIENT_VERSION, 3, EGL_NONE};
        context = eglCreateContext(display, config, EGL_NO_CONTEXT, context_attrs);
        if (context == EGL_NO_CONTEXT ||
                !eglMakeCurrent(display, EGL_NO_SURFACE, EGL_NO_SURFACE, context)) {
            __android_log_print(ANDROID_LOG_ERROR, tag,
                                "EGL YUV context failed error=0x%x", eglGetError());
            return -EIO;
        }
        context_current = true;
        create_image = reinterpret_cast<PFNEGLCREATEIMAGEKHRPROC>(
            eglGetProcAddress("eglCreateImageKHR"));
        destroy_image = reinterpret_cast<PFNEGLDESTROYIMAGEKHRPROC>(
            eglGetProcAddress("eglDestroyImageKHR"));
        target_texture = reinterpret_cast<PFNGLEGLIMAGETARGETTEXTURE2DOESPROC>(
            eglGetProcAddress("glEGLImageTargetTexture2DOES"));
        to_native_window_buffer = reinterpret_cast<ToNativeWindowBuffer>(
            dlsym(RTLD_DEFAULT,
                  "_ZN7android38AHardwareBuffer_to_ANativeWindowBufferEPK15AHardwareBuffer"));
        if (!create_image || !destroy_image || !target_texture ||
                !to_native_window_buffer) {
            return -ENOTSUP;
        }

        const char* vertex_source = R"(#version 300 es
layout(location=0) in vec2 position;
out vec2 texcoord;
void main() {
    texcoord = position * 0.5 + 0.5;
    gl_Position = vec4(position, 0.0, 1.0);
})";
        const char* identity_fragment = R"(#version 300 es
#extension GL_EXT_YUV_target : require
precision highp float;
uniform __samplerExternal2DY2YEXT texture0;
in vec2 texcoord;
layout(yuv) out vec4 color;
void main() {
    color = texture(texture0, texcoord);
})";
        const char* swapped_fragment = R"(#version 300 es
#extension GL_EXT_YUV_target : require
precision highp float;
uniform __samplerExternal2DY2YEXT texture0;
in vec2 texcoord;
layout(yuv) out vec4 color;
void main() {
    vec4 source = texture(texture0, texcoord);
    color = vec4(source.r, source.b, source.g, source.a);
})";
        const char* fragment_source = swap_chroma
            ? swapped_fragment : identity_fragment;
        vertex_shader = Compile(GL_VERTEX_SHADER, vertex_source);
        fragment_shader = Compile(GL_FRAGMENT_SHADER, fragment_source);
        if (!vertex_shader || !fragment_shader) return -ENOTSUP;
        program = glCreateProgram();
        glAttachShader(program, vertex_shader);
        glAttachShader(program, fragment_shader);
        glLinkProgram(program);
        GLint linked = 0;
        glGetProgramiv(program, GL_LINK_STATUS, &linked);
        if (!linked) {
            char log[1024]{};
            glGetProgramInfoLog(program, sizeof(log), nullptr, log);
            __android_log_print(ANDROID_LOG_ERROR, tag,
                                "program link failed: %s", log);
            return -ENOTSUP;
        }
        const float vertices[] = {-1, -1, 1, -1, -1, 1, 1, 1};
        glGenVertexArrays(1, &vertex_array);
        glBindVertexArray(vertex_array);
        glGenBuffers(1, &vertex_buffer);
        glBindBuffer(GL_ARRAY_BUFFER, vertex_buffer);
        glBufferData(GL_ARRAY_BUFFER, sizeof(vertices), vertices, GL_STATIC_DRAW);
        glEnableVertexAttribArray(0);
        glVertexAttribPointer(0, 2, GL_FLOAT, GL_FALSE, 0, nullptr);
        glGenFramebuffers(1, &framebuffer);
        glUseProgram(program);
        glUniform1i(glGetUniformLocation(program, "texture0"), 0);
        glDisable(GL_BLEND);
        glDisable(GL_DITHER);
        glDisable(GL_SCISSOR_TEST);
        glColorMask(GL_TRUE, GL_TRUE, GL_TRUE, GL_TRUE);
        glViewport(0, 0, kWidth, kHeight);
        __android_log_print(
            ANDROID_LOG_INFO, tag,
            "initialized renderer=%s version=%s yuv_target=1 chroma_swap=%d",
            reinterpret_cast<const char*>(glGetString(GL_RENDERER)),
            reinterpret_cast<const char*>(glGetString(GL_VERSION)),
            int(swap_chroma));
        return 0;
    }

    Entry& GetEntry(bool target, uint64_t id, const void* window_buffer) {
        const Key key{target, id};
        const auto found = entries.find(key);
        if (found != entries.end()) return found->second;
        Entry entry{};
        const EGLint image_attrs[] = {
            EGL_IMAGE_PRESERVED_KHR, EGL_TRUE, EGL_NONE};
        entry.image = create_image(
            display, EGL_NO_CONTEXT, EGL_NATIVE_BUFFER_ANDROID,
            const_cast<void*>(window_buffer), image_attrs);
        if (entry.image == EGL_NO_IMAGE_KHR) {
            __android_log_print(ANDROID_LOG_ERROR, tag,
                                "eglCreateImageKHR failed target=%d id=%llu error=0x%x",
                                int(target), static_cast<unsigned long long>(id),
                                eglGetError());
            return entries.emplace(key, Entry{}).first->second;
        }
        glGenTextures(1, &entry.texture);
        glBindTexture(GL_TEXTURE_EXTERNAL_OES, entry.texture);
        target_texture(GL_TEXTURE_EXTERNAL_OES, entry.image);
        glTexParameteri(GL_TEXTURE_EXTERNAL_OES, GL_TEXTURE_MIN_FILTER, GL_NEAREST);
        glTexParameteri(GL_TEXTURE_EXTERNAL_OES, GL_TEXTURE_MAG_FILTER, GL_NEAREST);
        glTexParameteri(GL_TEXTURE_EXTERNAL_OES, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
        glTexParameteri(GL_TEXTURE_EXTERNAL_OES, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);
        if (glGetError() != GL_NO_ERROR) {
            glDeleteTextures(1, &entry.texture);
            destroy_image(display, entry.image);
            return entries.emplace(key, Entry{}).first->second;
        }
        return entries.emplace(key, entry).first->second;
    }
};

VrxGpuYuvCopier::VrxGpuYuvCopier() = default;

VrxGpuYuvCopier::~VrxGpuYuvCopier() {
    End();
}

int VrxGpuYuvCopier::Begin(bool swap_chroma) {
    if (state_) return 0;
    try {
        auto state = std::make_unique<State>();
        const int result = state->Initialize(swap_chroma);
        if (result) {
            if (state->context_current) {
                eglMakeCurrent(state->display, EGL_NO_SURFACE,
                               EGL_NO_SURFACE, EGL_NO_CONTEXT);
            }
            if (state->context != EGL_NO_CONTEXT)
                eglDestroyContext(state->display, state->context);
            if (state->display != EGL_NO_DISPLAY) eglTerminate(state->display);
            return result;
        }
        state_ = std::move(state);
        return 0;
    } catch (const std::bad_alloc&) {
        return -ENOMEM;
    }
}

void VrxGpuYuvCopier::End() {
    if (!state_) return;
    auto& state = *state_;
    state.ClearImages();
    if (state.program) glDeleteProgram(state.program);
    if (state.vertex_shader) glDeleteShader(state.vertex_shader);
    if (state.fragment_shader) glDeleteShader(state.fragment_shader);
    if (state.vertex_buffer) glDeleteBuffers(1, &state.vertex_buffer);
    if (state.vertex_array) glDeleteVertexArrays(1, &state.vertex_array);
    if (state.framebuffer) glDeleteFramebuffers(1, &state.framebuffer);
    if (state.context_current) {
        eglMakeCurrent(state.display, EGL_NO_SURFACE,
                       EGL_NO_SURFACE, EGL_NO_CONTEXT);
    }
    if (state.context != EGL_NO_CONTEXT)
        eglDestroyContext(state.display, state.context);
    if (state.display != EGL_NO_DISPLAY) eglTerminate(state.display);
    state_.reset();
}

int VrxGpuYuvCopier::Copy(const AHardwareBuffer* source,
                          const void* destination_window, uint64_t& time_us) {
    if (!state_ || !source || !destination_window) return -EINVAL;
    auto& state = *state_;
    const auto start = std::chrono::steady_clock::now();
    // Clear only before either lookup. Clearing between the two lookups would
    // invalidate a reference to the first eye's cached EGLImage.
    if (state.entries.size() >= kMaxCachedImages - 2) state.ClearImages();
    const void* source_window = state.to_native_window_buffer(source);
    if (!source_window) return -EPROTO;
    uint64_t source_id = 0;
    if (AHardwareBuffer_getId(source, &source_id) != 0 || !source_id)
        source_id = reinterpret_cast<uintptr_t>(source);
    uint64_t destination_id = reinterpret_cast<uintptr_t>(destination_window);
    auto& source_entry = state.GetEntry(false, source_id, source_window);
    auto& destination_entry =
        state.GetEntry(true, destination_id, destination_window);
    if (!source_entry.texture || !destination_entry.texture ||
            source_entry.image == EGL_NO_IMAGE_KHR ||
            destination_entry.image == EGL_NO_IMAGE_KHR) return -EIO;

    glBindFramebuffer(GL_FRAMEBUFFER, state.framebuffer);
    glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0,
                           GL_TEXTURE_EXTERNAL_OES, destination_entry.texture, 0);
    const GLenum framebuffer_status = glCheckFramebufferStatus(GL_FRAMEBUFFER);
    if (framebuffer_status != GL_FRAMEBUFFER_COMPLETE) {
        __android_log_print(ANDROID_LOG_ERROR, tag,
                            "framebuffer incomplete status=0x%x",
                            framebuffer_status);
        return -EIO;
    }
    while (glGetError() != GL_NO_ERROR) {}
    glUseProgram(state.program);
    glActiveTexture(GL_TEXTURE0);
    glBindTexture(GL_TEXTURE_EXTERNAL_OES, source_entry.texture);
    glBindVertexArray(state.vertex_array);
    glDrawArrays(GL_TRIANGLE_STRIP, 0, 4);
    glFinish();
    time_us = static_cast<uint64_t>(
        std::chrono::duration_cast<std::chrono::microseconds>(
            std::chrono::steady_clock::now() - start).count());
    const GLenum error = glGetError();
    if (error != GL_NO_ERROR) {
        __android_log_print(ANDROID_LOG_ERROR, tag,
                            "YUV copy failed gl_error=0x%x", error);
        return -EIO;
    }
    return 0;
}

}  // namespace vrx
