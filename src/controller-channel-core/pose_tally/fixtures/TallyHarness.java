package local.vrx.bridge;
import java.io.IOException;
final class TallyHarness {
    static int checks;
    static void check(boolean condition) {
        if (!condition) throw new AssertionError("check " + (checks + 1));
        checks++;
    }
    static LenovoControllerPoseBridge.LocalProbe.Reading sample(long boot) {
        LenovoControllerPoseBridge.LocalProbe.Reading item = new LenovoControllerPoseBridge.LocalProbe.Reading();
        item.bootNs=boot; item.measurementNs=1000; item.targetNs=1020;
        item.rawStatus=2; item.rawQuality=1; item.predictedQuality=1; item.calibrated=true;
        return item;
    }
    public static void main(String[] args) {
        ControllerPoseTally tally = new ControllerPoseTally();
        tally.add(sample(10), 30);
        check(!tally.hasEvidence() && tally.distinct == 1 && tally.fresh == 1);
        tally.add(sample(10), 30);
        check(tally.duplicate == 1 && !tally.hasEvidence());
        tally.add(sample(11), 30);
        check(tally.hasEvidence() && tally.distinct == 2 && tally.statuses[2] == 3);
        tally.add(sample(9), 30);
        check(tally.reversed == 1 && tally.distinct == 2);
        tally.resetEpoch();
        tally.add(sample(9), 30);
        check(tally.distinct == 3 && tally.generationChanges == 1);
        tally.add(sample(12), 19);
        check(tally.timingErrors == 1 && tally.distinct == 3);
        LenovoControllerPoseBridge.LocalProbe.Reading item = sample(13);
        item.rawQuality = Float.NaN;
        tally.add(item, 30);
        check(tally.rawErrors == 1 && tally.distinct == 3);
        item = sample(14); item.calibrated = false;
        tally.add(item, 30);
        check(tally.invalidCalibration == 1 && tally.distinct == 3);
        item = sample(15); item.predictionError = new IOException("synthetic");
        tally.add(item, 30);
        check(tally.predictionErrors == 1 && tally.distinct == 3);
        item = sample(16); item.rawStatus = 1.1f;
        tally.add(item, 30);
        check(tally.statuses[4] == 1 && tally.distinct == 4);
        tally.stateError("synthetic");
        check(tally.stateErrors == 1 && tally.toString().contains("lastFailure=synthetic"));
        check(tally.toString().contains("bestEpochDistinct=2"));
        System.out.println("PASS " + checks + " synthetic aggregate evidence checks");
    }
}
