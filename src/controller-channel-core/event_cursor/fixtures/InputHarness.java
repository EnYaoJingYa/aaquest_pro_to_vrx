package local.vrx.bridge;
import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.util.List;
import local.vrx.bridge.LenovoControllerInput.Control;
import local.vrx.bridge.LenovoControllerInput.Cursor;
import local.vrx.bridge.LenovoControllerInput.Event;

final class InputHarness {
    private static int checks;
    private static void check(boolean condition) {
        if (!condition) throw new AssertionError("Fixture " + (checks + 1));
        ++checks;
    }
    private static ByteBuffer ring(int published) {
        ByteBuffer bytes = ByteBuffer.allocate(16 + 24 * 120).order(ByteOrder.LITTLE_ENDIAN);
        bytes.putInt(0, published).putInt(4, 120).putInt(8, 24);
        return bytes;
    }
    private static void event(ByteBuffer bytes, int slot, long stamp, int id, int component, float x, float y) {
        int offset = 16 + 24*slot;
        bytes.putLong(offset, stamp).putInt(offset+8, id).putInt(offset+12, component);
        if (component == 1 || component == 2) bytes.put(offset+16, (byte)x);
        else bytes.putFloat(offset+16,x).putFloat(offset+20,y);
    }
    private static boolean rejects(Cursor cursor) {
        try { cursor.drain(); return false; } catch(IOException expected) { return true; }
    }
    public static void main(String[] args) throws Exception {
        ByteBuffer bytes = ring(119);
        event(bytes, 118, 1, 17, 1, 1, 0);
        Cursor cur = new Cursor(bytes);
        check(cur.drain().isEmpty());
        event(bytes,119,2,17,1,1,0);
        event(bytes,0,3,2,5,0.25f,-0.5f);
        bytes.putInt(0,1);
        List<Event> events=cur.drain();
        check(events.size()==2);
        check(events.get(0).control==Control.A_CLICK && events.get(0).value==1 && events.get(0).factoryTimestamp==2);
        check(events.get(1).control==Control.THUMBSTICK_XY && events.get(1).value==0.25f && events.get(1).y==-0.5f);
        check(cur.drain().isEmpty());
        event(bytes,1,4,17,1,0,0);
        bytes.putInt(0,2);
        check(cur.drain().get(0).value==0);
        event(bytes,2,5,18,2,1,0);
        event(bytes,3,6,4,4,Float.NaN,0);
        bytes.putInt(0,4);
        check(rejects(cur));
        event(bytes,3,6,4,4,0.75f,0);
        events=cur.drain();
        check(events.size()==2 && events.get(0).control==Control.B_TOUCH && events.get(1).value==0.75f);
        bytes.putInt(0,5);
        check(cur.drain().isEmpty());
        event(bytes,5,7,999,1,0,0);
        bytes.putInt(0,6);
        check(rejects(cur));
        cur.discard();
        check(cur.drain().isEmpty());
        bytes.putInt(0,120);
        check(rejects(cur));
        bytes.putInt(8,25);
        boolean invalid = false;
        try { new Cursor(bytes); } catch(IOException expected) { invalid=true; }
        check(invalid);
        System.out.println("PASS "+checks+" synthetic event-cursor checks");
    }
}
