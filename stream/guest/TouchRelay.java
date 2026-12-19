package dev.local.relay;

import android.os.Looper;
import android.os.SystemClock;
import android.view.InputDevice;
import android.view.InputEvent;
import android.view.MotionEvent;
import java.io.DataInputStream;
import java.io.BufferedInputStream;
import java.io.InputStream;
import java.io.IOException;
import java.io.EOFException;
import java.lang.reflect.Method;

// Runs as the existing shell user in the dedicated AVD. No network listener.
public final class TouchRelay {
    private final Object manager;
    private final Method inject;
    private final MotionEvent.PointerProperties[] props = new MotionEvent.PointerProperties[10];
    private final MotionEvent.PointerCoords[] coords = new MotionEvent.PointerCoords[10];
    private long down;
    private int active;

    TouchRelay() throws Exception {
        Class<?> type = Class.forName("android.hardware.input.InputManagerGlobal");
        manager = type.getMethod("getInstance").invoke(null);
        inject = type.getMethod("injectInputEvent", InputEvent.class, int.class);
        for (int i = 0; i < 10; i++) {
            props[i] = new MotionEvent.PointerProperties();
            props[i].toolType = MotionEvent.TOOL_TYPE_FINGER;
            coords[i] = new MotionEvent.PointerCoords();
            coords[i].size = .1f;
        }
    }

    private void emit(int action, int count) throws Exception {
        long now = SystemClock.uptimeMillis();
        if (action == MotionEvent.ACTION_DOWN) down = now;
        MotionEvent event = MotionEvent.obtain(down, now, action, count, props, coords,
                0, 0, 1, 1, 0, 0, InputDevice.SOURCE_TOUCHSCREEN, 0);
        try {
            if (!Boolean.TRUE.equals(inject.invoke(manager, event, 0))) throw new IllegalStateException("Input refused");
        } finally {
            event.recycle();
        }
    }

    private void cancel() throws Exception {
        if (active > 0) emit(MotionEvent.ACTION_CANCEL, active);
        active = 0;
    }

    static final class HexInput extends InputStream {
        private final BufferedInputStream stream;
        HexInput(InputStream source) { stream=new BufferedInputStream(source,1024); }
        static int digit(int ch) throws IOException {
            if(ch>='0' && ch<='9') return ch-'0';
            if(ch>='a' && ch<='f') return ch-'a'+10;
            if(ch<0) throw new EOFException("Incomplete relay octet");
            throw new IOException("Invalid relay octet");
        }
        public int read() throws IOException {
            int first=stream.read();
            if(first<0) return -1;
            return (digit(first)<<4)|digit(stream.read());
        }
    }

    private void run(int width, int height, boolean hex) throws Exception {
        DataInputStream in = new DataInputStream(hex?new HexInput(System.in):System.in);
        System.out.println("READY");
        System.out.flush();
        try {
            while (true) {
                int action = in.read();
                if (action < 0) return;
                int index = in.readUnsignedByte(), n = in.readUnsignedByte();
                if (action == 3 && n == 0) { cancel(); continue; }
                if (n > 10 || index >= n || action > 6 || action == 4) throw new IllegalArgumentException();
                for (int i = 0; i < n; i++) {
                    props[i].id = in.readUnsignedByte();
                    coords[i].x = in.readUnsignedShort() * ((width-1)/65535f);
                    coords[i].y = in.readUnsignedShort() * ((height-1)/65535f);
                    coords[i].pressure = (action == 1 || action == 3 || (action == 6 && i == index)) ? 0f : 1f;
                }
                emit(action | (index << MotionEvent.ACTION_POINTER_INDEX_SHIFT), n);
                active = action == 1 || action == 3 ? 0 : n;
                if (action == 6) {
                    active--;
                    for (int i=index; i < active; i++) {
                        props[i].copyFrom(props[i+1]);
                        coords[i].copyFrom(coords[i+1]);
                    }
                }
            }
        } finally {
            cancel();
        }
    }

    public static void main(String[] args) throws Exception {
        Looper.prepareMainLooper();
        new TouchRelay().run(Integer.parseInt(args[0]), Integer.parseInt(args[1]),
                args.length==3 && "hex".equals(args[2]));
    }
}
