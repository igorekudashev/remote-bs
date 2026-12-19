package dev.local.pixelstream;

import android.os.PowerManager;
import android.net.wifi.WifiManager;
import android.util.Log;
import android.view.MotionEvent;
import android.view.Surface;
import java.io.*;
import java.net.*;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.util.Locale;
import java.util.concurrent.*;
import javax.net.ssl.*;
import org.json.JSONObject;

final class Session implements Runnable {
    private final String address, code;
    private final Surface surface;
    private final Player owner;
    private volatile Socket raw;
    private volatile boolean closed, panelTiming;
    private volatile Uplink uplink;
    private volatile Uplink focusChannel;
    private volatile boolean restoring;
    private boolean windowPaused;
    private volatile ManualTiming timing;
    private Uplink gesture;
    private double rtt;
    private long started;
    private final Playback.Samples arrivals=new Playback.Samples();
    private final java.util.ArrayDeque<String> intervals=new java.util.ArrayDeque<>();
    private int period,epoch;
    private WifiManager.WifiLock radio;
    private volatile String previousError="none";

    private void preferLowLatency(SSLSocket socket){
        if(socket.getInetAddress().isLoopbackAddress()) return;
        try{
            WifiManager wifi=owner.getApplicationContext().getSystemService(WifiManager.class);
            if(wifi==null) return;
            WifiManager.WifiLock lock=wifi.createWifiLock(WifiManager.WIFI_MODE_FULL_LOW_LATENCY,"PixelStream:media");
            lock.acquire();
            radio=lock;
        }catch(RuntimeException ignored){}
    }

    private void releaseWifi(){
        WifiManager.WifiLock lock=radio;
        radio=null;
        try{if(lock!=null && lock.isHeld()) lock.release();}catch(RuntimeException ignored){}
    }

    void diagnostics(PrintWriter out){
        out.println("PSERROR "+previousError);
        synchronized(intervals){
            for(String line:intervals) out.println("PSTIME "+line);
        }
        ManualTiming clock=timing;
        if(clock!=null) out.println("PSMARK "+clock.label);
    }

    Session(Player p,Surface s,String host,String key){
        owner=p;
        surface=s;
        address=host;
        code=key;
    }

    private static void shut(Socket s){
        try{ if(s!=null) s.close(); }catch(IOException ignored){}
    }

    void stop(){
        closed=true;
        final Socket s=raw;
        if(s!=null) new Thread(()->shut(s),"close").start();
    }

    boolean canRefocus(){
        return !closed && !restoring && focusChannel!=null && focusChannel==uplink;
    }

    boolean connected(){return !closed && uplink!=null;}
    boolean panelTiming(){return panelTiming;}

    void refocus(){
        Uplink tx=focusChannel;
        if(tx==null || tx!=uplink || closed || restoring) return;
        cancel();
        restoring=true;
        owner.status(this,"Возвращаем фокус окну игры…",false);
        tx.send((byte)'F',new byte[0]);
    }

    public void run(){
        android.os.Process.setThreadPriority(android.os.Process.THREAD_PRIORITY_DISPLAY);
        int delay=350;
        while(!closed && surface.isValid()){
            owner.status(this,"Подключение к "+address,false);
            try(Socket socket=new Socket()){
                raw=socket;
                if(closed) return;
                try(SSLSocket secure=Channel.connect(socket,address,code)){
                    delay=350;
                    play(secure);
                }
            }catch(UnsupportedOperationException ex){
                owner.status(this,"Нет декодера для выбранного формата. Снизьте разрешение или выберите H.264.",false);
                return;
            }catch(SSLHandshakeException ex){
                owner.status(this,"Не удалось проверить ПК. Проверьте код сопряжения и дату.",false);
                return;
            }catch(Exception ex){
                if(closed) return;
                previousError=ex.getClass().getSimpleName();
                if(owner.lab()) Log.i("PixelStream","disconnect="+ex.getClass().getSimpleName());
                owner.status(this,epoch>0?"Связь прервалась. Переподключение…":"Ожидание сервера. Повтор через "+delay+" мс",false);
            }finally{
                releaseWifi();
                raw=null;
                uplink=null;
            }
            try{Thread.sleep(delay);}catch(InterruptedException ex){return;}
            delay=Math.min(delay*2,1800);
        }
    }

