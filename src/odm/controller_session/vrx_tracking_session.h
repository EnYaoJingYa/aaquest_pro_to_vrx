#pragma once

#include <chrono>
#include <thread>

namespace vrx {

// Own only the temporary changes made by one explicit diagnostic invocation.
// The vendor ABI uses tracking mode 2 and VR state 4 for STOPPED.
template <typename Functions, typename Client>
class TrackingDiagnosticSession {
public:
    struct CleanupResult {
        bool stop_attempted = false;
        int stop_result = 0;
        int vr_mode = -1;
        bool mode_read_attempted = false;
        int mode_read_result = 0;
        unsigned tracking_mode = 0;
        bool restore_attempted = false;
        int restore_result = 0;
        bool state_restored = false;
    };

    TrackingDiagnosticSession(const Functions& functions, Client* client, unsigned original_mode)
        : functions_(functions), client_(client), original_mode_(original_mode) {}

    TrackingDiagnosticSession(const TrackingDiagnosticSession&) = delete;
    TrackingDiagnosticSession& operator=(const TrackingDiagnosticSession&) = delete;

    ~TrackingDiagnosticSession() { Restore(); }

    int SelectPositional() {
        if (original_mode_ == positional) {
            return 0;
        }
        // Even a failed call might have changed state. Cleanup reads it back.
        changed_tracking_ = true;
        return functions_.set_tracking_mode(client_, positional);
    }

    int Start() {
        if (functions_.get_vr_mode(client_) != stopped) {
            return -1;
        }
        const int result = functions_.start_vr_mode(client_);
        owns_vr_ = result == 0;
        return result;
    }

    bool Restore() {
        if (finished_) {
            return restored_;
        }
        finished_ = true;
        if (owns_vr_) {
            cleanup_.stop_attempted = true;
            cleanup_.stop_result = functions_.stop_vr_mode(client_);
            // VRX 1154 StopVRMode ORs display cleanup errors with the stop
            // command result. A nonzero result does not prove VR is still active.
            // Read the service state before deciding whether mode restoration
            // is possible; retain the original error even if it is restored.
            if (!WaitForStopped()) {
                return false;
            }
            owns_vr_ = false;
        }
        if (changed_tracking_) {
            cleanup_.vr_mode = functions_.get_vr_mode(client_);
            if (cleanup_.vr_mode != stopped) {
                return false;
            }
            unsigned current = 0;
            unsigned supported = 0;
            cleanup_.mode_read_attempted = true;
            cleanup_.mode_read_result = functions_.get_tracking_mode(client_, &current, &supported);
            cleanup_.tracking_mode = current;
            if (cleanup_.mode_read_result != 0) {
                return false;
            }
            if (current != original_mode_) {
                // Do not overwrite a different mode selected by another client.
                if (current != positional) {
                    return false;
                }
                cleanup_.restore_attempted = true;
                cleanup_.restore_result = functions_.set_tracking_mode(client_, original_mode_);
                cleanup_.mode_read_result = functions_.get_tracking_mode(client_, &current, &supported);
                cleanup_.tracking_mode = current;
                if (cleanup_.mode_read_result != 0 || current != original_mode_) {
                    return false;
                }
            }
        }
        cleanup_.state_restored = true;
        restored_ = cleanup_.stop_result == 0 && cleanup_.restore_result == 0;
        return restored_;
    }

    const CleanupResult& Cleanup() const { return cleanup_; }

private:
    bool WaitForStopped() {
        using namespace std::chrono_literals;
        const auto deadline = std::chrono::steady_clock::now() + 3s;
        int mode = functions_.get_vr_mode(client_);
        // The Lenovo client may acknowledge the request before draining its cameras.
        while (mode == stopping && std::chrono::steady_clock::now() < deadline) {
            std::this_thread::sleep_for(20ms);
            mode = functions_.get_vr_mode(client_);
        }
        cleanup_.vr_mode = mode;
        return mode == stopped;
    }

    static constexpr unsigned positional = 2;
    static constexpr int stopping = 3;
    static constexpr int stopped = 4;
    const Functions& functions_;
    Client* client_;
    unsigned original_mode_;
    bool changed_tracking_ = false;
    bool owns_vr_ = false;
    bool finished_ = false;
    bool restored_ = false;
    CleanupResult cleanup_;
};

}  // namespace vrx
