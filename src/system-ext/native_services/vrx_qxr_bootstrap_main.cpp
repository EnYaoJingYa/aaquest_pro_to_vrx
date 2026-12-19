#include "vrx_qxr_bootstrap.h"

#include <android/log.h>
#include <array>
#include <cstring>
#include <dlfcn.h>

int main(int argc, char** argv) {
    if (argc != 2 || std::strcmp(argv[1], "--serve") != 0) return 2;
    using Add = binder_status_t (*)(AIBinder*, const char*);
    using Check = AIBinder* (*)(const char*);
    using Run = void (*)();
    const auto add = reinterpret_cast<Add>(dlsym(RTLD_DEFAULT, "AServiceManager_addService"));
    const auto check = reinterpret_cast<Check>(dlsym(RTLD_DEFAULT, "AServiceManager_checkService"));
    const auto start = reinterpret_cast<Run>(dlsym(RTLD_DEFAULT, "ABinderProcess_startThreadPool"));
    const auto join = reinterpret_cast<Run>(dlsym(RTLD_DEFAULT, "ABinderProcess_joinThreadPool"));
    if (!add || !check || !start || !join) return 3;
    ndk::SpAIBinder existing(check(vrx::qxr_bootstrap_name));
    if (existing.get()) return 4; // Never replace an existing original provider.
    constexpr std::array<uid_t, 1> callers{1000};
    auto service = vrx::MakeQxrBootstrapBinder(callers);
    if (!service.get()) return 5;
    const binder_status_t status = add(service.get(), vrx::qxr_bootstrap_name);
    if (status != STATUS_OK) {
        __android_log_print(ANDROID_LOG_ERROR, "VrxQxrBootstrap", "Registration failed: %d", status);
        return 6;
    }
    __android_log_write(ANDROID_LOG_INFO, "VrxQxrBootstrap", "Registered real vendor FD broker");
    start();
    join();
    return 7;
}
