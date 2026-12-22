#pragma once
#include <stdint.h>

// Contract internal to the headset. No radio commands or predicted poses.
struct VrxCapture {
    uint64_t session;
    uint64_t cycle;       // common hardware trigger, not a per-camera frame counter
    uint64_t start_ns;    // already in the same time domain
    uint64_t end_ns;
    uint32_t camera;
    uint32_t purpose;     // confirmed applied mode, never inferred from frame parity
};

enum VrxPurpose : uint32_t { kUnknown = 0, kEnvironment = 1, kRing = 2 };
enum VrxStatus : int {
    kOk = 0, kBadArgument = -1, kOldSession = -2, kCameraMismatch = -3,
    kUnsynchronized = -4, kNoPulseOverlap = -5, kStaleInput = -6,
    kBusy = -7, kAlreadyReturned = -8, kClockRange = -9, kUnknownImuFormat = -10,
    kNoSample = -11, kOverrun = -12, kMalformedSample = -13,
    kUnconfirmedBinding = -14, kBeforeStart = -15
};

struct VrxInput {
    uint64_t generation;  // new cursor at reconnect, wake or identity change
    uint64_t sample_ns;
    uint32_t buttons;     // digital levels only, not the analog trigger
    uint32_t channel;
    uint32_t online;
    uint32_t sleeping;
};

struct VrxHand {
    uint64_t generation;
    uint64_t sample_ns;
    uint32_t suppressed;
    uint32_t delivered;
    uint32_t active;
    uint32_t retired;
    uint64_t binding_request;
    uint8_t address[6];
};

struct VrxEdges {
    uint32_t down;
    uint32_t up;
    uint32_t cancel;      // discard in-progress actions, never commit a click
    uint32_t active;
};

// Row-major 3x4 rigid maps. The reference in this board's calibration is trackingA.
// Optical axes point right, down, forward. Graphics axes point right, up, back.
struct VrxRigInput {
    double imu_optical_from_reference[12];
    double imu_graphics_from_display[12];
    double camera_optical_from_reference[12];
};

struct VrxLed {
    float position_m[3];
    float normal[3];
};

// In the original receiver frame. Identity, time domain and axes must be
// established before these values are usable as Quest inertial observations.
struct VrxControllerSample {
    float accel[3];
    float gyro[3];
    uint32_t format;
    uint32_t source_tag;
    uint64_t receiver_tick;
};

constexpr int kVrxNordicBytes = 512008;
// Internal identifiers, deliberately distinct from channel and IMU indices.
enum VrxSide : uint32_t { kNoSide = 0, kLeft = 0x4c, kRight = 0x52 };

// A measured optical pulse, never a requested LED setting or predicted phase.
struct VrxPulse {
    uint64_t session;
    uint64_t cycle;
    uint64_t start_ns;
    uint64_t end_ns;
    VrxSide side;
};

enum VrxBondStatus : uint32_t { kUnknownBond = 0, kUnbound = 1, kBound = 2 };
enum VrxReadback : uint32_t { kQueryFailed = 0, kCacheOnly = 1, kFreshReply = 2 };

// A pair of snapshots belongs to one command owner. The address stays in
// kernel display order. Only the board adapter exports a numeric lookup key.
struct VrxBond {
    uint64_t request;
    VrxSide side;
    VrxBondStatus last_confirmed;
    uint32_t pending;
    uint32_t confirmed;
    uint8_t address[6];
};

enum VrxQuery : uint32_t {
    kNoQuery = 0, kReadBonds = 1, kReadLeft = 2, kReadRight = 4,
    kReadLeftSerial = 8, kReadRightSerial = 16
};
struct VrxReceiver {
    VrxBond hands[2];
    uint64_t request;
    VrxQuery active;
    uint32_t refresh_mask;
    // Read-only S1154 serial numbers. Empty until a side-specific fresh reply.
    // Keep these private to the current binding, never substitute a MAC string.
    char serial[2][14];
};

// v74 PairedControllerInfo on the wire. The consumer widens capabilities
// to 64 bits and moves the tail. Never pass a callback object here.
struct VrxPairedControllerInfo {
    uint32_t type;
    uint32_t padding;
    uint64_t controller_id;
    uint8_t connected;
    uint8_t link_data[3];
    float battery_percent;
    char serial[16];
    char descriptions[4][64];
    uint32_t capabilities;
    uint8_t extra[484];
};

