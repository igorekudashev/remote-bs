package dev.local.pixelstream;

import java.nio.ByteBuffer;

public final class FrameTraceTest {
    public static void main(String[] args) {
        FrameTrace trace=new FrameTrace();
        trace.arrival(1,1000);
        trace.queued(1200);
        trace.arrival(2,7600);
        trace.queued(8200);
        trace.output(1200,9400,0);
        trace.output(8200,15000,15100);
        trace.rendered(8200,16000);
        trace.arrival(3,14000);
        trace.queued(14200);
        trace.output(14200,21400,21500);
        trace.rendered(14200,23000);
        assert trace.packet(1)==null;
        for(int i=4;i<=16;i++) trace.arrival(i,7000L*i);
        ByteBuffer b=ByteBuffer.wrap(trace.packet(2));
        int[] expected={2,1, 0,200,8200,-1,-1, 6600,600,6800,0,0, 6400,200,7200,6400,7000,
                        14000,-1,-1,-1,-1};
        for(int value:expected) assert b.getInt()==value;
        assert !b.hasRemaining() && trace.packet(3)==null;
        for(int i=17;i<=1234;i++){
            trace.arrival(i,i*7000L);
            trace.queued(i*7000L+100);
        }
        trace.output(1200,1234*7000L,0);
        b=ByteBuffer.wrap(trace.packet(4));
        assert b.getInt()==4 && b.getInt()==1234-12-255;
        for(int i=0;i<256;i++){
            assert b.getInt()==7000 && b.getInt()==100;
            assert b.getInt()==-1 && b.getInt()==-1 && b.getInt()==-1;
        }
        assert !b.hasRemaining();
    }
}