    static final class Uplink extends Thread {
        final BlockingDeque<byte[]> queue=new LinkedBlockingDeque<>(64);
        final OutputStream out;
        final Socket socket;
        volatile boolean done;
        Uplink(Socket s) throws IOException {
            super("uplink");
            socket=s;
            out=s.getOutputStream();
        }

        void send(byte kind,byte[] buf) {
            if(done) return;
            offer(ByteBuffer.allocate(5+buf.length).put(kind).putInt(buf.length).put(buf).array());
        }

        void acknowledge(int seq){
            if(!done) offer(new byte[]{'R',0,0,0,4,(byte)(seq>>>24),(byte)(seq>>>16),(byte)(seq>>>8),(byte)seq});
        }

        private void offer(byte[] data){
            if(!queue.offer(data)){
                done=true;
                new Thread(()->shut(socket),"overload").start();
            }
        }

        public void run(){
            long ping=0;
            boolean local=socket.getInetAddress().isLoopbackAddress();
            try{
                while(!done){
                    long now=System.nanoTime();
                    if(now-ping>(local?6000000L:500000000L) || ping==0){
                        ping=now;
                        out.write(ByteBuffer.allocate(13).put((byte)'P').putInt(8).putLong(now).array());
                    }
                    byte[] data=queue.poll(local?6:250,TimeUnit.MILLISECONDS);
                    if(data!=null) out.write(data);
                }
            }catch(IOException | InterruptedException ignored){
            }finally{shut(socket);}
        }
    }

    private void play(SSLSocket socket) throws Exception {
        DataInputStream in=new DataInputStream(new BufferedInputStream(socket.getInputStream(),32768));
        if(in.readUnsignedByte()!='C') throw new IOException("Missing config");
        JSONObject cfg=json(Channel.read(in,2048));
        int w=cfg.getInt("width"), h=cfg.getInt("height"), fps=cfg.getInt("fps");
        String codec=cfg.getString("codec");
        preferLowLatency(socket);
        owner.resize(this,w,h);
        boolean timed=fps>=120 && fps<=180 && owner.supports120();
        panelTiming=timed;
        Uplink tx=new Uplink(socket);
        try(Playback player=new Playback(surface,codec,w,h,fps,cfg.getBoolean("audio"),owner.lab(),
                                         timed?owner::panelPlayback:owner::smoothPlayback,()->shut(socket),
                                         owner.measurements() && cfg.optInt("frame_trace")==1,
                                         timed?20:0)){
            if(owner.lab()) Log.i("PixelStream","decoder="+player.name+" hw="+player.hardware+" ll="+player.lowLatency);
            tx.out.write(new byte[]{66,0,0,0,0});
            tx.start();
            if(owner.measurements()) tx.send((byte)'M',new byte[0]);
            uplink=tx;
            epoch++;
            started=System.nanoTime();
            owner.status(this,"Ожидание первого кадра",false);
            VideoPacket video=new VideoPacket();
            long lastRequest=0,lastArrival=0;
            while(!closed){
                int type=in.readUnsignedByte();
                if(type=='V'){
                    video.read(in);
                    int seq=video.sequence();
                    if(owner.measurements()){
                        long now=System.nanoTime();
                        if(player.trace!=null) player.trace.arrival(seq,now/1000);
                        if(lastArrival!=0) arrivals.add((now-lastArrival)/1e6);
                        lastArrival=now;
                    }
                    boolean consumed=player.input(video);
                    tx.acknowledge(seq);
                    if(!consumed && System.nanoTime()-lastRequest>60000000){
                        tx.send((byte)'K',new byte[0]);
                        lastRequest=System.nanoTime();
                    }
                    if(seq==1){
                        if(cfg.optBoolean("focus")) focusChannel=tx;
                        owner.ready(this);
                        if(cfg.optBoolean("scope") && owner.measurements()){
                            owner.runOnUiThread(()->{
                                if(!closed && uplink==tx) timing=new ManualTiming(owner.view,w,h);
                            });
                        }
                    }
                    continue;
                }
                byte[] data=Channel.read(in,65536);
                if(type=='P' && data.length==8){
                    rtt=(System.nanoTime()-ByteBuffer.wrap(data).getLong())/1e6;
                }else if(type=='A'){
                    player.audio(data);
                }else if(type=='F' && data.length==1 && tx==focusChannel){
                    restoring=false;
                    owner.notice(this,data[0]==1?"Окно игры возвращено":"Проверьте окно игры на ПК");
                    owner.ready(this);
                }else if(type=='S'){
                    stats(json(data),player,tx,video);
                }else throw new IOException("Unexpected packet");
            }
        }finally{
            focusChannel=null;
            restoring=false;
            uplink=null;
            ManualTiming t=timing;
            timing=null;
            if(t!=null) t.stop();
            tx.done=true;
            tx.interrupt();
            tx.join(800);
        }
    }