// CLOCK_BOOTTIME sampled between two CLOCK_MONOTONIC reads, in ns.
// Capture once before opening or draining either hand, never reuse after sleep.
struct VrxReceiverClock {
    uint64_t before_ns;
    uint64_t boot_ns;
    uint64_t after_ns;
};

// A cursor is private to a single reader and physical stream.
struct VrxNordicCursor {
    uint64_t session;
    uint64_t last_tick;
    uint32_t channel;
    uint32_t index;
    // last_tick stays in the original time domain for overwrite detection.
    uint64_t offset_ns;
    uint64_t lower_ns;
    uint64_t upper_ns;
    uint64_t start_boot_ns;
    uint64_t last_boot_ns;
};

struct VrxNordicObservation {
    uint64_t receiver_ns;  // CLOCK_MONOTONIC after checked conversion from the Nordic ring
    float gyro[3];
    float accel[3];
    // S1154 updateEvent field order. These are raw receiver values, not
    // Quest masks, normalized trigger travel or a battery percentage.
    uint32_t buttons;
    uint32_t touches;
    uint32_t battery;
    float analog[4];
};

// Internal button identities. Never copy these bit numbers into a Quest FMQ.
enum VrxButton : uint32_t {
    kMenu = 1, kSystem = 2, kA = 4, kB = 8, kX = 16, kY = 32, kStick = 64
};

struct VrxControlState {
    VrxHand hand;
    uint32_t blocked_axes;
    VrxSide owner;
};

struct VrxControls {
    VrxEdges edges;
    float x, y, squeeze, trigger;
};

struct VrxHandStream {
    VrxNordicCursor cursor;
    VrxControlState controls;
};

struct VrxHandFrame {
    VrxControls controls;
    VrxNordicObservation observation;
    // The IMU sample may still be valid when button travel is malformed.
    int32_t control_status;
    // v74 PairedControllerInfo bits 4..6 only. Not a connection or pose flag.
    uint32_t quest_hand_flags;
    uint64_t controller_id;
    uint64_t generation;
    uint32_t held_buttons;  // levels after wake filtering, not edge bits
};

// v74 prepareInputStream wire layout. The callback consumes a different
// 96-byte type. Only the clock owner may supply bytes 8..39.
struct VrxButtonData {
    uint64_t controller_id;
    uint8_t metadata[32];
    uint32_t pressed;
    uint32_t contact[4];
    float x, y, squeeze, trigger;
    uint32_t padding;
};

// One instance per physical device buffer. Only the capture owner mutates
// this table, after serializing consumer release callbacks on its event queue.
struct VrxLease {
    uint64_t session;
    uint64_t sequence;
    uint64_t acquired_ns;
    uint32_t pending;     // bit per reader, assigned by the owner
    uint32_t returning;   // driver release in flight or failed
};

struct VrxClockWindow {
    uint64_t session;
    uint64_t counter_mask;  // 2^N - 1
    uint64_t tick0;
    uint64_t tick1;
    uint64_t ns0;
    uint64_t ns1;
};

