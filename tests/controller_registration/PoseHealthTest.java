package local.vrx.bridge;

import static local.vrx.bridge.ControllerPoseHealth.Action.*;

public final class PoseHealthTest {
    public static void main(String[] args) {
        ControllerPoseHealth left = new ControllerPoseHealth();
        ControllerPoseHealth right = new ControllerPoseHealth();
        // SCTRL publishes new NotInitialized frames, even though the radio is up.
        for (int i = 0; i < 3000; i += 30) {
            assert right.missing(i, i + 1, true, false) == WAIT;
        }
        assert right.missing(3000, 3001, true, false) == FIRST_POSE;
        assert right.missing(6000, 6001, true, false) == WAIT;
        left.accepted(5000, 4999);
        // Moving Lost frames must not be considered a frozen producer.
        for (int i = 0; i < 8000; i += 34) {
            assert left.missing(5010 + i, 5010 + i, false, false) == WAIT;
        }
        left.accepted(14000, 13999);
        assert left.missing(15499, 13999, false, true) == WAIT;
        assert left.missing(15500, 13999, false, true) == FROZEN;
        left.accepted(19000, 18999);
        for (int i = 0; i < 3000; i += 30) {
            assert left.missing(19010 + i, 19010 + i, false, true) == WAIT;
        }
        assert left.missing(22010, 22010, false, true) == PREDICTION;
        left.accepted(22100, 22100);
        left.accepted(27101, 27101);
        assert left.missing(28601, 27101, false, false) == FROZEN;
        // The same connected hand can drop back to NotInitialized after
        // a camera/session reset. Its capture timestamp keeps increasing.
        right.accepted(31000, 31000);
        for (int i = 0; i < 3000; i += 30) {
            assert right.missing(31010 + i, 31010 + i, true, false) == WAIT;
        }
        assert right.missing(34010, 34010, true, false) == UNINITIALIZED;
        for (int i = 1; i < 100; ++i) {
            long t = 34010 + 33 * i;
            assert right.missing(t, t, false, false) == WAIT;
        }
        assert right.missing(40000, 37277, false, false) == FROZEN;
    }
}
