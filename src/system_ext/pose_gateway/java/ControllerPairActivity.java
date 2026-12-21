package local.vrx.bridge;

import android.app.Activity;
import android.app.AlertDialog;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.graphics.Canvas;
import android.graphics.Paint;
import android.graphics.RectF;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.net.LocalSocket;
import android.net.LocalSocketAddress;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.view.Gravity;
import android.view.View;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import java.io.DataInputStream;
import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.util.Locale;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/** Only visible, local button clicks can change a slot. Intents carry no commands. */
public final class ControllerPairActivity extends Activity {
    static final int MAGIC = 0x31585256, STATUS = 0, BIND = 1, CANCEL = 2, UNBIND = 3, WATCH = 4;
    private static final int NOTICE = 0x5653;
    private static final String CHANNEL = "vrx_pairing";
    private static final int ACCENT = 0xff86e1d5, INK = 0xffecf3fa, DIM = 0xffadc0d4;
    private static final int BG = 0xff101923, CARD = 0xff1c2a3b;
    private final Handler main = new Handler(Looper.getMainLooper());
    private final ExecutorService io = Executors.newSingleThreadExecutor();
    private final Button[] actions = new Button[2];
    private final TextView[] states = new TextView[2];
    private final Pad[] diagrams = new Pad[2];
    private final int[] operations = new int[2];
    private TextView footer;
    private boolean visible, commandPending;
    private int pending;
    private int active = -1;
    private String error;
    private final Runnable poll = () -> submit(STATUS, 0);

    private static String tr(String zh, String en) {
        return Locale.getDefault().getLanguage().equals("zh") ? zh : en;
    }

