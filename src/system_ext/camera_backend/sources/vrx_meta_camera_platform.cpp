#include "vrx_meta_camera_platform.h"
#include "vrx_meta_camera_calibration.h"
#include "vrx_meta_color_endpoint.h"
#include "vrx_native_camera_limits.h"

#include <android/log.h>
#include <algorithm>
#include <atomic>
#include <hidl/HidlBinderSupport.h>
#include <cerrno>
#include <chrono>
#include <cmath>
#include <cstring>
#include <limits>
#include <new>
#include <set>
#include <string_view>
#include <sys/system_properties.h>
#include <thread>

namespace vrx {
namespace {
constexpr char tag[] = "VrxMetaCameraPlatform";
constexpr double kVrx1154UnityGainIso = 100.0;
constexpr std::array<const char*, 4> kSeacliffTrackingNames{
    "Glacier Left", "Glacier Right", "Canyon Left", "Canyon Right"};
constexpr std::array<std::string_view, 4> kSeacliffCalibrationLabels{"cam0", "cam1", "cam2", "cam3"};

bool ValidName(const std::string& value) {
    return !value.empty() && value.find('\0') == std::string::npos;
}

bool IsVrx1154(const MetaCameraFmqSourceConfig& source) {
    char fingerprint[PROP_VALUE_MAX]{};
    __system_property_get("ro.vendor.build.fingerprint", fingerprint);
    return std::string_view(fingerprint) == "Lenovo/kona:11/RKQ1.231213.001/1154:user/release-keys" &&
        source.width == 640 && source.height == 480;
}

bool UsesVrx1154Iot(const VrxMetaCameraSystem& system, bool vrx1154) {
    return vrx1154 && !system.endpoint.source.map_frame && system.name == "worldTracking" &&
        std::find(system.purposes.begin(), system.purposes.end(), "iot") != system.purposes.end() &&
        std::all_of(system.purposes.begin(), system.purposes.end(), [](const auto& purpose) {
            return std::find(kVrxWorldPurposes.begin(), kVrxWorldPurposes.end(), purpose) !=
                   kVrxWorldPurposes.end();
        });
}

int AppendVrx1154ColorCatalog(std::string_view world, std::string& output) {
    constexpr std::string_view color =
        R"("color":{"niceEnabled":false,"configurations":{"default":{"frameRateVariant":"utility","frameRateMultiplier":0.5,"slots":[{"label":"default","cameraIds":[4,5]}]}},"modes":[{"name":"default","configuration":"default","purposes":[{"name":"passthrough","slots":[0]}],"controlPurposes":[],"capabilities":{},"frameTags":[0],"fidelities":[]}]})";
    if (world.size() < 2 || world.substr(world.size() - 2) != "}}")
        return -EPROTO;
    std::string ready;
    ready.reserve(world.size() + color.size() + 1);
    ready.append(world.data(), world.size() - 2);
    ready += ',';
    ready.append(color.data(), color.size());
    ready += "}}";
    output = std::move(ready);
    return 0;
}

int BindVrx1154IotIdentities(VrxMetaCameraSystem& system) {
    auto& streams = system.endpoint.source.streams;
    if (streams.size() != 2 || streams[0].native_stream != "tracking" ||
            streams[1].native_stream != "ctrl-tracking") return -ENODEV;
    // The factory headset transform puts the A lenses to the wearer's left
    // and the B lenses to the right. The tracking pair faces forward, while
    // ctrl-tracking looks farther outward. The v74 firmware uses ERS 0/1 for
    // the forward Glacier pair (also selected by mr_monochrome), and ERS 2/3
    // for the Canyon pair, in left/right order.
    constexpr std::array<std::array<uint32_t, 2>, 2> ids{{{0, 1}, {2, 3}}};
    for (size_t i = 0; i < streams.size(); ++i) {
        auto& stream = streams[i];
        if (stream.ers_camera_ids != std::array<uint32_t, 2>{} &&
                stream.ers_camera_ids != ids[i]) return -EPROTO;
        stream.ers_camera_ids = ids[i];
        for (size_t eye = 0; eye < ids[i].size(); ++eye) {
            auto& binding = system.factory_calibration.cameras[i * ids[i].size() + eye];
            const auto label = kSeacliffCalibrationLabels[ids[i][eye]];
            if (!binding.meta_label.empty() && binding.meta_label != label) return -EPROTO;
            if (!binding.device_minus_camera_time_s) return -ENODATA;
            const double alignment_ns = std::round(*binding.device_minus_camera_time_s * 1e9);
            if (!std::isfinite(alignment_ns) || alignment_ns < -0x1p63 || alignment_ns >= 0x1p63)
                return -ERANGE;
            binding.meta_label = label;
            stream.host_capture_alignment_ns[eye] = static_cast<int64_t>(alignment_ns);
            // v74's legacy tracking calibration loader drops the per-lens
            // offset. Publish already aligned timestamps and advertise their
            // residual offset, so other readers don't apply it a second time.
            binding.device_minus_camera_time_s = 0.0;
        }
        __android_log_print(ANDROID_LOG_INFO, tag,
            "worldTracking/iot native_stream=%s left_ers=%u right_ers=%u alignment_ns=%lld,%lld",
            stream.native_stream.c_str(), ids[i][0], ids[i][1],
            static_cast<long long>(stream.host_capture_alignment_ns[0]),
            static_cast<long long>(stream.host_capture_alignment_ns[1]));
    }
    return 0;
}

int MapVrx1154IotFrames(std::span<const MetaCameraCapturedPair> frames,
                       uint64_t max_capture_spread_ns, uint8_t mask, MetaCameraFrameSetMapping& mapping) {
    if (frames.empty() || frames.size() > 2) return -EPROTO;
    std::array<uint64_t, 4> midpoints{};
    bool fixed_pulse = false;
    for (size_t i = 0; i < static_cast<size_t>(frames.size()); ++i) {
        const auto& pair = frames[i];
        if (pair.lease.native_frame < 0) return -EPROTO;
        const auto& metadata = pair.lease.native_metadata;
        if (!pair.capture_processing_ns || !pair.secondary_capture_processing_ns ||
                !metadata.primary_sensitivity_iso || *metadata.primary_sensitivity_iso <= 0 ||
                !pair.timing.exposure_duration_ns ||
                !pair.timing.exposure_midpoint_native_ns || !metadata.secondary_timestamp ||
                !metadata.secondary_exposure || !metadata.secondary_exposure->duration_ns)
            return -ENODATA;
        const auto& sample = *metadata.secondary_exposure;
        if (sample.sensitivity_iso <= 0) return -ENODATA;
        const bool pulse = VrxFixedPulse(sample.duration_ns, sample.sensitivity_iso);
        // All four actual sensor exposures must agree. A switch in the
        // middle of a stereo pair must not label ambient pixels as LEDs.
        if (pulse != VrxFixedPulse(pair.timing.exposure_duration_ns, *metadata.primary_sensitivity_iso) ||
                (i && pulse != fixed_pulse)) return -EAGAIN;
        fixed_pulse = pulse;
        const uint64_t half_duration = sample.duration_ns / 2;
        if (*metadata.secondary_timestamp > std::numeric_limits<uint64_t>::max() - half_duration)
            return -EOVERFLOW;
        midpoints[2 * i] = pair.timing.exposure_midpoint_native_ns;
        midpoints[2 * i + 1] = *metadata.secondary_timestamp + half_duration;
    }
    const auto [earliest, latest] = std::minmax_element(midpoints.begin(), midpoints.begin() + frames.size() * 2);
    if (*latest - *earliest >= max_capture_spread_ns) return -EAGAIN;
    const int slot = VrxExposureSlot(mask, frames[0].lease.native_frame, fixed_pulse);
    if (slot < 0) return -ENOMSG;
    // Type 10 is the common generic type written by the original Syncboss
    // v2 producer; the actual slot is a separate field in the FrameSet.
    MetaCameraFrameSetMapping ready{};
    ready.slot_index = static_cast<uint8_t>(slot);
    ready.frame_type = 10;
    ready.frame_tag = kVrxFrameTags[slot];
    mapping = std::move(ready);
    return 0;
}

void BindWorldPurpose(MetaCameraEndpointConfig& endpoint, std::string_view purpose) {
    endpoint.world_purpose = purpose;
    // Copies of the IOT endpoint also serve object, hand and MR clients.
    // Only head tracking needs continuous four-camera publication.
    endpoint.source.watch_iot_progress = purpose == "iot";
    endpoint.source.map_frame = [mux = endpoint.world_mux,
                                 window = endpoint.source.max_start_delta_ns, mask = VrxSlotMask(purpose),
                                 mono = purpose == "mr_monochrome"](
            std::span<const MetaCameraCapturedPair> frames, MetaCameraFrameSetMapping& mapping) {
        const int status = MapVrx1154IotFrames(frames, window, mask, mapping);
        if (!status) {
            if (!mux) return -ENODEV;
            const uint32_t word = mux->active.load();
            mapping.mode_index = static_cast<uint8_t>(word);
            mapping.mode_sequence_id = static_cast<uint16_t>(word >> 8);
            mapping.mr_exposure_center = mono;
        }
        return status;
    };
}

int EncodeVrx1154IotExposure(const MetaExposureGainRequest& request,
                             std::span<QvrNativeExposureGain> output) {
    std::array<QvrNativeExposureGain, 2> native{};
    if (output.size() != native.size() || request.count != native.size() * 2) return -EINVAL;
    for (size_t i = 0; i < native.size(); ++i) {
        for (size_t eye = 0; eye < 2; ++eye) {
            const auto& requested = request.cameras[2 * i + eye];
            const double exposure_ns = std::round(requested.duration * 1e9);
            const double sensitivity_iso = std::round(requested.gain * kVrx1154UnityGainIso);
            if (!std::isfinite(exposure_ns) || exposure_ns < 1 ||
                    exposure_ns > std::numeric_limits<uint32_t>::max() ||
                    !std::isfinite(sensitivity_iso) || sensitivity_iso < 1 ||
                    sensitivity_iso > std::numeric_limits<int32_t>::max()) return -ERANGE;
            const QvrNativeExposureGain setting{static_cast<uint64_t>(exposure_ns),
                                                static_cast<int32_t>(sensitivity_iso)};
            // This SDK entry accepts one control for the native stereo
            // device. Reject requests that would need per-lens controls.
            if (eye && (setting.exposure != native[i].exposure ||
                        setting.gain != native[i].gain)) return -ENOTSUP;
            native[i] = setting;
        }
    }
    std::copy(native.begin(), native.end(), output.begin());
    return 0;
}

int BindVrx1154IotConfiguration(VrxMetaCameraSystem& system) {
    auto& endpoint = system.endpoint;
    if (endpoint.read_configuration) return 0;
    if (!system.native_y8_orientations || !endpoint.native_frame_rate_hz.value_or(0)) return -ENODATA;
    const auto orientations = *system.native_y8_orientations;
    if (!std::all_of(orientations.begin(), orientations.end(), IsV74PhysicalCameraOrientation))
        return -ERANGE;
    NativeCameraLimits cameras[4]{};
    const int read = ReadVrxTrackingCameraLimits(cameras);
    if (read) return read;
    if (system.factory_calibration.device_class == "FromFile") {
        for (size_t i = 0; i < std::size(cameras); ++i) {
            if (cameras[i].pixel_mm <= 0) return -ENODATA;
            system.factory_calibration.pixel_mm[i] = cameras[i].pixel_mm;
        }
    }
    const uint64_t frame_period_ns = 1'000'000'000ull / *endpoint.native_frame_rate_hz;
    std::array<NativeCameraLimits, 2> pairs{};
    for (size_t i = 0; i < pairs.size(); ++i) {
        const auto& left = cameras[2 * i];
        const auto& right = cameras[2 * i + 1];
        auto& common = pairs[i];
        common = {std::max(left.min_exposure_ns, right.min_exposure_ns),
                  std::min({left.max_exposure_ns, right.max_exposure_ns, frame_period_ns}),
                  std::max(left.min_iso, right.min_iso), std::min(left.max_iso, right.max_iso),
                  0};
        if (common.min_exposure_ns > common.max_exposure_ns || common.min_iso > common.max_iso)
            return -ERANGE;
    }
    endpoint.read_configuration = [pairs, orientations](
            const MetaCameraFmqSourceConfig& source, std::span<const MetaCameraImageLayout> layouts,
            meta::CameraStreamConfiguration& output) {
        const size_t lens_count = layouts.size();
        if (source.streams.empty() || source.streams.size() > pairs.size() ||
                lens_count != 2 * source.streams.size())
            return -EPROTO;
        meta::CameraStreamConfiguration ready{};
        ready.cameras.resize(lens_count);
        for (size_t i = 0; i < lens_count; ++i) {
            const auto& layout = layouts[i];
            const auto& limits = pairs[i / 2];
            auto& camera = ready.cameras[i];
            camera = {};
            camera.camera_id = source.streams[i / 2].ers_camera_ids[i % 2];
            camera.stream_type = source.stream_type;
            camera.width = layout.width;
            camera.height = layout.height;
            camera.stride = layout.stride;
            camera.format = layout.format;
            camera.orientation = orientations[i];
            camera.exposure_range = {limits.min_exposure_ns * 1e-9, limits.max_exposure_ns * 1e-9, 0};
            camera.gain_range = {limits.min_iso / kVrx1154UnityGainIso,
                                 limits.max_iso / kVrx1154UnityGainIso, 0};
            camera.scale = 1.0; // Native Y8 pixels are published without rescaling.
            camera.tail[0] = std::byte{1}; // v74's Y8 configuration record.
        }
        output = std::move(ready);
        return 0;
    };
    if (!endpoint.encode_exposure_gain) {
        endpoint.encode_exposure_gain = [pairs](const MetaExposureGainRequest& request,
                                                 std::span<QvrNativeExposureGain> output) {
            std::array<QvrNativeExposureGain, 2> native{};
            if (output.size() != native.size()) return -EINVAL;
            const int result = EncodeVrx1154IotExposure(request, native);
            if (result) return result;
            for (size_t i = 0; i < pairs.size(); ++i) {
                const auto& limits = pairs[i];
                const auto& setting = native[i];
                const auto iso = static_cast<uint32_t>(setting.gain);
                if (setting.exposure < limits.min_exposure_ns || setting.exposure > limits.max_exposure_ns ||
                        iso < limits.min_iso || iso > limits.max_iso) return -ERANGE;
            }
            std::copy(native.begin(), native.end(), output.begin());
            return 0;
        };
    }
    return 0;
}

int BindVrx1154TrackingCamera(VrxMetaCameraSystem& system,
                             std::span<const QvrCameraCalibrationBatch> calibration, bool iot) {
    auto& source = system.endpoint.source;
    for (size_t i = 0; i < source.streams.size(); ++i) {
        auto& stream = source.streams[i];
        const std::string_view name = stream.native_stream;
        const auto& lenses = system.factory_calibration.cameras;
        if (name != "tracking" && name != "ctrl-tracking") continue;
        // The serializer already matched these names to the acquired SDK
        // records. The 1154 QVR boot log identifies these pairs as OV7251.
        const bool known_lenses = name == "tracking"
            ? lenses[2 * i].native_sensor == "trackingA" && lenses[2 * i + 1].native_sensor == "trackingB"
            : lenses[2 * i].native_sensor == "ctrl-trackingA" && lenses[2 * i + 1].native_sensor == "ctrl-trackingB";
        if (!known_lenses) continue;
        // 1154 CSID publishes SOF_BOOT_TS (event 2). CamX passes it to the
        // shutter callback, or uses CLOCK_BOOTTIME if it was absent. QVR
        // preserves the resulting capture timestamp in each physical frame.
        if (stream.timestamp_source != QvrCameraTimestampSource::unknown &&
                stream.timestamp_source != QvrCameraTimestampSource::boottime) {
            __android_log_print(ANDROID_LOG_ERROR, tag,
                "1154 stream=%s requires the native BOOTTIME clock", stream.native_stream.c_str());
            return -EPROTO;
        }
        stream.timestamp_source = QvrCameraTimestampSource::boottime;
        stream.tracking_clock = MetaTrackingClock::host_monotonic;
        const auto& measured = calibration[i].primary_readout;
        if (measured && (measured->sensor_skew_ns || measured->output_skew_ns)) {
            __android_log_print(ANDROID_LOG_ERROR, tag,
                "1154 OV7251 stream=%s reported nonzero rolling shutter", stream.native_stream.c_str());
            return -EPROTO;
        }
        // This stock tuning has Iso100Gain=1.0. Both measured sensitivities
        // still come independently from the acquired frame.
        stream.global_shutter = MetaCameraGlobalShutter{kVrx1154UnityGainIso};
        __android_log_print(ANDROID_LOG_INFO, tag,
            "1154 OV7251 stream=%s BOOTTIME, host tracking clock, global shutter, unity gain ISO=100",
            stream.native_stream.c_str());
    }
    if (iot) {
        if (source.streams[0].tracking_clock != MetaTrackingClock::host_monotonic ||
                source.streams[1].tracking_clock != MetaTrackingClock::host_monotonic)
            return -ENODEV;
        // Both native tracking devices request stereo_sync_align_mid_exp in
        // trinity.txt. Publish each calibrated center with its measured
        // exposure duration. Avoid mixing a midpoint match with SOF output.
        source.align_exposure_midpoints = true;
        constexpr uint64_t kMaxCaptureSpreadNs = 1'000'000;
        if (!source.max_start_delta_ns) source.max_start_delta_ns = kMaxCaptureSpreadNs;
        if (source.max_start_delta_ns > kMaxCaptureSpreadNs) return -ERANGE;
        system.endpoint.world_mux = std::make_shared<WorldMux>();
        BindWorldPurpose(system.endpoint, "iot");
        const int configured = BindVrx1154IotConfiguration(system);
        if (configured) {
            __android_log_print(ANDROID_LOG_ERROR, tag, "native iot camera configuration result=%d", configured);
            return configured;
        }
        if (!system.endpoint.encode_exposure_gain) {
            system.endpoint.encode_exposure_gain = EncodeVrx1154IotExposure;
        }
        __android_log_print(ANDROID_LOG_INFO, tag,
            "worldTracking/iot v74 mode=0 slots=0,2 tracking capture_window_ns=%llu",
            static_cast<unsigned long long>(source.max_start_delta_ns));
    }
    return 0;
}

class VrxCameraBackend final : public MetaCameraProviderBackend {
public:
    explicit VrxCameraBackend(VrxMetaCameraPlatform platform) : platform_(std::move(platform)) {}

