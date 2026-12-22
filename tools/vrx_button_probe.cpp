// In-memory ARM64 queue exercise. Never installed on the headset.
#include "vrx_controller_clients.h"
#include "vrx_calibration_reply.h"
#include "vrx_controller_provider.h"
#include "vrx_pair_service.h"
#include "vrx_input_encoder.h"
#include "vrx_haptics.h"
#include "vrx_pair_hash.h"
#include <android/hidl/base/1.0/BpHwBase.h>
#include <android/hidl/manager/1.0/IServiceManager.h>
#include "vrx_receiver_loop.h"
#include <hidl/HidlBinderSupport.h>
#include <hwbinder/IInterface.h>
#include <sys/mman.h>
#include <unistd.h>
#include <cstring>
#include <vector>

#ifdef QUEST_CMS_CLIENT
// v74 allocates 24 bytes at 0x68c84 and passes the non-null strong
// reference indirectly at 0x68cc4. Keep these ABI declarations local to
// the probe. No private wrapper definitions enter the board library.
namespace quest_v74 {
struct alignas(8) Object { unsigned char bytes[24]; };
using Candidates = std::vector<vrx::sensors::AdvertisingControllerInfo>;
using Client = android::sp<vrx::sensors::IControllerManagementClient>;
using Status = vrx::sensors::ManagementResult;
static_assert(sizeof(Client) == 8 && sizeof(Candidates) == 24);

#define VRX_MANAGER "_ZN3OVR7Sensors11HidlWrapper26ControllerManagementClient"
void construct(Object*, Client*) asm(VRX_MANAGER "C1EN3gsl8not_nullIN7android2spIN6vendor6oculus8hardware7sensors4V1_027IControllerManagementClientEEEEE");
void destroy(Object*) asm(VRX_MANAGER "D1Ev");
Candidates scan(Object*) asm(VRX_MANAGER "25getAdvertisingControllersEv");
Status pair(Object*, uint64_t) asm(VRX_MANAGER "14pairControllerENS0_14ControllerAddrE");
Status unpair(Object*, uint64_t) asm(VRX_MANAGER "16unpairControllerENS0_14ControllerAddrE");
#undef VRX_MANAGER

struct Wrapper {
    Object object{};
    explicit Wrapper(Client client) {
        if (!client) _exit(172);
        construct(&object, &client);
    }
    ~Wrapper() { destroy(&object); }
    Wrapper(const Wrapper&) = delete;
    Wrapper& operator=(const Wrapper&) = delete;
};
}  // namespace quest_v74
#endif

namespace {
using namespace vrx;
struct Sample {
    VrxHandStream stream;
    VrxHandFrame frame;
    VrxReceiver receiver;
    VrxButtonData expected;
};
static_assert(sizeof(VrxReceiver) == 112 && sizeof(Sample) == 440);

struct HapticProbe {
    unsigned calls = 0;
    uint32_t last = 0;
    int result = 0;
};
static HapticProbe haptic_probe;

int haptics_contract() {
    using H = ControllerHaptics;
    uint32_t word = 0;
    if (!H::encode(0, 100, 255, word) || word != 0x8200ff0du) return 249;
    if (!H::encode(1, 100, 255, word) || word != 0x8200ff0eu) return 249;
    if (!H::encode(0, 0, 255, word) || word != 0x82000005u) return 249;
    if (!H::encode(1, 250, 0, word) || word != 0x82000006u) return 249;
    if (!H::encode(0, 200, 255, word) || word != 0x8200ff15u) return 249;
    if (!H::encode(1, 3100, 255, word) || word != 0x8200fffeu) return 249;
    return H::encode(2, 100, 255, word) || H::encode(0, 3101, 255, word) ||
           H::encode(0, UINT32_MAX, 255, word) ? 249 : 0;
}

int input_encoder_contract() {
    ControllerInputEncoder encoder;
    VrxHandFrame frame{};
    frame.generation = 1;
    frame.control_status = kOk;
    frame.observation.receiver_ns = 0x123456789ULL;
    ReceiverPayload out{};
    encoder.encode(0, frame, out);
    uint64_t capture = 0, processing = 0;
    std::memcpy(&capture, out.buttons.bytes, sizeof(capture));
    std::memcpy(&processing, out.buttons.bytes + 8, sizeof(processing));
    if (!out.have_buttons || out.have_imu || capture != frame.observation.receiver_ns ||
        processing != frame.observation.receiver_ns) return 250;
    for (unsigned i = 16; i < sizeof(out.buttons.bytes); ++i)
        if (out.buttons.bytes[i]) return 251;
    frame.control_status = kMalformedSample;
    out = ReceiverPayload{};
    encoder.encode(0, frame, out);
    if (out.have_buttons || out.have_imu) return 252;
    frame.control_status = kOk;
    frame.observation.receiver_ns = 0;
    out = ReceiverPayload{};
    encoder.encode(0, frame, out);
    return out.have_buttons || out.have_imu ? 253 : 0;
}

static_assert(sizeof(VrxReceiver) == 112 && sizeof(VrxControllerCalibration) == 296);

static void encode(uint32_t side, uint64_t address, char* text, size_t size) {
    VrxReceiver receiver;
    VrxControllerCalibration cal;
    if (read(95, &receiver, sizeof(receiver)) != sizeof(receiver) ||
        read(95, &cal, sizeof(cal)) != sizeof(cal) || cal.address != address) _exit(6);
    auto reject = [&](uint32_t channel, const VrxControllerCalibration& bad, size_t capacity) {
        text[0] = '!';
        if (vrx_controller_calibration(&receiver, channel, bad, text, capacity) == kOk || text[0])
            _exit(7);
    };
    reject(1 - side, cal, size);
    reject(side, cal, 80);
    auto bad = cal;
    bad.address ^= 1;
    reject(side, bad, size);
    bad = cal;
    bad.serial[1] ^= 1;
    reject(side, bad, size);
    bad = cal;
    bad.request++;
    reject(side, bad, size);
    bad = cal;
    bad.imu_m[0] = __builtin_nan("");
    reject(side, bad, size);
    bad = cal;
    memset(bad.gyro, 0, sizeof(bad.gyro));
    reject(side, bad, size);
    bad = cal;
    bad.visible_deg = 0;
    reject(side, bad, size);
    if (vrx_controller_calibration(&receiver, side, cal, text, size) != kOk) _exit(8);
    using Source = CalibrationSource;
    auto check = [&](unsigned channel, uint64_t target, uint8_t policy, Source source,
                     const VrxControllerCalibration* data, bool valid, bool forward = false) {
        unsigned count = 0;
        auto status = replyCalibration(receiver, channel, target, policy, source, data,
            [&](const CalibrationData& result) {
                ++count;
                const auto& payload = result.payload;
                if (result.prefix[0] || result.prefix[1] || (payload.size() != 0) != valid ||
                    (valid && (payload.size() != strlen(text) || strcmp(payload.c_str(), text)))) _exit(100);
                if (forward && write(96, payload.c_str(), payload.size()) != ssize_t(payload.size()))
                    _exit(101);
            });
        if (count != 1 || (status == kOk) != valid) _exit(102);
    };
    check(side, address, 0, Source::cached, &cal, true);
    check(side, address, 1, Source::cached, &cal, false);
    check(side, address, 2, Source::fresh, &cal, false);
    check(1 - side, address, 0, Source::fresh, &cal, false);
    check(side, address ^ 1, 0, Source::fresh, &cal, false);
    check(side, address, 1, Source::fresh, nullptr, false);
    bad = cal;
    bad.request++;
    check(side, address, 0, Source::cached, &bad, false);
    check(side, address, 1, Source::fresh, &cal, true, true);
}

constexpr uint32_t mask = 4;
constexpr uint32_t state_mask = 8;
constexpr uint32_t imu_mask = 16;

// The guest supplies S1154 driver responses at the syscall boundary.
int read_inventory() {
    using R = IdentityPort::Result;
    using Open = IdentityPort::Open;
    Open result{};
    uint32_t scenario = 0;
    for (const auto expected : {Open::missing_bus, Open::wrong_node, Open::invalid_properties,
                                Open::invalid_properties, Open::invalid_properties,
                                Open::invalid_properties, Open::missing_memory}) {
        if (write(69, &scenario, sizeof(scenario)) != sizeof(scenario) ||
            IdentityPort::openS1154(&result) || result != expected) return 234;
        ++scenario;
    }
    if (write(69, &scenario, sizeof(scenario)) != sizeof(scenario)) return 235;
    auto port = IdentityPort::openS1154(&result);
    if (!port || result != Open::ready || port->catalog() ||
        IdentityPort::openS1154(&result) || result != Open::locked) return 73;
    auto matches = [&](unsigned mask) {
        bool match = false;
        if (!port->catalog()) return false;
        port->catalog()->getPairedControllers([&](const ControllerCatalog::List& list) {
            unsigned seen = 0;
            for (const auto& item : list) {
                if (item.connected || item.battery_percent != 0) return;
                if (item.controller_id == 0x020000000002ULL && item.serial[0] == 'L') seen |= 1;
                if (item.controller_id == 0x020000000004ULL && item.serial[0] == 'R') seen |= 2;
            }
            match = seen == mask && list.size() == unsigned(__builtin_popcount(mask));
        });
        return match;
    };
    if (port->begin(3, 1, 0, 0) != R::invalid ||
        port->begin(3, 1, 0, 100) != R::stale_reply ||
        port->begin(3, 1, 0, 100) != R::waiting || port->begin(3, 0, 1, 100) != R::busy)
        return 74;
    // Empty reply, bonds, right MAC, right SN, left MAC, left SN.
    for (unsigned i = 1; i <= 5; ++i)
        if (port->poll(i) != R::waiting || port->catalog()) return 75;
    if (port->poll(6) != R::complete || !matches(3) || port->occupied()) return 76;
    const auto right = port->receiver().hands[1].request;
    if (port->begin(1, 0, 10, 100) != R::waiting || port->poll(20) != R::waiting ||
        port->poll(119) != R::waiting || port->poll(120) != R::timed_out ||
        port->begin(1, 0, 121, 100) != R::busy || port->poll(122) != R::bad_reply ||
        port->poll(123) != R::late_discarded || port->occupied() || !matches(3) ||
        port->receiver().hands[0].confirmed || port->receiver().hands[1].request != right)
        return 77;
    if (port->begin(1, 0, 124, 100) != R::waiting || port->poll(125) != R::complete ||
        !matches(2) || port->receiver().hands[1].request != right) return 78;
    if (port->begin(2, 1, 126, 100) != R::io_error || !port->occupied() ||
        port->begin(2, 1, 127, 100) != R::busy || port->poll(128) != R::late_discarded ||
        port->poll(129) != R::invalid || !matches(2)) return 79;
    return 0;
}

// Keep transport substitutes inside this offline executable. The camera,
// radio, HIDL services and device filesystem are never accessed here.
constexpr char name[] = "vendor.oculus.hardware.sensors@1.0::IControllerProvider";

// Execute v74 BnHwControllerProvider in process. Read the embedded buffer
// synchronously while both the catalog snapshot and the Parcel are alive.
bool paired_parcel(android::hidl::base::V1_0::BnHwBase& server, const ControllerCatalog::List& expected) {
    using namespace android::hardware;
    Parcel request, response;
    if (request.writeInterfaceToken(name)) return false;
    request.setDataPosition(0);
    bool equal = false;
    unsigned replies = 0;
    auto result = server.onTransact(1, request, &response, 0, [&](Parcel& reply) {
        ++replies;
        reply.setDataPosition(0);
        Status status;
        size_t parent, child;
        const void* buffer = nullptr;
        if (readFromParcel(&status, reply) || !status.isOk() ||
            reply.readBuffer(sizeof(ControllerCatalog::List), &parent, &buffer) || !buffer) return;
        const auto& list = *static_cast<const ControllerCatalog::List*>(buffer);
        if (list.size() != expected.size() || readEmbeddedFromParcel(list, reply, parent, 0, &child))
            return;
        equal = !list.size() || !std::memcmp(list.data(), expected.data(),
                                              list.size() * sizeof(VrxPairedControllerInfo));
    });
    return result == 0 && replies == 1 && equal;
}

// Read the real v74 BnHw reply without querying any host or controller.
bool unsupported_host(android::hidl::base::V1_0::BnHwBase& server) {
    using namespace android::hardware;
    Parcel request, response;
    if (request.writeInterfaceToken(name)) return false;
    request.setDataPosition(0);
    unsigned calls = 0;
    bool empty = false;
    auto status = server.onTransact(9, request, &response, 0, [&](Parcel& reply) {
        ++calls;
        reply.setDataPosition(0);
        Status result;
        size_t parent;
        const void* buffer = nullptr;
        const sensors::SecureHostInfo unavailable{};
        empty = !readFromParcel(&result, reply) && result.isOk() &&
                !reply.readBuffer(sizeof(unavailable), &parent, &buffer) && buffer &&
                !std::memcmp(buffer, &unavailable, sizeof(unavailable));
    });
    return status == 0 && calls == 1 && empty;
}

bool provider_contract(sensors::IControllerProvider& provider) {
    unsigned calls = 0;
    bool valid = true;
    if (!provider.interfaceDescriptor([&](const auto& value) {
            ++calls;
            valid &= !std::strcmp(value.c_str(), name);
        }).isOk() || !provider.interfaceChain([&](const auto& chain) {
            ++calls;
            valid &= chain.size() == 2 && !std::strcmp(chain[0].c_str(), name) &&
                     !std::strcmp(chain[1].c_str(), "android.hidl.base@1.0::IBase");
        }).isOk() || !provider.getHashChain([&](const auto& hashes) {
            ++calls;
            valid &= hashes.size() == 2;
        }).isOk() || !valid || calls != 3) return false;
    if (!provider.getWirelessFreqBlocklist([&](const auto&, bool success) {
            ++calls;
            valid &= !success;
        }).isOk() || !provider.getWirelessFreqBlocklists([&](const auto& lists, bool success) {
            ++calls;
            valid &= !success && lists.lists.size() == 0;
        }).isOk() || !valid || calls != 5) return false;
    auto rejected = [](sensors::Return<sensors::Result> status) {
        return status.isOk() && sensors::Result(status) == sensors::Result::invalid_client;
    };
    return rejected(provider.prepareStateStream(StateDescriptor{}, nullptr, {})) &&
           rejected(provider.prepareImuStream(HandImuDescriptor{}, nullptr, {})) &&
           rejected(provider.prepareInputStream(ButtonDescriptor{}, nullptr, {}));
}

// Local proxies retain actual BpInterface identity comparison. Model only
// the callbacks, never a remote process or a radio acknowledgement.
struct Peer final : android::hardware::BHwBinder {};
struct Token final : android::hardware::BpInterface<sensors::ISensorClient> {
    using Death = android::sp<android::hardware::hidl_death_recipient>;
    explicit Token(const android::sp<android::hardware::IBinder>& remote) : BpInterface(remote) {}
    bool isRemote() const override { return true; }
    Death death;
    uint64_t cookie = 0;
    bool die_on_link = false;
    sensors::Return<bool> linkToDeath(const Death& recipient, uint64_t id) override {
        if (death) return false;
        death = recipient;
        cookie = id;
        if (die_on_link) die();
        return true;
    }
    sensors::Return<bool> unlinkToDeath(const Death& recipient) override {
        if (death != recipient) return false;
        death.clear();
        return true;
    }
    void die() {
        auto callback = death;
        death.clear();
        callback->serviceDied(cookie, {});
    }
};

static native_handle_t* page(int fd) {
    auto* handle = native_handle_create(1, 0);
    if (!handle || (handle->data[0] = dup(fd)) < 0) _exit(103);
    return handle;
}

struct Subscriptions {
    using Client = android::sp<sensors::IControllerStreamingClient>;
    android::sp<Token> first = new Token(new Peer);
    android::sp<Token> second = new Token(new Peer);
    Client one, two;
    sensors::ControllerAddr left{0x020000000002ULL}, right{0x020000000004ULL};
    StateDescriptor state{2 * sizeof(VrxPairedControllerInfo), page(93), sizeof(VrxPairedControllerInfo), false};
    StateQueue status{state, false};
    HandImuDescriptor motion{2 * sizeof(HandImuData), page(92), sizeof(HandImuData), false};
    HandImuQueue imu{motion, false};
    ButtonDescriptor buttons{2 * sizeof(VrxButtonData), page(91), sizeof(VrxButtonData), false};
    ButtonQueue input{buttons, false};

