#include <android/log.h>
#include <dlfcn.h>
#include <time.h>
#include <unistd.h>

#include <array>
#include <cerrno>
#include <charconv>
#include <cinttypes>
#include <cmath>
#include <cstddef>
#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <optional>

#include "vrx_qvr_head.h"
#include "vrx_tracking_session.h"
#ifdef VRX_QVR_CAMERA_VERIFY
#include <sys/socket.h>
#include <sys/un.h>

#include <atomic>

#include "vrx_qvr_camera.h"
#include "vrx_qvr_camera_factory_calibration.h"
#endif
#ifdef VRX_QVR_BROKER_EXERCISE
#include "vrx_headtracker_broker.h"
#endif
#ifdef VRX_QVR_META_PUBLISH
#include <android/binder_auto_utils.h>
#include <android/binder_ibinder.h>
#include <android/binder_parcel.h>
#include <sys/random.h>
#include <sys/system_properties.h>

#include "vrx_qvr_factory_calibration.h"
#endif
#ifdef VRX_SUPERVISE_HEAD_PUBLISHER
#include <spawn.h>
#include <sys/wait.h>
#endif

namespace {

// VRX 1154 arm64 libqvrservice_client.qti.so, build 55ffd8f81807da11089a4b34c94cb833.
using vrx::QvrClient;
using HeadTrackingSample = vrx::QvrHeadSample;
struct QxrTracker;

constexpr uint32_t tracker_class = 0xff600001;
constexpr uint32_t tracker_version = 0x00010002;
constexpr uint32_t prediction_query = 0x5154490e;
constexpr uint32_t history_query = 0x5154490f;
constexpr uint32_t reference_pose_query = 0x51544912;
// The 1154 Lenovo runtime checks bit 2 before setting positional tracking flags.
constexpr uint16_t position_tracked = 1u << 2;

struct QxrReferencePoseQuery {
    uint32_t type = reference_pose_query;
    void* next = nullptr;
    std::array<float, 4> rotation{};
    std::array<float, 3> position{};
    uint64_t request_time = 0;
    uint16_t valid = 0;
};

struct QxrTrackerFunctions {
    int (*get_pose)(QxrTracker*, void*, uint64_t);
    int (*get_capabilities)(QxrTracker*, uint64_t*);
    void (*unused_before_reference_pose)();
    int (*get_reference_pose)(QxrTracker*, QxrReferencePoseQuery*, uint64_t);
};

struct QxrTracker {
    uint32_t version;
    uint32_t class_id;
    const QxrTrackerFunctions* functions;
};

struct QxrHistoryQuery {
    uint32_t type;
    void* next;
    const HeadTrackingSample* sample;
};

struct QxrPredictionQuery {
    uint32_t type;
    void* next;
    uint64_t header_state;
    std::array<const float*, 4> coefficients;
    std::array<const uint8_t*, 4> flags;
    const uint64_t* time;
};

struct QvrFunctions {
    QvrClient* (*create)();
    void (*release)(QvrClient*);
    void (*status_callback)();
    int (*get_vr_mode)(QvrClient*);
    int (*start_vr_mode)(QvrClient*);
    int (*stop_vr_mode)(QvrClient*);
    int (*get_tracking_mode)(QvrClient*, uint32_t*, uint32_t*);
    int (*set_tracking_mode)(QvrClient*, uint32_t);
    void (*unused_before_get_param[2])();
    int (*get_param)(QvrClient*, const char*, uint32_t*, char*);
    void (*unused_before_head_tracking[2])();
    vrx::ReadQvrHead get_head_tracking_data;
    void (*unused_before_class_handle[22])();
    QxrTracker* (*get_class_handle)(QvrClient*, uint32_t, const char*);
    void (*release_class_handle)(QvrClient*, QxrTracker*);
};

struct QvrApi {
    uint32_t version;
    const QvrFunctions* functions;
};

struct QxrCoreClient {
    void* library;
    const QvrApi* api;
    QvrClient* client;
};

static_assert(offsetof(QvrApi, functions) == 0x8);
static_assert(offsetof(QxrCoreClient, client) == 0x10);
static_assert(offsetof(QvrFunctions, get_vr_mode) == 0x18);
static_assert(offsetof(QvrFunctions, start_vr_mode) == 0x20);
static_assert(offsetof(QvrFunctions, stop_vr_mode) == 0x28);
static_assert(offsetof(QvrFunctions, get_tracking_mode) == 0x30);
static_assert(offsetof(QvrFunctions, set_tracking_mode) == 0x38);
static_assert(offsetof(QvrFunctions, get_param) == 0x50);
static_assert(offsetof(QvrFunctions, get_head_tracking_data) == 0x68);
static_assert(offsetof(QvrFunctions, get_class_handle) == 0x120);
static_assert(offsetof(QvrFunctions, release_class_handle) == 0x128);
static_assert(offsetof(QxrTracker, functions) == 0x8);
static_assert(offsetof(QxrTrackerFunctions, get_reference_pose) == 0x18);
static_assert(offsetof(QxrReferencePoseQuery, rotation) == 0x10);
static_assert(offsetof(QxrReferencePoseQuery, position) == 0x20);
static_assert(offsetof(QxrReferencePoseQuery, request_time) == 0x30);
static_assert(offsetof(QxrReferencePoseQuery, valid) == 0x38);
static_assert(sizeof(QxrReferencePoseQuery) == 0x40);
static_assert(offsetof(QxrHistoryQuery, sample) == 0x10);
static_assert(offsetof(QxrPredictionQuery, coefficients) == 0x18);
static_assert(offsetof(QxrPredictionQuery, flags) == 0x38);
static_assert(offsetof(QxrPredictionQuery, time) == 0x58);

__attribute__((format(printf, 3, 4)))
void Report(bool logcat, int priority, const char* format, ...) {
    va_list arguments;
    va_start(arguments, format);
    if (logcat) {
        __android_log_vprint(priority, "VrxQvrPose", format, arguments);
    } else {
        std::FILE* stream = priority >= ANDROID_LOG_ERROR ? stderr : stdout;
        std::vfprintf(stream, format, arguments);
        std::fputc('\n', stream);
    }
    va_end(arguments);
}

uint64_t ReadClockNs(clockid_t clock) {
    timespec now;
    if (clock_gettime(clock, &now) != 0) {
        return 0;
    }
    return static_cast<uint64_t>(now.tv_sec) * 1000000000 + now.tv_nsec;
}

struct PoseCounts {
    unsigned distinct = 0;
    unsigned positive_quality = 0;
    unsigned nonzero_state = 0;
    unsigned nonzero_position = 0;
    unsigned tracked_position = 0;
    unsigned position_candidates = 0;
};

struct QxrCounts {
    unsigned history_results = 0;
    unsigned same_timestamp = 0;
    unsigned same_timestamp_mismatches = 0;
    unsigned positive_quality = 0;
    unsigned nonzero_state = 0;
    unsigned nonzero_position = 0;
    unsigned tracked_position = 0;
    unsigned prediction_results = 0;
    unsigned nonzero_coefficients = 0;
};

void ReportQxrReferencePose(QxrTracker& tracker, uint64_t qvr_time) {
    if (!tracker.functions->get_reference_pose) {
        return;
    }
    QxrReferencePoseQuery reference;
    const int result = tracker.functions->get_reference_pose(&tracker, &reference, qvr_time);
    const bool usable = result == 0 && reference.valid == 1 && reference.request_time == qvr_time &&
                        vrx::HasFiniteQvrPose(reference.rotation, reference.position);
    if (!usable) {
        Report(true, ANDROID_LOG_INFO, "qxr_reference_pose result=%d valid=%u usable=0 request=%" PRIu64,
               result, static_cast<unsigned>(reference.valid), qvr_time);
        return;
    }
    Report(true, ANDROID_LOG_INFO, "qxr_reference_pose result=0 valid=1 usable=1 request=%" PRIu64
           " rotation=(%.6f,%.6f,%.6f,%.6f) position=(%.6f,%.6f,%.6f)",
           qvr_time, reference.rotation[0], reference.rotation[1], reference.rotation[2], reference.rotation[3],
           reference.position[0], reference.position[1], reference.position[2]);
}

void ReadQxrPose(QxrTracker& tracker, const HeadTrackingSample* legacy, unsigned index,
                 bool report, QxrCounts& counts) {
    QxrHistoryQuery history{history_query, nullptr, nullptr};
    const int history_result = tracker.functions->get_pose(&tracker, &history, 0);
    if (history_result == 0 && history.sample != nullptr) {
        HeadTrackingSample sample;
        std::memcpy(&sample, history.sample, sizeof(sample));
        ++counts.history_results;
        counts.positive_quality += std::isfinite(sample.quality) && sample.quality > 0;
        counts.nonzero_state += sample.tracking_state != 0;
        counts.nonzero_position += sample.position != std::array<float, 3>{};
        counts.tracked_position += (sample.tracking_state & position_tracked) != 0;
        if (legacy && sample.timestamp == legacy->timestamp) {
            ++counts.same_timestamp;
            counts.same_timestamp_mismatches += sample.rotation != legacy->rotation
                || sample.position != legacy->position || sample.tracking_state != legacy->tracking_state
                || sample.warning_flags != legacy->warning_flags || sample.quality != legacy->quality;
        }
        if (report) {
            Report(true, ANDROID_LOG_INFO, "qxr_history sample=%u timestamp=%" PRIu64 " paired_legacy=%" PRIu64
                   " state=0x%04x warnings=0x%04x quality=%.4f rotation=(%.6f,%.6f,%.6f,%.6f) "
                   "position=(%.6f,%.6f,%.6f)", index, sample.timestamp, legacy ? legacy->timestamp : 0,
                   static_cast<unsigned>(sample.tracking_state), static_cast<unsigned>(sample.warning_flags),
                   sample.quality, sample.rotation[0], sample.rotation[1], sample.rotation[2], sample.rotation[3],
                   sample.position[0], sample.position[1], sample.position[2]);
        }
    } else if (report) {
        Report(true, ANDROID_LOG_INFO, "qxr_history sample=%u result=%d has_sample=%d",
               index, history_result, history.sample != nullptr);
    }

    QxrPredictionQuery prediction{};
    prediction.type = prediction_query;
    const int prediction_result = tracker.functions->get_pose(&tracker, &prediction, 0);
    bool nonzero = false;
    if (prediction_result == 0 && prediction.time != nullptr) {
        ++counts.prediction_results;
        // Each array contains six coefficients consumed by Lenovo's PredictDl implementation.
        for (const float* values : prediction.coefficients) {
            if (values != nullptr) {
                for (size_t term = 0; term < 6; ++term) {
                    nonzero |= std::isfinite(values[term]) && values[term] != 0;
                }
            }
        }
        counts.nonzero_coefficients += nonzero;
    }
    if (report) {
        Report(true, ANDROID_LOG_INFO, "qxr_prediction sample=%u result=%d timestamp=%" PRIu64
               " nonzero_coefficients=%d header_state=%" PRIu64, index, prediction_result,
               prediction_result == 0 && prediction.time ? *prediction.time : 0, nonzero, prediction.header_state);
    }
}

PoseCounts SamplePoses(const QvrFunctions& functions, QvrClient* client, bool logcat,
                      unsigned attempts, const char* phase, QxrTracker* tracker = nullptr,
                      std::optional<int64_t> clock_offset = std::nullopt) {
    uint64_t previous_timestamp = 0;
    uint16_t previous_tracking_state = 0;
    PoseCounts counts;
    QxrCounts qxr_counts;
    Report(logcat, ANDROID_LOG_INFO, "pose_phase_begin=%s attempts=%u", phase, attempts);
    for (unsigned index = 0; index < attempts; ++index) {
        HeadTrackingSample sample;
        const int result = vrx::ReadQvrHeadSnapshot(functions.get_head_tracking_data, client, sample);
        const bool periodic_report = !logcat || index < 3 || index % 20 == 0;
        const bool have_sample = result == 0;
        if (!have_sample) {
            if (periodic_report) {
                Report(logcat, ANDROID_LOG_INFO, "sample=%u qvr_result=%d has_sample=0", index, result);
            }
        } else {
            const bool candidate = sample.timestamp > previous_timestamp
                && vrx::HasFiniteQvrPose(sample.rotation, sample.position);
            if (candidate) {
                const bool positive_quality = std::isfinite(sample.quality) && sample.quality > 0;
                const bool nonzero_state = sample.tracking_state != 0;
                const bool nonzero_position = sample.position != std::array<float, 3>{};
                const bool tracked_position = (sample.tracking_state & position_tracked) != 0;
                ++counts.distinct;
                counts.positive_quality += positive_quality;
                counts.nonzero_state += nonzero_state;
                counts.nonzero_position += nonzero_position;
                counts.tracked_position += tracked_position;
                counts.position_candidates += vrx::ValidQvrHead6Dof(sample);
                previous_timestamp = sample.timestamp;
            }
            if (periodic_report || previous_tracking_state != sample.tracking_state
                    || (candidate && counts.distinct <= 3)) {
                const uint64_t monotonic_before = ReadClockNs(CLOCK_MONOTONIC);
                const uint64_t boottime = ReadClockNs(CLOCK_BOOTTIME);
                const uint64_t monotonic_after = ReadClockNs(CLOCK_MONOTONIC);
                Report(logcat, ANDROID_LOG_INFO, "sample=%u timestamp=%" PRIu64 " rotation=(%.6f,%.6f,%.6f,%.6f) "
                       "position=(%.6f,%.6f,%.6f) state=0x%04x warnings=0x%04x quality=%.4f "
                       "monotonic=%" PRIu64 " boottime=%" PRIu64,
                       index, sample.timestamp, sample.rotation[0], sample.rotation[1], sample.rotation[2],
                       sample.rotation[3], sample.position[0], sample.position[1], sample.position[2],
                       static_cast<unsigned>(sample.tracking_state), static_cast<unsigned>(sample.warning_flags),
                       sample.quality, monotonic_after, boottime);
                if (clock_offset && candidate && vrx::ValidQvrHead6Dof(sample)) {
                    const auto pose_monotonic = vrx::QvrTimestampToMonotonic(sample.timestamp, *clock_offset);
                    if (pose_monotonic && *pose_monotonic <= monotonic_before
                            && monotonic_after >= monotonic_before
                            && boottime >= monotonic_after - *pose_monotonic) {
                        // Java elapsedRealtimeNanos uses boottime. Report an interval to retain
                        // the uncertainty from reading the two Android clocks sequentially.
                        Report(logcat, ANDROID_LOG_INFO,
                               "pose_clock phase=%s sample=%u monotonic_ns=%" PRIu64 " boottime_start_ns=%" PRIu64
                               " boottime_end_ns=%" PRIu64,
                               phase, index, *pose_monotonic, boottime - (monotonic_after - *pose_monotonic),
                               boottime - (monotonic_before - *pose_monotonic));
                    }
                }
            }
        }
        if (tracker != nullptr) {
            ReadQxrPose(*tracker, have_sample ? &sample : nullptr, index, periodic_report, qxr_counts);
            if (have_sample && sample.timestamp != 0 && (index % 100 == 0 || index + 1 == attempts ||
                    previous_tracking_state != sample.tracking_state)) {
                ReportQxrReferencePose(*tracker, sample.timestamp);
            }
        }
        if (have_sample) {
            previous_tracking_state = sample.tracking_state;
        }
        usleep(20000);
    }
    Report(logcat, ANDROID_LOG_INFO, "pose_phase_end=%s distinct_samples=%u attempts=%u positive_quality=%u "
           "nonzero_state=%u nonzero_position=%u tracked_position=%u position_candidates=%u",
           phase, counts.distinct, attempts, counts.positive_quality, counts.nonzero_state,
           counts.nonzero_position, counts.tracked_position, counts.position_candidates);
    if (tracker != nullptr) {
        Report(true, ANDROID_LOG_INFO, "qxr_phase_end=%s history_results=%u same_timestamp=%u "
               "same_timestamp_mismatches=%u positive_quality=%u nonzero_state=%u nonzero_position=%u "
               "tracked_position=%u prediction_results=%u nonzero_coefficients=%u", phase, qxr_counts.history_results,
               qxr_counts.same_timestamp, qxr_counts.same_timestamp_mismatches, qxr_counts.positive_quality,
               qxr_counts.nonzero_state, qxr_counts.nonzero_position, qxr_counts.tracked_position,
               qxr_counts.prediction_results, qxr_counts.nonzero_coefficients);
    }
    return counts;
}

std::optional<int64_t> ReportTrackerClock(const QvrFunctions& functions, QvrClient* client, const char* phase) {
    std::array<int64_t, 2> readings{};
    uint64_t tracker_before = 0;
    uint64_t tracker_after = 0;
    size_t index = 0;
    for (const char* name : {"tracker-current-time-ns", "tracker-android-offset-ns"}) {
        std::array<char, 96> value{};
        uint32_t length = value.size();
        const uint64_t before = ReadClockNs(CLOCK_MONOTONIC);
        const int result = functions.get_param(client, name, &length, value.data());
        const uint64_t after = ReadClockNs(CLOCK_MONOTONIC);
        value.back() = '\0';
        Report(true, ANDROID_LOG_INFO, "clock_phase=%s %s result=%d bytes=%" PRIu32 " value=%s "
               "monotonic_before=%" PRIu64 " monotonic_after=%" PRIu64 " boottime=%" PRIu64,
               phase, name, result, length, result == 0 ? value.data() : "", before, after,
               ReadClockNs(CLOCK_BOOTTIME));
        const char* end = value.data() + std::strlen(value.data());
        const auto parse = std::from_chars(value.data(), end, readings[index]);
        if (result != 0 || parse.ec != std::errc{} || parse.ptr != end) {
            return std::nullopt;
        }
        if (index == 0) {
            tracker_before = before;
            tracker_after = after;
        }
        ++index;
    }
    if (readings[0] <= 0 || tracker_before == 0) {
        return std::nullopt;
    }
    const auto monotonic = vrx::QvrTimestampToMonotonic(static_cast<uint64_t>(readings[0]), readings[1]);
    if (!monotonic || *monotonic < tracker_before || *monotonic > tracker_after) {
        return std::nullopt;
    }
    Report(true, ANDROID_LOG_INFO, "clock_phase=%s verified_tracker_offset_ns=%" PRId64, phase, readings[1]);
    return readings[1];
}

void ReportReferenceMode(const QvrFunctions& functions, QvrClient* client) {
    std::array<char, 32> mode{};
    uint32_t length = mode.size();
    const int result = functions.get_param(client, "tracker-6dof-reference-mode", &length, mode.data());
    mode.back() = '\0';
    Report(true, ANDROID_LOG_INFO, "qvr_reference_mode result=%d value=%s",
           result, result == 0 ? mode.data() : "");
}

int ExerciseTracker(const QvrFunctions& functions, QvrClient* client) {
    constexpr uint32_t positional = 2;
    constexpr int stopped = 4;
    if (!functions.get_vr_mode || !functions.get_tracking_mode || !functions.set_tracking_mode
            || !functions.get_param || !functions.start_vr_mode || !functions.stop_vr_mode) {
        Report(true, ANDROID_LOG_ERROR, "qvr_missing_mode_function");
        return 2;
    }
    uint32_t current = 0;
    uint32_t supported = 0;
    const int mode_result = functions.get_tracking_mode(client, &current, &supported);
    const int initial_vr_mode = functions.get_vr_mode(client);
    Report(true, ANDROID_LOG_INFO, "qvr_preflight=1 vr_mode=%d get_tracking=%d tracking=%" PRIu32 " supported=0x%x",
           initial_vr_mode, mode_result, current, static_cast<unsigned>(supported));
    if (mode_result != 0 || !(supported & positional) || initial_vr_mode != stopped) {
        return 5;
    }

    vrx::TrackingDiagnosticSession<QvrFunctions, QvrClient> session(functions, client, current);
    const auto finish = [&session, &functions, client](int result) {
        const bool restored = session.Restore();
        const int vr_mode = functions.get_vr_mode(client);
        uint32_t tracking_mode = 0;
        uint32_t supported = 0;
        const int tracking_result = functions.get_tracking_mode(client, &tracking_mode, &supported);
        const auto& cleanup = session.Cleanup();
        Report(true, restored ? ANDROID_LOG_INFO : ANDROID_LOG_ERROR,
               "qvr_diagnostic_cleanup restored=%d exercise_result=%d vr_mode=%d get_tracking=%d tracking=%" PRIu32
               " stop_attempted=%d stop_result=%d restore_attempted=%d restore_result=%d state_restored=%d"
               " cleanup_vr_mode=%d mode_read_attempted=%d mode_read_result=%d cleanup_tracking=%u",
               restored, result, vr_mode, tracking_result, tracking_mode,
               cleanup.stop_attempted, cleanup.stop_result, cleanup.restore_attempted, cleanup.restore_result,
               cleanup.state_restored, cleanup.vr_mode, cleanup.mode_read_attempted, cleanup.mode_read_result,
               cleanup.tracking_mode);
        return restored ? result : 8;
    };
    const int set_result = session.SelectPositional();
    Report(true, ANDROID_LOG_INFO, "qvr_set_positional=%d", set_result);
    if (set_result != 0) {
        return finish(5);
    }
    const auto idle_clock = ReportTrackerClock(functions, client, "mode-only");
    const PoseCounts without_vr = SamplePoses(functions, client, true, 100, "mode-only", nullptr, idle_clock);
    const int mode_after_set = functions.get_vr_mode(client);
    Report(true, ANDROID_LOG_INFO, "qvr_vr_mode_after_set=%d", mode_after_set);
    if (without_vr.position_candidates >= 2) {
        return finish(0);
    }
    if (mode_after_set != stopped) {
        return finish(5);
    }

    const int start_result = session.Start();
    Report(true, ANDROID_LOG_INFO, "qvr_start_vr=%d vr_mode=%d", start_result, functions.get_vr_mode(client));
    if (start_result != 0) {
        return finish(6);
    }
    const auto active_clock = ReportTrackerClock(functions, client, "vr-active");
    ReportReferenceMode(functions, client);
    const auto release_tracker = [&functions, client](QxrTracker* handle) {
        functions.release_class_handle(client, handle);
    };
    std::unique_ptr<QxrTracker, decltype(release_tracker)> tracker(nullptr, release_tracker);
    if (functions.get_class_handle && functions.release_class_handle) {
        tracker.reset(functions.get_class_handle(client, tracker_class, nullptr));
    }
    QxrTracker* readable_tracker = nullptr;
    if (tracker && tracker->version == tracker_version && tracker->class_id == tracker_class
            && tracker->functions && tracker->functions->get_pose) {
        readable_tracker = tracker.get();
    }
    uint64_t capabilities = 0;
    const int capability_result = readable_tracker && readable_tracker->functions->get_capabilities
        ? readable_tracker->functions->get_capabilities(readable_tracker, &capabilities) : -1;
    Report(true, ANDROID_LOG_INFO, "qxr_class_acquired=%d version=0x%08x capability_result=%d capabilities=0x%" PRIx64,
           readable_tracker != nullptr, tracker ? tracker->version : 0, capability_result, capabilities);
    const PoseCounts active = SamplePoses(functions, client, true, 600, "vr-active", readable_tracker, active_clock);
    tracker.reset();
    return finish(active.position_candidates >= 2 ? 0 : 7);
}

#ifdef VRX_QVR_META_PUBLISH
constexpr char bridge_property[] = "debug.vrx.head_bridge";
#ifdef VRX_START_TRACKING_ON_MOUNT
constexpr char mount_property[] = "sys.vrx.head_mounted";
#endif
constexpr uint64_t sample_max_age_ns = 50'000'000;
constexpr double clock_discontinuity_ns = 250'000;
constexpr uint64_t service_check_ns = 1'000'000'000;
constexpr uint64_t restart_delay_ns = 5'000'000'000;

bool PropertyEnabled(const char* property) {
    char value[PROP_VALUE_MAX]{};
    return __system_property_get(property, value) == 1 && value[0] == '1';
}

std::optional<bool> ReadInteractiveState() {
    // The installed v74 IPowerManager.Stub.Proxy uses transaction 15 for
    // isInteractive(), with a Java exception header followed by a boolean.
    constexpr transaction_code_t is_interactive = 15;
    using CheckService = AIBinder* (*)(const char*);
    static const auto check = reinterpret_cast<CheckService>(dlsym(RTLD_DEFAULT, "AServiceManager_checkService"));
    static AIBinder_Class* const interface = AIBinder_Class_define("android.os.IPowerManager",
        [](void*) -> void* { return nullptr; }, [](void*) {},
        [](AIBinder*, transaction_code_t, const AParcel*, AParcel*) -> binder_status_t {
            return STATUS_UNKNOWN_TRANSACTION;
        });
    static ndk::SpAIBinder power;
    if (!check || !interface) return std::nullopt;
    if (!power.get()) {
        power.set(check("power"));
        if (!power.get() || !AIBinder_associateClass(power.get(), interface)) {
            power.set(nullptr);
            return std::nullopt;
        }
    }
    ndk::ScopedAParcel request;
    ndk::ScopedAParcel reply;
    if (AIBinder_prepareTransaction(power.get(), request.getR()) != STATUS_OK ||
            AIBinder_transact(power.get(), is_interactive, request.getR(), reply.getR(), 0) != STATUS_OK) {
        power.set(nullptr);
        return std::nullopt;
    }
    ndk::ScopedAStatus status;
    bool interactive = false;
    if (AParcel_readStatusHeader(reply.get(), status.getR()) != STATUS_OK || !status.isOk() ||
            AParcel_readBool(reply.get(), &interactive) != STATUS_OK) return std::nullopt;
    return interactive;
}

bool IsInteractive() {
    using Clock = std::chrono::steady_clock;
    static Clock::time_point next_query{};
    static int last_state = -2;
    const auto now = Clock::now();
    if (now >= next_query) {
        const auto interactive = ReadInteractiveState();
        const int state = interactive ? static_cast<int>(*interactive) : -1;
        if (last_state != state) {
            Report(true, state < 0 ? ANDROID_LOG_WARN : ANDROID_LOG_INFO,
                   "head_bridge_interactive state=%d", state);
            last_state = state;
        }
        next_query = now + std::chrono::milliseconds(100);
    }
    return last_state == 1;
}

bool BridgeRequested() {
#ifdef VRX_START_TRACKING_ON_MOUNT
    if (PropertyEnabled(mount_property)) {
        return IsInteractive();
    }
#endif
    return PropertyEnabled(bridge_property) && IsInteractive();
}

#ifdef VRX_SUPERVISE_HEAD_PUBLISHER
int SupervisePublisher(char* executable) {
    char publish[] = "--publish-head";
    char* const worker[] = {executable, publish, nullptr};
    const timespec idle_timeout{1, 0};
    uint32_t serial = 0;
    Report(true, ANDROID_LOG_INFO, "head_bridge_supervisor_ready");
    for (;;) {
        if (!BridgeRequested()) {
            uint32_t observed = serial;
            if (__system_property_wait(nullptr, serial, &observed, &idle_timeout)) {
                serial = observed;
            }
            continue;
        }

        // Use a new process for every attempted session. The Meta Broker can
        // reclaim its exclusive writer when the previous Binder client dies.
        pid_t child = -1;
        const int spawned = posix_spawn(&child, executable, nullptr, nullptr, worker, environ);
        if (spawned != 0) {
            Report(true, ANDROID_LOG_ERROR, "head_bridge_worker_spawn_failed error=%d", spawned);
        } else {
            int status = 0;
            const pid_t waited = TEMP_FAILURE_RETRY(waitpid(child, &status, 0));
            Report(true, ANDROID_LOG_INFO, "head_bridge_worker_finished pid=%d wait=%d status=%d",
                   child, waited, status);
        }
        // A failed camera or Binder start must not cause a tight retry loop.
        // Re-evaluate real demand before starting any new client.
        if (BridgeRequested()) {
            usleep(1000000);
        }
    }
}
#endif

bool IsStageReferenceMode(const QvrFunctions& functions, QvrClient* client) {
    std::array<char, 32> mode{};
    uint32_t length = mode.size();
    return functions.get_param(client, "tracker-6dof-reference-mode", &length, mode.data()) == 0
        && std::memcmp(mode.data(), "stage", sizeof("stage")) == 0;
}

bool ReferenceChanged(const QxrReferencePoseQuery& previous, const QxrReferencePoseQuery& current) {
    // The native reference is a reset marker. Treat q and -q as the same
    // rotation and compare against the epoch origin, not the previous sample.
    double dot = 0;
    double previous_norm = 0;
    double current_norm = 0;
    for (size_t i = 0; i < current.rotation.size(); ++i) {
        dot += previous.rotation[i] * current.rotation[i];
        previous_norm += previous.rotation[i] * previous.rotation[i];
        current_norm += current.rotation[i] * current.rotation[i];
    }
    return std::abs(dot) / std::sqrt(previous_norm * current_norm) < 0.9999996 ||
        std::hypot(current.position[0] - previous.position[0],
                   current.position[1] - previous.position[1],
                   current.position[2] - previous.position[2]) > 0.001;
}

bool StartOdometryEpoch(vrx::QvrMetaFrame& frame) {
    const ssize_t size = TEMP_FAILURE_RETRY(
        getrandom(frame.odometry_id.data(), frame.odometry_id.size(), GRND_NONBLOCK));
    if (size != static_cast<ssize_t>(frame.odometry_id.size())) {
        return false;
    }
    frame.odometry_id[6] = (frame.odometry_id[6] & std::byte{0x0f}) | std::byte{0x40};
    frame.odometry_id[8] = (frame.odometry_id[8] & std::byte{0x3f}) | std::byte{0x80};
    ++frame.tracking_generation;
    return true;
}

int RegisterHeadRegion(vrx::QuestHeadBroker& broker) {
    const int result = broker.Register();
    if (result != 0) {
        return result;
    }
    return broker.WaitForAllocation(std::chrono::milliseconds(1500)) && broker.Ping() ? 0 : -ENXIO;
}

int PublishTracker(const QvrFunctions& functions, QvrClient* client, vrx::QuestHeadBroker& broker) {
    constexpr int stopped = 4;
    constexpr int started = 2;
    constexpr uint32_t positional = 2;
    if (!functions.get_vr_mode || !functions.get_tracking_mode || !functions.set_tracking_mode ||
        !functions.get_param || !functions.start_vr_mode || !functions.stop_vr_mode ||
        !functions.get_class_handle || !functions.release_class_handle) {
        return -ENOSYS;
    }
    uint32_t current = 0;
    uint32_t supported = 0;
    const int initial_mode = functions.get_vr_mode(client);
    if (functions.get_tracking_mode(client, &current, &supported) != 0 ||
        !(supported & positional) || (initial_mode != stopped && initial_mode != started) ||
        (initial_mode == started && current != positional)) {
        return -EBUSY;
    }

    vrx::TrackingDiagnosticSession<QvrFunctions, QvrClient> session(functions, client, current);
    const auto finish = [&](int result) {
        broker.TrackingLost();
        const bool restored = session.Restore();
        const auto& cleanup = session.Cleanup();
        Report(true, restored ? ANDROID_LOG_INFO : ANDROID_LOG_ERROR,
               "head_bridge_stop result=%d restored=%d stop_called=%d stop_result=%d mode=%d tracking=%u",
               result, restored, cleanup.stop_attempted, cleanup.stop_result, cleanup.vr_mode,
               cleanup.tracking_mode);
        return !restored && result == 0 ? -EIO : result;
    };
    if (!BridgeRequested()) {
        return finish(0);
    }
    if (initial_mode == stopped && (session.SelectPositional() != 0 || session.Start() != 0)) {
        return finish(-EIO);
    }

    const auto release_tracker = [&functions, client](QxrTracker* handle) {
        functions.release_class_handle(client, handle);
    };
    std::unique_ptr<QxrTracker, decltype(release_tracker)> tracker(nullptr, release_tracker);
    const auto class_deadline = std::chrono::steady_clock::now() + std::chrono::seconds(3);
    // StartVRMode can finish before the native tracking class is available.
    // Retry an absent handle during startup without accepting an unknown ABI.
    while (BridgeRequested() && std::chrono::steady_clock::now() < class_deadline) {
        tracker.reset(functions.get_class_handle(client, tracker_class, nullptr));
        if (tracker) {
            break;
        }
        usleep(25000);
    }
    if (!BridgeRequested()) {
        tracker.reset();
        return finish(0);
    }
    if (!tracker) {
        return finish(-ETIMEDOUT);
    }
    if (tracker->version != tracker_version || tracker->class_id != tracker_class ||
        !tracker->functions || !tracker->functions->get_reference_pose) {
        tracker.reset();
        return finish(-EPROTO);
    }

    vrx::QvrMetaFrame frame;
    frame.calibration = vrx::factory_head_calibration;
    // The adapter's LOCAL reference and odometry are defined in the same
    // calibrated Lenovo world for the lifetime of this epoch. Neither
    // transform stands in for a floor or Guardian boundary.
    const XrPosef local_identity{{0, 0, 0, 1}, {0, 0, 0}};
    frame.odometry_from_lenovo_world = local_identity;
    frame.reference_from_odometry = local_identity;
    std::optional<QxrReferencePoseQuery> epoch_reference;
    std::optional<int64_t> clock_offset;
    uint64_t next_check = 0;
    uint64_t previous_capture = 0;
    uint64_t last_fresh = 0;
    uint64_t published = 0;
    bool tracking = false;
    int status = -EAGAIN;
    auto lose_tracking = [&] {
        broker.TrackingLost();
        epoch_reference.reset();
        if (tracking) {
            Report(true, ANDROID_LOG_INFO, "head_bridge_lost generation=%u published=%" PRIu64,
                   frame.tracking_generation, published);
            tracking = false;
        }
    };
    const uint64_t start = ReadClockNs(CLOCK_MONOTONIC);
    while (BridgeRequested()) {
        const uint64_t now = ReadClockNs(CLOCK_MONOTONIC);
        if (now >= next_check) {
            if (!broker.Ping() || !IsStageReferenceMode(functions, client) ||
                (functions.get_vr_mode(client) != started && now - start > restart_delay_ns)) {
                status = -ENOTCONN;
                break;
            }
            const auto new_offset = ReportTrackerClock(functions, client, "head-bridge");
            if (!clock_offset || !new_offset ||
                std::abs(static_cast<double>(*new_offset) - static_cast<double>(*clock_offset)) >
                    clock_discontinuity_ns) {
                lose_tracking();
                clock_offset = new_offset;
            }
            Report(true, ANDROID_LOG_INFO, "head_bridge generation=%u tracking=%d published=%" PRIu64 " result=%d",
                   frame.tracking_generation, tracking, published, status);
            next_check = now + service_check_ns;
        }
        HeadTrackingSample sample;
        const int read = vrx::ReadQvrHeadSnapshot(functions.get_head_tracking_data, client, sample);
        const auto captured = clock_offset && read == 0
            ? vrx::QvrTimestampToMonotonic(sample.timestamp, *clock_offset) : std::nullopt;
        const uint64_t received = ReadClockNs(CLOCK_MONOTONIC);
        if (read == -EAGAIN && last_fresh && received - last_fresh <= sample_max_age_ns) {
            usleep(5000);
            continue;
        }
        if (!captured || !vrx::ValidQvrHead6Dof(sample) || sample.quality < frame.calibration->min_pose_quality ||
            received < *captured || received - *captured > sample_max_age_ns) {
            lose_tracking();
        } else if (sample.timestamp != previous_capture || !epoch_reference) {
            if (sample.timestamp < previous_capture) {
                lose_tracking();
            }
            previous_capture = sample.timestamp;
            QxrReferencePoseQuery reference;
            const int reference_result =
                tracker->functions->get_reference_pose(tracker.get(), &reference, sample.timestamp);
            if (reference_result != 0 || reference.valid != 1 || reference.request_time != sample.timestamp ||
                !vrx::HasFiniteQvrPose(reference.rotation, reference.position)) {
                lose_tracking();
            } else {
                if (!epoch_reference || ReferenceChanged(*epoch_reference, reference)) {
                    lose_tracking();
                    if (!StartOdometryEpoch(frame)) {
                        status = -EIO;
                        break;
                    }
                    epoch_reference = reference;
                }
                frame.capture_qvr_ns = sample.timestamp;
                frame.tracker_offset_ns = *clock_offset;
                status = broker.Publish(sample, frame, ReadClockNs(CLOCK_MONOTONIC), sample_max_age_ns);
                if (status == 0) {
                    last_fresh = received;
                    ++published;
                    if (!tracking) {
                        Report(true, ANDROID_LOG_INFO,
                               "head_bridge_first_pose generation=%u capture=%" PRIu64 " quality=%.3f",
                               frame.tracking_generation, *captured, sample.quality);
                        tracking = true;
                    }
                } else if (status != -EAGAIN) {
                    lose_tracking();
                }
            }
        }
        usleep(5000);
    }
    tracker.reset();
    return finish(BridgeRequested() ? status : 0);
}

int ServeHeadTracker(const QvrFunctions& functions, vrx::QuestHeadBroker& broker) {
    const timespec timeout{1, 0};
    uint32_t property_serial = 0;
    auto next_ping = std::chrono::steady_clock::now() + std::chrono::seconds(1);
    for (;;) {
        while (!BridgeRequested()) {
            const auto now = std::chrono::steady_clock::now();
            if (now >= next_ping) {
                if (!broker.Ping()) {
                    return -ENOTCONN;
                }
                next_ping = now + std::chrono::seconds(1);
            }
            uint32_t observed = property_serial;
            if (__system_property_wait(nullptr, property_serial, &observed, &timeout)) {
                property_serial = observed;
            }
        }

        std::unique_ptr<QvrClient, decltype(functions.release)> client(functions.create(), functions.release);
        const int result = client ? PublishTracker(functions, client.get(), broker) : -ENOTCONN;
        client.reset();
        Report(true, result == 0 ? ANDROID_LOG_INFO : ANDROID_LOG_ERROR, "head_bridge_session_end result=%d", result);
        if (!broker.Ping()) {
            return -ENOTCONN;
        }
        if (BridgeRequested()) {
            usleep(1000000);
        }
    }
}
#endif

#ifdef VRX_QVR_CAMERA_VERIFY
bool trace_camera_transport = false;

struct CameraVerification {
    const char* camera_name;
    const vrx::QvrCameraCalibration* pair_sensor = nullptr;
    vrx::QvrCameraLayout layout{};
    std::array<std::vector<uint8_t>, 2> image_planes{};
    uint64_t last_timestamp = 0;
    unsigned frames = 0;
};

void ReadCameraVerificationLayout(vrx::QvrCamera& camera, CameraVerification& verification) {
    const std::string_view name = verification.camera_name;
    const std::string sensor_name = name == "tracking" || name == "ctrl-tracking" ? std::string(name) + "A" : "";
    for (const auto& sensor : vrx::factory_camera_calibration) {
        if (sensor.name == sensor_name) {
            verification.pair_sensor = &sensor;
            break;
        }
    }
    const int status = camera.GetLayout(verification.layout);
    if (status == 0 && verification.pair_sensor) {
        const auto& sensor = *verification.pair_sensor;
        const size_t bytes = size_t{sensor.width} * sensor.height;
        for (auto& plane : verification.image_planes) {
            plane.resize(bytes);
        }
    }
    Report(true, ANDROID_LOG_INFO, "camera_layout name=%s result=%d format=%s arrangement=%s",
           verification.camera_name, status, verification.layout.format.c_str(), verification.layout.arrangement.c_str());
}

int CheckCameraFrame(void* context, const vrx::QvrCameraFrame& frame) noexcept {
    auto& verification = *static_cast<CameraVerification*>(context);
    if (frame.timestamp <= verification.last_timestamp || frame.pixels.size() > 64 * 1024 * 1024) {
        return -EINVAL;
    }
    if (verification.pair_sensor) {
        const int result = vrx::CopyQvrCameraY8(frame, verification.layout, *verification.pair_sensor,
                                              verification.image_planes[0], verification.image_planes[1]);
        if (result != 0) {
            return result;
        }
        uint64_t sums[2]{};
        for (size_t index = 0; index < verification.image_planes.size(); ++index) {
            for (uint8_t pixel : verification.image_planes[index]) {
                sums[index] += pixel;
            }
        }
        Report(true, ANDROID_LOG_INFO, "camera_stereo_planes name=%s width=%u height=%u stride=%u "
               "first_sum=%" PRIu64 " second_sum=%" PRIu64,
               verification.camera_name, verification.pair_sensor->width, verification.pair_sensor->height,
               verification.pair_sensor->width, sums[0], sums[1]);
    }
    Report(true, ANDROID_LOG_INFO, "camera_frame=%d name=%s timestamp=%" PRIu64 " layout=%ux%u bytes=%zu",
           frame.number, verification.camera_name, frame.timestamp, frame.width, frame.height, frame.pixels.size());
    verification.last_timestamp = frame.timestamp;
    ++verification.frames;
    return 0;
}

int VerifyCamera(const char* camera_name, vrx::QvrCamera* companion = nullptr) {
    if (BridgeRequested()) {
        Report(true, ANDROID_LOG_INFO, "camera_verify_skipped_tracking_in_use");
        return 0;
    }
    vrx::QvrCamera camera;
    const int connected = camera.Connect();
    Report(true, ANDROID_LOG_INFO, "camera_connect=%d", connected);
    if (connected != 0) {
        return 1;
    }
    std::vector<std::string> names;
    const int listed = camera.ListCameras(names);
    Report(true, ANDROID_LOG_INFO, "camera_list=%d count=%zu", listed, names.size());
    if (listed != 0) {
        return 1;
    }
    for (const auto& name : names) {
        Report(true, ANDROID_LOG_INFO, "camera_available=%s", name.c_str());
    }
    const int started = camera.Start(camera_name);
    Report(true, ANDROID_LOG_INFO, "camera_start=%d name=%s", started, camera_name);
    if (started != 0) {
        return 1;
    }
    CameraVerification verification{camera_name};
    CameraVerification companion_verification{"ctrl-tracking"};
    ReadCameraVerificationLayout(camera, verification);
    if (companion) {
        ReadCameraVerificationLayout(*companion, companion_verification);
    }
    constexpr unsigned required_frames = 6;
    int frame_result = -EAGAIN;
    int companion_result = 0;
    for (int poll = 0; poll < 100; ++poll) {
        if (BridgeRequested()) {
            break;
        }
        if (verification.frames < required_frames) {
            frame_result = camera.ReadLatest(CheckCameraFrame, &verification);
        }
        if (companion && companion_verification.frames < required_frames) {
            companion_result = companion->ReadLatest(CheckCameraFrame, &companion_verification);
        }
        if (verification.frames == required_frames &&
                (!companion || companion_verification.frames == required_frames)) {
            break;
        }
        usleep(40000);
    }
    const int stopped = camera.Stop();
    Report(true, ANDROID_LOG_INFO, "camera_verify_finished name=%s frames=%u paired_frames=%u last_frame_result=%d "
           "paired_result=%d stop=%d", camera_name, verification.frames, companion_verification.frames,
           frame_result, companion_result, stopped);
    const bool main_ready = verification.frames == required_frames && frame_result == 0;
    const bool companion_ready = !companion || (companion_verification.frames == required_frames && companion_result == 0);
    return main_ready && companion_ready && stopped == 0 ? 0 : 1;
}

int VerifyCameraPair() {
    if (BridgeRequested()) {
        Report(true, ANDROID_LOG_INFO, "camera_verify_skipped_tracking_in_use");
        return 0;
    }
    vrx::QvrCamera sync_master;
    const int connection = sync_master.Connect();
    const int started = connection == 0 ? sync_master.Start("ctrl-tracking") : connection;
    Report(true, ANDROID_LOG_INFO, "camera_sync_master_start=%d", started);
    const int paired = started == 0 ? VerifyCamera("tracking", &sync_master) : 1;
    const int stopped = sync_master.Stop();
    Report(true, ANDROID_LOG_INFO, "camera_sync_master_stop=%d", stopped);
    // Same socket and access policy, but a single native camera rather than a paired stream.
    if (paired != 0 && stopped == 0) {
        VerifyCamera("rgb-left");
    }
    return paired == 0 && stopped == 0 ? 0 : 1;
}
#endif

}  // namespace

