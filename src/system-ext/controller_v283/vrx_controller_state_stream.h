#pragma once

#include <hwbinder/IBinder.h>
#include <hwbinder/Parcel.h>
#include <functional>

namespace vrx {

using ControllerChange = std::function<android::status_t(uint32_t, uint64_t)>;
// Returns the hand index for a connected, unambiguous Nordic address.
int ControllerProfileHand(uint64_t address, bool cms, uint8_t policy);
android::sp<android::hardware::IBinder> CreateStreamingBinder(ControllerChange change);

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