    static Client get(sensors::IControllerProvider& provider, const android::sp<Token>& token) {
        auto result = provider.getStreamingClient(token);
        if (!result.isOk()) _exit(104);
        return result;
    }

    // Enter the factory server stub via its real v74 transaction numbers.
    static bool command(const Client& client, uint32_t code, sensors::ControllerAddr address) {
        using namespace android::hardware;
        auto binder = getOrCreateCachedBinder(client.get());
        if (!binder || !binder->localBinder() || !binder->checkSubclass(sensors::IBase::descriptor))
            return false;
        auto& server = *static_cast<android::hidl::base::V1_0::BnHwBase*>(binder.get());
        Parcel request, response;
        size_t handle;
        if (request.writeInterfaceToken("vendor.oculus.hardware.sensors@1.0::IControllerStreamingClient") ||
            request.writeBuffer(&address, sizeof(address), &handle)) return false;
        request.setDataPosition(0);
        // enable/disable write Status directly at 0xe1d60 and 0xe1eb0.
        // Only callback-based methods call the transaction callback.
        if (server.onTransact(code, request, &response, 0, nullptr)) return false;
        response.setDataPosition(0);
        Status status;
        return !readFromParcel(&status, response) && status.isOk();
    }

    int open(sensors::IControllerProvider& provider) {
        auto ok = [](sensors::Return<sensors::Result> result) {
            return result.isOk() && sensors::Result(result) == sensors::Result::success;
        };
        if (get(provider, nullptr)) return 105;
        second->die_on_link = true;
        if (get(provider, second)) return 106;
        second->die_on_link = false;
        FmqConfig config{};
        config.event_handle.setTo(page(94), true);
        config.write_notification = state_mask;
        if (!ok(provider.prepareStateStream(state, first, config))) return 107;
        one = get(provider, first);
        two = get(provider, second);
        if (!one || !two || one == two || get(provider, first) != one) return 108;
        config.write_notification = imu_mask;
        if (!ok(provider.prepareImuStream(motion, first, config))) return 109;
        config.write_notification = mask;
        if (!ok(provider.prepareInputStream(buttons, first, config))) return 110;
        auto bad = provider.prepareInputStream(buttons, first, {});
        if (!bad.isOk() || sensors::Result(bad) != sensors::Result::invalid_request) return 111;
        if (!command(one, 3, {123}) || !command(one, 3, right) || !one->enable(right).isOk() ||
            !two->enable(right).isOk() || !two->enable(left).isOk()) return 112;
        unsigned missing = 0;
        if (!one->getCalibrationData(right, 1, [&](const CalibrationData& data) {
                if (!data.payload.size()) ++missing;
            }).isOk() || missing != 1) return 113;
        return 0;
    }

    int deliver(NordicSession& owner, unsigned channel, const VrxHandFrame& frame, bool initial) {
        VrxPairedControllerInfo info{};
        if (initial && (!status.read(&info) || !info.connected || info.controller_id != frame.controller_id))
            return 114;
        if (status.availableToRead()) return 127;
        HandImuData record{};
        record.controller_id = frame.controller_id;
        record.capture = record.capture_in_processing_clock = frame.observation.receiver_ns;
        ButtonMetadata meta{};
        StreamSample packet{frame.generation, frame.observation.receiver_ns, &meta, &record};
        Dispatch report{};
        --packet.receiver_ns;
        if (owner.publish(channel, frame, packet, report) != kStaleInput) return 115;
        ++packet.receiver_ns;
        if (owner.publish(channel, frame, packet, report) || report.subscribers != (channel ? 2u : 1u) ||
            report.imu != channel || report.input != (channel && !initial) ||
            report.invalid != (channel && initial) || report.full) return 116;
        if (channel) {
            VrxButtonData read{};
            HandImuData measured{};
            if ((!initial && (!input.read(&read) || read.controller_id != right.value)) || !imu.read(&measured) ||
                memcmp(&measured, &record, sizeof(measured))) return 117;
            if (initial) return input.availableToRead() || imu.availableToRead() ? 128 : 0;
            if (owner.publish(channel, frame, packet, report) || report.duplicate != 2) return 118;
            if (!command(two, 4, right) || owner.publish(channel, frame, packet, report) ||
                report.subscribers != 1 || report.duplicate != 2) return 119;
        }
        return input.availableToRead() || imu.availableToRead() ? 120 : 0;
    }

    int pendingInput(sensors::IControllerProvider& provider, NordicSession& owner,
                     const VrxHandFrame& frame) {
        FmqConfig config{};
        config.event_handle.setTo(page(94), true);
        config.write_notification = mask;
        auto attached = provider.prepareInputStream(buttons, first, config);
        if (!attached.isOk() || sensors::Result(attached) != sensors::Result::success) return 149;
        ButtonMetadata metadata{};
        StreamSample packet{frame.generation, frame.observation.receiver_ns, &metadata, nullptr};
        VrxButtonData marker{};
        for (unsigned i = 0; i < 2; ++i) {
            Dispatch report{};
            if (!input.write(&marker) || !input.write(&marker) || owner.publish(1, frame, packet, report) ||
                report.full != 1 || report.input || owner.clients.flush()) return 150;
            if (!i && (!command(one, 4, right) || !command(one, 3, right))) return 151;
            if (!input.read(&marker) || !input.read(&marker)) return 152;
            if (!i && (!owner.clients.flush() || input.availableToRead())) return 153;
        }
        // The second pending record must be discarded by pause().
        return 0;
    }

    bool rightActive(NordicSession& owner) {
        ControllerBinding binding;
        if (!owner.catalog()->resolve(right.value, binding)) return false;
        unsigned active = 0;
        owner.clients.visitEnabled(binding, [&](uint64_t, ControllerStreams&) { ++active; });
        return active == 1;
    }