    private JSONObject json(byte[] data) throws Exception {
        return new JSONObject(new String(data,StandardCharsets.UTF_8));
    }

    private static int micros(double ms){
        return (int)Math.max(0,Math.min(Integer.MAX_VALUE,Math.round(ms*1000)));
    }

    private void stats(JSONObject s, Playback player,Uplink tx,VideoPacket video) throws Exception {
        long now=System.nanoTime();
        double guestHz=s.optDouble("sf_period_hz",0);
        double sent=s.optDouble("encode_fps",0);
        // Only the host's confirmed low-refresh menu filter can select 60 Hz.
        player.menuRate(s.optInt("compared",0)>0 && guestHz>0 && guestHz<=80 && sent>=45 && sent<=75);
        double dt=(now-started)/1e9;
        started=now;
        Playback.Metrics m=player.metrics();
        int heat=owner.getSystemService(PowerManager.class).getCurrentThermalStatus();
        double encode=s.getJSONObject("encode_ms").optDouble("p50_ms",0);
        if(owner.measurements()){
            double[] arrival=arrivals.get();
            String line=String.format(Locale.US,
                "epoch=%d sample=%d dt=%.4f decoded=%d rendered=%d drop=%d decode50=%.3f decode99=%.3f rtt=%.3f audio=%d under=%d p50=%.3f p90=%.3f p95=%.3f p99=%.3f heat=%d hz=%.2f hw=%d ll=%d decoder=%s",
                epoch,++period,dt,m.decoded,m.rendered,m.dropped,m.dt[0],m.dt[3],rtt,m.audio,m.under,
                m.frame[0],m.frame[1],m.frame[2],m.frame[3],heat,owner.getDisplay().getRefreshRate(),
                player.hardware?1:0,player.lowLatency?1:0,player.name)+" wifi="+((radio!=null && radio.isHeld())?1:0)
                    +String.format(Locale.US," hold50=%.3f hold95=%.3f recv50=%.3f recv95=%.3f recv99=%.3f videoBytes=%d videoAlloc=%d",
                            m.hold[0],m.hold[2],arrival[0],arrival[2],arrival[3],video.received(),video.allocated());
            synchronized(intervals){
                if(intervals.size()>=180) intervals.removeFirst();
                intervals.addLast(line);
            }
            int interval=s.optInt("interval",0);
            if(interval>0 && dt>0.000001 && dt<30){
                int flags=(heat<<3) | (player.hardware?1:0) | (player.lowLatency?2:0)
                    | ((radio!=null && radio.isHeld())?4:0);
                ByteBuffer b=ByteBuffer.allocate(53).putInt(interval).putInt(micros(dt*1000))
                    .putShort((short)m.decoded).putShort((short)m.rendered).putShort((short)m.dropped)
                    .putInt(micros(m.dt[0])).putInt(micros(m.dt[3])).putInt(micros(rtt))
                    .putInt(m.audio).putInt(m.under);
                for(double ms:m.frame) b.putInt(micros(ms));
                b.putShort((short)Math.round(owner.getDisplay().getRefreshRate()*100)).put((byte)flags);
                tx.send((byte)'T',b.array());
                if(player.trace!=null){
                    byte[] trace=player.trace.packet(interval);
                    if(trace!=null) tx.send((byte)'J',trace);
                }
            }
        }
        if(owner.lab()) Log.i("PixelStream",String.format(Locale.US,
            "dt=%.3f decoded=%d rendered=%d drop=%d decode50=%.3f decode99=%.3f rtt=%.3f audio=%d under=%d p50=%.3f p90=%.3f p95=%.3f p99=%.3f",
            dt,m.decoded,m.rendered,m.dropped,m.dt[0],m.dt[3],rtt,m.audio,m.under,m.frame[0],m.frame[1],m.frame[2],m.frame[3]));
        if(s.optBoolean("window_paused")){
            windowPaused=true;
            owner.status(this,"Верните окно QEMU в исходный размер на ПК",false);
            return;
        }
        if(restoring) return;
        if(windowPaused){
            windowPaused=false;
            owner.ready(this);
        }
        if(!owner.showingStats()) return;
        ManualTiming clock=timing;
        owner.status(this,String.format(Locale.US,
            "%s  •  %.1f Мбит/с  •  RTT %.1f мс  •  T%d\nЗахват %.0f   Код %.0f   Дек %.0f   Выход %.0f\nКод %.2f мс   Дек %.2f мс   В пути %d   Звук %d\nИнтервал P50 / 90 / 95 / 99   %.1f / %.1f / %.1f / %.1f мс\nCPU %s%%   GPU %s%%   Пропуски захвата %d   Сброс %d\nИгра %s FPS   Интервал %s мс   Повтор TCP %s Б",
            player.name,s.getDouble("video_mbps"),rtt,heat,s.getDouble("capture_fps"),
            s.getDouble("encode_fps"),m.decoded/dt,m.rendered/dt,encode,m.dt[0],s.getInt("outstanding"),m.queued,
            m.frame[0],m.frame[1],m.frame[2],m.frame[3],s.optString("cpu","—"),s.optString("gpu","—"),
            s.getInt("seq_gaps"),s.getInt("skipped")+m.dropped,
            s.optString("game_fps","—"),s.optString("game_interval_ms","—"),s.optString("tcp_retransmit_bytes","—"))
            +(clock==null?"":"\n"+clock.label),true);
    }

