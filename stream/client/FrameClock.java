package dev.local.pixelstream;

// Keep a single deadline. There is no queue or catch-up burst after a stall.
final class FrameClock {
    private final long step, maxHold;
    private long next;

    FrameClock(int fps){
        step=Math.round(1_000_000_000.0/fps);
        maxHold=Math.min(6_000_000L,step*3/4);
    }

    long deadline(long now,boolean enabled){
        if(!enabled){
            next=0;
            return now;
        }
        if(next==0 || now-next>step){
            next=now+step;
            return now;
        }
        // Let small late arrivals consume slack. Re-anchor before delay can build up.
        long due=Math.min(now+maxHold,Math.max(next,now-1_000_000L));
        next=due+step;
        return Math.max(now,due);
    }
}
