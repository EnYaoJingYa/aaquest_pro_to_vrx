#include "vrx_meta_camera_backend.h"

#include <algorithm>
#include <stdexcept>

namespace vrx {
namespace {
class MetaCameraManager final : public ::CameraHal::CameraHalBase {
public:
    MetaCameraManager(std::vector<MetaCameraBinding> cameras, std::vector<std::shared_ptr<MetaCameraOwner>> owners)
        : cameras_(std::move(cameras)), owners_(std::move(owners)) {}
    ~MetaCameraManager() override {
        // Stop callbacks before destroying any camera objects or host captures.
        for (const auto& owner : owners_) owner->Close();
    }
    std::vector<uint32_t> GetSupportedCameraIds() override {
        std::vector<uint32_t> ids;
        ids.reserve(cameras_.size());
        for (const auto& binding : cameras_) ids.push_back(binding.id);
        return ids;
    }
    MetaCameraRef GetCamera(uint32_t id) override {
        const auto found = std::lower_bound(cameras_.begin(), cameras_.end(), id,
            [](const MetaCameraBinding& binding, uint32_t value) { return binding.id < value; });
        return found != cameras_.end() && found->id == id ? found->camera : nullptr;
    }
private:
    std::vector<MetaCameraBinding> cameras_;
    std::vector<std::shared_ptr<MetaCameraOwner>> owners_;
};

// This layout is never used to own/copy the callback objects. It only checks
// offsets against the pinned original caller and factory implementation.
struct InitLayout {
    ::CameraHal::CameraHalBase* output;
    alignas(16) std::array<std::byte, 96> callbacks;
    alignas(MetaCameraInitView::SensorMap) std::byte sensor_mapping[40];
    bool flag0;
    bool flag1;
    alignas(std::string) std::byte configuration[sizeof(std::string)];
};
static_assert(sizeof(MetaCameraInitView::SensorMap) == 40);
static_assert(offsetof(InitLayout, output) == 0);
static_assert(offsetof(InitLayout, callbacks) == 0x10);
static_assert(offsetof(InitLayout, sensor_mapping) == 0x70);
static_assert(offsetof(InitLayout, flag0) == 0x98);
static_assert(offsetof(InitLayout, flag1) == 0x99);
static_assert(offsetof(InitLayout, configuration) == 0xa0);
static_assert(sizeof(InitLayout) == 0xc0);
} // namespace

std::unique_ptr<::CameraHal::CameraHalBase> MakeMetaCameraManager(std::vector<MetaCameraBinding> cameras,
        std::vector<std::shared_ptr<MetaCameraOwner>> owners) {
    if (cameras.empty()) return nullptr;
    if (std::any_of(owners.begin(), owners.end(), [](const auto& owner) { return !owner; })) return nullptr;
    std::sort(cameras.begin(), cameras.end(), [](const auto& a, const auto& b) { return a.id < b.id; });
    for (size_t index = 0; index < cameras.size(); ++index) {
        // The v74 original manager uses exactly thirteen logical ID slots.
        if (!cameras[index].camera || cameras[index].id > 12 ||
                (index && cameras[index - 1].id == cameras[index].id)) return nullptr;
    }
    return std::make_unique<MetaCameraManager>(std::move(cameras), std::move(owners));
}

const MetaCameraInitView::SensorMap& MetaCameraInitView::SensorMapping() const {
    if (!data_) throw std::invalid_argument("null CameraHalInitData");
    return *reinterpret_cast<const SensorMap*>(data_ + 0x70);
}
const std::string& MetaCameraInitView::Configuration() const {
    if (!data_) throw std::invalid_argument("null CameraHalInitData");
    return *reinterpret_cast<const std::string*>(data_ + 0xa0);
}
bool MetaCameraInitView::Flag0() const { return data_ && *reinterpret_cast<const bool*>(data_ + 0x98); }
bool MetaCameraInitView::Flag1() const { return data_ && *reinterpret_cast<const bool*>(data_ + 0x99); }
std::span<const std::byte, 96> MetaCameraInitView::OriginalCallbacks() const {
    if (!data_) throw std::invalid_argument("null CameraHalInitData");
    return std::span<const std::byte, 96>(data_ + 0x10, 96);
}
bool MetaCameraInitView::Commit(std::unique_ptr<::CameraHal::CameraHalBase> manager) const {
    if (!data_ || !manager) return false;
    auto& output = *reinterpret_cast<::CameraHal::CameraHalBase**>(data_);
    if (output) return false;
    const auto ids = manager->GetSupportedCameraIds();
    if (ids.empty() || ids.size() != SensorMapping().size()) return false;
    for (const auto id : ids) {
        if (SensorMapping().find(id) == SensorMapping().end() || !manager->GetCamera(id)) return false;
    }
    output = manager.release();
    return true;
}
} // namespace vrx
