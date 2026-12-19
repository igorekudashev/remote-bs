package dev.local.pixelstream;

public final class SurfaceClockTest {
    public static void main(String[] args) {
        long start=10_000_000_000L;
        SurfaceClock off=new SurfaceClock(120,0);
        assert !off.active() && off.schedule(start,false)==start;
        for(int fps:new int[]{120,144,180}) {
            long step=Math.round(1_000_000_000.0/fps);
            long lead=20_000_000L;
            SurfaceClock clock=new SurfaceClock(fps,20);
            assert clock.active();
            long prev=clock.schedule(start,false);
            assert prev==start+lead;
            for(int i=1;i<2000;i++){
                long now=start+i*step+(i%2==0?2_000_000L:-2_000_000L);
                long due=clock.schedule(now,false);
                assert due>=now && due-now<=lead+step;
                assert Math.abs(due-prev-step)<=50_000L;
                prev=due;
            }
            long stall=start+2500*step;
            prev=clock.schedule(stall,false);
            assert prev==stall;
            for(int i=0;i<32;i++){
                long now=stall+100_000L*i;
                long due=clock.schedule(now,false);
                assert due>=prev && due>=now && due<=now+lead+step;
                prev=due;
            }
            clock.reset();
            assert clock.schedule(start,false)==start+lead;
            for(int i=1;i<500;i++){
                long menu=start+i*16_666_667L;
                assert clock.schedule(menu,true)==menu+lead;
            }
            long resumed=start+500*16_666_667L;
            assert clock.schedule(resumed,false)==resumed+lead;
            assert clock.schedule(resumed+step,false)==resumed+step+lead;
        }
        for(int lead:new int[]{-1,25}){
            try{
                new SurfaceClock(120,lead);
                throw new AssertionError("Invalid lead");
            }catch(IllegalArgumentException expected){}
        }
    }
}
