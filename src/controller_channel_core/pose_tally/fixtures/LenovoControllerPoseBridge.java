package local.vrx.bridge;
import java.io.IOException;
final class LenovoControllerPoseBridge {
    static final class LocalProbe {
        static final class Reading {
            int rawCode, endCode;
            int rawCursor;
            long bootNs, measurementNs, targetNs;
            float rawQuality, rawStatus, predictedQuality;
            boolean calibrated;
            IOException predictionError;
        }
    }
}