#ifdef VRX_QVR_CAMERA_VERIFY
extern "C" ssize_t recvmsg(int fd, struct msghdr* message, int flags) {
    using Receive = ssize_t (*)(int, struct msghdr*, int);
    static const auto receive = reinterpret_cast<Receive>(dlsym(RTLD_NEXT, "recvmsg"));
    if (!receive) {
        errno = ENOSYS;
        return -1;
    }
    const size_t capacity = trace_camera_transport && message && message->msg_control ? message->msg_controllen : 0;
    const ssize_t result = receive(fd, message, flags);
    const int receive_errno = errno;
    if (capacity && result >= 0) {
        sockaddr_un peer{};
        socklen_t peer_length = sizeof(peer);
        if (getpeername(fd, reinterpret_cast<sockaddr*>(&peer), &peer_length) == 0 &&
                peer.sun_family == AF_UNIX &&
                std::strncmp(peer.sun_path, "/dev/socket/qvrservice_vndr_camera", sizeof(peer.sun_path)) == 0) {
            static std::atomic<unsigned> logged{};
            if (logged.fetch_add(1, std::memory_order_relaxed) < 96) {
                bool has_fd = false;
                for (auto* control = CMSG_FIRSTHDR(message); control; control = CMSG_NXTHDR(message, control)) {
                    has_fd |= control->cmsg_level == SOL_SOCKET && control->cmsg_type == SCM_RIGHTS &&
                        control->cmsg_len >= CMSG_LEN(sizeof(int));
                }
                const auto* first = message->msg_iovlen && message->msg_iov[0].iov_len >= 2 && result >= 2
                    ? static_cast<const uint8_t*>(message->msg_iov[0].iov_base) : nullptr;
                int32_t response_status = 0;
                const bool error_reply = first && first[0] == 0xff && first[1] == 4 && result >= 7 &&
                    message->msg_iov[0].iov_len >= 7;
                if (error_reply) {
                    std::memcpy(&response_status, first + 3, sizeof(response_status));
                }
                Report(true, ANDROID_LOG_INFO,
                       "camera_socket_recv fd=%d bytes=%zd control=%zu/%zu has_rights=%d truncated=%d "
                       "response=%02x size=%02x error_reply=%d error=%d", fd, result, message->msg_controllen, capacity,
                       has_fd, (message->msg_flags & MSG_CTRUNC) != 0, first ? first[0] : 0, first ? first[1] : 0,
                       error_reply, response_status);
            }
        }
    }
    errno = receive_errno;
    return result;
}
#endif

