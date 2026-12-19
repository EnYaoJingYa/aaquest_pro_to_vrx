package local.vrx.bridge;

import android.os.RemoteException;
import android.os.SharedMemory;
import android.system.ErrnoException;
import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;

/** Reads the original VRX controller plugin's event ring. */
public final class LenovoControllerInput implements AutoCloseable {
    private final LenovoControllerHost host;
    private final int id;
    private final SharedMemory memory;
    private final ByteBuffer mapping;
    private final Cursor cursor;
    private boolean closed;

    public LenovoControllerInput(LenovoControllerHost host, int id)
            throws RemoteException, ErrnoException, IOException {
        this.host = host;
        this.id = id;
        SharedMemory ring = host.eventMemory(id);
        if (ring == null) {
            throw new IOException("Lenovo controller event ring unavailable");
        }
        ByteBuffer mapped = null;
        boolean ready = false;
        try {
            mapped = ring.mapReadOnly();
            cursor = new Cursor(mapped);
            memory = ring;
            mapping = mapped;
            ready = true;
        } finally {
            if (!ready) {
                if (mapped != null) {
                    SharedMemory.unmap(mapped);
                }
                ring.close();
            }
        }
    }

    public synchronized List<Event> drain() throws RemoteException, IOException {
        if (closed) {
            throw new IOException("Lenovo controller event reader closed");
        }
        if (!host.connected(id)) {
            cursor.discard();
            throw new IOException("Lenovo controller is disconnected");
        }
        List<Event> events = cursor.drain();
        if (!events.isEmpty() && !host.connected(id)) {
            cursor.discard();
            throw new IOException("Lenovo controller disconnected during input read");
        }
        return events;
    }

    @Override
    public synchronized void close() {
        if (!closed) {
            closed = true;
            try {
                SharedMemory.unmap(mapping);
            } finally {
                memory.close();
            }
        }
    }

    public enum Control {
        SYSTEM_CLICK(8, 1), MENU_CLICK(29, 1),
        A_CLICK(17, 1), B_CLICK(18, 1), X_CLICK(19, 1), Y_CLICK(20, 1),
        A_TOUCH(17, 2), B_TOUCH(18, 2), X_TOUCH(19, 2), Y_TOUCH(20, 2),
        THUMBSTICK_CLICK(2, 1), THUMBSTICK_TOUCH(2, 2), THUMBSTICK_XY(2, 5),
        TRIGGER_TOUCH(4, 2), TRIGGER_VALUE(4, 4), SQUEEZE_VALUE(33, 4);

        private static final Control[] CONTROLS = values();
        private final int identifier;
        private final int component;

        Control(int identifier, int component) {
            this.identifier = identifier;
            this.component = component;
        }

        public int identifier() {
            return identifier;
        }

        public int component() {
            return component;
        }

        private static Control fromFactory(int identifier, int component) throws IOException {
            for (Control control : CONTROLS) {
                if (control.identifier == identifier && control.component == component) {
                    return control;
                }
            }
            throw new IOException("Unsupported Lenovo input event " + identifier + "/" + component);
        }
    }

    public static final class Event {
        public final long factoryTimestamp;
        public final Control control;
        /** Button state as 0 or 1, axis value, or thumbstick X. */
        public final float value;
        /** Thumbstick Y, otherwise zero. */
        public final float y;

        private Event(long factoryTimestamp, Control control, float value, float y) {
            this.factoryTimestamp = factoryTimestamp;
            this.control = control;
            this.value = value;
            this.y = y;
        }
    }

    static final class Cursor {
        private static final int HEADER_BYTES = 16;
        private static final int EVENT_BYTES = 24;
        private static final int CAPACITY = 120;

        private final ByteBuffer buffer;
        private int next;

        Cursor(ByteBuffer mapping) throws IOException {
            buffer = mapping.duplicate().order(ByteOrder.LITTLE_ENDIAN);
            if (buffer.limit() != HEADER_BYTES + EVENT_BYTES * CAPACITY
                    || buffer.getInt(4) != CAPACITY || buffer.getInt(8) != EVENT_BYTES) {
                throw new IOException("Invalid Lenovo controller event ring layout");
            }
            // The producer owns this ring and may already have published
            // events before this reader attached. Start at the current write
            // cursor so stale presses are not replayed on attach/reconnect.
            next = published();
        }

        private int published() throws IOException {
            int index = buffer.getInt(0);
            if (index < 0 || index >= CAPACITY) {
                throw new IOException("Invalid Lenovo controller event cursor " + index);
            }
            return index;
        }

        void discard() throws IOException {
            next = published();
        }

        List<Event> drain() throws IOException {
            for (int attempt = 0; attempt < 3; attempt++) {
                int published = published();
                int count = (published - next + CAPACITY) % CAPACITY;
                if (count == 0) {
                    return Collections.emptyList();
                }
                List<Event> events = new ArrayList<>(count);
                IOException invalid = null;
                try {
                    for (int index = 0; index < count; index++) {
                        Event event = decode(HEADER_BYTES + ((next + index) % CAPACITY) * EVENT_BYTES);
                        if (event != null) {
                            events.add(event);
                        }
                    }
                } catch (IOException failure) {
                    invalid = failure;
                }
                if (published() != published) {
                    continue;
                }
                if (invalid != null) {
                    throw invalid;
                }
                // Commit only after the complete stable batch is decoded;
                // otherwise an exception would silently consume valid events
                // preceding the malformed entry as well.
                next = published;
                return events;
            }
            throw new IOException("Lenovo controller event cursor changed during read");
        }

        private Event decode(int start) throws IOException {
            long timestamp = buffer.getLong(start);
            int identifier = buffer.getInt(start + 8);
            int component = buffer.getInt(start + 12);
            if (timestamp == 0 && identifier == 0 && component == 0) {
                return null; // The original plugin clears entries without changing the cursor.
            }
            Control control = Control.fromFactory(identifier, component);
            if (component == 1 || component == 2) {
                return new Event(timestamp, control, buffer.get(start + 16) != 0 ? 1 : 0, 0);
            }
            float value = buffer.getFloat(start + 16);
            float y = component == 5 ? buffer.getFloat(start + 20) : 0;
            if (!Float.isFinite(value) || !Float.isFinite(y)) {
                throw new IOException("Non-finite Lenovo controller input");
            }
            return new Event(timestamp, control, value, y);
        }
    }
}
