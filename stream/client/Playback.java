package dev.local.pixelstream;

import android.media.*;
import android.os.*;
import android.os.Process;
import android.view.Surface;
import java.io.*;
import java.nio.ByteBuffer;
import java.util.Arrays;
import java.util.concurrent.*;
import java.util.concurrent.atomic.*;
import java.util.concurrent.locks.LockSupport;
import java.util.function.BooleanSupplier;

final class Playback implements AutoCloseable {
    private static final String[] MIME={"video/avc","video/hevc","video/av01"};
    private final MediaCodec codec;
    private final Thread decoder;
    private final Thread sound;
    private final HandlerThread rendered = new HandlerThread("present");
    private final ArrayBlockingQueue<byte[]> pcm = new ArrayBlockingQueue<>(4);
    private final AtomicInteger decoded = new AtomicInteger(), played = new AtomicInteger();
    private final AtomicInteger soundBytes = new AtomicInteger(), drops = new AtomicInteger();
    private final Samples decodeTime = new Samples(), periods = new Samples(), holds = new Samples();
    private final FrameClock clock;
    private final SurfaceClock surfaceClock;
    final FrameTrace trace;
    private final BooleanSupplier smooth;
    private volatile boolean closed, failed;
    private volatile boolean menu;
    private volatile int underruns;
    private long previous;
    private boolean waitingForKey=true;
    final String name;
    final boolean hardware, lowLatency;

    static final class Samples {
        private final double[] data=new double[256];
        private int n;
        synchronized void add(double ms) {
            if (n<data.length && ms>0) data[n++]=ms;
        }
        synchronized double[] get() {
            if (n==0) return new double[4];
            Arrays.sort(data,0,n);
            double[] p=new double[4];
            int i=0;
            for (int q:new int[]{50,90,95,99}) p[i++]=data[(q*n+99)/100-1];
            n=0;
            return p;
        }
    }

    Playback(Surface target, String kind, int width, int height, int fps, boolean audio,
             boolean lab, BooleanSupplier smooth, Runnable abort, boolean tracing, int leadMs) throws Exception {
        this.smooth=smooth;
        trace=tracing?new FrameTrace():null;
        clock=new FrameClock(fps);
        surfaceClock=new SurfaceClock(fps,leadMs);
        if(width<16 || height<16 || width>4096 || height>4096 || fps<1 || fps>240)
            throw new IOException("Format");
        int mode=Arrays.asList("h264","hevc","av1").indexOf(kind);
        if(mode<0) throw new IOException("Unsupported codec");
        String mime=MIME[mode];
        MediaCodec chosen=null;
        boolean hw=false, ll=false;
        for(int pass=0;pass<(lab?2:1) && chosen==null;pass++){
            for(MediaCodecInfo info:new MediaCodecList(MediaCodecList.REGULAR_CODECS).getCodecInfos()){
                if(info.isEncoder() || info.isAlias() || info.isHardwareAccelerated()!=(pass==0)
                        || !Arrays.asList(info.getSupportedTypes()).contains(mime)) continue;
                MediaCodecInfo.CodecCapabilities caps=info.getCapabilitiesForType(mime);
                if(!caps.getVideoCapabilities().isSizeSupported(width,height)) continue;
                boolean low=caps.isFeatureSupported(MediaCodecInfo.CodecCapabilities.FEATURE_LowLatency);
                boolean boost=low && fps>=120 && fps<240;
                for(int attempt=boost?-1:low?0:1;attempt<2;attempt++){
                    MediaCodec candidate=null;
                    try{
                        MediaFormat format=MediaFormat.createVideoFormat(mime,width,height);
                        format.setInteger(MediaFormat.KEY_PRIORITY,0);
                        format.setInteger(MediaFormat.KEY_FRAME_RATE,fps);
                        format.setInteger(MediaFormat.KEY_MAX_INPUT_SIZE,4*1024*1024);
                        if(attempt<0) format.setInteger(MediaFormat.KEY_OPERATING_RATE,240);
                        if(attempt<=0) format.setInteger(MediaFormat.KEY_LOW_LATENCY,1);
                        candidate=MediaCodec.createByCodecName(info.getName());
                        candidate.configure(format,target,null,0);
                        candidate.start();
                        chosen=candidate;
                        hw=info.isHardwareAccelerated();
                        ll=attempt<=0;
                        break;
                    } catch(IOException | RuntimeException ex) {
                        if(candidate!=null) candidate.release();
                    }
                }
                if(chosen!=null) break;
            }
        }
        if(chosen==null) throw new UnsupportedOperationException("Decoder unavailable");
        codec=chosen;
        name=chosen.getName();
        hardware=hw;
        lowLatency=ll;
        rendered.start();
        codec.setOnFrameRenderedListener((source,pts,nanos)->{
            if(trace!=null) trace.rendered(pts,nanos/1000);
            if(previous>0) periods.add((nanos-previous)/1e6);
            previous=nanos;
            played.incrementAndGet();
        },new Handler(rendered.getLooper()));
        decoder=new Thread(()->{
            try{ drain(); }
            catch(RuntimeException e){ if(!closed){ failed=true; abort.run(); } }
        },"decoder");
        decoder.start();
        sound=audio ? new Thread(this::playSound,"pcm") : null;
        if(sound!=null) sound.start();
    }

