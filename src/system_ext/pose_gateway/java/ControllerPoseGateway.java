package local.vrx.bridge;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.Service;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.ServiceConnection;
import android.net.LocalSocket;
import android.net.LocalSocketAddress;
import android.os.IBinder;
import android.os.SystemClock;
import android.system.ErrnoException;
import android.util.Log;

import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicLong;

/**
 * Reads the OEM's finalized controller poses and sends private, binary samples
 * to the system adapter. It never writes Quest tracking memory or synthesizes
 * a sample when the OEM source is unavailable.
 */
public final class ControllerPoseGateway extends Service {
    private static final String TAG = "ControllerPoseGateway";
    private static final String SOCKET = "vrx.controller.pose";
    private static final int MAGIC = 0x5658504f; // "OPXV", little-endian
    private static final int VERSION = 5;
    private static final int KIND_POSE = 1;
    private static final int KIND_INVALID = 2;
    private static final int KIND_HAPTIC_RESULT = 3;
    private static final int KIND_INPUT_EVENT = 4;
    // Closing an input ring is different from temporarily losing optical tracking.
    private static final int KIND_INPUT_RESET = 5;
    private static final int COMMAND_MAGIC = 0x5658434f; // "OCXV"
    private static final int COMMAND_BYTES = 32;
    private static final int COMMAND_VERSION = 1;
    private static final int COMMAND_HAPTIC = 1;
    private static final int MESSAGE_BYTES = 184;
    // Measured QVR controller captures were ~54.7 ms behind the prediction
    // target under motion. Keep a bounded 80 ms window so fresh, calibrated
    // OEM poses are not rejected by the old 50 ms cliff.
    private static final long MAX_AGE_NS = 80_000_000L;
    // The native side keeps a 250 ms loss grace period. Repeating an invalid
    // marker at 10 Hz guarantees it observes the loss without invalidating
    // both hands at the 125 Hz pose rate when one controller is absent/asleep.
    private static final long INVALID_REPEAT_MS = 100;
    private static final String CHANNEL = "vrx_controller_pose_gateway";
    private static final int NOTIFICATION = 0x5652;
    private static final String HANDSHANK_PACKAGE = "com.shadowcreator.service.handshank";
    private static final String HANDSHANK_SERVICE =
            "com.shadowcreator.service.handshank.HandShankService";
    private static final String HANDSHANK_ACTION =
            "com.shadowcreate.service.handshank.action.Main";

    private final AtomicBoolean running = new AtomicBoolean();
    private final AtomicLong[] slotGenerations = {
            new AtomicLong(1), new AtomicLong(1)
    };
    private final AtomicLong sequence = new AtomicLong();
    private final ArrayBlockingQueue<IBinder> endpoints = new ArrayBlockingQueue<>(1);
    private volatile IBinder handshankBinder;
    private Thread worker;
    private volatile boolean disconnected;
    private volatile boolean bound;
    private volatile boolean handshankBindingLost;
    private volatile boolean handshankBound;
    private boolean handshankStarted;
    private final long[] failureCounts = new long[2];
    private final long[] lastFailureLogs = new long[2];
    private final long[] sessionFailureCounts = new long[2];
    private final long[] sessionFailureLogs = new long[2];
    private final long[] inputFailureCounts = new long[2];
    private final long[] lastInputFailureLogs = new long[2];
    private final float[] lastLoggedTrigger = {Float.NaN, Float.NaN};
    private final float[] lastLoggedSqueeze = {Float.NaN, Float.NaN};
    private final long[][] lastAnalogLogMs = new long[2][2];
    private long lastSessionFailureLog;

    private final LenovoControllerHost.Events events = new LenovoControllerHost.Events() {
        @Override public void connectionChanged(int id, int state) {
            // IInputHost device ids are the plugin's two stable slots.
            // A change on one hand must not invalidate the other's pose.
            if (id >= 0 && id < slotGenerations.length) {
                slotGenerations[id].incrementAndGet();
            } else {
                slotGenerations[0].incrementAndGet();
                slotGenerations[1].incrementAndGet();
            }
        }

        @Override public void batteryChanged(int id, int level) {
            // Battery does not change pose identity or validity.
        }

        @Override public void recentered() {
            slotGenerations[0].incrementAndGet();
            slotGenerations[1].incrementAndGet();
        }
    };

    private final ServiceConnection connection = new ServiceConnection() {
        @Override public void onServiceConnected(ComponentName name, IBinder binder) {
            disconnected = false;
            endpoints.clear();
            endpoints.offer(binder);
        }

        @Override public void onServiceDisconnected(ComponentName name) {
            disconnected = true;
            slotGenerations[0].incrementAndGet();
            slotGenerations[1].incrementAndGet();
            endpoints.clear();
        }

        @Override public void onBindingDied(ComponentName name) {
            onServiceDisconnected(name);
        }

        @Override public void onNullBinding(ComponentName name) {
            onServiceDisconnected(name);
        }
    };

