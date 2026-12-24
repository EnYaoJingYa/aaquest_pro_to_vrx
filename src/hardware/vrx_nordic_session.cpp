#include "vrx_nordic_session.h"
#include "vrx_haptics.h"
#include <android/log.h>
#include <cerrno>
#include <dlfcn.h>
#include <linux/ashmem.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

namespace vrx {
NordicApi NordicApi::load() {
    // Keep the factory client loaded for the lifetime of the provider.
    static void* const handle = dlopen("hal_nordic_client.so", RTLD_NOW | RTLD_LOCAL);
    if (!handle) return {};
    return {reinterpret_cast<decltype(memory)>(dlsym(handle, "hal_nordic_client_get_memory")),
            reinterpret_cast<decltype(start)>(dlsym(handle, "hal_nordic_client_start")),
            reinterpret_cast<decltype(stop)>(dlsym(handle, "hal_nordic_client_close")),
            reinterpret_cast<decltype(vibrate)>(dlsym(handle, "hal_nordic_client_set_vibration"))};
}

std::unique_ptr<NordicSession> NordicSession::create(NordicApi api, IdentityPort::Open* port_status) {
    if (!api.memory || !api.start || !api.stop) return nullptr;
    auto port = IdentityPort::openS1154(port_status);
    if (!port) return nullptr;
    int fd = -1, bytes = 0;
    api.memory(&fd, &bytes);
    if (fd < 0) {
        __android_log_print(ANDROID_LOG_ERROR, "VrxController",
                            "Nordic mapping: get_memory fd=%d bytes=%d", fd, bytes);
        return nullptr;
    }
    struct stat st{};
    errno = 0;
    const int stat_result = fstat(fd, &st);
    const int stat_error = errno;
    int actual = S_ISREG(st.st_mode) ? static_cast<int>(st.st_size) : -1;
    int ioctl_error = 0;
    if (stat_result == 0 && S_ISCHR(st.st_mode)) {
        errno = 0;
        actual = ioctl(fd, ASHMEM_GET_SIZE);
        ioctl_error = errno;
    }
    // ashmem is page-rounded, so its backing allocation is allowed to be
    // larger than the receiver layout while mmap still maps only `bytes`.
    const bool backing_size_matches =
        (S_ISREG(st.st_mode) && st.st_size >= bytes) ||
        (S_ISCHR(st.st_mode) && actual >= bytes);
    const bool valid =
        bytes == kVrxNordicBytes && stat_result == 0 && backing_size_matches;
    if (!valid) {
        __android_log_print(ANDROID_LOG_ERROR, "VrxController",
                            "Nordic mapping: fd=%d expected=%d bytes=%d fstat=%d/%d mode=%o "
                            "actual=%d ioctl_errno=%d fd_path=/proc/self/fd/%d",
                            fd, kVrxNordicBytes, bytes, stat_result, stat_error,
                            static_cast<unsigned>(st.st_mode), actual, ioctl_error, fd);
    }
    void* base = valid ? mmap(nullptr, bytes, PROT_READ, MAP_SHARED, fd, 0) : MAP_FAILED;
    if (valid && base == MAP_FAILED) {
        __android_log_print(ANDROID_LOG_ERROR, "VrxController",
                            "Nordic mapping: mmap fd=%d bytes=%d errno=%d", fd, bytes, errno);
    }
    close(fd);  // The S1154 client callback duplicates the HAL handle at 0x160c.
    if (base == MAP_FAILED) return nullptr;
    return std::unique_ptr<NordicSession>(new NordicSession(api, std::move(port), base));
}

NordicSession::~NordicSession() {
    VrxEdges ignored[2];
    pause(ignored);
    munmap(base, kVrxNordicBytes);
}

IdentityPort::Result NordicSession::discover(uint32_t mask, uint32_t first, uint64_t now,
                                            uint64_t timeout) {
    if (started || pairing()) return IdentityPort::Result::busy;
    // After a suspend, a matching cached bond mask cannot prove that
    // either controller is still the same physical device.
    if (!verified && mask != 3) return IdentityPort::Result::invalid;
    management.clear();
    verified = false;
    if (catalog()) catalog()->hold(mask);
    return port->begin(mask, first, now, timeout);
}

IdentityPort::Result NordicSession::poll(uint64_t now) {
    if (started || pairing()) return IdentityPort::Result::busy;
    auto result = port->poll(now);
    if (result == IdentityPort::Result::complete) {
        result = port->reconcile(3);
        verified = result == IdentityPort::Result::complete;
    }
    return result;
}

bool NordicSession::adoptInventory(const ShadowInventory& inventory) {
    if (inventory.mask & ~0x11u) return false;
    VrxReceiver receiver{};
    receiver.request = 2;
    receiver.active = kNoQuery;
    receiver.refresh_mask = 3;
    for (unsigned side = 0; side < 2; ++side) {
        const bool bound = inventory.mask & (side ? 16u : 1u);
        receiver.hands[side] = {side + 1, vrx_nordic_side(side),
                                bound ? kBound : kUnbound,
                                0u, 1u, {}};
        if (bound) {
            __builtin_memcpy(receiver.hands[side].address, inventory.address[side], 6);
            __builtin_memcpy(receiver.serial[side], inventory.serial[side],
                             sizeof(receiver.serial[side]));
        }
    }
    if (port->adopt(receiver) != IdentityPort::Result::complete) return false;
    verified = true;
    return true;
}

NordicSession::Result NordicSession::resume() {
    if (started || pairing() || port->occupied()) return Result::busy;
    if (!verified || port->reconcile() != IdentityPort::Result::complete) return Result::no_inventory;
    const int bound = (receiver().hands[0].last_confirmed == kBound ? 1 : 0) |
                      (receiver().hands[1].last_confirmed == kBound ? 16 : 0);
    if (!bound) return Result::unbound;
    // S1154 Start may wake the shared worker before returning a cached
    // mask. Even a mismatch must be paired with Stop before any further IO.
    started = true;
    const int hint = api.start();
    if (hint != bound) {
        verified = false;
        catalog()->hold(3);
    }
    if (hint < 0) return Result::driver_error;
    if (hint != bound) return Result::binding_mismatch;
    ready = true;
    return Result::ok;
}

int NordicSession::startHand(unsigned channel, const VrxReceiverClock& clock) {
    if (channel > 1) return kBadArgument;
    if (!ready || generation == UINT64_MAX) return kOldSession;
    const auto result = vrx_start_hand(&hands[channel], base, kVrxNordicBytes, channel,
                                       generation + 1, &receiver(), &clock);
    if (result == kOk) ++generation;
    return result;
}

const VrxHandStream* NordicSession::stream(unsigned channel) const {
    return channel < 2 && ready && hands[channel].cursor.session ? &hands[channel] : nullptr;
}

void NordicSession::disconnect(unsigned channel, uint64_t session) {
    catalog()->disconnect(channel, session);
    clients.visit([&](uint64_t, ControllerStreams& subscriber) {
        if (subscriber.input) subscriber.input->discard(channel);
        if (subscriber.state) subscriber.state->disconnect(channel, session);
    });
}

int NordicSession::retireHand(unsigned channel, uint64_t session, VrxEdges& cancel) {
    cancel = {};
    if (channel > 1) return kBadArgument;
    const int status = vrx_stop_hand(&hands[channel], session, &cancel);
    if (status == kOk) disconnect(channel, session);
    return status;
}

int NordicSession::read(unsigned channel, const VrxReceiverClock& clock, VrxHandFrame& frame,
                        Delivery& state) {
    frame = {};
    state = Delivery::unchanged;
    if (channel > 1) return kBadArgument;
    if (!stream(channel)) return kOldSession;
    auto& hand = hands[channel];
    const auto session = hand.cursor.session;
    const auto status = vrx_read_hand(&hand, base, kVrxNordicBytes, session, &receiver(), &frame, &clock);
    if (status != kOk) {
        if (!hand.cursor.session) disconnect(channel, session);
        return status;
    }
    // Same two signed indices as Nordic_Get_Connect_State. Never accept
    // the mask without a new packet from this particular session.
    const auto* indices = static_cast<const int32_t*>(base);
    const unsigned connected = (__atomic_load_n(indices, __ATOMIC_ACQUIRE) >= 0 ? 1u : 0u) |
                               (__atomic_load_n(indices+1, __ATOMIC_ACQUIRE) >= 0 ? 16u : 0u);
    // The producer can detach after copying a record but before sampling
    // its connection bit. Never publish that record into a retired stream.
    if (!(connected & (channel ? 16u : 1u))) {
        frame = {};
        retireHand(channel, session, frame.controls.edges);
        return kOldSession;
    }
    if (frame.control_status != kOk) {
        clients.visit([&](uint64_t, ControllerStreams& subscriber) {
            if (subscriber.input) subscriber.input->discard(channel);
        });
    }
    state = catalog()->sample(hand, frame, receiver(), connected);
    if (state == Delivery::delivered || state == Delivery::unchanged) {
        clients.visit([&](uint64_t, ControllerStreams& subscriber) {
            if (subscriber.state) subscriber.state->sample(hand, frame, receiver(), connected);
        });
    }
    // The caller still owns separate input and calibrated IMU publication.
    return kOk;
}

int NordicSession::publish(unsigned channel, const VrxHandFrame& frame, const StreamSample& sample,
                Dispatch& report) {
    report = {};
    const auto* metadata = sample.metadata;
    const auto* inertial = sample.inertial;
    if (channel > 1 || (!metadata && !inertial)) return kBadArgument;
    if (sample.generation != frame.generation || sample.receiver_ns != frame.observation.receiver_ns)
        return kStaleInput;
    const auto* hand = stream(channel);
    if (!hand) return kOldSession;
    const auto status = vrx_validate_frame(hand, &frame, &receiver());
    if (status != kOk) return status;
    ControllerBinding binding;
    if (!catalog()->resolve(frame.controller_id, binding) || binding.channel != channel ||
        binding.receiver.hands[channel].request != receiver().hands[channel].request)
        return kUnconfirmedBinding;
    auto count = [&](Delivery result, unsigned& committed) {
        switch (result) {
            case Delivery::notification_pending: ++report.pending; [[fallthrough]];
            case Delivery::delivered: ++committed; break;
            case Delivery::queue_full: ++report.full; break;
            case Delivery::bad_sample: ++report.invalid; break;
            case Delivery::out_of_order: ++report.duplicate; break;
            case Delivery::unchanged: break;
        }
    };
    clients.visitEnabled(binding, [&](uint64_t, ControllerStreams& queues) {
        ++report.subscribers;
        if (metadata && queues.input)
            count(queues.input->send(*hand, frame, receiver(), *metadata), report.input);
        if (inertial && queues.imu)
            count(queues.imu->send(*hand, frame, receiver(), sample.generation,
                                   sample.receiver_ns, *inertial), report.imu);
    });
    return kOk;
}

bool NordicSession::haptic(uint64_t cookie, uint64_t address, uint32_t duration_ms, uint8_t intensity) {
    if (!api.vibrate || !catalog()) return false;
    ControllerBinding binding;
    if (!catalog()->resolve(address, binding)) return false;
    uint32_t command = 0;
    if (!ControllerHaptics::encode(binding.channel, duration_ms, intensity, command)) return false;
    std::lock_guard io(haptic_io);
    if (!ready.load(std::memory_order_acquire)) return false;
    ControllerBinding after;
    if (!catalog()->resolve(address, after) ||
        after.channel != binding.channel || after.epoch != binding.epoch ||
        !clients.enabled(cookie, after)) return false;
    return api.vibrate(static_cast<int>(command)) >= 0;
}

bool NordicSession::disableClient(uint64_t cookie, uint64_t address) {
    std::lock_guard io(haptic_io);
    if (api.vibrate && ready.load(std::memory_order_acquire) && catalog()) {
        ControllerBinding binding;
        uint32_t command = 0;
        if (catalog()->resolve(address, binding) && clients.enabled(cookie, binding) &&
            ControllerHaptics::encode(binding.channel, 0, 0, command))
            api.vibrate(static_cast<int>(command));
    }
    return clients.disable(cookie, address);
}

bool NordicSession::disposeClient(uint64_t cookie) {
    std::lock_guard io(haptic_io);
    if (api.vibrate && ready.load(std::memory_order_acquire)) {
        const unsigned channels = clients.enabledChannels(cookie);
        for (unsigned channel = 0; channel < 2; ++channel) {
            uint32_t command = 0;
            if ((channels & (1u << channel)) &&
                ControllerHaptics::encode(channel, 0, 0, command))
                api.vibrate(static_cast<int>(command));
        }
    }
    return clients.dispose(cookie);
}

NordicSession::Result NordicSession::pause(VrxEdges (&cancel)[2]) {
    if (pairing()) return Result::busy;
    if (ready.exchange(false, std::memory_order_acq_rel) && api.vibrate) {
        std::lock_guard io(haptic_io);
        for (unsigned channel = 0; channel < 2; ++channel) {
            uint32_t command = 0;
            if (receiver().hands[channel].last_confirmed == kBound &&
                ControllerHaptics::encode(channel, 0, 0, command))
                api.vibrate(static_cast<int>(command));
        }
    }
    management.clear();
    verified = false;
    if (catalog()) catalog()->hold(3);
    for (unsigned c = 0; c < 2; ++c) {
        cancel[c] = {};
        const auto session = hands[c].cursor.session;
        if (!session) continue;
        retireHand(c, session, cancel[c]);
    }
    clients.flush();
    if (started && api.stop() != 0) return Result::driver_error;
    started = false;
    return Result::ok;
}
}  // namespace vrx
