#include "vrx_meta_iad.h"
#include "vrx_meta_fmq_signal.h"

#include <android/log.h>
#include <fmq/MessageQueue.h>
#include <hwbinder/IPCThreadState.h>
#include <sys/system_properties.h>

#include <algorithm>
#include <list>
#include <mutex>
#include <string_view>

namespace vrx {
namespace {
using namespace meta;
using ::android::hardware::IPCThreadState;
using ::android::hardware::interfacesEqual;
using Queue = ::android::hardware::MessageQueue<IadData,
        ::android::hardware::kSynchronizedReadWrite>;
constexpr char tag[] = "VrxMetaIad";
constexpr float spacing = VRX_FRUSTUM_DISTANCE_M;
static_assert(spacing > 0 && spacing < 0.1f);

class IadProvider final : public IIad {
    class Death final : public ::android::hardware::hidl_death_recipient {
    public:
        explicit Death(IadProvider* owner) : owner_(owner) {}
        void serviceDied(uint64_t generation, const ::android::wp<IBase>&) override {
            const auto owner = owner_.promote();
            if (owner) owner->Drop(generation);
        }
    private:
        ::android::wp<IadProvider> owner_;
    };
    struct Stream {
        sp<ISensorClient> client;
        sp<Death> death;
        uint64_t generation;
        pid_t pid;
        uid_t uid;
        std::unique_ptr<Queue> queue;
        std::unique_ptr<MetaFmqSignal> signal;
        bool active = false;
    };
    std::mutex mutex_;
    std::list<Stream> streams_;
    uint64_t next_ = 0;

    void Drop(uint64_t generation) {
        std::lock_guard lock(mutex_);
        streams_.remove_if([&](const Stream& s) {
            if (s.generation != generation) return false;
            __android_log_print(ANDROID_LOG_INFO, tag, "death pid=%d remaining=%zu",
                                s.pid, s.queue->availableToRead());
            return true;
        });
    }

public:
    Return<void> getProperties(PropertiesCallback cb) override {
        // Equal halves of the active VRX raster. Lens offsets are in the mesh.
        const IadProperties value{0, {}, 0.5f, spacing, spacing, 0, 0};
        __android_log_print(ANDROID_LOG_INFO, tag, "properties pid=%d fixed_m=%.6f",
                            IPCThreadState::self()->getCallingPid(), spacing);
        cb(value);
        return {};
    }

    Return<Result> prepareStream(const IadDescriptor& descriptor, const sp<ISensorClient>& client,
                                 const FmqConfig& config) override {
        if (!client) return Result::invalid_client;
        if (descriptor.getQuantum() != sizeof(IadData)) return Result::invalid_request;
        std::lock_guard lock(mutex_);
        if (streams_.size() >= 16) return Result::error;
        for (auto& s : streams_) {
            if (interfacesEqual(s.client, client)) return Result::invalid_client;
        }
        auto queue = std::make_unique<Queue>(descriptor, false);
        if (!queue->isValid() || !queue->getQuantumCount()) return Result::error;
        auto signal = std::make_unique<MetaFmqSignal>();
        const int err = signal->Initialize(config);
        if (err) {
            __android_log_print(ANDROID_LOG_ERROR, tag, "event flag error=%d", err);
            return Result::error;
        }
        auto* caller = IPCThreadState::self();
        sp<Death> death = new Death(this);
        const auto linked = client->linkToDeath(death, ++next_);
        if (!linked.isOk() || !linked) return Result::error;
        __android_log_print(ANDROID_LOG_INFO, tag, "prepare pid=%d capacity=%zu",
                            caller->getCallingPid(), queue->getQuantumCount());
        streams_.push_back({client, death, next_, caller->getCallingPid(), caller->getCallingUid(),
                            std::move(queue), std::move(signal)});
        return Result::success;
    }

    Return<Result> streamControl(const sp<ISensorClient>& client, StreamCommand command) override {
        if (!client) return Result::invalid_client;
        auto* caller = IPCThreadState::self();
        std::unique_lock lock(mutex_);
        auto it = std::find_if(streams_.begin(), streams_.end(), [&](const Stream& s) {
            return s.pid == caller->getCallingPid() && s.uid == caller->getCallingUid() &&
                   interfacesEqual(s.client, client);
        });
        if (it == streams_.end()) return Result::invalid_client;
        __android_log_print(ANDROID_LOG_INFO, tag, "control pid=%d command=%u remaining=%zu",
                            it->pid, unsigned(command), it->queue->availableToRead());
        switch (command) {
        case StreamCommand::start: {
            if (it->active) return Result::no_change;
            // Publish the fixed factory value once per start, never a simulated ADC stream.
            const IadData event{spacing};
            const bool written = it->queue->write(&event, 1);
            const int rc = written ? it->signal->Wake() : -ENOSPC;
            __android_log_print(rc ? ANDROID_LOG_ERROR : ANDROID_LOG_INFO, tag,
                                "initial pid=%d fixed_m=%.6f written=%d wake=%d",
                                it->pid, spacing, written, rc);
            if (rc) return Result::error;
            it->active = true;
            return Result::success;
        }
        case StreamCommand::stop:
            if (!it->active) return Result::no_change;
            it->active = false;
            return Result::success;
        case StreamCommand::release: {
            if (it->active) return Result::invalid_request;
            auto death = it->death;
            streams_.erase(it);
            lock.unlock();
            const auto result = client->unlinkToDeath(death);
            return result.isOk() && result ? Result::success : Result::error;
        }
        default:
            return Result::invalid_request;
        }
    }
};
} // namespace
} // namespace vrx

int main() {
    char vendor[PROP_VALUE_MAX]{};
    __system_property_get("ro.vendor.build.fingerprint", vendor);
    if (std::string_view(vendor) != "Lenovo/kona:11/RKQ1.231213.001/1154:user/release-keys") {
        __android_log_write(ANDROID_LOG_ERROR, vrx::tag, "VRX vendor mismatch");
        return 1;
    }
    android::hardware::configureRpcThreadpool(3, true);
    if (vrx::meta::IIad::tryGetService("default", false)) return 2;
    android::sp<vrx::meta::IIad> service = new vrx::IadProvider;
    const int rc = service->registerAsService("default");
    __android_log_print(rc ? ANDROID_LOG_ERROR : ANDROID_LOG_INFO, vrx::tag,
                        "IIad/default registration=%d", rc);
    if (rc) return 3;
    android::hardware::joinRpcThreadpool();
    return 4;
}