    private final ServiceConnection handshankConnection = new ServiceConnection() {
        @Override public void onServiceConnected(ComponentName name, IBinder binder) {
            handshankBinder = binder;
            handshankBindingLost = false;
            Log.i(TAG, "Original HandShankService bound for fresh descriptor transfer");
        }

        @Override public void onServiceDisconnected(ComponentName name) {
            handshankBinder = null;
            handshankBindingLost = true;
            slotGenerations[0].incrementAndGet();
            slotGenerations[1].incrementAndGet();
        }

        @Override public void onBindingDied(ComponentName name) {
            onServiceDisconnected(name);
        }

        @Override public void onNullBinding(ComponentName name) {
            onServiceDisconnected(name);
        }
    };

    private static boolean finitePose(float[] xyzw, float[] position) {
        if (xyzw == null || xyzw.length != 4 || position == null || position.length != 3) {
            return false;
        }
        double norm = 0;
        for (float value : xyzw) {
            if (!Float.isFinite(value)) return false;
            norm += value * value;
        }
        for (float value : position) {
            if (!Float.isFinite(value)) return false;
        }
        return Math.abs(norm - 1.0) < 0.02;
    }

    private static final class Source implements AutoCloseable {
        final int slot, type;
        LenovoControllerPoseBridge.LocalProbe probe;
        final ControllerPoseHealth health = new ControllerPoseHealth();
        final LenovoControllerInput input;
        final float optimalFrequency;
        LenovoControllerHost.VendorPoseChannels channels;
        volatile LenovoControllerPoseBridge.LocalProbe.Reading lastReading;
        long lastValidMs;
        long lastValidBootNs;

        LenovoControllerPoseBridge.LocalProbe.Reading observe()
                throws IOException, android.os.RemoteException {
            lastReading = null;
            LenovoControllerPoseBridge.LocalProbe.Reading reading = probe.read(MAX_AGE_NS);
            // A producer write can change the exposure angle by a whole
            // frame. Retry the complete read/predict/read transaction once.
            // Neither capture alone identifies a prediction spanning a write.
            if (reading.rawCode == -android.system.OsConstants.EAGAIN
                    || reading.endCode == -android.system.OsConstants.EAGAIN
                    || reading.measurementNs == -android.system.OsConstants.EAGAIN) {
                boolean crossing = reading.measurementNs == -android.system.OsConstants.EAGAIN;
                long start = reading.bootNs, end = reading.endBootNs;
                reading = probe.read(MAX_AGE_NS);
                if (crossing && Log.isLoggable("VrxCompat", Log.DEBUG)) {
                    Log.d("VrxCompat", "VrxCompat observation_retry slot=" + slot
                            + " crossed_ns=" + (end - start)
                            + " retry_measurement=" + reading.measurementNs);
                }
            }
            lastReading = reading;
            return reading;
        }

        void published(int hand, LenovoControllerPoseBridge.LocalProbe.Reading reading) {
            long now = SystemClock.elapsedRealtime();
            // Only attribute a prediction to the observed entry if the
            // producer did not advance during the call. Match native traces.
            if (reading.targetNs / 1_000_000 % 100 < 10
                    && reading.bootNs == reading.endBootNs
                    && reading.rawCursor == reading.endCursor
                    && Log.isLoggable("VrxCompat", Log.DEBUG)) {
                float[] p = reading.sample.positionMeters;
                Log.d("VrxCompat", "VrxCompat prediction hand=" + hand
                        + " target=" + reading.targetNs + " capture=" + reading.measurementNs
                        + " raw_y=" + reading.rawY + " delta=" + (p[0] - reading.rawX)
                        + "," + (p[1] - reading.rawY) + "," + (p[2] - reading.rawZ));
            }
            health.accepted(now, reading.bootNs);
            if (lastValidMs == 0) {
                Log.i(TAG, "OEM first pose hand=" + hand + " slot=" + slot
                        + " capture=" + reading.bootNs + " quality=" + reading.predictedQuality);
            }
            if (lastValidMs > 0 && now - lastValidMs >= 100) {
                Log.i(TAG, "OEM pose resumed hand=" + hand + " gapMs=" + (now - lastValidMs)
                        + " captureDeltaNs=" + (reading.bootNs - lastValidBootNs)
                        + " quality=" + reading.predictedQuality);
            }
            lastValidMs = now;
            lastValidBootNs = reading.bootNs;
        }