    static PendingIntent entry(Context app) {
        Intent intent = new Intent(app, ControllerPairActivity.class)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_SINGLE_TOP);
        return PendingIntent.getActivity(app, 0, intent, PendingIntent.FLAG_IMMUTABLE);
    }

    private static void request(LocalSocket s, int op, int side) throws IOException {
        s.connect(new LocalSocketAddress("vrx.controller.management",
                LocalSocketAddress.Namespace.ABSTRACT));
        if (s.getPeerCredentials().getUid() != 1000)
            throw new IOException("Unexpected VRX controller service");
        s.getOutputStream().write(ByteBuffer.allocate(12).order(ByteOrder.LITTLE_ENDIAN)
                .putInt(MAGIC).putInt(op).putInt(side).array());
    }

    /** An explicit Quest CMS discovery opens a notification, never a bind window. */
    static final class Watcher implements AutoCloseable {
        private volatile boolean closed;
        private volatile LocalSocket socket;
        void start(Context app) {
            NotificationManager service = app.getSystemService(NotificationManager.class);
            service.createNotificationChannel(new NotificationChannel(CHANNEL,
                    tr("手柄配对", "Controller pairing"), NotificationManager.IMPORTANCE_HIGH));
            new Thread(() -> {
                long last = -30000;
                while (!closed) {
                    try (LocalSocket channel = new LocalSocket()) {
                        socket = channel;
                        if (closed) return;
                        request(channel, WATCH, 0);
                        int msg = Integer.reverseBytes(new DataInputStream(channel.getInputStream()).readInt());
                        long now = SystemClock.elapsedRealtime();
                        if (!closed && msg == MAGIC && now - last >= 30000) {
                            last = now;
                            service.notify(NOTICE, new Notification.Builder(app, CHANNEL)
                                    .setSmallIcon(android.R.drawable.ic_menu_manage)
                                    .setContentTitle(tr("配对联想 VRX 手柄", "Pair VRX controllers"))
                                    .setContentText(tr("点此选择手柄。左手 X + 三横键，右手 B + 方形键。",
                                            "Select a hand. Left X + Menu, right B + square."))
                                    .setContentIntent(entry(app)).setAutoCancel(true)
                                    .setTimeoutAfter(60000).build());
                        }
                    } catch (IOException | RuntimeException e) {
                        if (!closed) SystemClock.sleep(2000);
                    } finally {
                        socket = null;
                    }
                }
            }, "vrx-pairing-notices").start();
        }
        @Override public void close() {
            closed = true;
            LocalSocket s = socket;
            if (s != null) {
                try { s.shutdownInput(); } catch (IOException ignored) {}
                try { s.close(); } catch (IOException ignored) {}
            }
        }
    }

    private int dp(int d) { return Math.round(getResources().getDisplayMetrics().density * d); }

    private static GradientDrawable box(int color, float radius) {
        GradientDrawable d = new GradientDrawable();
        d.setColor(color);
        d.setCornerRadius(radius);
        return d;
    }

    private TextView text(LinearLayout parent, String message, int size, int color) {
        TextView t = new TextView(this);
        t.setText(message);
        t.setTextSize(size);
        t.setTextColor(color);
        t.setPadding(0, dp(4), 0, dp(4));
        t.setGravity(Gravity.CENTER);
        parent.addView(t, -1, -2);
        return t;
    }

    private String side(int i) {
        return i == 0 ? tr("左手柄", "Left") : tr("右手柄", "Right");
    }

    // VRX face as seen from above. The right controller has A/B and a square key.
    private final class Pad extends View {
        final boolean left;
        boolean pairing, live;
        final Paint pen = new Paint(Paint.ANTI_ALIAS_FLAG);
        Pad(int i) {
            super(ControllerPairActivity.this);
            left = i == 0;
            pen.setTypeface(Typeface.DEFAULT_BOLD);
            pen.setTextAlign(Paint.Align.CENTER);
        }
        void disc(Canvas c, int x, int y, int r, int color) {
            pen.setColor(color);
            c.drawCircle(x, y, r, pen);
        }
        @Override protected void onDraw(Canvas c) {
            float scale = Math.min(getWidth()/188f, getHeight()/156f);
            c.translate(getWidth()/2f, 0);
            c.scale(scale, scale);
            pen.setStyle(Paint.Style.STROKE);
            pen.setStrokeWidth(6);
            pen.setColor(0xff72879f);
            c.drawOval(new RectF(-78, 6, 78, 125), pen);
            pen.setStyle(Paint.Style.FILL);
            pen.setColor(0xff405671);
            c.drawRoundRect(-23, 90, 23, 155, 16, 16, pen);
            disc(c, 0, 75, 61, 0xff334860);
            disc(c, 0, 39, 19, BG);
            disc(c, 0, 37, 15, 0xff637b94);
            for (int i=0; i<2; ++i) {
                int x = i==0 ? -27 : 27;
                boolean pressed = pairing && i == 1;
                disc(c, x, 77, 18, pressed ? ACCENT : BG);
                pen.setTextSize(18);
                pen.setColor(pressed ? BG : INK);
                c.drawText(left ? (i==0 ? "Y" : "X") : (i==0 ? "A" : "B"), x, 84, pen);
            }
            disc(c, 0, 112, 16, live ? BG : ACCENT);
            pen.setColor(live ? INK : BG);
            pen.setStrokeWidth(2.5f);
            if (left) {
                for (int y = 107; y<=117; y+=5) c.drawLine(-8,y,8,y,pen);
            } else {
                pen.setStyle(Paint.Style.STROKE);
                c.drawRect(-7,105,7,119,pen);
            }
        }
    }

    @Override public void onCreate(Bundle b) {
        super.onCreate(b);
        setTitle(tr("联想 VRX 手柄", "Lenovo VRX controllers"));
        ScrollView scroll = new ScrollView(this);
        scroll.setFillViewport(true);
        LinearLayout root = new LinearLayout(this);
        root.setBackgroundColor(BG);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setGravity(Gravity.CENTER);
        root.setPadding(dp(18), dp(12), dp(18), dp(16));
        scroll.addView(root, -1, -2);
        text(root, tr("联想 VRX 手柄", "Lenovo VRX controllers"), 25, INK).setTypeface(Typeface.DEFAULT_BOLD);
        text(root, tr("每次配对一只。已配对的手柄只需开机。", "Pair one at a time. Power on a paired controller to reconnect."), 15, DIM);
        LinearLayout row = new LinearLayout(this);
        root.addView(row, -1, -2);
        for (int i = 0; i < 2; i++) {
            final int hand = i;
            LinearLayout card = new LinearLayout(this);
            card.setOrientation(LinearLayout.VERTICAL);
            card.setBackground(box(CARD, dp(18)));
            card.setPadding(dp(10),dp(8),dp(10),dp(12));
            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(0, -2, 1);
            lp.setMargins(dp(5), dp(12), dp(5), dp(10));
            row.addView(card, lp);
            text(card, side(i), 20, INK);
            card.addView(diagrams[i] = new Pad(i), -1, dp(146));
            states[i] = text(card, tr("正在读取", "Reading status"), 16, ACCENT);
            states[i].setMinLines(2);
            Button action = actions[i] = new Button(this);
            action.setFilterTouchesWhenObscured(true);
            action.setAllCaps(false);
            action.setEnabled(false);
            action.setOnClickListener(view -> clicked(hand));
            card.addView(action, -1, dp(50));
        }
        footer = text(root, "", 16, INK);
        footer.setMinLines(2);
        setContentView(scroll);
    }

    private void clicked(int hand) {
        int op = operations[hand];
        if (op == UNBIND) {
            AlertDialog alert = new AlertDialog.Builder(this)
                    .setTitle(tr("解除配对", "Unpair") + " · " + side(hand))
                    .setMessage(tr("解除后需要重新配对才能使用这只手柄。另一只手柄不受影响。",
                            "This hand will need pairing again. The other hand is unchanged."))
                    .setNegativeButton(android.R.string.cancel, null)
                    .setPositiveButton(tr("确认解绑", "Unpair"), (dialog, which) -> {
                        if (operations[hand] == UNBIND) submit(UNBIND, hand);
                    }).show();
            alert.getButton(AlertDialog.BUTTON_POSITIVE).setFilterTouchesWhenObscured(true);
        } else if (op == BIND || op == CANCEL) {
            submit(op, hand);
        }
    }

    private void submit(int op, int hand) {
        if (!visible || commandPending || (pending != 0 && op == STATUS)) return;
        main.removeCallbacks(poll);
        pending++;
        if (op != STATUS) {
            commandPending = true;
            error = null;
            for (Button b : actions) b.setEnabled(false);
        }
        io.execute(() -> {
            int[] reply = new int[8];
            try (LocalSocket s = new LocalSocket()) {
                request(s, op, hand);
                s.setSoTimeout(2500);
                DataInputStream in = new DataInputStream(s.getInputStream());
                for (int i=0; i<reply.length; ++i) reply[i] = Integer.reverseBytes(in.readInt());
                if (reply[0] != MAGIC) throw new IOException("Unknown reply");
            } catch (IOException | RuntimeException e) {
                reply[1] = -1;
                reply[2] = -1;
            }
            main.post(() -> {
                pending--;
                if (op != STATUS) commandPending = false;
                // The serial worker may have been polling when the user clicked.
                // Never re-enable a destructive button from the earlier reply.
                if (!visible || pending != 0) return;
                render(reply, op);
                main.removeCallbacks(poll);
                main.postDelayed(poll, 500);
            });
        });
    }

    private void render(int[] r, int op) {
        if (r[2] < 0) {
            active = -1;
            for (int i=0; i<2; i++) {
                actions[i].setEnabled(false);
                operations[i] = STATUS;
                diagrams[i].live = false;
                diagrams[i].pairing = false;
                diagrams[i].invalidate();
                states[i].setText(tr("状态未知", "Unavailable"));
            }
            footer.setText(tr("无法读取手柄服务，请稍候。", "Waiting for the controller service."));
            return;
        }
        if (r[1] != 0 && op != STATUS)
            error = tr("请求未完成，请检查手柄状态。", "Request failed. Check the controller status.") + " (" + r[1] + ")";
        active = r[4] == STATUS ? -1 : r[5];
        for (int i=0; i<2; ++i) {
            boolean bound = (r[2] & (1 << i)) != 0;
            boolean live = r[3] >= 0 && (r[3] & (1 << i)) != 0;
            boolean tracked = (r[7] & (1 << i)) != 0;
            boolean wait = active == i;
            diagrams[i].pairing = wait && r[4] == BIND;
            diagrams[i].live = live;
            diagrams[i].invalidate();
            states[i].setText(wait ? (r[4] == BIND ? tr("配对中", "Pairing") : tr("正在解绑", "Unpairing"))
                    : !bound ? tr("未配对", "Not paired")
                    : r[3] < 0 ? tr("已配对 · 连接状态未知", "Paired · Connection unknown")
                    : !live ? tr("已配对 · 未连接", "Paired · Offline")
                    : tracked ? tr("已连接 · 位姿已提交", "Connected · Pose sent")
                    : tr("已连接 · 等待定位", "Connected · Locating"));
            int next = wait ? CANCEL : bound ? UNBIND : BIND;
            operations[i] = next;
            Button action = actions[i];
            action.setText(wait && r[4] == UNBIND ? tr("正在解绑", "Unpairing")
                    : wait ? tr("取消配对", "Cancel") : bound ? tr("解除配对", "Unpair") : tr("开始配对", "Pair"));
            action.setEnabled(active < 0 || (wait && r[4] == BIND));
            action.setBackground(box(next == UNBIND ? 0xff314860 : ACCENT, dp(14)));
            action.setTextColor(next == UNBIND ? INK : BG);
            action.setAlpha(action.isEnabled() ? 1 : .42f);
        }
        String hint;
        if (error != null) hint = error;
        else if (active >= 0 && r[4] == BIND) {
            hint = active == 0
                    ? tr("同时按住左手柄的 X 和三横菜单键，直到振动两次。", "Hold X + Menu on the left until it vibrates twice.")
                    : tr("同时按住右手柄的 B 和方形键，直到振动两次。", "Hold B + the square button on the right until it vibrates twice.");
        } else if (active >= 0) {
            hint = tr("正在等待联想无线服务确认解绑。", "Waiting for confirmation from the radio.");
        } else if (r[6] == -110) {
            hint = tr("操作超时，请核对电池和手柄状态后再试。", "Timed out. Check batteries and controller status.");
        } else if (r[6] < 0 && r[6] != -125) {
            hint = tr("手柄操作未完成", "Controller operation failed") + " (" + r[6] + ")";
        } else if (r[3] > 0 && (r[3] & ~r[7]) != 0) {
            hint = tr("将手柄移到头显前方，保持灯环无遮挡。", "Move the controllers in front of the headset with the rings visible.");
        } else {
            hint = tr("开机时长按左手三横菜单键或右手方形键约 2 秒。", "Hold left Menu or the right square button for 2 seconds to power on.");
        }
        footer.setText(hint);
    }

    @Override protected void onResume() {
        super.onResume();
        visible = true;
        getSystemService(NotificationManager.class).cancel(NOTICE);
        submit(STATUS, 0);
    }
    @Override protected void onPause() {
        visible = false;
        main.removeCallbacks(poll);
        super.onPause();
    }
    @Override protected void onDestroy() {
        io.shutdown();
        super.onDestroy();
    }
}
