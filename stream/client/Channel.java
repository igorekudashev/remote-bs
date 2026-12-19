package dev.local.pixelstream;

import android.util.Base64;
import java.io.*;
import java.net.*;
import java.security.*;
import java.security.cert.*;
import java.util.Arrays;
import javax.net.ssl.*;

final class Channel {
    static final int PORT = 48136;
    private static final int FLAGS = Base64.URL_SAFE | Base64.NO_PADDING | Base64.NO_WRAP;

    static InetAddress address(String host) throws IOException {
        if (!host.matches("[0-9]{1,3}(\\.[0-9]{1,3}){3}")) throw new IOException("IPv4");
        String[] parts = host.split("\\.");
        byte[] raw = new byte[4];
        for (int i=0; i<4; i++) {
            int v = Integer.parseInt(parts[i]);
            if (v>255) throw new IOException("IPv4");
            raw[i]=(byte)v;
        }
        InetAddress addr=InetAddress.getByAddress(raw);
        if (!addr.isSiteLocalAddress() && !addr.isLoopbackAddress()) throw new IOException("Private IPv4");
        return addr;
    }

    static byte[] secret(String code) {
        if (!code.matches("[A-Za-z0-9_-]{43}")) throw new IllegalArgumentException("Pairing");
        byte[] data = Base64.decode(code,FLAGS);
        if (data.length!=32 || !Base64.encodeToString(data,FLAGS).equals(code))
            throw new IllegalArgumentException("Pairing");
        return data;
    }

    private static final class Pin implements X509TrustManager {
        final byte[] pin;
        Pin(byte[] key) { pin=Arrays.copyOf(key,16); }
        public X509Certificate[] getAcceptedIssuers() { return new X509Certificate[0]; }
        public void checkClientTrusted(X509Certificate[] c, String auth) throws CertificateException {
            throw new CertificateException();
        }
        public void checkServerTrusted(X509Certificate[] chain,String auth) throws CertificateException {
            if (chain==null || chain.length!=1) throw new CertificateException();
            try {
                byte[] digest = MessageDigest.getInstance("SHA-256").digest(chain[0].getEncoded());
                if (!MessageDigest.isEqual(Arrays.copyOf(digest,16),pin)) throw new CertificateException("Pin");
                chain[0].checkValidity();
            } catch (NoSuchAlgorithmException e) { throw new CertificateException(e); }
        }
    }

    static SSLSocket connect(Socket raw, String host, String code) throws Exception {
        return connect(raw,host,code,PORT);
    }

    static SSLSocket connect(Socket raw, String host, String code,int port) throws Exception {
        byte[] key = secret(code);
        raw.setTcpNoDelay(true);
        raw.setSoTimeout(6000);
        raw.connect(new InetSocketAddress(address(host), port), 3500);
        SSLContext ctx = SSLContext.getInstance("TLS");
        ctx.init(null, new TrustManager[]{new Pin(key)}, new SecureRandom());
        SSLSocket socket=(SSLSocket)ctx.getSocketFactory().createSocket(raw,host,port,true);
        socket.setEnabledProtocols(new String[]{"TLSv1.3"});
        socket.setSoTimeout(6000);
        socket.startHandshake();
        byte[] auth = new byte[20];
        System.arraycopy(new byte[]{80,83,48,50},0,auth,0,4);
        System.arraycopy(key,16,auth,4,16);
        socket.getOutputStream().write(auth);
        return socket;
    }

    static byte[] read(DataInputStream in, int max) throws IOException {
        int length = in.readInt();
        if (length<0 || length>max) throw new IOException("Packet size");
        byte[] data=new byte[length];
        in.readFully(data);
        return data;
    }
}
