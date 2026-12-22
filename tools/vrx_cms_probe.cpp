// Offline Android ARM64 probe for the patched v74 CMS scan path.
// This executable is never installed on a headset.
#include "vrx_management.h"
#include "vrx_pair_client.h"
#include <android/hidl/base/1.0/BpHwBase.h>
#include <android/hidl/manager/1.0/IServiceManager.h>
#include <hidl/HidlBinderSupport.h>
#include <hidl/ServiceManagement.h>
#include <hwbinder/Binder.h>
#include <hwbinder/Parcel.h>
#include <cstdint>
#include <cstring>
#include <dlfcn.h>
#include <new>
#include <unistd.h>
#include <vector>

namespace sensors = ::vendor::oculus::hardware::sensors::V1_0;
namespace pairing = ::vrx::pairing;
namespace hidlbase = ::android::hidl::base::V1_0;
using android::sp;
using android::status_t;
using android::hardware::BHwBinder;
using android::hardware::Parcel;
using TransactCallback = android::hardware::IBinder::TransactCallback;

namespace {
using namespace sensors;
constexpr char kCmsPath[] = "/system_ext/lib64/libcmsservice-headset.so";
constexpr char kScanSymbol[] =
    "_ZN3OVR15TrackingService14ControllerGlue17scanAndPairDeviceERK"
    "N6oculus8internal6remote23ScanAndPairDeviceFilterENSt3__16chrono8duration"
    "IxNS8_5ratioILl1ELl1000EEEEE";
constexpr uintptr_t kScanOffset = 0xa86c8;
constexpr uintptr_t kFactoryOffset = 0x153640;
constexpr uintptr_t kCallSites[] = {0xa8908, 0xa8ee4};

struct RemoteFilter {
    uint8_t prefix[8]{};
    int32_t slot = -1;       // +0x08
    int32_t pad = 0;         // +0x0c
    int64_t address = -1;    // +0x10
    uint8_t serial[24]{};    // +0x18, libc++ basic_string storage
    int32_t model = -1;      // +0x30
    int32_t tail = 0;        // +0x34
};
static_assert(sizeof(RemoteFilter) == 56);
static_assert(offsetof(RemoteFilter, slot) == 0x08);
static_assert(offsetof(RemoteFilter, address) == 0x10);
static_assert(offsetof(RemoteFilter, serial) == 0x18);
static_assert(offsetof(RemoteFilter, model) == 0x30);

struct ProbeState {
    uint32_t radio_calls = 0;
    uint32_t descriptor_calls = 0;
    uint32_t service_transacts = 0;
    uint32_t submits = 0;
    uint32_t cancels = 0;
    uint32_t collects = 0;
    uint32_t scans = 0;
    uint32_t pairs = 0;
    uint32_t unpairs = 0;
    uint32_t enters = 0;
    uint32_t exits = 0;
    uint32_t disposes = 0;
    uint32_t wait_before_pair = 2;
    int32_t link[2] = {int32_t(pairing::Link::unbound), int32_t(pairing::Link::unbound)};
    uint64_t address[2] = {0, 0};
    int32_t expected_slot = -1;
    int32_t expected_model = -1;
    int64_t expected_address = -1;
    uint64_t expected_serial = 0;
    int64_t expected_timeout = 0;
    uint64_t candidate_address = 0x020000000004ULL;
    sp<android::hardware::IBinder> management_binder;
};

ProbeState* g_state = nullptr;

struct FakeTicket final : BHwBinder {
    uint32_t remaining;
    bool collected = false;

    explicit FakeTicket(uint32_t wait) : remaining(wait) {}