    int retire(sensors::IControllerProvider& provider, NordicSession& owner) {
        const auto old = first->death;
        const auto id = first->cookie;
        const auto before_dispose = haptic_probe.calls;
        if (!one->dispose().isOk() || haptic_probe.calls != before_dispose + 1 ||
            haptic_probe.last != 0x82000006 || first->death || !command(one, 3, left) ||
            owner.clients.owns(id)) return 121;
        auto replacement = get(provider, first);
        if (!replacement || replacement == one || first->cookie == id) return 122;
        old->serviceDied(id, {});
        if (!replacement->enable(right).isOk() || !two->enable(left).isOk()) return 123;
        second->die();
        if (!command(two, 3, right) || owner.clients.owns(second->cookie) ||
            !replacement->enable(right).isOk()) return 124;
        one = replacement;
        return 0;
    }
};

// The system clock calls, wait and two radio rings are supplied at the
// guest syscall boundary. This encoder is only a transport test, never
// a substitute for measured timing, axes and thermal calibration.
// The guest has no kernel Binder driver. Supply peer metadata at the
// dispatch boundary only. The production entry point always reads hwbinder.
struct LocalCaller final : android::hardware::BHwBinder {
    android::sp<pairing::Endpoint> endpoint;
    pairing::Peer peer{1000, 321, "u:r:cms_app:s0"};
    explicit LocalCaller(pairing::Endpoint* e) : endpoint(e) {}
    android::status_t onTransact(uint32_t op, const pairing::Parcel& data, pairing::Parcel* reply,
                                 uint32_t, TransactCallback) override {
        return endpoint->dispatch(peer, op, data, *reply);
    }
};

// A remote caller gets a fresh Parcel positioned at zero. In-process
// BHwBinder resets the cursor in the callback only. IBase::ping returns
// a scalar status without invoking a callback (Pro 0x8bffc).
struct ReplyBoundary final : android::hardware::BHwBinder {
    android::sp<pairing::IBinder> target;
    explicit ReplyBoundary(android::sp<pairing::IBinder> binder) : target(std::move(binder)) {}
    android::status_t transact(uint32_t code, const pairing::Parcel& in, pairing::Parcel* out,
                               uint32_t flags, TransactCallback callback) override {
        const auto rc = target->transact(code, in, out, flags, std::move(callback));
        if (!rc && out) out->setDataPosition(0);
        return rc;
    }
};

struct PairDirectory final : android::hidl::manager::V1_0::IServiceManager {
    using Name = android::hardware::hidl_string;
    using Notice = android::hidl::manager::V1_0::IServiceNotification;
    template<typename T> using Ret = android::hardware::Return<T>;
    android::sp<pairing::Base> endpoint;
    Transport transport = Transport::EMPTY;
    unsigned lookups = 0;
    static bool matches(const Name& type, const Name& instance) {
        return type == pairing::kService && instance == pairing::kInstance;
    }
    Ret<Transport> getTransport(const Name& type, const Name& instance) override {
        if (!matches(type, instance)) _exit(227);
        return transport;
    }
    Ret<android::sp<pairing::Base>> get(const Name& type, const Name& instance) override {
        if (!matches(type, instance)) _exit(227);
        ++lookups;
        return endpoint;
    }
    Ret<bool> add(const Name&, const android::sp<pairing::Base>&) override { _exit(228); }
    Ret<void> list(list_cb) override { _exit(228); }
    Ret<void> listByInterface(const Name&, listByInterface_cb) override { _exit(228); }
    Ret<bool> registerForNotifications(const Name&, const Name&, const android::sp<Notice>&) override {
        _exit(228);
    }
    Ret<void> debugDump(debugDump_cb) override { _exit(228); }
    Ret<void> registerPassthroughClient(const Name&, const Name&) override { _exit(228); }
};

int service_contract(const android::sp<pairing::Channel>& channel) {
    using namespace pairing;
    auto service = createService(channel);
    if (!service) return 218;
    auto binder = android::hardware::getOrCreateCachedBinder(service.get());
    if (!binder || !binder->localBinder()) return 219;
    if (!binder->localBinder()->isRequestingSid()) return 220;
    if (binder != android::hardware::getOrCreateCachedBinder(service.get())) return 221;
    // Send generated IBase calls down the actual Pro binder transport.
    sp<IBinder> wire = new ReplyBoundary(binder);
    sp<Base> proxy = new android::hidl::base::V1_0::BpHwBase(wire);
    bool valid = true;
    unsigned callbacks = 0;
    if (!proxy->interfaceDescriptor([&](const auto& descriptor) {
            valid &= !strcmp(descriptor.c_str(), kService);
            ++callbacks;
        }).isOk() || !valid || callbacks != 1) return 222;
    if (!proxy->interfaceChain([&](const auto& names) {
            valid &= names.size() == 2 && !strcmp(names[0].c_str(), kService) &&
                     !strcmp(names[1].c_str(), Base::descriptor);
            ++callbacks;
        }).isOk() || !valid || callbacks != 2) return 223;
    if (!proxy->getHashChain([&](const auto& hashes) {
            valid &= hashes.size() == 2 && !memcmp(hashes[0].data(), kInterfaceHash, 32);
            ++callbacks;
        }).isOk() || !valid || callbacks != 3) return 224;
    if (!proxy->ping().isOk()) return 225;
    sp<PairDirectory> manager = new PairDirectory;
    if (findService(*manager)) return 229;
    manager->transport = PairDirectory::Transport::PASSTHROUGH;
    if (findService(*manager) || manager->lookups) return 230;
    manager->transport = PairDirectory::Transport::HWBINDER;
    if (findService(*manager)) return 231;
    manager->endpoint = service;
    if (findService(*manager)) return 232;
    manager->endpoint = proxy;
    auto resolved = findService(*manager);
    if (resolved != wire || manager->lookups != 3) return 233;
    RadioState state;
    // A local caller cannot supply a CMS SID in the parcel.
    return radioState(resolved, Slot::right, state) == android::PERMISSION_DENIED &&
           state.link == Link::unknown ? 0 : 226;
}

struct RadioProbe {
    using Link = pairing::Link;
    android::sp<pairing::Channel> service;
    android::sp<LocalCaller> front;
    explicit RadioProbe(const std::shared_ptr<NordicSession>& owner)
        : service(new pairing::Channel(owner)), front(new LocalCaller(service.get())) {}

    bool check(unsigned c, Link wanted, int battery = -1) {
        const auto address = c ? 0x020000000004ULL : 0x020000000002ULL;
        const bool bound = wanted == Link::online || wanted == Link::offline;
        pairing::RadioState sample{};
        const auto slot = c ? pairing::Slot::right : pairing::Slot::left;
        return !pairing::radioState(front, slot, sample) && sample.link == wanted &&
               sample.address == (bound ? address : 0) && sample.battery_percent == battery;
    }

    bool rejects() {
        pairing::RadioState sample{Link::online, 42, 90};
        if (pairing::radioState(front, pairing::Slot(2), sample) != android::BAD_VALUE ||
            sample.link != Link::unknown || sample.address || sample.battery_percent != -1) return false;
        front->peer.uid = 10001;
        const auto rc = pairing::radioState(front, pairing::Slot::left, sample);
        front->peer.uid = 1000;
        return rc == android::PERMISSION_DENIED && sample.link == Link::unknown;
    }
};

struct LoopProbe final : ReceiverEncoder {
    Subscriptions& queues;
    uint64_t previous_id = 0, previous_time = 0;
    uint64_t generation[2]{};
    unsigned seen = 0, changed = 0;
    bool ok = true;
    explicit LoopProbe(Subscriptions& q) : queues(q) {}

    bool drain() {
        if (!previous_id) return true;
        VrxButtonData buttons{};
        HandImuData imu{};
        if (!queues.input.read(&buttons) || !queues.imu.read(&imu) ||
            buttons.controller_id != previous_id || imu.controller_id != previous_id ||
            uint64_t(imu.capture) != previous_time ||
            memcmp(buttons.metadata, &previous_time, sizeof(previous_time)) ||
            queues.input.availableToRead() || queues.imu.availableToRead()) return false;
        previous_id = 0;
        return true;
    }

    void encode(unsigned c, const VrxHandFrame& frame, ReceiverPayload& out) override {
        if (!drain() || frame.control_status != kOk) ok = false;
        if (generation[c] && generation[c] != frame.generation) changed |= 1u << c;
        generation[c] = frame.generation;
        previous_id = frame.controller_id;
        previous_time = frame.observation.receiver_ns;
        ++seen;
        out.have_imu = out.have_buttons = true;
        memcpy(out.buttons.bytes, &previous_time, sizeof(previous_time));
        out.imu.controller_id = previous_id;
        out.imu.capture = out.imu.capture_in_processing_clock = previous_time;
        memcpy(out.imu.angular_rate, frame.observation.gyro, sizeof(out.imu.angular_rate));
        memcpy(out.imu.acceleration, frame.observation.accel, sizeof(out.imu.acceleration));
    }

