package dev.local.pixelstream;

import android.view.Gravity;
import android.widget.TextView;
import java.io.DataInputStream;
import java.io.IOException;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import javax.net.ssl.SSLSocket;
import org.json.JSONObject;

// Only the ADB shell (or another holder of the system DUMP permission) can launch this entry.
public final class UsbSetup extends Player {
    void receive(){
        TextView state=new TextView(this);
        state.setGravity(Gravity.CENTER);
        state.setText("Сопряжение с ПК по USB…");
        setContentView(state);
        String ticket=getIntent().getStringExtra("ticket");
        int port=getIntent().getIntExtra("port",-1);
        getIntent().removeExtra("ticket");
        new Thread(()->{
            try(Socket raw=new Socket()){
                if(port<1024 || port>65535 || ticket==null) throw new IOException("Ticket");
                try(SSLSocket tls=Channel.connect(raw,"127.0.0.1",ticket,port)){
                    DataInputStream in=new DataInputStream(tls.getInputStream());
                    if(in.readUnsignedByte()!='U') throw new IOException("Unexpected reply");
                    JSONObject o=new JSONObject(new String(Channel.read(in,512),StandardCharsets.UTF_8));
                    String host=o.getString("address"), token=o.getString("code");
                    Channel.address(host);
                    Channel.secret(token);
                    boolean stats=o.getBoolean("metrics"), save=o.getBoolean("save");
                    tls.getOutputStream().write(1);
                    runOnUiThread(()->{
                        if(!isFinishing() && !isDestroyed()) paired(host,token,stats,save);
                    });
                }
            }catch(Exception e){
                runOnUiThread(()->state.setText("Сеанс USB завершён. Повторите подключение с компьютера."));
            }
        },"USB pairing").start();
    }
}
