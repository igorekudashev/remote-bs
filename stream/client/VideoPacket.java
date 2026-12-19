package dev.local.pixelstream;

import java.io.DataInputStream;
import java.io.IOException;

// Only the network thread owns this buffer. MediaCodec receives its own copy before the next read.
final class VideoPacket {
    private static final int HEADER=9, MAX_BYTES=4*1024*1024;
    private byte[] payload=new byte[65536];
    private int sequence, length;
    private boolean key;
    private long allocated=payload.length, received;

    void read(DataInputStream in) throws IOException {
        int size=in.readInt();
        if(size<=HEADER || size>HEADER+MAX_BYTES) throw new IOException("Invalid video length");
        int next=in.readInt();
        if(next!=sequence+1) throw new IOException("Incorrect order");
        in.readInt(); // Host encoding duration in microseconds.
        int flags=in.readUnsignedByte();
        if(flags>1) throw new IOException("Invalid video flags");
        int bytes=size-HEADER;
        if(bytes>payload.length){
            payload=new byte[Math.min(MAX_BYTES,Math.max(bytes,payload.length*2))];
            allocated+=payload.length;
        }
        in.readFully(payload,0,bytes);
        key=flags==1;
        length=bytes;
        sequence=next;
        received+=bytes;
    }

    int sequence(){return sequence;}
    int size(){return length;}
    boolean key(){return key;}
    long allocated(){return allocated;}
    long received(){return received;}
    void copyTo(java.nio.ByteBuffer dest){dest.put(payload,0,length);}
}
