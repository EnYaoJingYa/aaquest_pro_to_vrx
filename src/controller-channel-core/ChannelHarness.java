package local.vrx.bridge;
import java.io.Closeable;
import java.io.IOException;
final class ChannelHarness {
  static int checks;
  static void check(boolean condition) { checks++; if(!condition) throw new AssertionError(checks); }
  static final class Handle implements Closeable { int closes; boolean fail; public void close() throws IOException { closes++; if(fail) throw new IOException("synthetic"); } }
  static final class Wire implements ControllerChannels1154.Wire<Handle> {
    final Object[] data; int cursor;
    Wire(Object... data) { this.data=data; }
    public int available() { return (data.length-cursor)*4; }
    public int number() { return ((Integer)data[cursor++]).intValue(); }
    public Handle descriptor() { return (Handle)data[cursor++]; }
  }
  static void reject(Wire wire) { boolean failed=false; try { ControllerChannels1154.acquire(wire); } catch(IllegalArgumentException e) { failed=true; } check(failed); }
  public static void main(String[] args) throws Exception {
    try(ControllerChannels1154<Handle> c=ControllerChannels1154.acquire(new Wire(-1))) {check(c.state()==ControllerChannels1154.State.NULL_ARRAY);}
    try(ControllerChannels1154<Handle> c=ControllerChannels1154.acquire(new Wire(0))) {check(c.state()==ControllerChannels1154.State.EMPTY_ARRAY);}
    Handle a=new Handle(),b=new Handle();
    ControllerChannels1154<Handle> pair=ControllerChannels1154.acquire(new Wire(2,1,1,a,512008,1,1,b,27208));
    check(pair.state()==ControllerChannels1154.State.PAIR); check(pair.borrowImu()==a); check(pair.borrowPoseForPrediction()==b);
    pair.close(); pair.close(); check(a.closes==1&&b.closes==1);
    boolean closed=false; try{pair.borrowImu();}catch(IOException e){closed=true;} check(closed);
    Handle single=new Handle(); try(ControllerChannels1154<Handle> c=ControllerChannels1154.acquire(new Wire(2,1,1,single,512008,0))) {check(c.state()==ControllerChannels1154.State.IMU_ONLY); boolean notReady=false; try{c.borrowPoseForPrediction();}catch(IOException e){notReady=true;} check(notReady);} check(single.closes==1);
    reject(new Wire(1)); reject(new Wire(2,2)); reject(new Wire(0,99));
    Handle bad=new Handle(); reject(new Wire(2,1,1,bad,1)); check(bad.closes==1);
    Handle duplicate=new Handle(); reject(new Wire(2,1,1,duplicate,512008,1,1,duplicate,27208)); check(duplicate.closes==1);
    Handle x=new Handle(),y=new Handle(); x.fail=true; ControllerChannels1154<Handle> fail=ControllerChannels1154.acquire(new Wire(2,1,1,x,512008,1,1,y,27208));
    boolean closeFailed=false; try{fail.close();}catch(IOException e){closeFailed=true;} check(closeFailed); check(x.closes==1&&y.closes==1);
    System.out.println("PASS "+checks+" synthetic ownership/parser checks; no device or transport");
  }
}