        Source(LenovoControllerHost host, int slot, int type)
                throws IOException, android.os.RemoteException {
            this.slot = slot;
            this.type = type;
            optimalFrequency = host.optimalHapticFrequency(slot);
            channels = host.vendorPoseChannels(slot);
            if (channels == null) throw new IOException("Missing controller channels");
            try {
                probe = new LenovoControllerPoseBridge.LocalProbe(
                        host, slot, type, channels);
                try {
                    input = new LenovoControllerInput(host, slot);
                } catch (ErrnoException unavailable) {
                    throw new IOException("OEM event ring unavailable", unavailable);
                }
            } catch (IOException | android.os.RemoteException
                     | RuntimeException unavailable) {
                try { channels.close(); } catch (IOException ignored) { }
                throw unavailable;
            }
        }

        @Override public void close() {
            try {
                input.close();
            } finally {
                try { channels.close(); } catch (IOException ignored) { }
            }
        }

    }

    private final class Transport {
        private final Object writeLock = new Object();
        private LocalSocket socket;
        private OutputStream output;
        private Thread reader;
        private volatile LenovoControllerHost activeHost;
        private volatile Source[] activeSources;

        boolean send(ByteBuffer message) {
            synchronized (writeLock) {
                try {
                    if (output == null) {
                        socket = new LocalSocket();
                        socket.connect(new LocalSocketAddress(
                                SOCKET, LocalSocketAddress.Namespace.ABSTRACT));
                        output = socket.getOutputStream();
                        InputStream stream = socket.getInputStream();
                        reader = new Thread(() -> readCommands(stream), "vrx-pose-gateway-haptics");
                        reader.start();
                    }
                    output.write(message.array());
                    output.flush();
                    return true;
                } catch (IOException unavailable) {
                    close();
                    return false;
                }
            }
        }

        synchronized void attach(LenovoControllerHost host, Source[] sources) {
            activeHost = host;
            activeSources = sources;
        }

        void detach(LenovoControllerHost host) {
            if (activeHost == host) {
                activeSources = null;
                activeHost = null;
            }
        }

        private void readExactly(InputStream stream, byte[] target) throws IOException {
            int offset = 0;
            while (offset < target.length) {
                int count = stream.read(target, offset, target.length - offset);
                if (count < 0) throw new IOException("Native pose gateway closed");
                offset += count;
            }
        }

        private void readCommands(InputStream input) {
            byte[] raw = new byte[COMMAND_BYTES];
            try {
                while (running.get()) {
                    readExactly(input, raw);
                    ByteBuffer command = ByteBuffer.wrap(raw).order(ByteOrder.LITTLE_ENDIAN);
                    int magic = command.getInt();
                    int version = command.getShort() & 0xffff;
                    int kind = command.getShort() & 0xffff;
                    int hand = command.get();
                    command.get();
                    command.getShort();
                    int request = command.getInt();
                    if (magic != COMMAND_MAGIC || version != COMMAND_VERSION
                            || kind != COMMAND_HAPTIC || hand < 0 || hand > 1) {
                        throw new IOException("Invalid native controller command");
                    }
                    long duration = command.getLong();
                    float frequency = command.getFloat();
                    float amplitude = command.getFloat();
                    boolean ok = false;
                    LenovoControllerHost host = activeHost;
                    Source[] sources = activeSources;
                    if (host != null && sources != null && duration > 0
                            && Float.isFinite(frequency) && frequency >= 0
                            && Float.isFinite(amplitude) && amplitude >= 0 && amplitude <= 1) {
                        // Active sources are indexed by handedness, matching
                        // Quest's per-hand device registration and routing.
                        Source source = sources[hand];
                        if (source != null && 2 - source.type == hand) {
                            try {
                                float effectiveFrequency =
                                        frequency > 0 ? frequency : source.optimalFrequency;
                                ok = host.vibrate(source.slot, duration,
                                        effectiveFrequency, amplitude);
                            } catch (android.os.RemoteException unavailable) {
                                ok = false;
                            }
                        }
                    }
                    synchronized (writeLock) {
                        if (reader != Thread.currentThread() || !send(acknowledge(hand, ok, request))) return;
                    }
                }
            } catch (IOException unavailable) {
                synchronized (writeLock) {
                    // A stale haptics reader must not tear down a replacement socket.
                    if (reader == Thread.currentThread()) close();
                }
            }
        }

        void close() {
            synchronized (writeLock) {
                if (socket != null) {
                    try { socket.close(); } catch (IOException ignored) { }
                }
                socket = null;
                output = null;
                reader = null;
            }
        }

        void resetInput(int hand) {
            if (!send(header(KIND_INPUT_RESET, hand, false, sequence.incrementAndGet()))) {
                Log.w(TAG, "input reset transport closed hand=" + hand);
            }
        }
    }