    int Initialize() {
        if (platform_.systems.empty() || !platform_.raw_image_mode || !platform_.channels) return -ENODATA;
        const int connected = discovery_.Connect(platform_.connection);
        if (connected) {
            __android_log_print(ANDROID_LOG_ERROR, tag, "native connect=%d loader=%s",
                connected, discovery_.LibraryError().c_str());
            return connected;
        }
        std::vector<std::string> native_names;
        const int listed = discovery_.ListCameras(native_names);
        if (listed) {
            __android_log_print(ANDROID_LOG_ERROR, tag, "native enumeration result=%d", listed);
            return listed;
        }
        std::set<uint32_t> calibration_ids;
        std::set<std::string> system_names;
        std::set<uint32_t> frame_types;
        std::array<QvrCameraCalibrationBatch, 2> tracking_calibration;
        MetaCameraCalibrationProfile tracking_profile;
        bool tracking_ready = false;
        entries_.reserve(platform_.systems.size());
        for (auto& system : platform_.systems) {
            const auto& source = system.endpoint.source;
            if (!ValidName(system.name) || source.streams.empty() || source.streams.size() > 2 ||
                    !ValidName(system.endpoint.original_stream_name) ||
                    system.factory_calibration.cameras.size() != source.CameraCount() ||
                    system.purposes.empty() || !source.width || !source.height ||
                    !system_names.insert(system.name).second) return -EINVAL;
            const bool vrx1154 = IsVrx1154(source);
            const bool iot = UsesVrx1154Iot(system, vrx1154);
            if (iot) {
                const int identities = BindVrx1154IotIdentities(system);
                if (identities) return identities;
            }
            Entry entry;
            if (iot) {
                // The original factory registry uses one shared
                // camera_calibration.json for each of the four ERS IDs.
                for (const auto& stream : source.streams) {
                    for (const uint32_t id : stream.ers_camera_ids) {
                        if (id >= kSeacliffTrackingNames.size()) return -EPROTO;
                        entry.properties.push_back({id, kSeacliffTrackingNames[id], ""});
                    }
                }
            } else {
                entry.properties.push_back({system.calibration_id, system.name, ""});
            }
            for (const auto& camera : entry.properties)
                if (!calibration_ids.insert(camera.camera_id).second) return -EEXIST;
            std::set<uint32_t> camera_ids;
            std::set<std::string> stream_names;
            for (const auto& stream : source.streams) {
                if (!ValidName(stream.native_stream) ||
                        !stream_names.insert(stream.native_stream).second) return -EINVAL;
                if (std::find(native_names.begin(), native_names.end(), stream.native_stream) == native_names.end()) {
                    __android_log_print(ANDROID_LOG_ERROR, tag, "native stream absent=%s",
                        stream.native_stream.c_str());
                    return -ENODEV;
                }
                for (const auto id : stream.ers_camera_ids)
                    if (!camera_ids.insert(id).second) return -EINVAL;
            }
            std::set<std::string> purposes;
            for (const auto& purpose : system.purposes)
                if (!ValidName(purpose) || !purposes.insert(purpose).second) return -EINVAL;
            for (const auto type : system.frame_types)
                if (static_cast<uint32_t>(type) <= 1 ||
                        !frame_types.insert(static_cast<uint32_t>(type)).second) return -EINVAL;
            // Every endpoint must use the exact client/namespace whose source
            // enumeration succeeded. No hidden vendor/SDK fallback is allowed.
            system.endpoint.source.connection = platform_.connection;
            std::vector<QvrCameraCalibrationBatch> calibration(source.streams.size());
            if (iot) {
                // The factory ctrl-tracking pair is the synchronization master.
                // Keep it streaming while the forward pair obtains its first
                // calibrated frame. Preserve tracking-first ERS order in output.
                QvrCamera master;
                int status = master.Connect(source.connection);
                if (!status) status = master.Start(source.streams[1].native_stream);
                if (!status) status = discovery_.Start(source.streams[0].native_stream);
                std::array<uint32_t, 2> rates{};
                if (!status) status = ReadPhysicalCalibration(discovery_, source,
                        source.streams[0], calibration[0], &rates[0]);
                if (!status) status = ReadPhysicalCalibration(master, source,
                        source.streams[1], calibration[1], &rates[1]);
                const int forward_stop = discovery_.Stop();
                const int master_stop = master.Stop();
                if (!status) status = forward_stop ? forward_stop : master_stop;
                if (!status && (!rates[0] || rates[0] != rates[1])) status = -EPROTO;
                __android_log_print(status ? ANDROID_LOG_ERROR : ANDROID_LOG_INFO, tag,
                    "tracking rig rates=%u,%u stop=%d,%d result=%d",
                    rates[0], rates[1], forward_stop, master_stop, status);
                if (status) return status;
                auto& configured_rate = system.endpoint.native_frame_rate_hz;
                if (configured_rate && *configured_rate != rates[0]) return -EPROTO;
                configured_rate = rates[0];
            } else {
                for (size_t i = 0; i < source.streams.size(); ++i) {
                    int status = discovery_.Start(source.streams[i].native_stream);
                    if (status) return status;
                    status = ReadPhysicalCalibration(discovery_, source, source.streams[i],
                                                     calibration[i], nullptr);
                    const int stopped = discovery_.Stop();
                    if (status || stopped) return status ? status : stopped;
                }
            }
            if (iot) {
                const auto rate = *system.endpoint.native_frame_rate_hz;
                // The reviewed v74 iot configuration uses the utility rate
                // with multiplier 1.0. VRX can report its actual rate; 90 Hz
                // has no equivalent in the original utility-frequency API.
                if (rate != 50 && rate != 60) {
                    __android_log_print(ANDROID_LOG_ERROR, tag, "no v74 utility frequency for native rate=%u", rate);
                    return -ENOTSUP;
                }
                native_utility_frequency_ = rate == 50 ? meta::UtilityFrequency::hz50
                                                       : meta::UtilityFrequency::hz60;
                if (platform_.utility_frequency && platform_.utility_frequency != native_utility_frequency_) {
                    __android_log_print(ANDROID_LOG_ERROR, tag,
                        "camera profile utility frequency=%u conflicts with native rate=%u",
                        static_cast<uint32_t>(*platform_.utility_frequency), rate);
                    return -EPROTO;
                }
                platform_.utility_frequency = native_utility_frequency_;
            }
            // The pinned 1154 model-5 radial branch and the v74 KB3
            // projection use the same focal/principal-point order and
            // theta polynomial for the native, unrotated Y8 pixels. The
            // serializer still validates every live lens and coefficient.
            if (iot) system.factory_calibration.projection_verified = true;
            if (vrx1154) {
                const int bound = BindVrx1154TrackingCamera(system, calibration, iot);
                if (bound) return bound;
            }
            if (iot && calibration.size() == tracking_calibration.size()) {
                tracking_calibration = {calibration[0], calibration[1]};
                tracking_profile = system.factory_calibration;
                tracking_ready = true;
            }
            std::string factory;
            int result = EncodeMetaCameraCalibration(calibration, system.factory_calibration, factory);
            if (result) {
                __android_log_print(ANDROID_LOG_ERROR, tag, "factory calibration system=%s result=%d",
                    system.name.c_str(), result);
                return result;
            }
            __android_log_print(ANDROID_LOG_INFO, tag,
                "factory class=%s lenses=%zu bytes=%zu", system.factory_calibration.device_class.c_str(),
                system.factory_calibration.cameras.size(), factory.size());
            result = MakeMetaCameraCalibrationHandle(factory,
                system.online_calibration, entry.calibration);
            if (result) {
                __android_log_print(ANDROID_LOG_ERROR, tag, "calibration handle result=%d", result);
                return result;
            }
            // Allocate real original ImageBuffers now, before advertising the
            // system. A missing allocator/library is an initialization failure.
            std::shared_ptr<MetaCameraFmqSource> physical_source;
            result = CreateMetaCameraEndpoint(system.endpoint, entry.initial_stream, &physical_source);
            if (result) {
                __android_log_print(ANDROID_LOG_ERROR, tag, "initial endpoint allocation result=%d", result);
                return result;
            }
            meta::CameraStreamConfiguration configuration;
            result = ReadMetaCameraConfiguration(system.endpoint, physical_source->ImageLayouts(), configuration);
            if (result) {
                __android_log_print(ANDROID_LOG_ERROR, tag, "initial configuration result=%d", result);
                return result;
            }
            entry.system = &system;
            entry.native_world_tracking_iot = iot;
            entries_.push_back(std::move(entry));
            __android_log_print(ANDROID_LOG_INFO, tag,
                "bound system=%s native_streams=%zu cameras=%zu size=%ux%u",
                system.name.c_str(), source.streams.size(),
                source.CameraCount(), source.width, source.height);
        }
        if (platform_.color && tracking_ready) {
            const int color = InitializeColor(tracking_calibration, tracking_profile);
            if (color) {
                __android_log_print(
                    ANDROID_LOG_ERROR, tag,
                    "color/passthrough disabled result=%d; world tracking remains active",
                    color);
            }
        } else if (platform_.color) {
            __android_log_print(
                ANDROID_LOG_ERROR, tag,
                "color/passthrough unavailable: world tracking calibration was not bound");
        }
        return platform_.utility_frequency ? 0 : -ENODATA;
    }