    int run(unsigned mode, const std::shared_ptr<NordicSession>& session, sensors::IControllerProvider& provider) {
        using namespace pairing;
        auto& owner = *session;
        if (write(89, &mode, sizeof(mode)) != sizeof(mode)) return 130;
        if (mode) {
            queues.one = Subscriptions::get(provider, queues.first);
            if (!queues.one || !Subscriptions::command(queues.one, 3, queues.right) ||
                (mode != 3 && !Subscriptions::command(queues.one, 3, queues.left))) return 131;
            FmqConfig config{};
            config.event_handle.setTo(page(94), true);
            config.write_notification = imu_mask;
            auto motion = provider.prepareImuStream(queues.motion, queues.first, config);
            config.write_notification = mask;
            auto input = provider.prepareInputStream(queues.buttons, queues.first, config);
            if (!motion.isOk() || !input.isOk() || sensors::Result(motion) != sensors::Result::success ||
                sensors::Result(input) != sensors::Result::success) return 132;
        }
        sp<Channel> channel = new Channel(session);
        sp<LocalCaller> front = new LocalCaller(channel.get());
        sp<IBinder> ticket;
        const Request request{Slot::right, -1, -1, 0, 60000};
        if (mode == 2 ? forget(front, Slot::right, queues.left.value, ticket) :
                        submit(front, request, ticket)) return 203;
        const auto result = channel->runReceiver(89, 1000000, this);
        sp<LocalCaller> action = new LocalCaller(static_cast<Endpoint*>(ticket->localBinder()));
        pairing::Result reply;
        Client client;
        const auto wanted = !mode ? pairing::Result::cancelled : mode != 2 ? pairing::Result::wake :
                            pairing::Result::busy;
        if (collect(action, reply, client) || client || reply != wanted) return 204;
        using End = ReceiverReport::End;
        if (!mode) return !seen && !result.stopped && result.end == End::cancelled ? 0 : 133;
        if (!queues.one->dispose().isOk() || !ok || !drain() || owner.stream(0) || owner.stream(1) ||
            result.start != NordicSession::Result::ok || !result.stopped || !result.notifications_drained)
            return 134;
        if (result.end != (mode == 2 ? End::suspended : End::cancelled)) return 135;
        const auto& left = result.hands[0];
        const auto& right = result.hands[1];
        if (mode == 1 && (changed != 1 || left.opened != 2 || left.detached != 1 || left.early != 1 ||
            right.opened != 1 || right.deferred != 1 || result.backlog_batches != 1 || result.batches != 6))
            return 136;
        if (mode == 2 && (right.error != kClockRange && left.error != kClockRange)) return 137;
        if (mode == 3 && (left.opened || right.opened != 1)) return 138;
        for (unsigned c = 0; c < 2; ++c) {
            const auto& h = result.hands[c];
            const uint64_t expected = mode == 1 ? (c ? 37 : 2) : c;
            if (h.samples != expected || h.inputs != expected || h.inertial != expected ||
                h.queue_full || h.invalid || h.invalid_state || h.missing_buttons || h.missing_imu ||
                (h.error && mode != 2)) return 139 + c;
        }
        return 0;
    }
};

using Manager = android::sp<sensors::IControllerManagementClient>;
using Response = sensors::ManagementResult;
constexpr char managementName[] = "vendor.oculus.hardware.sensors@1.0::IControllerManagementClient";

Manager manager(sensors::IControllerProvider& provider) {
    auto value = provider.getManagementClient();
    if (!value.isOk()) _exit(161);
    return value;
}

// Exercise the v74 generated server with the same descriptor and transaction
// numbers as the headset wrapper. No remote IPC or hardware is involved.
bool managementCommand(const Manager& client, unsigned code, uint64_t key, Response expected) {
    using namespace android::hardware;
    auto binder = getOrCreateCachedBinder(client.get());
    if (!binder || !binder->localBinder()) return false;
    auto& server = *static_cast<android::hidl::base::V1_0::BnHwBase*>(binder.get());
    Parcel request, reply;
    size_t handle;
    sensors::ControllerAddr address{key};
    if (request.writeInterfaceToken(managementName) ||
        request.writeBuffer(&address, sizeof(address), &handle)) return false;
    request.setDataPosition(0);
    // Unlike the one-way streaming methods, v74 requires a transaction
    // callback even for a scalar management result (0xbb7d0..0xbb7e4).
    unsigned calls = 0;
    bool ok = false;
    auto rc = server.onTransact(code, request, &reply, 0, [&](Parcel& parcel) {
        ++calls;
        parcel.setDataPosition(0);
        Status status;
        int32_t result = -1;
        ok = !readFromParcel(&status, parcel) && status.isOk() &&
             !parcel.readInt32(&result) && result == int32_t(expected);
    });
    return !rc && calls == 1 && ok;
}

bool advertising(const Manager& client, uint64_t key = 0) {
    using namespace android::hardware;
    using Vector = sensors::IControllerManagementClient::Advertising;
    auto binder = getOrCreateCachedBinder(client.get());
    if (!binder || !binder->localBinder()) return false;
    auto& server = *static_cast<android::hidl::base::V1_0::BnHwBase*>(binder.get());
    Parcel request, response;
    if (request.writeInterfaceToken(managementName)) return false;
    request.setDataPosition(0);
    unsigned calls = 0;
    bool ok = false;
    auto rc = server.onTransact(2, request, &response, 0, [&](Parcel& reply) {
        ++calls;
        reply.setDataPosition(0);
        Status status;
        size_t parent, child;
        const void* buffer = nullptr;
        if (readFromParcel(&status, reply) || !status.isOk() ||
            reply.readBuffer(sizeof(Vector), &parent, &buffer) || !buffer) return;
        const auto& list = *static_cast<const Vector*>(buffer);
        if (readEmbeddedFromParcel(list, reply, parent, 0, &child)) return;
        if (!key) { ok = list.size() == 0; return; }
        if (list.size() != 1 || list[0].address.value != key) return;
        ok = write(87, list.data(), sizeof(list[0])) == sizeof(list[0]);
    });
    return !rc && calls == 1 && ok;
}

int foreground_channel(const std::shared_ptr<NordicSession>& session, pairing::Request right, uint64_t now) {
    using namespace pairing;
    using P = NordicSession::PairResult;
    using R = IdentityPort::Result;
    constexpr uint64_t budget = 2'000'000'000;
    auto clock = [&] { return write(86, &now, sizeof(now)) == sizeof(now); };
    sp<Channel> channel = new Channel(session);
    sp<LocalCaller> front = new LocalCaller(channel.get());
    sp<IBinder> ticket, extra;
    if (!clock() || !channel->isRequestingSid() || submit(channel, right, ticket) != android::PERMISSION_DENIED)
        return 182;
    for (auto peer : {pairing::Peer{1000, 321, nullptr}, pairing::Peer{1000, 321, "u:r:system_app:s0"},
                      pairing::Peer{1000, 0, "u:r:cms_app:s0"}, pairing::Peer{10001, 321, "u:r:cms_app:s0"}}) {
        front->peer = peer;
        if (submit(front, right, ticket) != android::PERMISSION_DENIED || ticket) return 183;
    }
    front->peer = {1000, 321, "u:r:cms_app:s0"};
    auto run = [&](P expected, int fd = 82) {
        const auto loop = channel->runIdle(fd, 100'000'000, budget);
        if (loop.end != ControlReport::End::stopped || session->pairing() ||
            loop.completed != (fd == 80 ? 0 : 1) || loop.last != expected ||
            submit(front, right, extra) != android::NO_INIT) return false;
        front.clear();
        channel.clear();
        channel = new Channel(session);
        front = new LocalCaller(channel.get());
        return true;
    };
    auto restricted = right;
    restricted.address = 42;
    if (submit(front, restricted, ticket) != android::BAD_VALUE ||
        forget(front, right.slot, 0, ticket) != android::BAD_VALUE) return 184;
#ifdef QUEST_CMS_CLIENT
    // One hand has unknown identity. The other is confirmed empty.
    // Drop the actual platform wrapper before any receiver writes.
    unsigned char filter[56]{};
    std::memset(filter + 16, 0xff, 8);
    std::memset(filter + 48, 0xff, 4);
    auto beginScan = [&]() { return openScan(front, filter, right.timeout_ms); };
    filter[8] = 1;
    if (beginScan()) return 245;
    filter[8] = 2;
    if (beginScan()) return 245;
    filter[8] = 0;
    filter[24] = 2;
    if (beginScan()) return 245;
    filter[24] = 1;
    filter[32] = 32;
    if (beginScan()) return 245;
    filter[24] = filter[32] = 0;
    filter[16] = 42;
    if (beginScan()) return 245;
    filter[16] = 0xff;
    std::memset(filter + 48, 0, 4);
    filter[48] = 2;
    if (beginScan()) return 245;
    filter[48] = 1;
    if (openScan(front, filter, 0)) return 245;
    auto* wrapped = static_cast<quest_v74::Object*>(beginScan());
    if (!wrapped || beginScan()) return 246;
    quest_v74::destroy(wrapped);
    ::operator delete(wrapped);
#else
    if (submit(front, right, ticket) || submit(front, right, extra) != android::WOULD_BLOCK) return 185;
    ticket.clear();
#endif
    if (!run(P::cancelled)) return 186;

    sp<LocalCaller> action;
    auto accept = [&] {
        if (!ticket || !ticket->localBinder()) return false;
        action = new LocalCaller(static_cast<Endpoint*>(ticket->localBinder()));
        ticket.clear();
        return action->endpoint->isRequestingSid();
    };
    P result;
    Client client;
    if (submit(front, right, ticket) || !accept()) return 187;
    action->peer.pid++;
    if (collect(action, result, client) != android::PERMISSION_DENIED ||
        cancel(action) != android::PERMISSION_DENIED) return 188;
    action->peer.pid--;
    if (collect(action, result, client) || result != P::waiting || client) return 189;
#ifdef QUEST_CMS_CLIENT
    {
        quest_v74::Wrapper abandoned(scanClient(action));
        if (!quest_v74::scan(&abandoned.object).empty()) return 240;
    }
    if (collect(action, result, client) || result != P::cancelled || client) return 241;
#else
    if (cancel(action)) return 189;
#endif
    if (!run(P::cancelled)) return 189;
    if (submit(front, right, ticket) || !accept()) return 190;
    now += 60'000'000'000;
    if (!clock() || !run(P::timed_out) ||
        collect(action, result, client) || result != P::timed_out || client) return 191;
    if (session->discover(3, 0, now, budget) != R::waiting ||
        session->poll(++now) != R::complete) return 192;
    if (submit(front, right, ticket) || !accept() || !run(P::stale, 80) ||
        collect(action, result, client) || result != P::cancelled || client) return 205;
    const uint64_t address = 0x020000000004;
    for (bool remove : {false, true}) {
        // Stop after the bond read, while the receiver is still checking
        // the address. The original binding must survive the cancellation.
        if (remove && (forget(front, right.slot, address, ticket) || !accept() ||
                       !run(P::cancelled, 83) || collect(action, result, client) ||
                       result != P::cancelled || client ||
                       vrx_controller_id(1, &session->receiver().hands[1]) != address)) return 206;
        if ((remove ? forget(front, right.slot, address, ticket) : submit(front, right, ticket)) ||
            !accept()) return 193;
        auto expected = remove ? P::forgotten : P::paired;
        if (collect(action, result, client) || result != P::waiting || client) return 194;
#ifdef QUEST_CMS_CLIENT
        std::unique_ptr<quest_v74::Wrapper> scan;
        if (!remove) {
            if (scanClient(nullptr)) return 242;
            scan.reset(new quest_v74::Wrapper(scanClient(action)));
            if (!quest_v74::scan(&scan->object).empty() ||
                quest_v74::pair(&scan->object, address) != Response::error ||
                quest_v74::unpair(&scan->object, address) != Response::error) return 243;
        }
#endif
        if (!run(expected, remove ? 81 : 82)) return 195;
        if (remove && cancel(action) != android::INVALID_OPERATION) return 202;
#ifdef QUEST_CMS_CLIENT
        if (scan) {
            const auto list = quest_v74::scan(&scan->object);
            if (list.size() != 1 || list[0].address.value != address ||
                quest_v74::unpair(&scan->object, address) != Response::error ||
                quest_v74::pair(&scan->object, address ^ 1) != Response::error ||
                quest_v74::pair(&scan->object, address) != Response::success ||
                quest_v74::pair(&scan->object, address) != Response::error) return 244;
        } else
#endif
        if (collect(action, result, client) || result != expected || !client) return 196;
        Client duplicate;
        if (collect(action, result, duplicate) != android::INVALID_OPERATION || duplicate) return 197;
        action.clear();
#ifdef QUEST_CMS_CLIENT
        if (remove) {
            quest_v74::Wrapper stock(client);
            if (quest_v74::unpair(&stock.object, address) != Response::success) return 198;
        }
#else
        if (!remove) {
            bool seen = false;
            auto rc = client->getAdvertisingControllers([&](const auto& list) {
                seen = list.size() == 1 && list[0].address.value == address;
            });
            if (!rc.isOk() || !seen) return 200;
        }
        if (!managementCommand(client, remove ? 6 : 5, address, Response::success)) return 201;
#endif
        client.clear();
    }
    // A late open ACK outlives the stop budget. Retain the same receiver,
    // consume that ACK once, close once, then reconcile the final inventory.
    if (submit(front, right, ticket) || !accept()) return 207;
    const auto interrupted = channel->runIdle(84, 100'000'000, budget);
    if (interrupted.end != ControlReport::End::drain_pending || !session->pairing() ||
        interrupted.completed || submit(front, right, extra) != android::NO_INIT ||
        session->resume() != NordicSession::Result::busy) return 208;
    sp<Channel> other = new Channel(session);
    if (other->runIdle(84, 100'000'000, budget).end != ControlReport::End::invalid ||
        !run(P::timed_out, 84) || collect(action, result, client) ||
        result != P::cancelled || client) return 209;
    return 0;
}

int pairing_lifecycle(const std::shared_ptr<NordicSession>& session, sensors::IControllerProvider& provider) {
    NordicSession& owner = *session;
    RadioProbe radio(session);
    using Link = pairing::Link;
    using P = NordicSession::PairResult;
    using Slot = NordicSession::QuestSlot;
    using R = IdentityPort::Result;
    using S = NordicSession::Result;
    constexpr uint64_t budget = 2'000'000'000;
    uint64_t now = 14'000'000'000, token = 0;
    auto clock = [&] { return write(86, &now, sizeof(now)) == sizeof(now); };
    Manager active;
    auto attach = [&] {
        if (!clock() || takeManagementClient(session, token - 1) ||
            takeManagementClient(session, token + 1)) return false;
        active = takeManagementClient(session, token);
        return active && !takeManagementClient(session, token);
    };
    Manager previous = manager(provider);
    if (!advertising(previous)) return 162;
    auto tick = [&](bool cancel = false) { return owner.pollPair(token, ++now, cancel); };
    auto steps = [&](unsigned n, P last) {
        while (--n) if (tick() != P::waiting) return false;
        return tick() == last;
    };
    auto scan = [&] {
        now += 500'000'000;
        return tick() == P::waiting;
    };
    auto id = [&](unsigned c) { return vrx_controller_id(c, &owner.receiver().hands[c]); };
    using Request = NordicSession::PairRequest;
    static_assert(sizeof(Request) == 32);
    Request requests[4];
    if (read(85, requests, sizeof(requests)) != sizeof(requests)) return 168;
    const auto& [right, left, unsupported, companion] = requests;
    if (right.slot != Slot::right || left.slot != Slot::left || right.timeout_ms != 60'000 ||
        left.timeout_ms != 60'000 || companion.timeout_ms != 15'000) return 169;
    if (owner.beginPair(left, 1, now, budget) != P::no_inventory ||
        owner.discover(3, 0, now, budget) != R::waiting || owner.poll(++now) != R::complete ||
        owner.beginPair(unsupported, 1, now, budget) != P::invalid) return 150;
    for (Request bad : {Request{}, Request{Slot(-1), -1, -1, 0, 15000},
                        Request{Slot::left, 2, -1, 0, 15000}, Request{Slot::left, 1, 42, 0, 15000},
                        Request{Slot::left, 1, -1, 1, 15000}, Request{Slot::left, 1, -1, 0, -1},
                        Request{Slot::left, 1, -1, 0, INT64_MAX}})
        if (owner.beginPair(bad, 1, now, budget) != P::invalid) return 170;

    if (!radio.check(0, Link::unbound) || !radio.check(1, Link::unbound)) return 210;
    for (const auto& request : {right, left}) {
        const unsigned c = request.slot == Slot::right ? 1 : 0;
        const auto other = owner.receiver().hands[c ^ 1].request;
        if (owner.beginPair(request, ++token, now, budget) != P::waiting ||
            owner.pollPair(token - 1, now, true) != P::stale || owner.poll(now) != R::busy ||
            owner.discover(3, 0, now, budget) != R::busy || owner.resume() != S::busy ||
            owner.beginPair(left, token + 1, now, budget) != P::busy) return 151;
        auto background = manager(provider);
        if (!advertising(background) || !manager(provider)->dispose().isOk() || !attach()) return 163;
        auto client = active;
        if (!advertising(client)) return 164;
#ifdef QUEST_CMS_CLIENT
        quest_v74::Wrapper stock(client);
        if (!quest_v74::scan(&stock.object).empty()) return 177;
#endif
        // Open, ACK, interval, unbound, then read back address and serial.
        if (!steps(3, P::waiting) || id(c) || !scan() || tick() != P::waiting || id(c) ||
            !scan() || !steps(3, P::waiting) || !id(c)) return 152;
        const auto address = id(c);
        ControllerBinding pending{};
        bool visible = false;
        auto listed = provider.getPairedControllers([&](const ControllerCatalog::List& list) {
            for (const auto& entry : list) if (entry.controller_id == address) visible = true;
        });
        if (!listed.isOk() || visible || owner.catalog()->resolve(address, pending) ||
            !radio.check(c, Link::unknown) || !radio.check(c ^ 1, c ? Link::unbound : Link::offline))
            return 211;
        // Successful pairing closes the window and confirms the same identity again.
        if (!steps(4, P::paired) || owner.pairing() || id(c) != address ||
            tick() != P::stale || owner.beginPair(request, token, now, budget) != P::stale) return 153;
        if (!radio.check(c, Link::offline) || !owner.catalog()->resolve(address, pending)) return 212;
        if (owner.beginPair(request, token + 1, now, budget) != P::busy ||
            !clock() || !advertising(previous) || !advertising(manager(provider)) ||
            !advertising(background) || !managementCommand(background, 5, address, Response::error) ||
            !background->dispose().isOk() || !managementCommand(client, 5, address, Response::error) ||
            !advertising(client, address) ||
            !managementCommand(client, 3, address, Response::error) ||
            !managementCommand(client, 4, address, Response::error) ||
            !managementCommand(client, 6, address, Response::error) ||
            !managementCommand(client, 5, address ^ (1ULL<<48), Response::error)) return 160;
#ifdef QUEST_CMS_CLIENT
        if (quest_v74::pair(&stock.object, address ^ (1ULL<<48)) != Response::error) return 178;
        const auto candidates = quest_v74::scan(&stock.object);
        if (candidates.size() != 1 || candidates[0].address.value != address ||
            candidates[0].type != 1 || candidates[0].capabilities != (c ? 0x250u : 0x260u) ||
            memcmp(candidates[0].serial, owner.receiver().serial[c], 13)) return 173;
        if (quest_v74::pair(&stock.object, address) != Response::success ||
            !quest_v74::scan(&stock.object).empty()) return 174;
#else
        if (!managementCommand(client, 5, address, Response::success)) return 174;
#endif
        if (!managementCommand(client, 5, address, Response::error) || !advertising(client)) return 175;
        previous = client;
        if (owner.beginPair(request, ++token, now, budget) != P::waiting || !attach() || !steps(3, P::wake) ||
            !advertising(manager(provider)) ||
            owner.receiver().hands[c ^ 1].request != other || id(c) != address) return 154;
    }
    for (auto slot : {Slot::left, Slot::right}) {
        const unsigned c = slot == Slot::right ? 1 : 0;
        const auto other = id(c ^ 1), address = id(c);
        if (owner.forget(slot, id(c) + 1, token + 1, now, budget) != P::changed ||
            owner.forget(slot, id(c), ++token, now, budget) != P::waiting || !attach() ||
            !managementCommand(active, 6, address, Response::error) ||
            !steps(4, P::waiting) || !id(c) || !scan() || tick() != P::forgotten ||
            id(c) || id(c ^ 1) != other || !clock()) return 155;
        auto client = active;
        if (!managementCommand(manager(provider), 6, address, Response::error) ||
            !advertising(client) || !managementCommand(client, 5, address, Response::error) ||
            !managementCommand(client, 6, address + 1, Response::error)) return 165;
#ifdef QUEST_CMS_CLIENT
        quest_v74::Wrapper stock(client);
        if (quest_v74::unpair(&stock.object, address + 1) != Response::error ||
            quest_v74::unpair(&stock.object, address) != Response::success) return 179;
#else
        if (!managementCommand(client, 6, address, Response::success)) return 179;
#endif
        if (!managementCommand(client, 6, address, Response::error)) return 180;
    }

    // Cancel during preflight, then with an open command still in flight.
    if (owner.beginPair(right, ++token, now, budget) != P::waiting ||
        !advertising(manager(provider)) || tick() != P::cancelled || takeManagementClient(session, token) ||
        owner.beginPair(right, ++token, now, budget) != P::waiting || !attach() ||
        !active) return 176;
#ifdef QUEST_CMS_CLIENT
    { quest_v74::Wrapper abandoned(active); }
#else
    if (!active->dispose().isOk()) return 181;
#endif
    if (tick() != P::cancelled ||
        owner.beginPair(right, ++token, now, budget) != P::waiting || !attach() || tick() != P::waiting ||
        tick(true) != P::waiting || !steps(3, P::cancelled) || !advertising(manager(provider)) || id(1)) return 156;
    if (owner.beginPair(companion, ++token, now, budget) != P::waiting || !attach() ||
        !steps(2, P::waiting)) return 157;
    if (!clock()) return 166;
    auto timed = active;
    now += 15'000'000'000 - 3;
    if (!clock() || !managementCommand(timed, 5, 1, Response::error)) return 171;
    ++now;
    if (!clock() || !managementCommand(timed, 5, 1, Response::timeout)) return 167;
    if (!steps(3, P::timed_out) || owner.pairing() || owner.resume() != S::no_inventory) return 158;

    // An unrelated ACK must not release the slot or become success on late drain.
    if (owner.discover(3, 0, now, budget) != R::waiting || owner.poll(++now) != R::complete ||
        owner.beginPair(left, ++token, now, budget) != P::waiting || !attach() || tick() != P::waiting ||
        tick() != P::bad_reply || !owner.pairing() || owner.resume() != S::busy ||
        !steps(3, P::bad_reply) || owner.pairing()) return 159;
    if (!radio.check(0, Link::unknown) || !radio.check(1, Link::unbound)) return 213;
    return foreground_channel(session, right, now);
}

int receiver_lifecycle() {
    using R = IdentityPort::Result;
    using S = NordicSession::Result;
    static unsigned starts = 0, stops = 0;
    static int hint = 17;
    NordicApi api{
        [](int* fd, int* size) { *fd = dup(90); *size = kVrxNordicBytes; },
        []() { ++starts; return hint; },
        []() { ++stops; return 0; },
        [](int command) {
            ++haptic_probe.calls;
            haptic_probe.last = static_cast<uint32_t>(command);
            return haptic_probe.result;
        },
    };
    for (int fd : {65, 66, 67}) {
        std::shared_ptr<NordicSession> first = NordicSession::create(api);
        if (!first) return 235;
        const auto check = pairing::initialInventory(*first, fd, 10'000'000, 1'000'000'000);
        if (starts || stops) return 236;
        if (fd == 65) {
            // Confirmed empty is a valid first-pair inventory.
            if (!check.ready() || !first->catalog() ||
                first->catalog()->radioState(0).link != pairing::Link::unbound ||
                first->catalog()->radioState(1).link != pairing::Link::unbound ||
                !pairing::createService(new pairing::Channel(first))) return 237;
        } else if (fd == 66) {
            if (!check.stopped || check.ready() || check.inventory != R::complete) return 238;
        } else if (check.ready() || check.stopped || check.inventory != R::timed_out ||
                   first->catalog() || pairing::createService(new pairing::Channel(first))) return 239;
    }
    auto endpoints = std::make_shared<ControllerEndpoints>();
    std::shared_ptr<NordicSession> owner = NordicSession::create(api);
    if (createControllerProvider(owner, endpoints) ||
        pairing::createService(new pairing::Channel(owner))) return 96;
    if (!owner || owner->resume() != S::no_inventory || starts) return 80;
    auto scan = [&](int fd) { return pairing::initialInventory(*owner, fd, 10'000'000, 1'000'000'000); };
    if (!scan(86).stopped || owner->catalog() || scan(87).inventory != R::io_error ||
        owner->catalog() || !scan(88).ready() || !owner->catalog() || starts ||
        scan(88).inventory != R::invalid) return 81;
    if (owner->resume() != S::ok ||
        owner->beginPair({NordicSession::QuestSlot::left, -1, -1, 0, 60000}, 1, 7, 100) != NordicSession::PairResult::busy ||
        owner->resume() != S::busy || owner->discover(3, 0, 7, 100) != R::busy || starts != 1)
        return 82;
    RadioProbe radio(owner);
    using Link = pairing::Link;
    if (int failure = service_contract(radio.service)) return failure;
    if (!radio.rejects() || !radio.check(0, Link::offline) || !radio.check(1, Link::offline)) return 214;
    auto provider = createControllerProvider(owner, endpoints);
    if (!provider || createControllerProvider(owner, nullptr) || !provider_contract(*provider)) return 97;
    auto binder = android::hardware::getOrCreateCachedBinder(provider.get());
    if (!binder || !binder->localBinder() || !binder->checkSubclass(sensors::IBase::descriptor)) return 98;
    auto& server = *static_cast<android::hidl::base::V1_0::BnHwBase*>(binder.get());
    if (!unsupported_host(server)) return 240;
    Subscriptions subscriptions;
    if (int failure = subscriptions.open(*provider)) return failure;
    {
        auto accepted = [](const sensors::Return<bool>& result) {
            return result.isOk() && bool(result);
        };
        const sensors::hidl_vec<uint8_t> no_samples;
        haptic_probe = {};
        if (accepted(subscriptions.one->setSimpleHaptics(subscriptions.left, 255)) ||
            haptic_probe.calls) return 255;
        if (!accepted(subscriptions.one->setSimpleHaptics(subscriptions.right, 255)) ||
            haptic_probe.calls != 1 || haptic_probe.last != 0x8200ff0e) return 255;
        if (!accepted(subscriptions.two->setSimpleHaptics(subscriptions.left, 255)) ||
            haptic_probe.calls != 2 || haptic_probe.last != 0x8200ff0d) return 255;
        if (!accepted(subscriptions.two->setBufferedHaptics(
                subscriptions.right, 0.25, 255, true, no_samples)) ||
            haptic_probe.calls != 3 || haptic_probe.last != 0x8200ff1e) return 255;
        if (!accepted(subscriptions.two->setBufferedHaptics(
                subscriptions.left, 0.16, 128, false, no_samples)) ||
            haptic_probe.calls != 4 || haptic_probe.last != 0x82008815) return 255;
        if (!accepted(subscriptions.two->setBufferedHaptics(
                subscriptions.left, 0.0, 255, false, no_samples)) ||
            haptic_probe.calls != 5 || haptic_probe.last != 0x82000005) return 255;
        if (!accepted(subscriptions.two->setSimpleHaptics(subscriptions.right, 0)) ||
            haptic_probe.calls != 6 || haptic_probe.last != 0x82000006) return 255;
        for (double duration : {-0.1, 3.2, __builtin_nan(""), __builtin_inf()}) {
            if (accepted(subscriptions.two->setBufferedHaptics(
                    subscriptions.left, duration, 255, false, no_samples)) ||
                haptic_probe.calls != 6) return 255;
        }
        haptic_probe.result = -1;
        if (accepted(subscriptions.two->setSimpleHaptics(subscriptions.right, 255)) ||
            haptic_probe.calls != 7 || haptic_probe.last != 0x8200ff0e) return 255;
        haptic_probe.result = 0;
        const auto before_disable = haptic_probe.calls;
        if (!subscriptions.command(subscriptions.one, 4, subscriptions.right) ||
            haptic_probe.calls != before_disable + 1 ||
            haptic_probe.last != 0x82000006 ||
            accepted(subscriptions.one->setSimpleHaptics(subscriptions.right, 255)) ||
            haptic_probe.calls != before_disable + 1 ||
            !subscriptions.one->enable(subscriptions.right).isOk()) return 255;
    }
    unsigned bound = 3;
    auto connected = [&] {
        unsigned bits = 0, seen = 0, calls = 0;
        auto status = provider->getPairedControllers([&](const ControllerCatalog::List& list) {
            ++calls;
            if (list.size() != unsigned(__builtin_popcount(bound)) || !paired_parcel(server, list)) {
                bits = 4u;
                return;
            }
            for (const auto& item : list) {
                unsigned hand = item.serial[0] == 'L' ? 1 : 2;
                seen |= hand;
                if (item.connected) bits |= hand;
            }
        });
        return status.isOk() && calls == 1 && seen == bound ? bits : 4u;
    };
    VrxReceiverClock before{1, 1, 1}, after{2000000000, 2000000000, 2000000000};
    VrxHandFrame frame{};
    Delivery state{};
    if (owner->startHand(0, before) || owner->startHand(1, before) ||
        owner->read(0, before, frame, state) != kNoSample || connected()) return 83;
    VrxHandFrame right_frame{};
    // Advance one physical ring at a time through the original S1154 stores.
    for (unsigned c : {1u, 0u}) {
        if (write(98, &c, sizeof(c)) != sizeof(c) ||
            owner->read(c, after, frame, state) || state != Delivery::delivered ||
            frame.controller_id != (c ? 0x020000000004ULL : 0x020000000002ULL) ||
            connected() != (c ? 2u : 3u)) return 84;
        if (!radio.check(c, Link::online, int(frame.observation.battery * 10)) ||
            (c && !radio.check(0, Link::offline))) return 215;
        if (int failure = subscriptions.deliver(*owner, c, frame, true)) return failure;
        if (c) {
            if (write(98, &c, sizeof(c)) != sizeof(c) || owner->read(c, after, frame, state) ||
                state != Delivery::unchanged) return 129;
            if (int failure = subscriptions.deliver(*owner, c, frame, false)) return failure;
            right_frame = frame;
        }
        if (owner->read(c, after, frame, state) != kNoSample) return 84;
    }
    if (int failure = subscriptions.retire(*provider, *owner)) return failure;
    const auto prior = owner->stream(0)->cursor.session;
    VrxEdges cancel[2]{};
    if (owner->retireHand(0, prior, cancel[0]) || connected() != 2 || stops ||
        !owner->stream(1) || owner->startHand(0, after) ||
        owner->retireHand(0, prior, cancel[0]) != kOldSession || !owner->stream(0) ||
        owner->read(0, after, frame, state) != kNoSample || connected() != 2) return 89;
    if (!radio.check(0, Link::offline) ||
        !radio.check(1, Link::online, int(right_frame.observation.battery * 10))) return 216;
    if (int failure = subscriptions.pendingInput(*provider, *owner, right_frame)) return failure;
    const auto before_pause = haptic_probe.calls;
    if (owner->pause(cancel) != S::ok || haptic_probe.calls != before_pause + 2 ||
        haptic_probe.last != 0x82000006 ||
        subscriptions.input.availableToRead() || stops != 1 || connected() || owner->stream(0) ||
        owner->read(1, after, frame, state) != kOldSession) return 85;
    if (!radio.check(0, Link::unknown) || !radio.check(1, Link::unknown)) return 217;
    auto rediscover = [&](uint64_t now) {
        if (owner->resume() != S::no_inventory || owner->discover(1, 0, now, 100) != R::invalid ||
            owner->discover(3, 0, now, 100) != R::waiting) return false;
        for (unsigned i = 1; i <= 4; ++i)
            if (owner->poll(now + i) != R::waiting) return false;
        return owner->poll(now + 5) == R::complete;
    };
    if (!rediscover(20) || !subscriptions.rightActive(*owner) || owner->resume() != S::ok || owner->startHand(0, after) ||
        owner->stream(0)->cursor.session <= prior || owner->read(0, after, frame, state) != kNoSample ||
        connected() || owner->pause(cancel) != S::ok) return 86;
    hint = 1;
    if (!rediscover(40) || owner->resume() != S::binding_mismatch || owner->startHand(0, after) != kOldSession ||
        owner->discover(3, 0, 10, 100) != R::busy || connected()) return 87;
    if (owner->pause(cancel) != S::ok || owner->resume() != S::no_inventory) return 90;
    uint64_t tick = 200;
    for (unsigned c : {0u, 1u}) {
        bound = 1u << c;
        hint = c ? 16 : 1;
        if (owner->discover(3, c, ++tick, 100) != R::waiting ||
            owner->poll(++tick) != R::waiting || owner->poll(++tick) != R::waiting ||
            owner->poll(++tick) != R::complete || owner->resume() != S::ok ||
            owner->startHand(c ^ 1, after) != kUnconfirmedBinding ||
            owner->startHand(c, after) || connected()) return 91;
        // Left-only discovery retired the previous right-hand identity.
        // The same right address returning is a different binding.
        if (c && (subscriptions.rightActive(*owner) || !subscriptions.one->enable(subscriptions.right).isOk() ||
                  !subscriptions.rightActive(*owner))) return 125;
        if (write(98, &c, sizeof(c)) != sizeof(c)) return 92;
        after = {after.after_ns + 2000000000, after.boot_ns + 2000000000, after.after_ns + 2000000000};
        if (owner->read(c, after, frame, state) || state != Delivery::delivered ||
            connected() != (1u << c) || owner->pause(cancel) != S::ok || connected()) return 93;
    }
    bound = 0;
    if (owner->discover(3, 0, ++tick, 100) != R::waiting || owner->poll(++tick) != R::complete ||
        owner->resume() != S::unbound || connected()) return 94;
    if (!subscriptions.one->enable(subscriptions.right).isOk() || subscriptions.rightActive(*owner) ||
        !subscriptions.one->dispose().isOk())
        return 126;
    for (unsigned mode = 0; mode <= 3; ++mode) {
        hint = mode == 3 ? 16 : 17;
        if (mode == 1 || mode == 2) {
            tick += 20;
            if (!rediscover(tick)) return 141;
        } else if (mode == 3) {
            tick += 20;
            if (owner->discover(3, 1, tick, 100) != R::waiting ||
                owner->poll(tick + 1) != R::waiting || owner->poll(tick + 2) != R::waiting ||
                owner->poll(tick + 3) != R::complete) return 142;
        }
        LoopProbe probe(subscriptions);
        if (int failure = probe.run(mode, owner, *provider)) return failure;
        if (!mode && owner->pause(cancel) != S::ok) return 143;
    }
    // A real change of binding hands off the same ticket, but issues no
    // command on the streaming thread. No previous binding may be reused.
    for (unsigned mode : {4u, 5u}) {
        tick += 20;
        if (owner->discover(3, 1, tick, 100) != R::waiting ||
            owner->poll(tick + 1) != R::waiting || owner->poll(tick + 2) != R::waiting ||
            owner->poll(tick + 3) != R::complete || write(89, &mode, sizeof(mode)) != sizeof(mode))
            return 244;
        using namespace pairing;
        sp<Channel> channel = new Channel(owner);
        if (mode == 4) {
            sp<LocalCaller> front = new LocalCaller(channel.get());
            sp<IBinder> ticket;
            if (submit(front, {Slot::left, -1, -1, 0, 60000}, ticket)) return 245;
            const auto yield = channel->runReceiver(89, 1'000'000, nullptr);
            sp<LocalCaller> action = new LocalCaller(static_cast<Endpoint*>(ticket->localBinder()));
            Client client;
            pairing::Result state;
            if (!yield.stopped || yield.end != ReceiverReport::End::control ||
                collect(action, state, client) || state != pairing::Result::waiting || client ||
                pairing::cancel(action)) return 246;
            continue;
        }
        FmqConfig config{};
        config.event_handle.setTo(page(94), true);
        config.write_notification = state_mask;
        auto setup = provider->prepareStateStream(subscriptions.state, subscriptions.first, config);
        if (!setup.isOk() || sensors::Result(setup) != sensors::Result::success) return 247;
        auto stream = Subscriptions::get(*provider, subscriptions.first);
        auto result = channel->run(89, 10'000'000, 1'000'000'000, 5'000'000, nullptr);
        VrxPairedControllerInfo first{}, last{};
        if (!stream || result.end != ControlReport::End::stopped ||
            !subscriptions.status.read(&first) || !subscriptions.status.read(&last) ||
            !first.connected || last.connected || first.controller_id != subscriptions.right.value ||
            first.controller_id != last.controller_id || subscriptions.status.availableToRead() ||
            subscriptions.input.availableToRead() || subscriptions.imu.availableToRead() ||
            !stream->dispose().isOk()) return 248;
    }
    if (int failure = pairing_lifecycle(owner, *provider)) return failure;
    owner.reset();
    return starts == 11 && stops == 11 ? 0 : 88;
}

int catalog_transitions(const Sample& left, const Sample& right) {
    VrxDiscovery owner{};
    if (ControllerCatalog::open(owner)) return 50;
    owner.receiver = left.receiver;
    const auto initial = owner;
    auto catalog = ControllerCatalog::open(owner);
    if (!catalog) return 51;
    auto list_matches = [&](unsigned paired, unsigned online) {
        unsigned calls = 0;
        bool match = true;
        catalog->getPairedControllers([&](const ControllerCatalog::List& list) {
            ++calls;
            // Guest captures both the real HIDL header and its referenced
            // payload while the callback owns the array. No filesystem I/O.
            if (write(97, &list, sizeof(list)) != sizeof(list)) match = false;
            unsigned i = 0;
            for (unsigned c = 0; c < 2; ++c) {
                if (!(paired & (1u << c))) continue;
                const auto& sample = c ? right : left;
                VrxPairedControllerInfo expected{};
                const auto req = sample.stream.controls.hand.binding_request;
                if (vrx_paired_identity(&sample.receiver, c, req, &expected)) match = false;
                expected.connected = (online >> c) & 1;
                if (expected.connected) expected.battery_percent = float(sample.frame.observation.battery * 10);
                if (i >= list.size() || std::memcmp(&list[i], &expected, sizeof(expected))) match = false;
                ++i;
            }
            if (i != list.size()) match = false;
        });
        return calls == 1 && match;
    };
    auto post = [&](const Sample& s) {
        return catalog->sample(s.stream, s.frame, s.receiver, 17);
    };
    if (!list_matches(3, 0) || post(right) != Delivery::delivered || !list_matches(3, 2) ||
        post(left) != Delivery::delivered || !list_matches(3, 3)) return 52;
    VrxIdentityRequest next{};
    if (vrx_discover(&owner, 1, 0, &next) || catalog->reconcile(owner) != kUnconfirmedBinding ||
        post(left) != Delivery::bad_sample || !list_matches(3, 3)) return 53;
    const auto pending = owner;
    auto answer = [&](const char* message) {
        return vrx_discover_reply(&owner, next.request, kFreshReply, reinterpret_cast<const uint8_t*>(message),
                                  std::strlen(message), &next);
    };
    if (answer("left/right joyStick bond state:0:1") || next.request ||
        catalog->reconcile(owner) != kBusy || catalog->reconcile(pending) != kStaleInput ||
        post(left) != Delivery::bad_sample || !list_matches(3, 3)) return 54;
    // The owner may coalesce updates and publish only the final response.
    auto direct = ControllerCatalog::open(initial);
    if (!direct || direct->sample(left.stream, left.frame, left.receiver, 17) != Delivery::delivered ||
        direct->reconcile(owner) != kBusy || direct->reconcile(initial) != kStaleInput ||
        direct->sample(left.stream, left.frame, left.receiver, 17) != Delivery::bad_sample ||
        direct->sample(right.stream, right.frame, right.receiver, 17) != Delivery::delivered) return 58;
    if (catalog->disconnect(0, left.frame.generation) != Delivery::delivered ||
        catalog->reconcile(owner) || catalog->reconcile(pending) != kStaleInput ||
        !list_matches(2, 2) || catalog->reconcile(initial) != kStaleInput ||
        post(left) != Delivery::bad_sample || !list_matches(2, 2)) return 55;
    if (catalog->disconnect(1, right.frame.generation) != Delivery::delivered || !list_matches(2, 0) ||
        post(right) != Delivery::out_of_order || vrx_discover(&owner, 2, 1, &next) ||
        answer("left/right joyStick bond state:0:0") || catalog->reconcile(owner) ||
        !list_matches(0, 0)) return 56;
    catalog = ControllerCatalog::open(owner);
    return catalog && list_matches(0, 0) ? 0 : 57;
}

// Use the wrapper's two actual config fields and a temporary native
// handle. The transport releases its copy before the first queue write.
template<class Writer, class QueueDescriptor>
bool prepare(ControllerStreams& streams, std::unique_ptr<Writer> ControllerStreams::* slot,
             const QueueDescriptor& descriptor) {
    FmqConfig config{};
    uint32_t bits[2];
    auto* h = native_handle_create(1, 0);
    if (!h) return false;
    h->data[0] = dup(4);
    config.event_handle.setTo(h, true);
    if (read(8, bits, sizeof(bits)) != sizeof(bits)) return false;
    config.read_notification = bits[0];
    if (Writer::attach(descriptor, config)) return false;
    config.write_notification = bits[1];
    if (!streams.prepare(slot, descriptor, config)) return false;
    const auto* installed = (streams.*slot).get();
    config.write_notification = 0;
    return installed && !streams.prepare(slot, descriptor, config) && (streams.*slot).get() == installed;
}

int state_transitions(Sample left, Sample right, uint32_t* flags, ControllerStreams& streams) {
    auto* h = native_handle_create(1, 0);
    if (!h) return 20;
    h->data[0] = 6;
    StateDescriptor descriptor(2 * sizeof(VrxPairedControllerInfo), h, sizeof(VrxPairedControllerInfo), false);
    StateQueue reader(descriptor, false);
    if (!prepare(streams, &ControllerStreams::state, descriptor)) return 21;
    auto& writer = streams.state;
    if (!reader.isValid() || !writer || reader.getQuantumCount() != 2) return 21;
    auto take_flag = [&]() { return __atomic_exchange_n(flags, 0, __ATOMIC_ACQ_REL) == state_mask; };
    auto post = [&](const Sample& s, unsigned bits) {
        return writer->sample(s.stream, s.frame, s.receiver, bits);
    };
    auto drain = [&](const Sample& s, bool online) {
        VrxPairedControllerInfo info{}, expected{};
        auto channel = s.stream.cursor.channel;
        if (vrx_paired_identity(&s.receiver, channel, s.stream.controls.hand.binding_request, &expected))
            return false;
        expected.connected = online;
        if (online) expected.battery_percent = float(s.frame.observation.battery * 10);
        return reader.read(&info) && !std::memcmp(&info, &expected, sizeof(info));
    };
    const uint64_t gen = right.frame.generation;
    if (post(right, 1) != Delivery::bad_sample || *flags ||
        post(right, 16) != Delivery::notification_pending || !streams.flush() || !take_flag()) return 22;
    if (post(left, 17) != Delivery::delivered || !take_flag()) return 23;
    // A missed disconnect would leave a phantom right controller in CMS.
    if (writer->disconnect(1, gen) != Delivery::queue_full || streams.flush() || *flags ||
        !drain(right, true) || !streams.flush() || !take_flag()) return 24;
    if (post(right, 17) != Delivery::out_of_order ||
        writer->disconnect(1, gen) != Delivery::unchanged || *flags ||
        !drain(left, true) || !drain(right, false)) return 25;
    auto advance = [](Sample& s) {
        auto tick = ++s.stream.cursor.last_tick - s.stream.cursor.offset_ns;
        s.frame.observation.receiver_ns = s.stream.controls.hand.sample_ns = tick;
    };
    advance(left);
    if (post(left, 1) != Delivery::unchanged || *flags) return 26;
    advance(left);
    left.frame.observation.battery = 7;
    if (post(left, 1) != Delivery::delivered || !take_flag() || !drain(left, true)) return 27;
    right.frame.generation = right.stream.cursor.session = right.stream.controls.hand.generation = gen+1;
    if (post(right, 17) != Delivery::delivered || !take_flag() ||
        writer->disconnect(1, gen) != Delivery::out_of_order ||
        writer->disconnect(1, gen+1) != Delivery::delivered || !take_flag() ||
        !drain(right, true) || !drain(right, false)) return 28;
    if (writer->disconnect(0, left.frame.generation) != Delivery::delivered || !take_flag() ||
        !drain(left, false) || reader.availableToRead()) return 29;
    // A fast reconnect during backpressure cannot overwrite a pending
    // disconnect. No explicit resubmission or subsequent sample is needed.
    auto reconnect = [](Sample& s) {
        ++s.frame.generation;
        s.stream.cursor.session = s.stream.controls.hand.generation = s.frame.generation;
    };
    reconnect(left);
    reconnect(right);
    if (post(left, 17) != Delivery::delivered || !take_flag() ||
        post(right, 17) != Delivery::delivered || !take_flag()) return 66;
    auto old = right;
    if (writer->disconnect(1, old.frame.generation) != Delivery::queue_full) return 67;
    reconnect(right);
    right.frame.observation.battery = 5;
    if (post(right, 17) != Delivery::queue_full || post(old, 17) != Delivery::out_of_order ||
        writer->disconnect(1, old.frame.generation) != Delivery::out_of_order || *flags ||
        !drain(left, true) || streams.flush() || !take_flag() || !drain(old, true) ||
        !streams.flush() || !take_flag() || !drain(old, false) || !drain(right, true)) return 68;
    // Both hands are caught up. Leave the last battery change pending,
    // then return to the already announced level before there is space.
    advance(left);
    left.frame.observation.battery = 4;
    if (post(left, 1) != Delivery::delivered || !take_flag()) return 69;
    advance(right);
    right.frame.observation.battery = 3;
    if (post(right, 16) != Delivery::delivered || !take_flag()) return 70;
    auto changed = left;
    advance(changed);
    changed.frame.observation.battery = 1;
    if (post(changed, 1) != Delivery::queue_full) return 71;
    advance(changed);
    changed.frame.observation.battery = 4;
    if (post(changed, 1) != Delivery::unchanged || !drain(left, true) || !drain(right, true) ||
        !streams.flush() || reader.availableToRead() || *flags) return 72;
    return 0;
}

Delivery send(ButtonWriter& writer, const Sample& sample) {
    ButtonMetadata metadata;
    std::memcpy(metadata.bytes, sample.expected.metadata, sizeof(metadata.bytes));
    return writer.send(sample.stream, sample.frame, sample.receiver, metadata);
}
// Two-slot queue, no package or device required. Use the same prepared
// transport as the client test, independently of the main wake counters.
int backpressure(Sample left, Sample right) {
    Subscriptions q;
    FmqConfig config{};
    config.event_handle.setTo(page(94), true);
    config.write_notification = mask;
    ControllerStreams streams;
    if (!streams.prepare(&ControllerStreams::input, q.buttons, config) ||
        q.input.availableToRead()) return 144;
    auto post = [&](Sample& s, float pressure, uint8_t tag) {
        ++s.stream.cursor.last_tick;
        ++s.stream.controls.hand.sample_ns;
        ++s.frame.observation.receiver_ns;
        s.frame.controls.trigger = pressure;
        s.expected.metadata[0] = tag;
        return send(*streams.input, s);
    };
    auto read_one = [&](const Sample& s, float pressure, uint8_t tag) {
        VrxButtonData data{};
        return q.input.read(&data) && data.controller_id == s.frame.controller_id &&
               data.trigger == pressure && data.metadata[0] == tag;
    };
    // The consumer has only observed presses when both final releases
    // arrive. Drain one at a time. No new radio IRQ after the releases.
    using D = Delivery;
    if (post(left, 1, 1) != D::delivered || post(right, 1, 2) != D::delivered ||
        post(left, 0, 3) != D::queue_full || post(right, 0, 4) != D::queue_full ||
        streams.flush() || !read_one(left, 1, 1) || streams.flush() ||
        !read_one(right, 1, 2) || !streams.flush() || !read_one(left, 0, 3) ||
        !read_one(right, 0, 4) || !streams.flush() || q.input.availableToRead()) return 145;
    // A stalled subscriber must not receive a late click once the button
    // was already released. A pending record on the other hand can retire.
    if (post(left, 0, 5) != D::delivered || post(right, 0, 6) != D::delivered ||
        post(right, 1, 7) != D::queue_full) return 146;
    const auto stale = right;
    if (post(right, 0, 8) != D::queue_full || send(*streams.input, stale) != D::out_of_order ||
        post(left, 1, 9) != D::queue_full) return 147;
    streams.input->discard(0);
    if (!read_one(left, 0, 5) || !read_one(right, 0, 6) || !streams.flush() ||
        !read_one(right, 0, 8) || q.input.availableToRead()) return 148;
    return 0;
}

}

int main() {
    if (const int status = haptics_contract()) return status;
    if (const int status = input_encoder_contract()) return status;
    // Resolve the actual S1154 client symbols. No kernel Binder or device IO.
    const auto factory = NordicApi::load();
    if (!factory.memory || !factory.start || !factory.stop || !factory.vibrate) return 95;
    for (unsigned side : {0u, 1u}) {
        struct { uint32_t length, channel; uint64_t address; } header;
        if (read(95, &header, sizeof(header)) != sizeof(header) ||
            header.length || header.channel != side || !header.address) return 99;
        char text[16384];
        encode(side, header.address, text, sizeof(text));
    }
    if (int status = read_inventory()) return status;
    if (int status = receiver_lifecycle()) return status;
    auto* h = native_handle_create(1, 0);
    if (!h) return 1;
    h->data[0] = 3;
    ButtonDescriptor descriptor(2 * sizeof(VrxButtonData), h, sizeof(VrxButtonData), false);
    ButtonQueue reader(descriptor, false);
    auto* flags = static_cast<uint32_t*>(mmap(nullptr, 4096, PROT_READ | PROT_WRITE, MAP_SHARED, 4, 0));
    if (flags == MAP_FAILED || !reader.isValid() || reader.getQuantumCount() != 2) return 2;
    if (ButtonWriter::attach(descriptor, FmqConfig{})) return 3;
    ControllerClients clients;
    if (clients.prepareInputStream(descriptor, nullptr, FmqConfig{}) != ControllerClients::Status::bad_client)
        return 42;
    bool visited = false;
    clients.visit([&](uint64_t, ControllerStreams&) { visited = true; });
    if (visited) return 43;
    ControllerStreams streams;
    if (!prepare(streams, &ControllerStreams::input, descriptor)) return 4;
    auto& writer = streams.input;
    if (!writer) return 4;

    // Leave both hands queued. Force a full-queue retry before every later
    // sample, keeping the previous record for the other hand intact.
    auto* imu_handle = native_handle_create(1, 0);
    if (!imu_handle) return 30;
    imu_handle->data[0] = 7;
    HandImuDescriptor imu_descriptor(2 * sizeof(HandImuData), imu_handle, sizeof(HandImuData), false);
    HandImuQueue imu_reader(imu_descriptor, false);
    if (!prepare(streams, &ControllerStreams::imu, imu_descriptor)) return 31;
    auto& imu = streams.imu;
    if (!imu || !imu_reader.isValid() || imu_reader.getQuantumCount() != 2) return 31;
    HandImuData last_imu[2]{};
    auto drain_imu = [&](unsigned index) {
        HandImuData actual{};
        return imu_reader.read(&actual) && !std::memcmp(&actual, &last_imu[index % 2], sizeof(actual)) &&
               write(1, &actual, sizeof(actual)) == sizeof(actual);
    };

    Sample left{};
    VrxButtonData previous[2]{};
    unsigned count = 0;
    auto drain = [&]() {
        VrxButtonData actual{};
        return reader.read(&actual) &&
               !std::memcmp(&actual, &previous[count % 2], sizeof(actual));
    };
    for (;;) {
        Sample s{};
        const auto n = read(5, &s, sizeof(s));
        if (n == 0) break;
        if (n != sizeof(s) || s.stream.cursor.channel != count % 2) return 5;
        if (count < 2) {
            // Corrupt one provenance field at a time before the first write.
            // None may advance a queue, claim a connection or raise an event.
            auto rejected = [&](const Sample& sample) {
                VrxPairedControllerInfo link{};
                HandImuData data{};
                data.controller_id = sample.frame.controller_id;
                data.capture = data.capture_in_processing_clock = 1;
                const auto buttons_before = reader.availableToRead();
                const auto imu_before = imu_reader.availableToRead();
                return send(*writer, sample) == Delivery::bad_sample &&
                       vrx_paired_live(&sample.receiver, &sample.stream, &sample.frame, 17, &link) != kOk &&
                       imu->send(sample.stream, sample.frame, sample.receiver, sample.frame.generation,
                                 sample.frame.observation.receiver_ns, data) == Delivery::bad_sample &&
                       !*flags && reader.availableToRead() == buttons_before &&
                       imu_reader.availableToRead() == imu_before;
            };
            Sample bad = s;
            bad.stream.controls.hand.retired = 1;
            if (!rejected(bad)) return 60;
            bad = s;
            ++bad.stream.controls.hand.generation;
            if (!rejected(bad)) return 61;
            bad = s;
            bad.stream.controls.hand.address[5] ^= 1;
            if (!rejected(bad)) return 62;
            bad = s;
            bad.stream.controls.owner = count ? kLeft : kRight;
            if (!rejected(bad)) return 63;
            bad = s;
            ++bad.stream.cursor.last_tick;
            if (!rejected(bad)) return 64;
            bad = s;
            bad.receiver.serial[count][0] = 0;
            if (!rejected(bad)) return 65;
        }
        if (!count) left = s;
        if (count == 1) {
            if (int failure = backpressure(left, s)) return failure;
            const int catalog_rc = catalog_transitions(left, s);
            if (catalog_rc) return catalog_rc;
            const int rc = state_transitions(left, s, flags, streams);
            if (rc) return rc;
        }
        if (count >= 2) {
            if (send(*writer, s) != Delivery::queue_full || *flags || !drain()) return 6;
        }
        const auto status = send(*writer, s);
        if (!count) {
            // Both the initial wake and its immediate retry are interrupted.
            if (status != Delivery::notification_pending || *flags != mask ||
                send(*writer, s) != Delivery::out_of_order || !writer->notify()) return 11;
        } else if (status != Delivery::delivered) return 12;
        if (__atomic_exchange_n(flags, 0, __ATOMIC_ACQ_REL) != mask) return 7;
        if (send(*writer, s) != Delivery::out_of_order || !writer->notify() || *flags) return 8;
        // Exercise the transport only. Marker clocks and temperature do not
        // model the controller and must never be used by the hardware provider.
        const auto tick = s.frame.observation.receiver_ns;
        const auto generation = s.frame.generation;
        HandImuData input{};
        input.controller_id = s.frame.controller_id;
        input.capture = 1000 + count / 2;
        input.capture_in_processing_clock = 2000 + count / 2;
        input.temperature = 12.25f;
        input.metadata[0] = count;
        input.tail[11] = 0x5a;
        std::memcpy(input.acceleration, s.frame.observation.accel, sizeof(input.acceleration));
        std::memcpy(input.angular_rate, s.frame.observation.gyro, sizeof(input.angular_rate));
        if (!count) {
            s.frame.control_status = kMalformedSample;
            s.stream.controls.hand.active = 0;
        }
        auto post_imu = [&](const HandImuData& value) {
            return imu->send(s.stream, s.frame, s.receiver, generation, tick, value);
        };
        auto bad = input;
        bad.controller_id ^= 1;
        if (post_imu(bad) != Delivery::bad_sample ||
            imu->send(s.stream, s.frame, s.receiver, generation + 1, tick, input) != Delivery::bad_sample ||
            imu->send(s.stream, s.frame, s.receiver, generation, tick - 1, input) != Delivery::bad_sample)
            return 32;
        bad = input;
        bad.angular_rate[2] = __builtin_nanf("");
        if (post_imu(bad) != Delivery::bad_sample) return 33;
        bad = input;
        bad.capture_in_processing_clock = tick + 1;
        if (post_imu(bad) != Delivery::bad_sample || *flags) return 34;
        if (count >= 2) {
            bad = input;
            --bad.capture;
            if (post_imu(bad) != Delivery::out_of_order) return 35;
            bad = input;
            --bad.capture_in_processing_clock;
            if (post_imu(bad) != Delivery::out_of_order) return 36;
            if (post_imu(input) != Delivery::queue_full || *flags || !drain_imu(count)) return 37;
        }
        const auto sent = post_imu(input);
        if (!count) {
            if (sent != Delivery::notification_pending || *flags != imu_mask ||
                post_imu(input) != Delivery::out_of_order || !imu->notify()) return 38;
        } else if (sent != Delivery::delivered) return 39;
        if (__atomic_exchange_n(flags, 0, __ATOMIC_ACQ_REL) != imu_mask ||
            post_imu(input) != Delivery::out_of_order || *flags) return 40;
        last_imu[count % 2] = input;
        previous[count++ % 2] = s.expected;
    }
    if (!drain_imu(count) || !drain_imu(count + 1) || imu_reader.availableToRead()) return 41;
    if (count < 4 || count % 2 || !drain()) return 9;
    ++count;
    if (!drain() || reader.availableToRead()) return 10;
    munmap(flags, 4096);
    return 0;
}
