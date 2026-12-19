package dev.local.pixelstream;

import java.io.*;
import java.nio.ByteBuffer;

public class VideoPacketTest {
    private static DataInputStream packet(int length, int seq, int flags, int bytes) throws IOException {
        ByteArrayOutputStream data=new ByteArrayOutputStream();
        DataOutputStream out=new DataOutputStream(data);
        out.writeInt(length);
        out.writeInt(seq);
        out.writeInt(1600);
        out.writeByte(flags);
        for(int i=0;i<bytes;i++) out.writeByte(i+seq);
        return new DataInputStream(new ByteArrayInputStream(data.toByteArray()));
    }

    private static void rejected(VideoPacket frame, DataInputStream in) {
        try {
            frame.read(in);
            throw new AssertionError("Invalid video accepted");
        } catch (IOException expected) {}
    }

    public static void main(String[] args) throws IOException {
        VideoPacket frame=new VideoPacket();
        rejected(frame,packet(-1,1,1,0));
        rejected(frame,packet(9,1,1,0));
        rejected(frame,packet(4194314,1,1,0));
        rejected(frame,packet(10,2,1,1));
        rejected(frame,packet(10,1,2,1));
        rejected(frame,packet(99,1,1,89));
        assert frame.sequence()==0 && frame.received()==0;
        int seq=0;
        long total=0;
        for(int bytes:new int[]{35000,65536,70000,3,1,90000,11}){
            int key=seq==0 ? 1:0;
            DataInputStream source=packet(bytes+9,++seq,key,bytes);
            frame.read(source);
            assert source.available()==0 && frame.sequence()==seq;
            assert frame.size()==bytes && frame.key()==(key==1);
            ByteBuffer dst=ByteBuffer.allocate(bytes);
            frame.copyTo(dst);
            assert dst.position()==bytes;
            for(int i=0;i<bytes;i++) assert dst.get(i)==(byte)(seq+i);
            total+=bytes;
            assert frame.received()==total;
        }
        assert frame.allocated()==65536+131072;
    }
}