    status_t transact(uint32_t code, const Parcel& in, Parcel* out,
                      uint32_t flags, TransactCallback callback) override {
        if (flags || !out) return android::BAD_VALUE;
        const_cast<Parcel&>(in).setDataPosition(0);
        if (!in.enforceInterface(pairing::kTicket)) return android::BAD_VALUE;
        if (code == pairing::kCancel) {
            if (in.dataAvail()) return android::BAD_VALUE;
            ++g_state->cancels;
            if (out->writeInt32(0)) return android::BAD_VALUE;
            if (callback) callback(*out);
            return android::OK;
        }
        if (code != pairing::kCollect || in.dataAvail()) return android::UNKNOWN_TRANSACTION;
        if (collected) return android::INVALID_OPERATION;
        ++g_state->collects;
        int32_t result;
        if (remaining) {
            --remaining;
            result = int32_t(pairing::Result::waiting);
        } else {
            result = int32_t(pairing::Result::paired);
            collected = true;
        }
        if (out->writeInt32(result)) return android::BAD_VALUE;
        if (result == int32_t(pairing::Result::paired)) {
            if (!g_state->management_binder) return android::NO_INIT;
            if (out->writeStrongBinder(g_state->management_binder)) return android::BAD_VALUE;
        }
        if (callback) callback(*out);
        return android::OK;
    }
};

struct FakeService final : BHwBinder {
    status_t transact(uint32_t code, const Parcel& in, Parcel* out,
                      uint32_t flags, TransactCallback callback) override {
        ++g_state->service_transacts;
        if (flags || !out) return android::BAD_VALUE;
        const_cast<Parcel&>(in).setDataPosition(0);
        if (!in.enforceInterface(pairing::kService)) return android::BAD_VALUE;
        if (code == pairing::kRadioState) {
            int32_t slot;
            if (in.readInt32(&slot) || in.dataAvail() || (slot != 0 && slot != 1))
                return android::BAD_VALUE;
            ++g_state->radio_calls;
            if (out->writeInt32(g_state->link[slot]) ||
                out->writeUint64(g_state->address[slot]) ||
                out->writeInt32(g_state->link[slot] == int32_t(pairing::Link::online) ? 75 : -1))
                return android::BAD_VALUE;
            if (callback) callback(*out);
            return android::OK;
        }
        if (code != pairing::kPair) return android::UNKNOWN_TRANSACTION;
        int32_t slot, model;
        int64_t address, timeout;
        uint64_t serial;
        if (in.readInt32(&slot) || in.readInt32(&model) || in.readInt64(&address) ||
            in.readUint64(&serial) || in.readInt64(&timeout) || in.dataAvail())
            return android::BAD_VALUE;
        if (g_state->submits) {
            if (slot != g_state->expected_slot || model != g_state->expected_model ||
                address != g_state->expected_address || serial != g_state->expected_serial ||
                timeout != g_state->expected_timeout) return android::BAD_VALUE;
        } else {
            g_state->expected_slot = slot;
            g_state->expected_model = model;
            g_state->expected_address = address;
            g_state->expected_serial = serial;
            g_state->expected_timeout = timeout;
        }
        ++g_state->submits;
        sp<FakeTicket> ticket = new FakeTicket(g_state->wait_before_pair);
        if (out->writeStrongBinder(ticket)) return android::BAD_VALUE;
        if (callback) callback(*out);
        return android::OK;
    }
};

struct FakeRemoteBase final : hidlbase::BpHwBase {
    using hidlbase::BpHwBase::BpHwBase;
    Return<void> interfaceDescriptor(interfaceDescriptor_cb callback) override {
        ++g_state->descriptor_calls;
        callback(hidl_string(pairing::kService));
        return {};
    }
};

struct FakeManagement final : sensors::IControllerManagementClient {
    Return<void> dispose() override {
        ++g_state->disposes;
        return {};
    }
    Return<void> getAdvertisingControllers(Callback reply) override {
        ++g_state->scans;
        Advertising list;
        sensors::AdvertisingControllerInfo item{};
        item.type = 1;
        item.address.value = g_state->candidate_address;
        static constexpr char kSerial[] = "R0123456789AB";
        std::memcpy(item.serial, kSerial, sizeof(kSerial) - 1);
        item.capabilities = 0x250;
        list.resize(1);
        list[0] = item;
        reply(list);
        return {};
    }
    Return<ManagementResult> pairController(const ControllerAddr& address) override {
        ++g_state->pairs;
        return address.value == g_state->candidate_address
                   ? ManagementResult::success : ManagementResult::error;
    }
    Return<ManagementResult> unpairController(const ControllerAddr&) override {
        ++g_state->unpairs;
        return ManagementResult::error;
    }
    Return<ManagementResult> enterDMM(const ControllerAddr&) override {
        ++g_state->enters;
        return ManagementResult::error;
    }
    Return<ManagementResult> exitDMM(const ControllerAddr&) override {
        ++g_state->exits;
        return ManagementResult::error;
    }
    Return<ManagementResult> updateFirmware(const ControllerAddr&, ControllerType,
                                            const FWUpdateCallbackConfig&) override {
        return ManagementResult::error;
    }
};

struct FakeDirectory final : android::hidl::manager::V1_0::IServiceManager {
    using Name = android::hardware::hidl_string;
    using Notice = android::hidl::manager::V1_0::IServiceNotification;
    template<typename T> using Ret = android::hardware::Return<T>;