extern "C" {
// Build once per calibrated camera. Never apply to a pose already in the display frame.
int vrx_display_from_camera(const VrxRigInput* input, double out[12]);
int vrx_decode_controller_imu(const uint8_t* packet, uint32_t size, uint64_t receiver_tick,
                              VrxControllerSample* sample);
// The reader never starts a radio, advances a shared cursor or writes into
// the receiver mapping. Start at the current head to exclude pre-wake history.
int vrx_open_nordic(const void* mapping, uint64_t bytes, uint64_t session, uint32_t channel,
                    VrxNordicCursor* cursor, const VrxReceiverClock* clock);
int vrx_next_nordic(const void* mapping, uint64_t bytes, uint64_t session, VrxNordicCursor* cursor,
                    VrxNordicObservation* out, const VrxReceiverClock* clock);
// Each row consists of two adjacent 640-pixel streams. Buffers must be disjoint.
// Physical order is preserved. Mapping to logical roles requires actual calibration.
int vrx_split_raw10(const uint8_t* src, uint64_t bytes, uint32_t stride,
                    uint8_t* first, uint8_t* second, uint64_t capacity_each);
int vrx_split_y8(const uint8_t* src, uint64_t bytes, uint32_t stride,
                 uint8_t* first, uint8_t* second, uint64_t capacity_each);
int vrx_map_tick(const VrxClockWindow* clock, uint64_t session, uint64_t tick, uint64_t* ns);
int vrx_acquire(VrxLease* lease, uint64_t session, uint64_t sequence, uint64_t acquired_ns,
                uint32_t readers);
// Exactly the final reader sets release_driver. The slot remains busy until
// a successful driver return is explicitly acknowledged.
int vrx_release(VrxLease* lease, uint64_t session, uint64_t sequence, uint32_t reader,
                uint32_t* release_driver);
int vrx_returned(VrxLease* lease, uint64_t session, uint64_t sequence);
// Evaluate each physical hand separately. Environment frames use kNoSide and a null pulse.
int vrx_validate_cycle(const VrxCapture* frames, uint32_t count, uint64_t session,
                       uint64_t max_midpoint_skew_ns, VrxSide side, const VrxPulse* pulse,
                       uint64_t* common_overlap_ns);
int vrx_update_hand(VrxHand* state, const VrxInput* input, const VrxBond* bond, VrxEdges* out);
// One zero-initialized state per physical hand. Pass a fresh event from the
// corresponding ring, with receiver_ns converted to the session clock.
int vrx_controls(VrxControlState* state, const VrxNordicObservation* event, const VrxBond* bond,
                 uint32_t channel, uint64_t generation, VrxControls* out);
// One owner per hand. Pass the current receiver snapshot even with no new
// packets. Consume cancel on errors as well. kNoSample preserves prior levels.
int vrx_start_hand(VrxHandStream* stream, const void* mapping, uint64_t bytes, uint32_t channel,
                   uint64_t generation, const VrxReceiver* receiver, const VrxReceiverClock* clock);
int vrx_read_hand(VrxHandStream* stream, const void* mapping, uint64_t bytes, uint64_t generation,
                  const VrxReceiver* receiver, VrxHandFrame* out, const VrxReceiverClock* clock);
int vrx_stop_hand(VrxHandStream* stream, uint64_t generation, VrxEdges* edges);
// All Quest outputs require the same physical binding and the current
// receiver sample, even when individual fields (e.g. pressure) are bad.
int vrx_validate_frame(const VrxHandStream* stream, const VrxHandFrame* frame,
                       const VrxReceiver* receiver);
// Fill just the verified control fields in a caller-owned timed record.
// Discard on any error. Does not generate events to simulate lost tracking.
int vrx_button_fields(const VrxHandStream* stream, const VrxHandFrame* frame,
                      const VrxReceiver* receiver, VrxButtonData* record);
// HAL classification alone does not prove the physical binding.
VrxSide vrx_nordic_side(uint32_t channel);
uint32_t vrx_quest_hand_flags(uint32_t channel, const VrxBond* bond);
// Local CMS key, never a credential or proof of pairing.
uint64_t vrx_controller_id(uint32_t channel, const VrxBond* bond);
// Build a disconnected snapshot for one confirmed binding. Link updates
// require independent proof of a live stream. Do not publish on error.
int vrx_paired_identity(const VrxReceiver* state, uint32_t channel, uint64_t binding_request,
                        VrxPairedControllerInfo* out);
// Call only on a new receiver event, before notifying a link transition.
// The mask is Nordic_Get_Connect_State, not a tracking or Bluetooth flag.
int vrx_paired_live(const VrxReceiver* state, const VrxHandStream* stream, const VrxHandFrame* frame,
                    uint32_t connected_mask, VrxPairedControllerInfo* out);
// Single serialized transaction. Local request IDs reject late callbacks,
// but are not carried on the wire. Only the transport can attest freshness.
int vrx_begin_query(VrxReceiver* state, uint64_t request, VrxQuery query, uint32_t refresh_mask);
int vrx_finish_query(VrxReceiver* state, uint64_t request, VrxReadback source,
                     const uint8_t* reply, uint32_t size);
const VrxLed* vrx_nordic_leds(uint32_t channel, const VrxBond* bond, uint32_t* count);
}
