package dev.local.pixelstream;

// Schedule the SurfaceView directly. The codec thread never sleeps to pace video.
final class SurfaceClock {
    private final long streamStep, lead;
    private long next, step;

    SurfaceClock(int fps, int leadMs) {
        if(fps<1 || fps>240 || leadMs<0 || leadMs>24) throw new IllegalArgumentException();
        streamStep=Math.round(1_000_000_000.0/fps);
        lead=leadMs*1_000_000L;
    }

    boolean active(){return lead>0;}
    void reset(){next=0;}

    long schedule(long now,boolean menu) {
        if(lead==0) return now;
        long period=menu?16_666_667L:streamStep;
        if(period!=step){
            step=period;
            reset();
        }
        long target=now+lead;
        long error=target-next;
        if(next!=0 && now-next>step){
            // A whole slot was lost. Show the first recovered frame immediately.
            next=target;
            return now;
        }
        if(next==0 || error < -step*2){
            next=target;
        }else{
            // Slowly follow the sender's clock without copying delivery jitter.
            next+=Math.max(-50_000L,Math.min(50_000L,error/96));
        }
        long due=Math.min(next,target+step);
        next=due+step;
        return Math.max(now,due);
    }
}
