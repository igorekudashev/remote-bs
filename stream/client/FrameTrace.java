package dev.local.pixelstream;

import java.nio.ByteBuffer;

// Each connection owns one ring. Match asynchronous decoder callbacks by the
// original presentation timestamp, including when an output has been discarded.
final class FrameTrace {
    private static final int CAPACITY=512, MASK=CAPACITY-1;
    private final long[] pts=new long[CAPACITY];
    private final int[][] times=new int[CAPACITY][5];
    private int latest, sent;
    private long previousArrival, previousSubmit, previousRender;

    private static int elapsed(long a,long b){
        return a==0 ? 0 : (int)Math.min(Integer.MAX_VALUE,Math.max(0,b-a));
    }

    synchronized void arrival(int sequence,long nowUs){
        latest=sequence;
        int i=sequence&MASK;
        pts[i]=0;
        times[i][0]=elapsed(previousArrival,nowUs);
        previousArrival=nowUs;
        for(int j=1;j<5;j++) times[i][j]=-1;
    }

    synchronized void queued(long timeUs){
        pts[latest&MASK]=timeUs;
        times[latest&MASK][1]=elapsed(previousArrival,timeUs);
    }

    private int[] find(long timeUs){
        for(int s=latest;s>Math.max(0,latest-64);s--){
            if(timeUs>0 && pts[s&MASK]==timeUs) return times[s&MASK];
        }
        return null;
    }

    synchronized void output(long timeUs,long readyUs,long submitUs){
        int[] row=find(timeUs);
        if(row!=null){
            row[2]=elapsed(timeUs,readyUs);
            row[3]=submitUs==0 ? -1 : elapsed(previousSubmit,submitUs);
        }
        if(submitUs!=0) previousSubmit=submitUs;
    }

    synchronized void rendered(long timeUs,long nowUs){
        int[] row=find(timeUs);
        if(row!=null) row[4]=elapsed(previousRender,nowUs);
        previousRender=nowUs;
    }

    // Leave the last twelve inputs in flight. A delayed report skips old rows
    // instead of blocking the decoder or filling the touch queue.
    synchronized byte[] packet(int sample){
        int end=latest-12;
        if(end<=sent) return null;
        int first=Math.max(sent+1,end-255);
        ByteBuffer b=ByteBuffer.allocate(8+20*(end-first+1));
        b.putInt(sample).putInt(first);
        for(int s=first;s<=end;s++) for(int value:times[s&MASK]) b.putInt(value);
        sent=end;
        return b.array();
    }
}