    private static ByteBuffer header(int kind, int hand, boolean valid, long sequence) {
        ByteBuffer message = ByteBuffer.allocate(MESSAGE_BYTES).order(ByteOrder.LITTLE_ENDIAN);
        message.putInt(MAGIC);
        message.putShort((short) VERSION);
        message.putShort((short) kind);
        message.put((byte) hand);
        message.put((byte) (valid ? 1 : 0));
        message.putShort((short) 0);
        message.putInt((int) sequence);
        return message;
    }

    private ByteBuffer invalidate(int hand) {
        ByteBuffer message = header(KIND_INVALID, hand, false, sequence.incrementAndGet());
        message.position(64);
        return message;
    }

    private ByteBuffer acknowledge(int hand, boolean ok, int request) {
        ByteBuffer message = header(KIND_HAPTIC_RESULT, hand, ok, sequence.incrementAndGet());
        message.putInt(request);
        message.putInt(ok ? 1 : 0);
        message.position(MESSAGE_BYTES);
        return message;
    }

    private ByteBuffer encodeInputEvent(int hand, LenovoControllerInput.Event event) {
        ByteBuffer message = header(KIND_INPUT_EVENT, hand, true, sequence.incrementAndGet());
        message.putLong(event.factoryTimestamp);
        message.putInt(event.control.identifier());
        message.putInt(event.control.component());
        message.putFloat(pressureValue(event));
        message.putFloat(event.y);
        message.position(MESSAGE_BYTES);
        return message;
    }

    private static float pressureValue(LenovoControllerInput.Event event) {
        if (event.control != LenovoControllerInput.Control.TRIGGER_VALUE
                && event.control != LenovoControllerInput.Control.SQUEEZE_VALUE) {
            return event.value;
        }
        // ShadowCreatorDevice.javaUpdateEvent_Oculus emits (10 - raw) / 10,
        // including negative values for raw 11..15. The original v74 direct
        // encoder clamps at 0, so keep the same endpoints on the gateway path.
        if (event.value <= 0f) return 0f;
        if (event.value >= 1f) return 1f;
        return event.value;
    }

    private void logAnalogEvent(int hand, LenovoControllerInput.Event event) {
        if (event.control != LenovoControllerInput.Control.TRIGGER_VALUE
                && event.control != LenovoControllerInput.Control.SQUEEZE_VALUE) {
            return;
        }
        if (!Log.isLoggable("VrxCompat", Log.DEBUG)) return;
        long now = SystemClock.elapsedRealtime();
        int axis = event.control == LenovoControllerInput.Control.TRIGGER_VALUE ? 0 : 1;
        float[] previous = event.control == LenovoControllerInput.Control.TRIGGER_VALUE
                ? lastLoggedTrigger : lastLoggedSqueeze;
        Float old = previous[hand];
        boolean changed = !Float.isFinite(old)
                || Math.abs(event.value - old) >= 0.05f;
        if (!changed || (lastAnalogLogMs[hand][axis] != 0
                && now - lastAnalogLogMs[hand][axis] < 40)) {
            return;
        }
        lastAnalogLogMs[hand][axis] = now;
        previous[hand] = event.value;
        Log.i(TAG, "controller analog hand=" + hand + " control=" + event.control
                + " raw=" + event.value + " normalized=" + pressureValue(event));
    }

    private ByteBuffer encode(int hand, long observedEpoch,
                              LenovoControllerPoseBridge.LocalProbe.Reading evidence,
                              LenovoControllerPrediction.PoseSample pose) {
        ByteBuffer message = header(KIND_POSE, hand, true, sequence.incrementAndGet());
        message.putLong(pose.targetNs);
        message.putLong(evidence.measurementNs);
        message.putFloat(pose.quality);
        message.putInt(1);
        message.putLong(observedEpoch);
        putPose(message, pose.grip);
        putPose(message, pose.aim);
        putVector(message, pose.linearVelocity);
        putVector(message, pose.angularVelocity);
        for (float value : pose.orientationXyzw) message.putFloat(value);
        for (float value : pose.positionMeters) message.putFloat(value);
        message.putInt(0);
        putVector(message, pose.linearAcceleration);
        putVector(message, pose.angularAcceleration);
        if (message.position() != MESSAGE_BYTES) {
            throw new IllegalStateException("Pose message size mismatch");
        }
        return message;
    }

    private static void putPose(ByteBuffer message,
                                LenovoControllerPrediction.CalibratedPose pose) {
        for (float value : pose.orientationXyzw) message.putFloat(value);
        for (float value : pose.positionMeters) message.putFloat(value);
    }

