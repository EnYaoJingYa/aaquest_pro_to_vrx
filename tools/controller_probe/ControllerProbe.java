package local.vrx.bridge;

import android.app.Instrumentation;
import android.content.*;
import android.os.*;
import java.util.Arrays;
import java.util.concurrent.*;

public final class ControllerProbe extends Instrumentation {
    private class Binding implements ServiceConnection, AutoCloseable {
        private final ArrayBlockingQueue<IBinder> replies = new ArrayBlockingQueue<>(1);
        Binding(Intent intent) {
            if (!getTargetContext().bindService(intent, this, Context.BIND_AUTO_CREATE)) {
                throw new IllegalStateException("Not available: " + intent);
            }
        }
        public void onServiceConnected(ComponentName n, IBinder binder) { replies.offer(binder); }
        public void onServiceDisconnected(ComponentName n) {}
        IBinder await() throws Exception {
            IBinder b = replies.poll(4, TimeUnit.SECONDS);
            if (b == null) throw new IllegalStateException("Service timeout");
            return b;
        }
        public void close() { getTargetContext().unbindService(this); }
    }
    private void emit(String s) {
        Bundle b = new Bundle();
        b.putString("stream", s + "\n");
        sendStatus(0, b);
    }
    public void onCreate(Bundle args) { super.onCreate(args); start(); }
    private static String vec(float[] v) { return Arrays.toString(v).replace(" ", ""); }
    private static String offset(LenovoControllerHost.PoseCalibration c) {
        return c == null ? "none" : vec(c.orientationCorrectionDegrees) + "/" + vec(c.positionOffsetMeters);
    }
    public void onStart() {
        int count = 0;
        try (Binding input = new Binding(LenovoControllerHost.serviceIntent());
             Binding raw = new Binding(new Intent("com.shadowcreate.service.handshank.action.Main")
                    .setClassName("com.shadowcreator.service.handshank",
                                 "com.shadowcreator.service.handshank.HandShankService"));
             LenovoControllerHost host = new LenovoControllerHost(input.await(), raw.await(),
                 new LenovoControllerHost.Events() {
                     public void connectionChanged(int id, int state) {}
                     public void batteryChanged(int id, int level) {}
                     public void recentered() {}
                 })) {
            int slots = Math.min(2, host.deviceCount());
            emit("slots=" + slots);
            LenovoControllerPoseBridge.LocalProbe[] probes = new LenovoControllerPoseBridge.LocalProbe[slots];
            LenovoControllerHost.VendorPoseChannels[] rings = new LenovoControllerHost.VendorPoseChannels[slots];
            try {
                for (int frame=0; frame<260; frame++) {
                    for (int i=0; i<slots; i++) {
                        try {
                            int type = host.controllerType(i);
                            if (frame == 0 || frame % 50 == 0)
                                emit("slot=" + i + " type=" + type + " connected=" + host.connected(i)
                                     + " grip=" + offset(host.gripCalibration(i))
                                     + " aim=" + offset(host.aimCalibration(i)));
                            if (!host.connected(i)) continue;
                            if (probes[i] == null) {
                                if (rings[i] == null) rings[i] = host.vendorPoseChannels(i);
                                probes[i] = new LenovoControllerPoseBridge.LocalProbe(host, i, type, rings[i]);
                            }
                            LenovoControllerPoseBridge.LocalProbe.Reading r = probes[i].read(80000000L);
                            LenovoControllerPrediction.PoseSample v = r.sample;
                            if (v == null || r.measurementNs <= 0 || !r.calibrated ||
                                    !(r.predictedQuality > 0 && r.rawQuality > 0)) {
                                if (frame % 30 == 0) emit("invalid slot=" + i + " code=" + r.rawCode
                                        + " raw=" + r.rawQuality + " error=" + r.predictionError);
                                continue;
                            }
                            emit("sample hand=" + (2-type) + " t=" + v.targetNs + " measured=" + r.measurementNs
                                + " quality=" + v.quality + " body=" + vec(v.positionMeters)
                                + " q=" + vec(v.orientationXyzw) + " grip=" + vec(v.grip.positionMeters)
                                + " gq=" + vec(v.grip.orientationXyzw) + " aim=" + vec(v.aim.positionMeters)
                                + " aq=" + vec(v.aim.orientationXyzw) + " v=" + vec(v.linearVelocity)
                                + " w=" + vec(v.angularVelocity));
                            count++;
                        } catch (Exception ex) {
                            if (frame % 40 == 0) emit("slot=" + i + " error=" + ex);
                        }
                    }
                    SystemClock.sleep(32);
                }
            } finally {
                for (LenovoControllerHost.VendorPoseChannels ring : rings) if (ring != null) ring.close();
            }
        } catch (Throwable ex) { emit("error=" + ex); }
        emit("samples=" + count);
        finish(count > 0 ? -1 : 0, new Bundle());
    }
}
