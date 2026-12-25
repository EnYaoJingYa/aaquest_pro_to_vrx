// Do not start Quest's optional Zapper/RPC worker when VRX has no IZapper.
//
// trackingservice constructs SelftrackState with createZapStream(). On a
// normal Quest the provider exists and the worker is started below. VRX has
// no Zapper hardware/provider, so createZapStream() returns NULL. The stock
// startCapability() still spawned CtrlSelfTrack, whose first instruction
// dereferenced SelftrackState::zapStream_ (+0x98) and crashed.
//
// Preserve the original state-capability lifecycle, but skip only the
// worker thread when the stream is absent. If a stream is present, retain the
// original "already running else spawn" decision.
.text
.global vrx_trackingservice_zap_start
vrx_trackingservice_zap_start:
    ldr x9, [x21, #0x98]
    cbz x9, already_done
    ldr x8, [x21]
    cbnz x8, already_done
    b spawn
already_done:
    b unlock_and_return
