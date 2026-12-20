package local.vrx.bridge;

/** One physical hand, with elapsedRealtime deadlines and BOOTTIME capture stamps. */
final class ControllerPoseHealth {
    enum Action { WAIT, FROZEN, FIRST_POSE, REINITIALIZE, PREDICTION }

    private long lastCapture, advancedAt = -1, failedSince = -1;
    private boolean published, retried;
    private long retryAt, lastSuccessAt = -1;

    boolean needsNewSession(long now) {
        // After refreshing the mapping a live Lost stream can replace
        // the frozen one before its first usable pose. Do not reset it.
        return retried && now - retryAt >= 2000
                && (now - advancedAt >= 1500 || failedSince >= 0 && now - failedSince >= 2000);
    }

    private boolean healthy(long now) {
        return lastSuccessAt >= 0 && now - lastSuccessAt < 250 && !retried && failedSince < 0;
    }

    // Never cycle the shared client for a single bad hand when a peer
    // is still acquiring or tracking. The budget survives host recreation.
    static final class Session {
        private boolean attempted;
        private long goodSince = -1;

        void idle() {
            attempted = false;
            goodSince = -1;
        }

        boolean restart(long now, ControllerPoseHealth left, ControllerPoseHealth right) {
            if (left == null && right == null) return false;
            boolean healthy = (left != null && left.healthy(now)) || (right != null && right.healthy(now));
            if (healthy) {
                if (goodSince < 0) goodSince = now;
                if (now - goodSince >= 5000) attempted = false;
            } else {
                goodSince = -1;
            }
            if (attempted || (left != null && !left.needsNewSession(now))
                    || (right != null && !right.needsNewSession(now))) return false;
            attempted = true;
            return true;
        }
    }

    void accepted(long now, long captureNs) {
        lastCapture = captureNs;
        advancedAt = now;
        lastSuccessAt = now;
        failedSince = -1;
        published = true;
        retried = false;
    }

    Action missing(long now, long captureNs, boolean uninitialized, boolean rawTracked) {
        if (advancedAt < 0 || captureNs > lastCapture) {
            lastCapture = captureNs;
            advancedAt = now;
        }
        // A moving ring with Lost frames is a live producer. Occlusion alone
        // must never tear down the input channel or the other hand.
        // SCTRL can re-enter NotInitialized with advancing captures after
        // a mode switch. A successful pose before that switch is irrelevant.
        if (!uninitialized && !rawTracked) failedSince = -1;
        else if (failedSince < 0) failedSince = now;
        if (retried) return Action.WAIT;
        Action action;
        if (now - advancedAt >= 1500) action = Action.FROZEN;
        else if (failedSince >= 0 && now - failedSince >= 3000)
            action = !uninitialized ? Action.PREDICTION
                    : published ? Action.REINITIALIZE : Action.FIRST_POSE;
        else return Action.WAIT;
        retried = true;
        retryAt = now;
        return action;
    }
}
