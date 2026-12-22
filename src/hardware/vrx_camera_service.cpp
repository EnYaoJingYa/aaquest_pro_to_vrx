#include "vrx_camera_provider.h"

#include <android/log.h>
#include <hidl/HidlTransportSupport.h>

namespace {
constexpr char kTag[] = "VrxCameraService";
using vendor::oculus::hardware::sensors::V1_0::ICameraProvider;
}  // namespace

int main() {
    android::hardware::configureRpcThreadpool(4, true);
    if (ICameraProvider::tryGetService("default", false)) {
        __android_log_print(ANDROID_LOG_ERROR, kTag,
                            "ICameraProvider/default already registered");
        return 2;
    }
    android::sp<ICameraProvider> service = vrx::createVrxCameraProvider();
    if (!service) {
        __android_log_print(ANDROID_LOG_ERROR, kTag,
                            "camera provider allocation failed");
        return 3;
    }
    const auto registered = service->registerAsService("default");
    if (registered != android::OK) {
        __android_log_print(ANDROID_LOG_ERROR, kTag,
                            "ICameraProvider register result=%d", registered);
        return 4;
    }
    __android_log_print(ANDROID_LOG_INFO, kTag,
                        "ICameraProvider/default registered");
    android::hardware::joinRpcThreadpool();
    return 5;
}