    private static void putVector(ByteBuffer message, float[] values) {
        if (values == null || values.length != 3) {
            throw new IllegalArgumentException("Expected three-vector");
        }
        for (float value : values) message.putFloat(value);
    }

    private boolean bindSource(Context context) {
        return context.bindService(
                LenovoControllerHost.serviceIntent(), connection, Context.BIND_AUTO_CREATE);
    }

    private boolean startHandshankService(Context context) {
        try {
            ComponentName started = context.startForegroundService(
                    new Intent(HANDSHANK_ACTION).setClassName(
                            HANDSHANK_PACKAGE, HANDSHANK_SERVICE));
            if (started != null) {
                Log.i(TAG, "Original HandShankService foreground start requested");
                return true;
            }
        } catch (RuntimeException unavailable) {
            Log.w(TAG, "Original HandShankService foreground start unavailable", unavailable);
        }
        return false;
    }

    private boolean bindHandshank(Context context) {
        try {
            return context.bindService(
                    new Intent(HANDSHANK_ACTION).setClassName(
                            HANDSHANK_PACKAGE, HANDSHANK_SERVICE),
                    handshankConnection, Context.BIND_AUTO_CREATE);
        } catch (RuntimeException unavailable) {
            Log.w(TAG, "Original HandShankService bind unavailable", unavailable);
            return false;
        }
    }

    private void logSampleFailure(int hand, Source source, Exception failure) {
        long count = ++failureCounts[hand];
        long now = SystemClock.elapsedRealtime();
        if (count == 1 || count % 100 == 0 || now - lastFailureLogs[hand] >= 10000) {
            lastFailureLogs[hand] = now;
            LenovoControllerPoseBridge.LocalProbe.Reading reading = source.lastReading;
            String raw = reading == null ? "" : " slot=" + source.slot
                    + " type=" + source.type
                    + " rawCaptureNs=" + reading.bootNs
                    + " rawCursor=" + reading.rawCursor
                    + " rawStatus=" + reading.rawStatus
                    + " rawQuality=" + reading.rawQuality
                    + " rawEndCode=" + reading.endCode;
            Log.w(TAG, "OEM sample unavailable hand=" + hand + " count=" + count
                    + raw + " reason=" + failure.getMessage());
        }
    }

    private void logHandSessionFailure(int slot, int hand, int type, Exception failure) {
        long count = ++sessionFailureCounts[slot];
        long now = SystemClock.elapsedRealtime();
        if (count == 1 || count % 100 == 0 || now - sessionFailureLogs[slot] >= 10000) {
            sessionFailureLogs[slot] = now;
            Log.w(TAG, "OEM hand session unavailable slot=" + slot + " hand=" + hand
                    + " type=" + type + " count=" + count
                    + " reason=" + failure.getMessage());
        }
    }

    private void logInputFailure(int hand, Source source, Exception failure) {
        long count = ++inputFailureCounts[hand];
        long now = SystemClock.elapsedRealtime();
        if (count == 1 || count % 100 == 0 || now - lastInputFailureLogs[hand] >= 10000) {
            lastInputFailureLogs[hand] = now;
            Log.w(TAG, "OEM input unavailable hand=" + hand + " count=" + count
                    + " slot=" + source.slot + " type=" + source.type
                    + " reason=" + failure.getMessage());
        }
    }

    private boolean sendInvalid(Transport transport, int hand, long[] lastInvalidMs) {
        long now = SystemClock.elapsedRealtime();
        if (lastInvalidMs[hand] == 0
                || now - lastInvalidMs[hand] >= INVALID_REPEAT_MS) {
            if (transport.send(invalidate(hand))) {
                lastInvalidMs[hand] = now;
                return true;
            }
        }
        return false;
    }

    /** Immutable-by-publication snapshot indexed by physical hand, not plugin slot. */
    private static Source[] snapshot(Source[] sources) {
        return new Source[] {sources[0], sources[1]};
    }

    private static int handForSlot(Source[] sources, int slot) {
        for (int hand = 0; hand < sources.length; hand++) {
            if (sources[hand] != null && sources[hand].slot == slot) return hand;
        }
        return -1;
    }

    private void closeSlot(Transport transport, LenovoControllerHost host,
                           Source[] sources, int slot, String reason) {
        int hand = handForSlot(sources, slot);
        if (hand < 0) return;
        Source source = sources[hand];
        sources[hand] = null;
        slotGenerations[slot].incrementAndGet();
        transport.resetInput(hand);
        // Readers only see immutable snapshots, so remove the closed session
        // before releasing its rings and haptic handle.
        transport.attach(host, snapshot(sources));
        try {
            source.close();
        } catch (RuntimeException failure) {
            Log.w(TAG, "OEM session close failed slot=" + slot, failure);
        }
        Log.i(TAG, "controller session closed hand=" + hand + " slot=" + slot
                + " type=" + source.type + " reason=" + reason);
    }