    int InitializeColor(
        const std::array<QvrCameraCalibrationBatch, 2>& tracking,
        const MetaCameraCalibrationProfile& world) {
        if (!platform_.color) return 0;
        const auto& color = *platform_.color;
        if (!platform_.utility_frequency ||
                *platform_.utility_frequency != meta::UtilityFrequency::hz60 ||
                color.binding.camera_ids != std::array<uint32_t, 2>{4, 5} ||
                color.binding.stream_type != 0 ||
                color.binding.frame_type != 9 ||
                color.binding.mode_index != 0 ||
                color.binding.slot_index != 0 ||
                color.binding.frame_tag != 0 ||
                color.binding.output_rate_hz != 30 ||
                color.orientation != 1 ||
                tracking[0].sensors.size() != 2 ||
                tracking[1].sensors.size() != 2 ||
                world.cameras.size() != 4 || world.color ||
                !std::isfinite(color.tolerance_ns) ||
                !color.tolerance_ns ||
                color.tolerance_ns >= 1'000'000'000 / 90 / 2)
            return -ENOTSUP;
        for (const auto& noise : color.noise) {
            if (!std::isfinite(noise.shot) || !std::isfinite(noise.read) ||
                    noise.shot <= 0 || noise.read <= 0)
                return -ERANGE;
        }
        try {
            VrxColorSource source;
            int result = source.Start(color.connection, color.tolerance_ns);
            if (result) {
                __android_log_print(
                    ANDROID_LOG_ERROR, tag,
                    "color source start failed result=%d", result);
                source.Stop();
                return result;
            }
            std::string factory;
            result = source.EncodeRig(
                std::span<const QvrCameraCalibrationBatch>(tracking), world,
                std::span<const VrxColorNoise>(color.noise), factory);
            const int stopped = source.Stop();
            if (result || stopped) {
                __android_log_print(
                    ANDROID_LOG_ERROR, tag,
                    "color calibration encode=%d stop=%d", result, stopped);
                return result ? result : stopped;
            }
            meta::hidl_handle calibration;
            result = MakeMetaCameraCalibrationHandle(
                std::string_view(factory), {}, calibration);
            if (result) {
                __android_log_print(
                    ANDROID_LOG_ERROR, tag,
                    "color calibration handle result=%d", result);
                return result;
            }
            const MetaColorEndpointConfig endpoint_config{
                color.binding, color.connection, color.tolerance_ns,
                color.buffer_count, color.orientation};
            ::android::sp<meta::ICameraStream> initial;
            result = CreateMetaColorEndpoint(endpoint_config, initial);
            if (result) {
                __android_log_print(
                    ANDROID_LOG_ERROR, tag,
                    "color endpoint allocation result=%d", result);
                return result;
            }
            color_config_ = color;
            initial_color_ = std::move(initial);
            color_calibration_ = calibration;
            color_properties_ = {
                {4, "rgb-left", "VRX S5KJD1SP"},
                {5, "rgb-right", "VRX S5KJD1SP"},
            };
            color_enabled_ = true;
            __android_log_print(
                ANDROID_LOG_INFO, tag,
                "color/passthrough initialized cameras=4,5 rate=30 "
                "calibration_bytes=%zu buffers=%u",
                factory.size(), color.buffer_count);
            return 0;
        } catch (const std::bad_alloc&) {
            return -ENOMEM;
        } catch (...) {
            return -EFAULT;
        }
    }

    int Properties(meta::hidl_vec<meta::CameraProperties>& output) override {
        std::vector<meta::CameraProperties> cameras;
        for (const auto& entry : entries_)
            cameras.insert(cameras.end(), entry.properties.begin(), entry.properties.end());
        if (color_enabled_)
            cameras.insert(cameras.end(), color_properties_.begin(),
                           color_properties_.end());
        output = meta::hidl_vec<meta::CameraProperties>(cameras);
        return 0;
    }

    int Calibration(uint32_t id, meta::hidl_handle& output) override {
        for (const auto& entry : entries_) {
            const bool found = std::any_of(entry.properties.begin(), entry.properties.end(),
                [id](const auto& camera) { return camera.camera_id == id; });
            if (!found) continue;
            // MRSS consumes one whole-device calibration document. Once the
            // color system is active, every published camera ID must expose
            // the complete six-lens rig so camera 0 also describes ERS 4/5.
            output = color_enabled_ ? color_calibration_ : entry.calibration;
            return 0;
        }
        if (color_enabled_ && (id == 4 || id == 5)) {
            output = color_calibration_;
            return 0;
        }
        return -ENOENT;
    }

    ::android::sp<meta::ICameraStream> Stream(meta::FrameType type) override {
        if (color_enabled_ && static_cast<uint32_t>(type) == 9)
            return NewColorStream();
        for (auto& entry : entries_) {
            const auto& types = entry.system->frame_types;
            if (std::find(types.begin(), types.end(), type) != types.end()) return NewStream(entry);
        }
        return nullptr;
    }

    ::android::sp<meta::ICameraStream> StreamByPurpose(const meta::hidl_string& system,
                                                     const meta::hidl_string& purpose) override {
        const std::string_view system_name(system.c_str(), system.size());
        const std::string_view purpose_name(purpose.c_str(), purpose.size());
        if (color_enabled_ && system_name == "color" &&
                purpose_name == "passthrough")
            return NewColorStream();
        auto* entry = FindPurpose(system, purpose);
        if (purpose_name == "constellation" || purpose_name == "ambient_controller")
            __android_log_print(ANDROID_LOG_INFO, tag,
                "controller camera request purpose=%s known=%d mask=%u",
                purpose.c_str(), int(entry != nullptr), unsigned(VrxSlotMask(purpose_name)));
        return entry ? NewStream(*entry, purpose_name) : nullptr;
    }

    int ReadPurposeMetadata(const meta::hidl_string& system, const meta::hidl_string& purpose,
                            meta::PurposeMetadata& output) override {
        const std::string_view system_name(system.c_str(), system.size());
        const std::string_view purpose_name(purpose.c_str(), purpose.size());
        if (system_name == "color" && purpose_name == "passthrough") {
            if (!color_enabled_) return -ENOENT;
            output = {meta::hidl_vec<uint32_t>(
                          std::vector<uint32_t>{4, 5}), {}};
            return 0;
        }
        const auto* entry = FindPurpose(system, purpose);
        if (!entry) return -ENOENT;
        if (!entry->native_world_tracking_iot) return -ENOTSUP;
        const auto& source = entry->system->endpoint.source;
        std::vector<uint32_t> ids;
        ids.reserve(source.CameraCount());
        for (const auto& stream : source.streams)
            ids.insert(ids.end(), stream.ers_camera_ids.begin(), stream.ers_camera_ids.end());
        std::sort(ids.begin(), ids.end());
        // The v74 mr_monochrome subscription filters the four-camera rig
        // down to the forward stereo pair. No purpose filters stream types.
        if (std::string_view(purpose.c_str(), purpose.size()) == "mr_monochrome") {
            if (ids != std::vector<uint32_t>{0, 1, 2, 3}) return -EPROTO;
            ids.resize(2);
        }
        output = {meta::hidl_vec<uint32_t>(ids), {}};
        return 0;
    }

    ::android::sp<meta::ICameraStreamControlTarget> Controller(
            const meta::hidl_string&, const meta::hidl_string&) override {
        __android_log_print(ANDROID_LOG_ERROR, tag, "separate stream controller unsupported");
        return nullptr;
    }
    int Control(const meta::hidl_vec<::android::sp<meta::ICameraStreamControlTarget>>&,
                meta::StreamCommand) override { return -ENOTSUP; }
    meta::UtilityFrequency UtilityFrequency() const override { return *platform_.utility_frequency; }
    meta::Result SetUtilityFrequency(meta::UtilityFrequency requested) const override {
        // The physical streams already supply this frequency. The v74
        // UtilityFrequencyManager returns 4 with no transition for this case.
        if (native_utility_frequency_ == requested) return meta::Result::no_change;
        return meta::Result::error;
    }
    bool RawImageMode() const override { return *platform_.raw_image_mode; }
    meta::ChannelSettings Channels() const override { return *platform_.channels; }
    int CameraMuxCatalog(meta::hidl_string& output) const override {
        if (platform_.camera_mux_catalog.empty()) return -ENOTSUP;
        if (entries_.size() != 1 || !entries_.front().native_world_tracking_iot) return -EPROTO;
        try {
            if (color_enabled_) {
                std::string merged;
                const int result = AppendVrx1154ColorCatalog(
                    platform_.camera_mux_catalog, merged);
                if (result) return result;
                output = std::move(merged);
            } else {
                output = platform_.camera_mux_catalog;
            }
            return 0;
        } catch (const std::bad_alloc&) {
            return -ENOMEM;
        }
    }
    meta::Result SelectMuxMode(const meta::hidl_string& system, MuxSelection mode,
                               MuxUpdate& update) override {
        const std::string_view name(system.c_str(), system.size());
        if (name == "color") {
            if (!color_enabled_) return meta::Result::error;
            const auto* index = std::get_if<uint8_t>(&mode);
            const bool current = index
                ? *index == color_config_->binding.mode_index
                : std::get<std::string_view>(mode) == "default";
            return current ? meta::Result::no_change
                           : meta::Result::invalid_request;
        }
        // Both logical configurations share the same four physical sensors.
        if (platform_.camera_mux_catalog.empty() || entries_.size() != 1 ||
                !entries_.front().native_world_tracking_iot || entries_.front().system->name != name)
            return meta::Result::error;
        const auto* index = std::get_if<uint8_t>(&mode);
        const uint8_t next = index ? *index :
            std::get<std::string_view>(mode) == kVrxIotModeName ? 0 :
            std::get<std::string_view>(mode) == kVrxCombinedModeName ? 1 : 0xff;
        if (next > 1) return meta::Result::invalid_request;
        auto mux = entries_.front().system->endpoint.world_mux;
        if (!mux) return meta::Result::error;
        std::lock_guard lock(mux->mutex);
        const uint32_t previous = mux->active.load();
        if (next == uint8_t(previous)) return meta::Result::no_change;
        update.index = next;
        update.sequence = uint16_t((previous >> 8) + 1);
        if (!update.sequence) update.sequence = 1;
        for (size_t i = 0; i < mux->observers.size(); ++i)
            update.observers[i] = mux->observers[i].lock();
        for (size_t i = 0; i < subscriptions_.size(); ++i) {
            const auto& sub = subscriptions_[i];
            if (!sub.color && sub.death && !sub.death->dead.load())
                update.subscribers[i] = sub.callback;
        }
        mux->active.store((uint32_t(update.sequence) << 8) | next);
        __android_log_print(ANDROID_LOG_INFO, tag, "worldTracking mode=%u sequence=%u",
                            unsigned(next), unsigned(update.sequence));
        return meta::Result::success;
    }
    void RegisterMuxCallback(const ::android::sp<meta::ICameraProviderClient>& client,
            const meta::hidl_string& system,
            const ::android::sp<meta::IMuxModeTransitionCallback>& callback) override {
        const std::string_view name(system.c_str(), system.size());
        const bool color = name == "color";
        if (!client || (color ? !color_enabled_ :
                name != "worldTracking" || entries_.size() != 1 || !entries_.front().native_world_tracking_iot)) {
            __android_log_print(ANDROID_LOG_ERROR, tag, "invalid mux subscription system=%s", system.c_str());
            return;
        }
        Subscription* slot = nullptr;
        for (auto& sub : subscriptions_) {
            if (sub.death && sub.death->dead.load()) sub = {};
            if (sub.client && sub.color == color && ::android::hardware::interfacesEqual(sub.client, client)) {
                sub.callback = callback;
                if (!callback) {
                    auto status = client->unlinkToDeath(sub.death);
                    (void)status.isOk();
                    sub = {};
                }
                return;
            }
            if (!sub.client) slot = &sub;
        }
        if (!callback) return;
        if (slot) {
            ::android::sp<SubscriptionDeath> death = new (std::nothrow) SubscriptionDeath;
            if (death) {
                auto linked = client->linkToDeath(death, 0);
                if (linked.isOk() && linked) {
                    *slot = {client, callback, death, color};
                    __android_log_print(ANDROID_LOG_INFO, tag, "mux subscribed system=%s", system.c_str());
                    return;
                }
            }
        }
        __android_log_print(ANDROID_LOG_ERROR, tag, "mux subscription failed system=%s", system.c_str());
    }

private:
    struct SubscriptionDeath final : ::android::hardware::hidl_death_recipient {
        std::atomic<bool> dead{false};
        void serviceDied(uint64_t, const ::android::wp<::android::hidl::base::V1_0::IBase>&) override {
            dead.store(true);
        }
    };
    struct Subscription {
        ::android::sp<meta::ICameraProviderClient> client;
        ::android::sp<meta::IMuxModeTransitionCallback> callback;
        ::android::sp<SubscriptionDeath> death;
        bool color = false;
    };
    std::array<Subscription, 8> subscriptions_{};
    int ReadPhysicalCalibration(QvrCamera& camera, const MetaCameraFmqSourceConfig& source,
                                const MetaCameraNativeStream& stream,
                                QvrCameraCalibrationBatch& output, uint32_t* native_rate) {
        const auto& native_name = stream.native_stream;
        // Start only submits the request. Layout queries can fail before the
        // stock SDK reports started, even when the request will succeed.
        // Use one deadline for both startup and the first calibrated frame.
        const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(2);
        QvrCameraLayout layout;
        int result = camera.WaitForStart(deadline);
        if (!result) result = camera.GetLayout(layout);
        if (!result && (layout.format != "y8" ||
                        (layout.arrangement != "horizontal" && layout.arrangement != "vertical")))
            result = -ENOTSUP;
        if (!result) {
            result = camera.ReadCalibration(output);
            while (result == -EAGAIN) {
                const auto now = std::chrono::steady_clock::now();
                if (now >= deadline) {
                    result = -ETIMEDOUT;
                    break;
                }
                std::this_thread::sleep_until(std::min(deadline, now + std::chrono::milliseconds(10)));
                result = camera.ReadCalibration(output);
            }
        }
        if (!result && native_rate) {
            result = camera.GetStreamFrameRate(*native_rate);
            __android_log_print(result ? ANDROID_LOG_ERROR : ANDROID_LOG_INFO, tag,
                "active native camera stream=%s rate_hz=%u result=%d",
                native_name.c_str(), *native_rate, result);
        }
        if (!result) {
            const bool horizontal = layout.arrangement == "horizontal";
            const uint64_t expected_width = uint64_t{source.width} * (horizontal ? 2 : 1);
            const uint64_t expected_height = uint64_t{source.height} * (horizontal ? 1 : 2);
            if (output.image_width != expected_width || output.image_height != expected_height ||
                    output.sensors.size() != stream.ers_camera_ids.size()) result = -EPROTO;
            // The original SDK may return success after falling back to
            // nominal calibration. Reject a mismatch before serializing it
            // for Meta; do not silently rescale intrinsics or crop values.
            for (size_t i = 0; i < output.sensors.size(); ++i) {
                VrxCameraOptics optics{};
                const int decoded = DecodeVrxCameraOptics(output, i, optics);
                const bool matches = !decoded && optics.width == source.width &&
                    optics.height == source.height;
                if (!matches && !result) result = decoded ? decoded : -EPROTO;
                __android_log_print(matches ? ANDROID_LOG_INFO : ANDROID_LOG_ERROR, tag,
                    "calibration geometry stream=%s sensor=%zu name=%.*s size=%ux%u expected=%ux%u decode=%d",
                    native_name.c_str(), i, static_cast<int>(optics.name.size()),
                    decoded ? "" : optics.name.data(), optics.width, optics.height,
                    source.width, source.height, decoded);
            }
            __android_log_print(result ? ANDROID_LOG_ERROR : ANDROID_LOG_INFO, tag,
                "acquired image stream=%s size=%ux%u arrangement=%s expected=%llux%llu result=%d",
                native_name.c_str(), output.image_width, output.image_height,
                layout.arrangement.c_str(), static_cast<unsigned long long>(expected_width),
                static_cast<unsigned long long>(expected_height), result);
        }
        __android_log_print(result ? ANDROID_LOG_ERROR : ANDROID_LOG_INFO, tag,
            "native calibration stream=%s result=%d sensors=%zu frame=%d timestamp=%llu",
            native_name.c_str(), result, result ? size_t{0} : output.sensors.size(),
            result ? -1 : output.frame_number,
            result ? 0ull : static_cast<unsigned long long>(output.native_timestamp));
        return result;
    }

    struct Entry {
        const VrxMetaCameraSystem* system = nullptr;
        bool native_world_tracking_iot = false;
        std::vector<meta::CameraProperties> properties;
        meta::hidl_handle calibration;
        ::android::sp<meta::ICameraStream> initial_stream;
    };
    Entry* FindPurpose(const meta::hidl_string& system, const meta::hidl_string& purpose) {
        const std::string_view system_name(system.c_str(), system.size());
        const std::string_view purpose_name(purpose.c_str(), purpose.size());
        for (auto& entry : entries_) {
            if (system_name != entry.system->name) continue;
            const auto& purposes = entry.system->purposes;
            if (std::find(purposes.begin(), purposes.end(), purpose_name) != purposes.end()) return &entry;
        }
        return nullptr;
    }

    ::android::sp<meta::ICameraStream> NewColorStream() {
        if (!color_enabled_ || !color_config_) return nullptr;
        if (initial_color_) {
            auto stream = initial_color_;
            initial_color_.clear();
            return stream;
        }
        ::android::sp<meta::ICameraStream> stream;
        const auto& color = *color_config_;
        const MetaColorEndpointConfig endpoint_config{
            color.binding, color.connection, color.tolerance_ns,
            color.buffer_count, color.orientation};
        const int result = CreateMetaColorEndpoint(endpoint_config, stream);
        if (result) {
            __android_log_print(
                ANDROID_LOG_ERROR, tag,
                "create color stream result=%d", result);
            return nullptr;
        }
        return stream;
    }

    ::android::sp<meta::ICameraStream> NewStream(Entry& entry, std::string_view purpose = {}) {
        if (entry.initial_stream && (purpose.empty() || purpose == "iot")) {
            auto stream = entry.initial_stream;
            entry.initial_stream.clear();
            return stream;
        }
        ::android::sp<meta::ICameraStream> stream;
        // Each original consumer receives its own queue, image leases and
        // native SDK client; the original driver still enforces control rights.
        auto endpoint = entry.system->endpoint;
        if (entry.native_world_tracking_iot && !purpose.empty()) {
            if (!VrxSlotMask(purpose)) return nullptr;
            BindWorldPurpose(endpoint, purpose);
            if (purpose == "mr_monochrome") {
                auto& source = endpoint.source;
                if (source.streams.size() != 2 || source.streams[0].native_stream != "tracking" ||
                        source.streams[0].ers_camera_ids != std::array<uint32_t, 2>{0, 1}) return nullptr;
                source.streams.resize(1);
                source.align_exposure_midpoints = false; // No second pair to match.
            }
        }
        const int result = CreateMetaCameraEndpoint(endpoint, stream);
        if (result) __android_log_print(ANDROID_LOG_ERROR, tag,
            "create stream system=%s result=%d", entry.system->name.c_str(), result);
        return stream;
    }
    VrxMetaCameraPlatform platform_;
    std::optional<meta::UtilityFrequency> native_utility_frequency_;
    std::optional<VrxMetaColorSystem> color_config_;
    ::android::sp<meta::ICameraStream> initial_color_;
    meta::hidl_handle color_calibration_;
    std::vector<meta::CameraProperties> color_properties_;
    bool color_enabled_ = false;
    QvrCamera discovery_;
    std::vector<Entry> entries_;
};
} // namespace

int CreateVrxMetaCameraProvider(VrxMetaCameraPlatform platform,
                              ::android::sp<meta::ICameraProvider>& output) {
    try {
        auto backend = std::make_unique<VrxCameraBackend>(std::move(platform));
        const int result = backend->Initialize();
        if (result) return result;
        auto provider = CreateMetaCameraProvider(std::move(backend));
        if (!provider) return -ENOMEM;
        output = std::move(provider);
        return 0;
    } catch (const std::bad_alloc&) { return -ENOMEM; }
    catch (...) { return -EFAULT; }
}

int RegisterVrxMetaCameraProvider(VrxMetaCameraPlatform platform,
                                ::android::sp<meta::ICameraProvider>& output) {
    ::android::sp<meta::ICameraProvider> provider;
    int result = CreateVrxMetaCameraProvider(std::move(platform), provider);
    if (!result) result = provider->registerAsService("default");
    __android_log_print(result ? ANDROID_LOG_ERROR : ANDROID_LOG_INFO, tag,
        "ICameraProvider/default registration=%d", result);
    if (!result) output = std::move(provider);
    return result;
}
} // namespace vrx
