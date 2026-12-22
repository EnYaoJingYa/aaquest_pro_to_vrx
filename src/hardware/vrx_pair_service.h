#pragma once
#include "vrx_pair_channel.h"
#include <android/hidl/base/1.0/IBase.h>

namespace vrx::pairing {
using Base = android::hidl::base::V1_0::IBase;
// Create only after receiver discovery. Keep the channel and the service
// in the same process for the lifetime of the receiver.
sp<Base> createService(const sp<Channel>& channel);
status_t registerService(const sp<Channel>& channel);
}  // namespace vrx::pairing
