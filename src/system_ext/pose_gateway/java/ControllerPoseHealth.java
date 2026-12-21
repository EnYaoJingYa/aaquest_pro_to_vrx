package local.vrx.bridge;

/** One physical hand, with elapsedRealtime deadlines and BOOTTIME capture stamps. */
final class ControllerPoseHealth {
    enum Action { WAIT, FROZEN, FIRST_POSE, UNINITIALIZED, PREDICTION }

    private long lastCapture, advancedAt = -1, failedSince = -1;
    private boolean published, reported;

    void accepted(long now, long captureNs) {
        lastCapture = captureNs;
        advancedAt = now;
        failedSince = -1;
        published = true;
        reported = false;
    }

    Action missing(long now, long captureNs, boolean uninitialized, boolean rawTracked) {
        if (advancedAt < 0 || captureNs > lastCapture) {
            if (!uninitialized && !rawTracked) reported = false;
            lastCapture = captureNs;
            advancedAt = now;
        }
        // Lost with advancing samples is an active producer, not a frozen channel.
        // SCTRL can re-enter NotInitialized with advancing captures after
        // a mode switch. A successful pose before that switch is irrelevant.
        if (!uninitialized && !rawTracked) failedSince = -1;
        else if (failedSince < 0) failedSince = now;
        if (reported) return Action.WAIT;
        Action action;
        if (now - advancedAt >= 1500) action = Action.FROZEN;
        else if (failedSince >= 0 && now - failedSince >= 3000)
            action = !uninitialized ? Action.PREDICTION
                    : published ? Action.UNINITIALIZED : Action.FIRST_POSE;
        else return Action.WAIT;
        reported = true;
        return action;
    }
}
