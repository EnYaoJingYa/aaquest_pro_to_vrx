package local.vrx.bridge;

import java.util.Arrays;

/** Aggregate evidence only. The measurement timestamp and input poses never leave the process. */
final class ControllerPoseTally {
    int offline, online, rawPositive, predicted, calibrated, fresh, distinct, duplicate, reversed;
    int rawErrors, predictionErrors, invalidCalibration, timingErrors, stateErrors, generationChanges;
    final int[] statuses = new int[5]; // OEM status 0..3 or other, not a tracking claim.
    private long lastBootNs;
    private int currentEpochDistinct, bestEpochDistinct;

    boolean hasEvidence() { return bestEpochDistinct >= 2; }
    private String lastFailure = "none";

    void resetEpoch() {
        lastBootNs = 0;
        currentEpochDistinct = 0;
        generationChanges++;
    }

    void stateError(String reason) {
        stateErrors++;
        lastFailure = reason;
    }

    void add(LenovoControllerPoseBridge.LocalProbe.Reading sample, long maxAgeNs) {
        boolean raw = sample.rawCode == 0 && sample.bootNs > 0 && Float.isFinite(sample.rawStatus)
                && Float.isFinite(sample.rawQuality) && sample.rawQuality > 0;
        if (raw) {
            rawPositive++;
            int status = (int) sample.rawStatus;
            statuses[status >= 0 && status <= 3 && status == sample.rawStatus ? status : 4]++;
        } else {
            rawErrors++;
            lastFailure = "raw:" + sample.rawCode;
        }
        if (sample.predictionError != null || !(sample.predictedQuality > 0 && sample.predictedQuality <= 1)) {
            predictionErrors++;
            lastFailure = sample.predictionError != null
                    ? "prediction:" + sample.predictionError.getMessage() : "prediction:invalid_quality";
            return;
        }
        predicted++;
        if (!sample.calibrated) {
            invalidCalibration++;
            lastFailure = "calibration:invalid_grip_or_aim";
            return;
        }
        calibrated++;
        if (!raw) return;
        if (sample.endCode != 0 || sample.measurementNs <= 0 || maxAgeNs <= 0 ||
                sample.measurementNs > sample.targetNs || sample.targetNs - sample.measurementNs > maxAgeNs) {
            timingErrors++;
            if (sample.endCode != 0) lastFailure = "second_read:" + sample.endCode;
            else if (sample.measurementNs <= 0) lastFailure = "correlation:" + sample.measurementNs;
            else lastFailure = "correlation:target_outside_window";
            return;
        }
        if (sample.bootNs < lastBootNs) {
            reversed++;
            lastFailure = "correlation:reversed";
            return;
        }
        fresh++;
        // Distinctness uses the hardware timestamp, not noisy converted clocks.
        if (sample.bootNs == lastBootNs) duplicate++;
        else {
            distinct++;
            bestEpochDistinct = Math.max(bestEpochDistinct, ++currentEpochDistinct);
            lastBootNs = sample.bootNs;
        }
    }

    @Override public String toString() {
        return "offline=" + offline + " online=" + online + " rawPositive=" + rawPositive
                + " statusBins0123Other=" + Arrays.toString(statuses)
                + " predicted=" + predicted + " calibrated=" + calibrated
                + " fresh=" + fresh + " distinct=" + distinct + " duplicate=" + duplicate
                + " reversed=" + reversed + " rawErrors=" + rawErrors
                + " predictionErrors=" + predictionErrors + " invalidCalibration=" + invalidCalibration
                + " timingErrors=" + timingErrors + " stateErrors=" + stateErrors
                + " bestEpochDistinct=" + bestEpochDistinct + " generationChanges=" + generationChanges + " lastFailure=" + lastFailure;
    }
}
