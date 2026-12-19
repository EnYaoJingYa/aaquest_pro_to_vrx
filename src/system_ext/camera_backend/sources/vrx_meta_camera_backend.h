#pragma once

#include <array>
#include <cstddef>
#include <cstdint>
#include <memory>
#include <span>
#include <string>
#include <unordered_map>
#include <vector>

namespace CameraHal {
class CameraBase;

// v74 manager ABI. Original libcamerahal.so stores its dlopen handle at +8.
// CameraBase remains opaque until its pixel/control contract is reconstructed.
class CameraHalBase {
public:
    virtual ~CameraHalBase() = default;
    virtual std::vector<uint32_t> GetSupportedCameraIds() = 0;
    virtual std::shared_ptr<CameraBase> GetCamera(uint32_t id) = 0;
    void* backend_library_handle = nullptr;
};
static_assert(sizeof(CameraHalBase) == 16);
} // namespace CameraHal

namespace vrx {
using MetaCameraRef = std::shared_ptr<::CameraHal::CameraBase>;
struct MetaCameraBinding { uint32_t id; MetaCameraRef camera; };
class MetaCameraOwner {
public:
    virtual ~MetaCameraOwner() = default;
    virtual int Close() = 0;
};

// Only constructed camera objects are enumerated. No implicit camera IDs,
// null placeholders, synthetic cameras or default calibration are installed.
std::unique_ptr<::CameraHal::CameraHalBase> MakeMetaCameraManager(
    std::vector<MetaCameraBinding> cameras,
    std::vector<std::shared_ptr<MetaCameraOwner>> owners = {});

// Read-only view of the original factory's CameraHalInitData. The callback
// block contains live, type-erased original std::function objects. It must not
// be memcpy'd, invoked through a guessed signature or retained past the call.
class MetaCameraInitView {
public:
    using SensorMap = std::unordered_map<uint32_t, uint32_t>;
    explicit MetaCameraInitView(void* data) : data_(static_cast<std::byte*>(data)) {}
    bool Valid() const { return data_ != nullptr; }
    const SensorMap& SensorMapping() const;
    const std::string& Configuration() const;
    bool Flag0() const;
    bool Flag1() const;
    std::span<const std::byte, 96> OriginalCallbacks() const;
    // Transfer ownership only after all cameras and callbacks are ready.
    bool Commit(std::unique_ptr<::CameraHal::CameraHalBase> manager) const;
private:
    std::byte* data_;
};
} // namespace vrx
