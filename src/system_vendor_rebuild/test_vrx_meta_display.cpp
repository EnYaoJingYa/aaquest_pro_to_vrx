// Exercise the installed original HAL and real driver; never request a mode
// outside the already verified single 90-Hz panel configuration.
#include <hidl/Status.h>

#include <cstdint>
#include <cstdio>
#include <cstring>
#include <dlfcn.h>

int main() {
    using android::hardware::Return;
    void* support = dlopen("libvndksupport.so", RTLD_NOW | RTLD_LOCAL);
    if (!support) { std::fprintf(stderr, "%s\n", dlerror()); return 1; }
    const auto load = reinterpret_cast<void* (*)(const char*, int)>(dlsym(support, "android_load_sphal_library"));
    if (!load) return 2;
    void* library = load("/odm/lib64/hw/vendor.oculus.hardware.graphics.composer@1.1-impl-seacliff.so", RTLD_NOW);
    if (!library) { std::fprintf(stderr, "%s\n", dlerror()); return 3; }
    const auto create = reinterpret_cast<void* (*)(const char*)>(dlsym(library, "HIDL_FETCH_IComposer"));
    using Query = Return<int32_t> (*)(void*);
    const auto get_default = reinterpret_cast<Query>(dlsym(library, "_ZN6vendor6oculus8hardware8graphics8composer4V1_114implementation8Composer21getDefaultRefreshRateEv"));
    const auto get_active = reinterpret_cast<Query>(dlsym(library, "_ZN6vendor6oculus8hardware8graphics8composer4V1_114implementation8Composer20getActiveRefreshRateEv"));
    const auto set = reinterpret_cast<Return<int32_t> (*)(void*, int32_t)>(dlsym(library, "_ZN6vendor6oculus8hardware8graphics8composer4V1_114implementation8Composer14setRefreshRateEi"));
    if (!create || !get_default || !get_active || !set) return 4;
    void* object = create("default");
    if (!object) { std::fputs("Original composer factory could not access the driver\n", stderr); return 5; }
    int exit_code = 0;
    {
        auto baseline = get_default(object);
        auto before = get_active(object);
        if (!baseline.isOk() || !before.isOk()) exit_code = 6;
        else {
            std::printf("original_composer: default=%d active_before=%d\n", int32_t(baseline), int32_t(before));
            if (int32_t(baseline) != 90 || int32_t(before) != 90) exit_code = 7;
            else {
                auto result = set(object, 90);
                if (!result.isOk()) exit_code = 8;
                else {
                    std::printf("original_composer: set_90_result=%d\n", int32_t(result));
                    if (int32_t(result) != 0) exit_code = 9;
                    auto after = get_active(object);
                    if (!after.isOk()) exit_code = 10;
                    else {
                        std::printf("original_composer: active_after=%d\n", int32_t(after));
                        if (int32_t(after) != 90) exit_code = 11;
                    }
                }
            }
        }
    }
    // Original deleting destructor, invoked before its module is released.
    const auto table = *static_cast<const uintptr_t* const*>(object);
    reinterpret_cast<void (*)(void*)>(table[1])(object);
    dlclose(library);
    dlclose(support);
    return exit_code;
}