    private void work() {
        Context app = getApplicationContext();
        android.os.PowerManager power = app.getSystemService(android.os.PowerManager.class);
        Transport transport = new Transport();
        while (running.get()) {
            if (!handshankStarted) {
                handshankStarted = startHandshankService(app);
                if (!handshankStarted) {
                    SystemClock.sleep(500);
                    continue;
                }
            }
            if (!handshankBound || handshankBindingLost) {
                if (handshankBound) {
                    try { app.unbindService(handshankConnection); }
                    catch (RuntimeException ignored) { }
                }
                handshankBindingLost = false;
                handshankBound = bindHandshank(app);
                if (!handshankBound) {
                    SystemClock.sleep(500);
                    continue;
                }
            }
            IBinder remote = endpoints.peek();
            IBinder handshank = handshankBinder;
            if (remote == null || handshank == null || disconnected) {
                if (disconnected && bound) {
                    try { app.unbindService(connection); } catch (RuntimeException ignored) { }
                    bound = false;
                    disconnected = false;
                }
                if (!bound) bound = bindSource(app);
                SystemClock.sleep(bound ? 100 : 500);
                continue;
            }
            Log.i(TAG, "Using fresh HandShank ring descriptors for controller sessions");
            try (LenovoControllerHost host =
                         new LenovoControllerHost(remote, handshank, events)) {
                // Quest registers remote devices in a handedness slot and
                // routes every stream by that device identity. Keep the same
                // shape here: entries are indexed by physical hand, not by the
                // Lenovo plugin's Binder slot.
                Source[] sources = new Source[2];
                long[] nextConnectProbeMs = new long[2];
                long[] nextSourceRetryMs = new long[2];
                long[] lastInvalidMs = new long[2];
                int[] invalidBurstRemaining = new int[2];
                slotGenerations[0].incrementAndGet();
                slotGenerations[1].incrementAndGet();
                transport.attach(host, snapshot(sources));
                long nextPowerPoll = 0;
                boolean awake = false;
                try {
                    while (running.get() && !disconnected && endpoints.peek() == remote
                            && handshankBinder == handshank && !handshankBindingLost) {
                        long tick = SystemClock.elapsedRealtime();
                        if (tick >= nextPowerPoll) {
                            nextPowerPoll = tick + 150;
                            boolean interactive = power.isInteractive();
                            if (awake && !interactive) {
                                for (int slot = 0; slot < 2; ++slot) {
                                    closeSlot(transport, host, sources, slot, "screen off");
                                    transport.send(invalidate(slot));
                                }
                                host.setTracking(false);
                            }
                            awake = interactive;
                        }
                        if (!awake) {
                            SystemClock.sleep(50);
                            continue;
                        }
                        boolean anyActivity = false;
                        for (int hand = 0; hand < 2; hand++) {
                            if (invalidBurstRemaining[hand] > 0
                                    && sendInvalid(transport, hand, lastInvalidMs)) {
                                invalidBurstRemaining[hand]--;
                            }
                        }
                        for (int slot = 0; slot < 2; slot++) {
                            int hand = handForSlot(sources, slot);
                            long now = SystemClock.elapsedRealtime();
                            if (hand < 0) {
                                if (now < nextConnectProbeMs[slot]) continue;
                                // Lenovo exposes connected() by polling, not a
                                // per-device status stream. Probe an unused slot at
                                // 10 Hz instead of tying it to the live hand's rate.
                                nextConnectProbeMs[slot] = now + 100;
                            }
                            boolean connected;
                            int currentType = 0;
                            try {
                                connected = host.connected(slot);
                                if (connected && hand >= 0) currentType = host.controllerType(slot);
                            } catch (android.os.RemoteException | RuntimeException unavailable) {
                                // An empty or waking slot can fail independently. The
                                // current slot has no new evidence. Retire only its session.
                                logHandSessionFailure(slot, hand, 0, unavailable);
                                if (hand >= 0) {
                                    closeSlot(transport, host, sources, slot, "slot unavailable");
                                    invalidBurstRemaining[hand] = sendInvalid(
                                            transport, hand, lastInvalidMs) ? 4 : 5;
                                }
                                nextConnectProbeMs[slot] = now + 100;
                                continue;
                            }
                            if (!connected) {
                                if (hand >= 0) {
                                    closeSlot(transport, host, sources, slot, "disconnected");
                                    invalidBurstRemaining[hand] = sendInvalid(
                                            transport, hand, lastInvalidMs) ? 4 : 5;
                                }
                                nextConnectProbeMs[slot] = now + 100;
                                nextSourceRetryMs[slot] = 0;
                                continue;
                            }
                            if (hand >= 0 && currentType != sources[hand].type) {
                                closeSlot(transport, host, sources, slot, "hand reassigned");
                                transport.send(invalidate(hand));
                                nextSourceRetryMs[slot] = now + 100;
                                continue;
                            }
                            if (hand < 0) {
                                if (now < nextSourceRetryMs[slot]) continue;
                                int type = 0;
                                Source opening = null;
                                try {
                                    type = host.controllerType(slot);
                                    if (type != 1 && type != 2) {
                                        throw new IOException("Unknown controller type " + type);
                                    }
                                    hand = 2 - type;
                                    if (sources[hand] != null && sources[hand].slot != slot) {
                                        throw new IOException("Hand slot already registered by "
                                                + "plugin slot " + sources[hand].slot);
                                    }
                                    host.setTracking(true);
                                    long openingEpoch = slotGenerations[slot].get();
                                    opening = new Source(host, slot, type);
                                    if (!host.connected(slot)
                                            || handshank != handshankBinder || endpoints.peek() != remote
                                            || openingEpoch != slotGenerations[slot].get()
                                            || host.controllerType(slot) != type) {
                                        opening.close();
                                        opening = null;
                                        throw new IOException(
                                                "Controller changed while opening session");
                                    }
                                    sources[hand] = opening;
                                    opening = null;
                                    lastInvalidMs[hand] = 0;
                                    invalidBurstRemaining[hand] = 0;
                                    transport.attach(host, snapshot(sources));
                                    Log.i(TAG, "controller session active hand=" + hand
                                            + " slot=" + slot + " type=" + type);
                                } catch (IOException | android.os.RemoteException
                                         | RuntimeException unavailable) {
                                    if (opening != null) opening.close();
                                    logHandSessionFailure(slot, hand, type, unavailable);
                                    nextSourceRetryMs[slot] = now + 250;
                                    continue;
                                }
                            }
                            Source source = sources[hand];
                            boolean poseValid = false;
                            try {
                                long epoch = slotGenerations[source.slot].get();
                                // LocalProbe owns the independent raw-before/raw-after
                                // observation. Preserve its exact target and evidence.
                                LenovoControllerPoseBridge.LocalProbe.Reading evidence =
                                        source.observe();
                                boolean stillConnected = host.connected(source.slot);
                                if (evidence.rawCode != 0 || evidence.endCode != 0
                                        || evidence.sample == null || evidence.predictionError != null
                                        || !evidence.calibrated
                                        || evidence.measurementNs <= 0
                                        || evidence.targetNs <= 0
                                        || evidence.predictedQuality <= 0
                                        || evidence.predictedQuality > 1
                                        || !stillConnected) {
                                    throw new IOException("OEM freshness failed raw="
                                            + evidence.rawCode + " end=" + evidence.endCode
                                            + " prediction=" + evidence.predictionError
                                            + " calibrated=" + evidence.calibrated
                                            + " measurement=" + evidence.measurementNs
                                            + " endCaptureNs=" + evidence.endBootNs
                                            + " endCursor=" + evidence.endCursor
                                            + " target=" + evidence.targetNs
                                            + " quality=" + evidence.predictedQuality
                                            + " connected=" + stillConnected);
                                }
                                // This exact prediction was bracketed by the two ring reads.
                                // A second call could cross into an unverified/lost frame.
                                LenovoControllerPrediction.PoseSample pose = evidence.sample;
                                if (pose.targetNs != evidence.targetNs
                                        || handshank != handshankBinder || endpoints.peek() != remote
                                        || !host.connected(source.slot)
                                        || host.controllerType(source.slot) != source.type
                                        || slotGenerations[source.slot].get() != epoch
                                        || !finitePose(pose.grip.orientationXyzw,
                                                pose.grip.positionMeters)
                                        || !finitePose(pose.aim.orientationXyzw,
                                                pose.aim.positionMeters)) {
                                    throw new IOException("OEM binding changed");
                                }
                                if (!transport.send(encode(hand, epoch, evidence, pose))) {
                                    throw new IOException("pose transport closed");
                                }
                                source.published(hand, evidence);
                                poseValid = true;
                            } catch (IOException unavailable) {
                                logSampleFailure(hand, source, unavailable);
                                sendInvalid(transport, hand, lastInvalidMs);
                                LenovoControllerPoseBridge.LocalProbe.Reading r = source.lastReading;
                                ControllerPoseHealth.Action action = source.health.missing(now,
                                        r == null ? 0 : r.bootNs,
                                        r != null && r.rawStatus == 0 && r.rawQuality == 0,
                                        r != null && r.rawCode == 0 && r.rawQuality > 0);
                                if (action != ControllerPoseHealth.Action.WAIT) {
                                    Log.w(TAG, "OEM pose fault hand=" + hand + " reason=" + action);
                                }
                            } catch (android.os.RemoteException | RuntimeException unavailable) {
                                logSampleFailure(hand, source, unavailable);
                                sendInvalid(transport, hand, lastInvalidMs);
                                closeSlot(transport, host, sources, slot,
                                        "pose session error");
                                invalidBurstRemaining[hand] = 4;
                                nextSourceRetryMs[slot] = now + 250;
                                continue;
                            }

                            // Input is an independent ring. A missed pose sample must
                            // not leave trigger/squeeze/buttons stuck or delayed.
                            try {
                                for (LenovoControllerInput.Event event : source.input.drain()) {
                                    logAnalogEvent(hand, event);
                                    if (!transport.send(encodeInputEvent(hand, event))) {
                                        throw new IOException("input transport closed");
                                    }
                                    anyActivity = true;
                                }
                            } catch (IOException unavailable) {
                                logInputFailure(hand, source, unavailable);
                                sendInvalid(transport, hand, lastInvalidMs);
                                closeSlot(transport, host, sources, slot,
                                        "input session error");
                                invalidBurstRemaining[hand] = 4;
                                nextSourceRetryMs[slot] = now + 250;
                            } catch (android.os.RemoteException | RuntimeException unavailable) {
                                logInputFailure(hand, source, unavailable);
                                sendInvalid(transport, hand, lastInvalidMs);
                                closeSlot(transport, host, sources, slot,
                                        "input session error");
                                invalidBurstRemaining[hand] = 4;
                                nextSourceRetryMs[slot] = now + 250;
                            }
                            // Keep the normal polling cadence during a brief optical
                            // dropout. Back off only when both hands stay inactive.
                            if (poseValid || (source.lastValidMs > 0
                                    && now - source.lastValidMs < 500)) anyActivity = true;
                        }
                        if (sources[0] == null && sources[1] == null) {
                            host.setTracking(false);
                        }
                        SystemClock.sleep(anyActivity ? 8 : 20);
                    }
                } finally {
                    transport.detach(host);
                    for (int hand = 0; hand < 2; hand++) {
                        if (sources[hand] != null) {
                            Source source = sources[hand];
                            transport.resetInput(hand);
                            sources[hand] = null;
                            try {
                                source.close();
                            } catch (RuntimeException failure) {
                                Log.w(TAG, "OEM session cleanup failed hand=" + hand, failure);
                            }
                        }
                    }
                }
            } catch (android.os.RemoteException | RuntimeException failure) {
                long now = SystemClock.elapsedRealtime();
                if (now - lastSessionFailureLog >= 1000) {
                    lastSessionFailureLog = now;
                    Log.w(TAG, "OEM session unavailable", failure);
                }
                transport.resetInput(0);
                transport.resetInput(1);
                transport.send(invalidate(0));
                transport.send(invalidate(1));
            }
            if (bound) {
                try { app.unbindService(connection); } catch (RuntimeException ignored) { }
                bound = false;
            }
            endpoints.clear();
            if (running.get()) SystemClock.sleep(500);
        }
        if (handshankBound) {
            try { app.unbindService(handshankConnection); }
            catch (RuntimeException ignored) { }
            handshankBound = false;
        }
        transport.close();
    }

    private final ControllerPairActivity.Watcher pairing = new ControllerPairActivity.Watcher();

    @Override public void onCreate() {
        super.onCreate();
        NotificationManager notifications = getSystemService(NotificationManager.class);
        notifications.createNotificationChannel(new NotificationChannel(
                CHANNEL, "VRX Controller Bridge", NotificationManager.IMPORTANCE_LOW));
        Notification notification = new Notification.Builder(this, CHANNEL)
                .setSmallIcon(android.R.drawable.stat_notify_sync_noanim)
                .setContentTitle("Lenovo VRX")
                .setContentText("手柄配对与连接状态 · Controllers")
                .setContentIntent(ControllerPairActivity.entry(this))
                .setOngoing(true)
                .build();
        startForeground(NOTIFICATION, notification);
        pairing.start(this);
        running.set(true);
        worker = new Thread(this::work, "vrx-controller-pose-gateway");
        worker.start();
    }

    @Override public void onDestroy() {
        pairing.close();
        running.set(false);
        if (worker != null) {
            try { worker.join(1000); } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
            }
        }
        super.onDestroy();
    }

    @Override public IBinder onBind(Intent intent) {
        return null;
    }

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        return START_NOT_STICKY;
    }
}
