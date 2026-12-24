#include "vrx_controller_clients.h"
#include <android/log.h>
#include <hidl/HidlTransportSupport.h>
#include <hwbinder/IPCThreadState.h>

namespace vrx {
using android::hardware::IPCThreadState;
using android::hardware::interfacesEqual;

struct ControllerClients::Death final : android::hardware::hidl_death_recipient {
    explicit Death(const std::shared_ptr<Registry>& value) : target(value) {}
    std::weak_ptr<Registry> target;

    void serviceDied(uint64_t cookie, const android::wp<Base>&) override {
        if (auto owner = target.lock()) owner->remove(cookie);
    }
};

void ControllerClients::Registry::remove(uint64_t cookie) {
    std::list<Subscriber> retired;
    std::list<OptionalSubscriber> retired_optional;
    std::lock_guard hold(lock);
    for (auto it = clients.begin(); it != clients.end(); ++it) {
        if (it->cookie != cookie) continue;
        retired.splice(retired.end(), clients, it);
        break;
    }
    for (auto it = optional.begin(); it != optional.end(); ++it) {
        if (it->cookie != cookie) continue;
        retired_optional.splice(retired_optional.end(), optional, it);
        break;
    }
    // 'retired' drops strong references and mappings after unlocking.
}

bool ControllerClients::flush() {
    bool ready = true;
    visit([&](uint64_t, ControllerStreams& streams) {
        if (!streams.flush()) ready = false;
    });
    return ready;
}

ControllerClients::~ControllerClients() {
    std::list<Subscriber> retired;
    std::list<OptionalSubscriber> retired_optional;
    {
        std::lock_guard hold(registry->lock);
        retired.splice(retired.end(), registry->clients);
        retired_optional.splice(retired_optional.end(), registry->optional);
    }
    for (auto& c : retired) {
        if (!c.linked) continue;
        auto result = c.token->unlinkToDeath(c.death);
        result.isOk();
    }
    for (auto& c : retired_optional) {
        if (!c.linked) continue;
        auto result = c.token->unlinkToDeath(c.death);
        result.isOk();
    }
}

template<class Writer, class D>
ControllerClients::Status ControllerClients::prepare(std::unique_ptr<Writer> ControllerStreams::* slot,
                                                     const D& descriptor, const Token& token,
                                                     const FmqConfig& config) {
    if (!token || !token->isRemote()) return Status::bad_client;
    ControllerStreams staged;
    if (!staged.prepare(slot, descriptor, config)) return Status::bad_descriptor;
    return attach(token, [&](Subscriber& c) { (c.streams.*slot).swap(staged.*slot); });
}

ControllerClients::Streaming ControllerClients::streamingClient(
        const Token& token, const std::function<Streaming(uint64_t)>& create) {
    Streaming result;
    const auto status = attach(token, [&](Subscriber& c) {
        if (!c.streaming) c.streaming = create(c.cookie);
        result = c.streaming;
    });
    if (status != Status::ok) {
        const auto* thread = IPCThreadState::self();
        __android_log_print(
            ANDROID_LOG_WARN, "VrxController",
            "getStreamingClient status=%u token=%d remote=%d caller_pid=%d caller_uid=%u",
            unsigned(status), token != nullptr, token ? int(token->isRemote()) : -1,
            thread->getCallingPid(), thread->getCallingUid());
    }
    return result;
}

ControllerClients::Subscriber* ControllerClients::callerLocked(uint64_t cookie) {
    auto* thread = IPCThreadState::self();
    for (auto& c : registry->clients) {
        if (c.linked && c.cookie == cookie && c.streaming && c.pid == thread->getCallingPid() &&
            c.uid == thread->getCallingUid()) return &c;
    }
    return nullptr;
}

bool ControllerClients::owns(uint64_t cookie) {
    std::lock_guard hold(registry->lock);
    return callerLocked(cookie) != nullptr;
}

bool ControllerClients::enable(uint64_t cookie, const ControllerBinding& binding) {
    std::lock_guard hold(registry->lock);
    auto* c = callerLocked(cookie);
    if (!c || !binding.address || !binding.epoch || binding.channel > 1) return false;
    auto& current = c->hands[binding.channel];
    if (current.epoch > binding.epoch) return false;
    if ((current.epoch != binding.epoch || current.address != binding.address) && c->streams.input)
        c->streams.input->discard(binding.channel);
    current = {binding.address, binding.epoch};
    return true;
}

bool ControllerClients::disable(uint64_t cookie, uint64_t address) {
    std::lock_guard hold(registry->lock);
    auto* c = callerLocked(cookie);
    if (!c || !address) return false;
    for (unsigned channel = 0; channel < 2; ++channel) {
        auto& hand = c->hands[channel];
        if (hand.address != address) continue;
        hand.address = 0;
        if (c->streams.input) c->streams.input->discard(channel);
    }
    return true;
}

bool ControllerClients::enabled(uint64_t cookie, const ControllerBinding& binding) {
    std::lock_guard hold(registry->lock);
    auto* c = callerLocked(cookie);
    if (!c || binding.channel > 1 || !binding.address || !binding.epoch) return false;
    const auto& hand = c->hands[binding.channel];
    return hand.address == binding.address && hand.epoch == binding.epoch;
}

unsigned ControllerClients::enabledChannels(uint64_t cookie) {
    std::lock_guard hold(registry->lock);
    auto* c = callerLocked(cookie);
    if (!c) return 0;
    unsigned mask = 0;
    for (unsigned channel = 0; channel < 2; ++channel)
        if (c->hands[channel].address) mask |= 1u << channel;
    return mask;
}

bool ControllerClients::dispose(uint64_t cookie) {
    std::list<Subscriber> retired;
    {
        std::lock_guard hold(registry->lock);
        if (!callerLocked(cookie)) return false;
        for (auto it = registry->clients.begin(); it != registry->clients.end(); ++it) {
            if (it->cookie != cookie) continue;
            retired.splice(retired.end(), registry->clients, it);
            break;
        }
    }
    // Drop the subscription before the remote unlink, so a late death
    // or a new attachment of the same token cannot remove the replacement.
    auto& c = retired.front();
    auto result = c.token->unlinkToDeath(c.death);
    result.isOk();
    return true;
}

ControllerClients::Status ControllerClients::attach(
        const Token& token, const std::function<void(Subscriber&)>& install) {
    if (!token || !token->isRemote()) return Status::bad_client;
    auto* thread = IPCThreadState::self();
    const auto pid = thread->getCallingPid();
    const auto uid = thread->getCallingUid();
    if (pid <= 0) return Status::bad_client;
    std::lock_guard serialize(control);
    const auto recipient = android::sp<Death>(new Death(registry));
    uint64_t cookie;
    {
        std::lock_guard hold(registry->lock);
        for (auto& c : registry->clients) {
            if (!interfacesEqual(c.token, token)) continue;
            if (!c.linked || c.pid != pid || c.uid != uid) return Status::bad_client;
            install(c);
            return Status::ok;
        }
        if (registry->clients.size() >= 16 || next_cookie == UINT64_MAX) return Status::full;
        cookie = ++next_cookie;
        registry->clients.push_back({cookie, pid, uid, token, recipient, {}});
    }
    // A death can arrive before linkToDeath returns. Reserve an unpublished
    // entry first and never insert it again after it has been removed.
    auto linked = token->linkToDeath(recipient, cookie);
    if (!linked.isOk() || !bool(linked)) {
        registry->remove(cookie);
        return Status::link_error;
    }
    std::lock_guard hold(registry->lock);
    for (auto& c : registry->clients) {
        if (c.cookie != cookie) continue;
        c.linked = true;
        install(c);
        return Status::ok;
    }
    return Status::link_error;
}

ControllerClients::Status ControllerClients::prepareStateStream(const StateDescriptor& d,
                                                               const Token& token, const FmqConfig& cfg) {
    return prepare(&ControllerStreams::state, d, token, cfg);
}
ControllerClients::Status ControllerClients::prepareImuStream(const HandImuDescriptor& d,
                                                             const Token& token, const FmqConfig& cfg) {
    return prepare(&ControllerStreams::imu, d, token, cfg);
}
ControllerClients::Status ControllerClients::prepareInputStream(const ButtonDescriptor& d,
                                                               const Token& token, const FmqConfig& cfg) {
    return prepare(&ControllerStreams::input, d, token, cfg);
}

ControllerClients::Status ControllerClients::attachOptional(
        const Token& token, uint32_t code, std::shared_ptr<void> queue,
        std::unique_ptr<QueueSignal> signal) {
    if (!token || !token->isRemote() || !queue || !signal) return Status::bad_client;
    auto* thread = IPCThreadState::self();
    const auto pid = thread->getCallingPid();
    const auto uid = thread->getCallingUid();
    if (pid <= 0) return Status::bad_client;
    std::lock_guard serialize(control);
    std::list<OptionalSubscriber> replaced;
    {
        std::lock_guard hold(registry->lock);
        for (auto it = registry->optional.begin(); it != registry->optional.end(); ++it) {
            if (it->code != code || !interfacesEqual(it->token, token)) continue;
            if (!it->linked || it->pid != pid || it->uid != uid) return Status::bad_client;
            replaced.splice(replaced.end(), registry->optional, it);
            break;
        }
        if (registry->optional.size() >= 64 || next_cookie == UINT64_MAX) return Status::full;
    }
    // Retire the prior mapping before installing its replacement, matching
    // the state/input/imu streams. The client may prepare the same queue more
    // than once during initialization.
    for (auto& old : replaced) {
        auto result = old.token->unlinkToDeath(old.death);
        result.isOk();
    }
    const auto recipient = android::sp<Death>(new Death(registry));
    uint64_t cookie;
    {
        std::lock_guard hold(registry->lock);
        if (registry->optional.size() >= 64 || next_cookie == UINT64_MAX) return Status::full;
        cookie = ++next_cookie;
        registry->optional.push_back(
            {cookie, pid, uid, code, token, recipient, std::move(queue), std::move(signal), false});
    }
    auto linked = token->linkToDeath(recipient, cookie);
    if (!linked.isOk() || !bool(linked)) {
        registry->remove(cookie);
        return Status::link_error;
    }
    std::lock_guard hold(registry->lock);
    for (auto& c : registry->optional) {
        if (c.cookie != cookie) continue;
        c.linked = true;
        return Status::ok;
    }
    return Status::link_error;
}
}  // namespace vrx