    boolean input(VideoPacket packet) throws IOException {
        if(failed || closed) throw new IOException("Decoder stopped");
        if(waitingForKey && !packet.key()) return false;
        int idx=codec.dequeueInputBuffer(12000);
        if(idx<0) {
            waitingForKey=true;
            drops.incrementAndGet();
            return false;
        }
        ByteBuffer b=codec.getInputBuffer(idx);
        int size=packet.size();
        if(b==null || size<1 || size>b.capacity()) throw new IOException("Decode buffer size");
        b.clear();
        packet.copyTo(b);
        long pts=System.nanoTime()/1000;
        if(trace!=null) trace.queued(pts);
        codec.queueInputBuffer(idx,0,size,pts,0);
        waitingForKey=false;
        return true;
    }

    void menuRate(boolean enabled){menu=enabled;}

    private void drain(){
        Process.setThreadPriority(Process.THREAD_PRIORITY_DISPLAY);
        MediaCodec.BufferInfo info=new MediaCodec.BufferInfo();
        while(!closed){
            int cur=codec.dequeueOutputBuffer(info,10000);
            if(cur<0) continue;
            while(true){
                decoded.incrementAndGet();
                long pts=info.presentationTimeUs,ready=System.nanoTime()/1000;
                decodeTime.add((ready-pts)/1000.);
                if(surfaceClock.active() && smooth.getAsBoolean()){
                    long now=System.nanoTime();
                    long due=surfaceClock.schedule(now,menu);
                    holds.add((due-now)/1e6);
                    codec.releaseOutputBuffer(cur,due);
                    if(trace!=null) trace.output(pts,ready,now/1000);
                    break;
                }
                surfaceClock.reset();
                int newer=codec.dequeueOutputBuffer(info,0);
                if(newer<0) {
                    long now=System.nanoTime();
                    long due=clock.deadline(now,!surfaceClock.active() && smooth.getAsBoolean());
                    if(due>now) LockSupport.parkNanos(due-now);
                    long submit=System.nanoTime();
                    holds.add((submit-now)/1e6);
                    codec.releaseOutputBuffer(cur,submit);
                    if(trace!=null) trace.output(pts,ready,submit/1000);
                    break;
                }
                codec.releaseOutputBuffer(cur,false);
                if(trace!=null) trace.output(pts,ready,0);
                drops.incrementAndGet();
                cur=newer;
            }
        }
    }

    void audio(byte[] block){
        if(sound==null || block.length%4!=0 || block.length==0) return;
        if(!pcm.offer(block)){
            pcm.poll();
            pcm.offer(block);
        }
    }

    private void playSound(){
        Process.setThreadPriority(Process.THREAD_PRIORITY_AUDIO);
        AudioTrack track=null;
        try{
            int min=AudioTrack.getMinBufferSize(48000,AudioFormat.CHANNEL_OUT_STEREO,AudioFormat.ENCODING_PCM_16BIT);
            int base=Math.max(480,min/4);
            track=new AudioTrack.Builder().setAudioAttributes(new AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_GAME).setContentType(AudioAttributes.CONTENT_TYPE_MUSIC).build())
                    .setAudioFormat(new AudioFormat.Builder().setSampleRate(48000)
                    .setEncoding(AudioFormat.ENCODING_PCM_16BIT).setChannelMask(AudioFormat.CHANNEL_OUT_STEREO).build())
                    .setTransferMode(AudioTrack.MODE_STREAM).setBufferSizeInBytes(4*(base+480))
                    .setPerformanceMode(AudioTrack.PERFORMANCE_MODE_LOW_LATENCY).build();
            track.setBufferSizeInFrames(base);
            int previous=0;
            track.play();
            while(!closed){
                byte[] data=pcm.poll(100,TimeUnit.MILLISECONDS);
                if(data==null) continue;
                while(pcm.size()>1) data=pcm.take();
                int off=0;
                while(!closed && off<data.length){
                    int n=track.write(data,off,data.length-off,AudioTrack.WRITE_BLOCKING);
                    if(n<=0) return;
                    soundBytes.addAndGet(n);
                    off+=n;
                }
                underruns=track.getUnderrunCount();
                if(underruns>previous){
                    previous=underruns;
                    track.setBufferSizeInFrames(Math.min(base+480,track.getBufferSizeInFrames()+192));
                }
            }
        }catch(InterruptedException ignored) {
        }catch(RuntimeException e){
            underruns=-1;
        }finally{
            if(track!=null) track.release();
        }
    }

    static final class Metrics {
        int decoded, rendered, dropped, audio, under, queued;
        double[] dt, frame, hold;
    }

    Metrics metrics() {
        Metrics m=new Metrics();
        m.decoded=decoded.getAndSet(0);
        m.rendered=played.getAndSet(0);
        m.dropped=drops.getAndSet(0);
        m.audio=soundBytes.getAndSet(0);
        m.under=underruns;
        m.queued=pcm.size();
        m.dt=decodeTime.get();
        m.frame=periods.get();
        m.hold=holds.get();
        return m;
    }

    public void close() {
        closed=true;
        if(sound!=null) sound.interrupt();
        try{
            decoder.join(1500);
            if(sound!=null) sound.join(800);
        }catch(InterruptedException e){Thread.currentThread().interrupt();}
        rendered.quitSafely();
        codec.release();
    }
}