    void cancel(){
        Uplink tx=uplink;
        if(tx!=null && gesture==tx) tx.send((byte)'I',new byte[]{3,0,0});
        ManualTiming clock=timing;
        if(clock!=null) clock.event(MotionEvent.ACTION_CANCEL,0);
        gesture=null;
    }

    boolean touch(MotionEvent e,int width,int height){
        Uplink tx=uplink;
        if(tx==null || restoring){gesture=null;return true;}
        int n=e.getPointerCount(), a=e.getActionMasked();
        if(a==3 || n>10){cancel();return true;}
        if(a!=0 && a!=1 && a!=2 && a!=5 && a!=6) return true;
        if(a==0) gesture=tx;
        if(gesture!=tx) return true;
        ByteBuffer b=ByteBuffer.allocate(3+5*n);
        b.put((byte)a).put((byte)e.getActionIndex()).put((byte)n);
        for(int i=0;i<n;i++) {
            b.put((byte)e.getPointerId(i));
            b.putShort(norm(e.getX(i),width));
            b.putShort(norm(e.getY(i),height));
        }
        tx.send((byte)'I',b.array());
        ManualTiming clock=timing;
        if(clock!=null) clock.event(a,e.getEventTime());
        if(a==1) gesture=null;
        return true;
    }

    private static short norm(float v,int size){
        return (short)Math.max(0,Math.min(65535,Math.round(v*65535f/Math.max(1,size-1))));
    }
}