    sp<hidlbase::IBase> endpoint;
    unsigned lookups = 0;

    Ret<Transport> getTransport(const Name& type, const Name& instance) override {
        if (type == pairing::kService && instance == pairing::kInstance) return Transport::HWBINDER;
        return Transport::EMPTY;
    }
    Ret<sp<hidlbase::IBase>> get(const Name& type, const Name& instance) override {
        if (type != pairing::kService || instance != pairing::kInstance) return sp<hidlbase::IBase>();
        ++lookups;
        return endpoint;
    }
    Ret<bool> add(const Name&, const sp<hidlbase::IBase>&) override { return false; }
    Ret<void> list(list_cb) override { return {}; }
    Ret<void> listByInterface(const Name&, listByInterface_cb) override { return {}; }
    Ret<bool> registerForNotifications(const Name&, const Name&, const sp<Notice>&) override {
        return false;
    }
    Ret<void> debugDump(debugDump_cb) override { return {}; }
    Ret<void> registerPassthroughClient(const Name&, const Name&) override { return {}; }
};

sp<android::hidl::manager::V1_0::IServiceManager> g_directory;
}  // namespace

namespace android::hardware {
sp<::android::hidl::manager::V1_0::IServiceManager> defaultServiceManager() {
    return g_directory;
}
}  // namespace android::hardware

namespace quest_v74 {
struct alignas(8) Object { uint8_t bytes[24]; };
using Candidates = std::vector<sensors::AdvertisingControllerInfo>;
using Client = sp<sensors::IControllerManagementClient>;
using Status = sensors::ManagementResult;

#define VRX_MANAGER "_ZN3OVR7Sensors11HidlWrapper26ControllerManagementClient"
void destroy(Object*) asm(VRX_MANAGER "D1Ev");
Candidates scan(Object*) asm(VRX_MANAGER "25getAdvertisingControllersEv");
Status pair(Object*, uint64_t) asm(VRX_MANAGER "14pairControllerENS0_14ControllerAddrE");
Status unpair(Object*, uint64_t) asm(VRX_MANAGER "16unpairControllerENS0_14ControllerAddrE");
Status enterDMM(Object*, uint64_t) asm(VRX_MANAGER "8enterDMMENS0_14ControllerAddrE");
Status exitDMM(Object*, uint64_t) asm(VRX_MANAGER "7exitDMMENS0_14ControllerAddrE");
#undef VRX_MANAGER
}  // namespace quest_v74

extern "C" void* vrx_cms_probe_factory(void* factory, const void* filter, int64_t ms);