int main(int argc, char** argv) {
#ifdef VRX_QVR_CAMERA_VERIFY
    if (argc == 3 && std::strcmp(argv[1], "--verify-camera") == 0) {
        trace_camera_transport = true;
        return VerifyCamera(argv[2]);
    }
    if (argc == 2 && std::strcmp(argv[1], "--verify-camera-pair") == 0) {
        trace_camera_transport = true;
        return VerifyCameraPair();
    }
#endif
#ifdef VRX_SUPERVISE_HEAD_PUBLISHER
    if (argc == 2 && std::strcmp(argv[1], "--supervise-head") == 0) {
        return SupervisePublisher(argv[0]);
    }
#endif
    const bool exercise = argc == 2 && std::strcmp(argv[1], "--exercise-tracker") == 0;
#ifdef VRX_QVR_META_PUBLISH
    const bool publish = argc == 2 && std::strcmp(argv[1], "--publish-head") == 0;
    const bool serve = argc == 2 && std::strcmp(argv[1], "--serve-head") == 0;
#else
    constexpr bool publish = false;
    constexpr bool serve = false;
#endif
    const bool logcat = publish || serve || exercise || (argc == 2 && std::strcmp(argv[1], "--logcat") == 0);
    const bool use_qxr_core = argc == 3 && std::strcmp(argv[1], "--qxr-core") == 0;
    if (argc != 1 && !use_qxr_core && !logcat) {
        std::fprintf(stderr, "usage: %s [--logcat | --exercise-tracker | --qxr-core /path/to/libqxrcoreclient.so]\n",
                     argv[0]);
        return 2;
    }
#ifdef VRX_QVR_META_PUBLISH
    std::optional<vrx::QuestHeadBroker> head_region;
    if (serve) {
        head_region.emplace();
        const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(30);
        int result = RegisterHeadRegion(*head_region);
        while (result == -ENOENT && std::chrono::steady_clock::now() < deadline) {
            usleep(250000);
            result = RegisterHeadRegion(*head_region);
        }
        if (result != 0) {
            Report(true, ANDROID_LOG_ERROR, "head_bridge_registration_failed error=%d", result);
            return 1;
        }
        Report(true, ANDROID_LOG_INFO, "head_bridge_region_ready");
    }
#endif
    const char* library_path = use_qxr_core ? argv[2] : "/vendor/lib64/libqvrservice_client.qti.so";
    void* library = dlopen(library_path, RTLD_NOW | RTLD_LOCAL);
    if (library == nullptr) {
        Report(logcat, ANDROID_LOG_ERROR, "qvr_library_error=%s", dlerror());
        return 1;
    }
    const auto close_library = [](void* handle) { dlclose(handle); };
    const std::unique_ptr<void, decltype(close_library)> library_handle(library, close_library);
    const auto free_helper = [](QxrCoreClient* helper) { std::free(helper); };
    std::unique_ptr<QxrCoreClient, decltype(free_helper)> qxr_core(nullptr, free_helper);
    const QvrApi* api = nullptr;
    if (use_qxr_core) {
        using Create = QxrCoreClient* (*)(void*, void*, const char*);
        const auto create = reinterpret_cast<Create>(
            dlsym(library, "_Z20QXRCoreClient_CreateP7_JavaVMP8_jobjectPKc"));
        if (!create) {
            std::fprintf(stderr, "qxr_core_missing_factory\n");
            return 2;
        }
        // The vendor client uses the native service manager route for the literal "none".
        qxr_core.reset(create(nullptr, nullptr, "none"));
        if (!qxr_core) {
            std::fprintf(stderr, "qxr_core_connect_failed\n");
            return 3;
        }
        api = qxr_core->api;
    } else {
        using GetApi = const QvrApi* (*)();
        const auto get_api = reinterpret_cast<GetApi>(dlsym(library, "getQvrServiceClientInstance"));
        api = get_api == nullptr ? nullptr : get_api();
    }
    if (api == nullptr || api->version != 8 || api->functions == nullptr) {
        Report(logcat, ANDROID_LOG_ERROR, "qvr_unsupported_api=%" PRIu32, api == nullptr ? 0 : api->version);
        return 2;
    }
    const QvrFunctions& functions = *api->functions;
    if ((!use_qxr_core && !functions.create) || !functions.release || !functions.get_head_tracking_data) {
        Report(logcat, ANDROID_LOG_ERROR, "qvr_missing_function");
        return 2;
    }
#ifdef VRX_QVR_META_PUBLISH
    if (serve) {
        const int result = ServeHeadTracker(functions, *head_region);
        Report(true, ANDROID_LOG_ERROR, "head_bridge_service_exit result=%d", result);
        return 1;
    }
#endif
    const std::unique_ptr<QvrClient, decltype(functions.release)> client(
        use_qxr_core ? qxr_core->client : functions.create(), functions.release);
    if (!client) {
        Report(logcat, ANDROID_LOG_ERROR, "qvr_connect_failed");
        return 3;
    }
    Report(logcat, ANDROID_LOG_INFO, "qvr_client_connected version=%" PRIu32, api->version);

#ifdef VRX_QVR_META_PUBLISH
    if (publish) {
        vrx::QuestHeadBroker broker;
        const int registration = RegisterHeadRegion(broker);
        const int result = registration == 0 ? PublishTracker(functions, client.get(), broker) : registration;
        Report(true, result == 0 ? ANDROID_LOG_INFO : ANDROID_LOG_ERROR, "head_bridge_exit result=%d", result);
        return result == 0 ? 0 : 1;
    }
#endif
    if (exercise) {
#ifdef VRX_QVR_BROKER_EXERCISE
        vrx::QuestHeadBroker broker;
        const int registration = broker.Register();
        const bool mapped = registration == 0 && broker.WaitForAllocation(std::chrono::milliseconds(1500));
        const bool alive = mapped && broker.Ping();
        Report(true, alive ? ANDROID_LOG_INFO : ANDROID_LOG_ERROR,
               "qvr_meta_bridge registration=%d mapped=%d alive=%d", registration, mapped, alive);
        if (!alive) {
            return 9;
        }
        const int result = ExerciseTracker(functions, client.get());
        Report(true, ANDROID_LOG_INFO, "qvr_meta_bridge_end broker_alive=%d exercise_result=%d",
               broker.Ping(), result);
        return result;
#else
        return ExerciseTracker(functions, client.get());
#endif
    }
    auto passive_clock = std::optional<int64_t>{};
    if (logcat && functions.get_param) {
        ReportReferenceMode(functions, client.get());
        passive_clock = ReportTrackerClock(functions, client.get(), "passive");
    }
    const PoseCounts passive = SamplePoses(functions, client.get(), logcat, logcat ? 240 : 40, "passive",
                                        nullptr, passive_clock);
    return passive.distinct >= 2 ? 0 : 4;
}
