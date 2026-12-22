#pragma once
#include "vrx_queue_signal.h"
#include <android/hidl/base/1.0/IBase.h>

namespace vendor::oculus::hardware::sensors::V1_0 {
using ::android::hardware::Return;
using ::android::hardware::hidl_handle;
using ::android::hardware::hidl_string;
using ::android::hardware::hidl_vec;
using ::android::sp;
using ::android::hidl::base::V1_0::IBase;

// Recovered from the pinned v74 generated transport, not from NDK interfaces.
enum class Result : int32_t { success = 0, error = 1, invalid_client = 2, invalid_request = 3, no_change = 4 };
struct ISensorClient : IBase {};
}  // namespace vendor::oculus::hardware::sensors::V1_0
