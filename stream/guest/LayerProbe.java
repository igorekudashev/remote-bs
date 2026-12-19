package dev.local.relay;

import android.os.IBinder;
import java.io.FileDescriptor;

// One shell in our ARM guest. Only the same SurfaceFlinger --latency query as dumpsys.
public final class LayerProbe {
    public static void main(String[] args) throws Exception {
        if(args.length!=1 || !args[0].contains("com.supercell.brawlstars") ||
                !args[0].contains("SurfaceView") || args[0].length()>512) return;
        IBinder service=(IBinder)Class.forName("android.os.ServiceManager")
                .getMethod("getService",String.class).invoke(null,"SurfaceFlinger");
        if(service==null) return;
        String[] query={"--latency",args[0]};
        System.out.println("READY");
        System.out.flush();
        while(System.in.read()=='r'){
            service.dump(FileDescriptor.out,query);
            System.out.println("END");
            System.out.flush();
        }
    }
}
