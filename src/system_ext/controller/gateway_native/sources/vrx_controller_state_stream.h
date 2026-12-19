#pragma once

#include <hwbinder/IBinder.h>
#include <hwbinder/Parcel.h>
#include <functional>

namespace vrx {

using ControllerChange = std::function<android::status_t(uint32_t, uint64_t)>;
using ControllerHaptic = std::function<int(uint64_t, int64_t, float, float)>;
// Returns the hand index for a connected, unambiguous Nordic address.
int ControllerProfileHand(uint64_t address, bool cms, uint8_t policy);
int ControllerAddressHand(uint64_t address);
android::sp<android::hardware::IBinder> CreateStreamingBinder(
        ControllerChange change, ControllerHaptic haptic);

android::status_t OpenControllerStreamingClient(
        const android::hardware::Parcel& request, android::hardware::Parcel* reply,
        uint32_t flags, const android::hardware::IBinder::TransactCallback& callback);

// Synchronous IControllerProvider::prepareStateStream from the v74 generated HAL.
android::status_t PrepareControllerStateStream(
        const android::hardware::Parcel& request, android::hardware::Parcel* reply,
        uint32_t flags, const android::hardware::IBinder::TransactCallback& callback);

android::status_t PrepareControllerImuStream(
        const android::hardware::Parcel& request, android::hardware::Parcel* reply,
        uint32_t flags, const android::hardware::IBinder::TransactCallback& callback);

android::status_t PrepareControllerInputStream(
        const android::hardware::Parcel& request, android::hardware::Parcel* reply,
        uint32_t flags, const android::hardware::IBinder::TransactCallback& callback);

android::status_t PrepareOptionalControllerStream(uint32_t code,
        const android::hardware::Parcel& request, android::hardware::Parcel* reply,
        uint32_t flags, const android::hardware::IBinder::TransactCallback& callback);

}  // namespace vrx