namespace {
uint32_t instruction(uintptr_t address) {
    return *reinterpret_cast<const uint32_t*>(address);
}

bool branches_to(uint32_t opcode, uintptr_t pc, uintptr_t target) {
    if ((opcode & 0xfc000000u) != 0x94000000u) return false;
    int64_t immediate = int32_t(opcode << 6) >> 4;
    return pc + uintptr_t(immediate) == target;
}

void marker(char value) {
    if (write(3, &value, 1) != 1) _exit(200);
}

int run_scan(void* factory) {
    ProbeState state;
    g_state = &state;
    sp<FakeManagement> management = new FakeManagement;
    state.management_binder =
        android::hardware::getOrCreateCachedBinder(management.get());
    if (!state.management_binder) return 10;

    sp<FakeService> service = new FakeService;
    sp<FakeDirectory> directory = new FakeDirectory;
    directory->endpoint = new FakeRemoteBase(service);
    g_directory = directory;

    RemoteFilter filter;
    filter.slot = 0;
    filter.address = -1;
    filter.model = -1;
    state.wait_before_pair = 2;
    void* object = vrx_cms_probe_factory(factory, &filter, 60000);
    if (!object) return 110;
    if (state.radio_calls != 1 || state.descriptor_calls != 1 ||
        state.service_transacts != 2 || !state.submits) return 111;
    if (state.expected_slot != 0 || state.expected_model != -1 ||
        state.expected_address != -1 || state.expected_serial || state.expected_timeout != 60000)
        return 12;
    if (directory->lookups != 1) return 13;

    if (!quest_v74::scan(static_cast<quest_v74::Object*>(object)).empty()) return 14;
    if (!quest_v74::scan(static_cast<quest_v74::Object*>(object)).empty()) return 15;
    const auto list = quest_v74::scan(static_cast<quest_v74::Object*>(object));
    if (state.collects != 3 || state.scans != 1 || list.size() != 1 ||
        list[0].type != 1 || list[0].address.value != state.candidate_address ||
        list[0].capabilities != 0x250 ||
        std::memcmp(list[0].serial, "R0123456789AB", 13)) return 16;

    if (quest_v74::pair(static_cast<quest_v74::Object*>(object),
                        state.candidate_address ^ 1) != quest_v74::Status::error) return 17;
    if (quest_v74::pair(static_cast<quest_v74::Object*>(object),
                        state.candidate_address) != quest_v74::Status::success) return 18;
    if (quest_v74::unpair(static_cast<quest_v74::Object*>(object),
                          state.candidate_address) != quest_v74::Status::error ||
        state.unpairs || state.pairs != 2) return 19;
    if (quest_v74::enterDMM(static_cast<quest_v74::Object*>(object),
                            state.candidate_address) != quest_v74::Status::error ||
        quest_v74::exitDMM(static_cast<quest_v74::Object*>(object),
                           state.candidate_address) != quest_v74::Status::error ||
        state.enters || state.exits) return 20;
    quest_v74::destroy(static_cast<quest_v74::Object*>(object));
    ::operator delete(object);
    if (state.disposes != 1) return 21;

    // A caller that abandons an unfinished scan must cancel its ticket.
    state = ProbeState{};
    g_state = &state;
    state.management_binder =
        android::hardware::getOrCreateCachedBinder(management.get());
    state.wait_before_pair = 100;
    filter.slot = 1;
    object = vrx_cms_probe_factory(factory, &filter, 15000);
    if (!object || state.submits != 1 || state.expected_slot != 1 ||
        state.expected_timeout != 15000) return 22;
    if (!quest_v74::scan(static_cast<quest_v74::Object*>(object)).empty() ||
        state.cancels) return 23;
    quest_v74::destroy(static_cast<quest_v74::Object*>(object));
    ::operator delete(object);
    if (state.cancels != 1 || state.disposes) return 24;

    // Requests with unsupported constraints are refused before any radio use.
    state = ProbeState{};
    g_state = &state;
    state.management_binder =
        android::hardware::getOrCreateCachedBinder(management.get());
    filter = RemoteFilter{};
    filter.slot = 2;
    if (vrx_cms_probe_factory(factory, &filter, 1000)) return 25;
    filter.slot = 0;
    filter.address = 42;
    if (vrx_cms_probe_factory(factory, &filter, 1000)) return 26;
    filter.address = -1;
    filter.model = 2;
    if (vrx_cms_probe_factory(factory, &filter, 1000)) return 27;
    filter.model = -1;
    filter.serial[0] = 6;  // short libc++ string length 3
    std::memcpy(filter.serial + 1, "VRX", 3);
    if (vrx_cms_probe_factory(factory, &filter, 1000)) return 28;
    filter.serial[0] = 1;  // long-string marker, nonempty size at +8
    filter.serial[8] = 32;
    if (vrx_cms_probe_factory(factory, &filter, 1000)) return 29;
    filter = RemoteFilter{};
    filter.slot = 0;
    if (vrx_cms_probe_factory(factory, &filter, 0)) return 30;
    if (state.submits || state.radio_calls) return 31;

    // An already bound receiver is not overwritten by a new scan.
    state.link[0] = int32_t(pairing::Link::online);
    state.address[0] = 0x020000000004ULL;
    if (vrx_cms_probe_factory(factory, &filter, 1000)) return 32;
    if (state.submits || state.radio_calls != 1) return 33;
    return 0;
}
}  // namespace

int main() {
    void* cms = dlopen(kCmsPath, RTLD_NOW);
    if (!cms) _exit(1);
    marker('C');  // CMS loaded; client must not be opened yet.

    void* scan_symbol = dlsym(cms, kScanSymbol);
    if (!scan_symbol) _exit(2);
    uintptr_t base = reinterpret_cast<uintptr_t>(scan_symbol) - kScanOffset;
    uintptr_t entry = base + kFactoryOffset;
    uintptr_t factory = entry + 12;
    for (size_t i = 0; i < 2; ++i) {
        uintptr_t site = base + kCallSites[i];
        if (!branches_to(instruction(site), site, factory)) _exit(3 + int(i));
    }
    if (dlsym(cms, "vrx_open_scan_v74")) _exit(5);

    int status = run_scan(reinterpret_cast<void*>(factory));
    marker('S');
    if (dlclose(cms)) return 201;
    return status;
}
