package dev.local.pixelstream;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.SharedPreferences;
import android.graphics.*;
import android.os.*;
import android.text.InputType;
import android.view.*;
import android.widget.*;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

public class Player extends Activity {
    private SharedPreferences prefs;
    private FrameLayout stage;
    private TextView hud;
    private CheckBox show, resume;
    private String host, code;
    private boolean foreground, playing, statMessage;
    private volatile boolean overlay, diagnostics, smooth, sync120;
    protected SurfaceView view;
    private Session session;
    private Surface surface;

    protected boolean lab(){return false;}
    boolean measurements(){return diagnostics;}
    boolean showingStats(){return overlay;}
    boolean smoothPlayback(){return smooth;}
    boolean panelPlayback(){return sync120;}

    boolean supports120(){
        Display display=getDisplay();
        if(display==null) return false;
        for(Display.Mode mode:display.getSupportedModes()){
            if(Math.abs(mode.getRefreshRate()-120)<1) return true;
        }
        return false;
    }

    protected void onCreate(Bundle b){
        super.onCreate(b);
        prefs=getSharedPreferences("private",MODE_PRIVATE);
        getWindow().getDecorView();
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        getWindow().setStatusBarColor(0xff101b2c);
        getWindow().setNavigationBarColor(0xff101b2c);
        host=prefs.getString("address","");
        code=prefs.getString("pair","");
        diagnostics=prefs.getBoolean("stats",false);
        overlay=prefs.getBoolean("hud",diagnostics);
        smooth=prefs.getBoolean("smooth",false);
        sync120=prefs.getBoolean("sync120",true);
        if(this instanceof UsbSetup) ((UsbSetup)this).receive();
        else if(!lab() && prefs.getBoolean("auto",false) && !code.isEmpty()) open(host,code,diagnostics);
        else menu();
    }

    void paired(String address,String token,boolean stats,boolean save){
        if(save) prefs.edit().putString("address",address).putString("pair",token)
                .putBoolean("stats",stats).putBoolean("auto",true).apply();
        open(address,token,stats);
    }

    @Override public void dump(String prefix,java.io.FileDescriptor fd,java.io.PrintWriter out,String[] args){
        if(diagnostics && session!=null){
            out.println("PSPREF hud="+overlay+" visible="+(hud.getVisibility()==View.VISIBLE)
                    +" smooth="+(session.panelTiming()?sync120:smooth)+" sync120="+(session.panelTiming() && sync120));
            session.diagnostics(out);
        }
    }

    private int dp(int value){return Math.round(value*getResources().getDisplayMetrics().density);}

    private TextView text(String value, int size, int color){
        TextView t=new TextView(this);
        t.setText(value);
        t.setTextSize(size);
        t.setTextColor(color);
        return t;
    }

    private EditText field(LinearLayout panel,String hint,String value,boolean key){
        EditText t=new EditText(this);
        t.setTextSize(15);
        t.setSingleLine();
        t.setTextColor(0xfff0f7ff);
        t.setHintTextColor(0xff92a7bb);
        t.setHint(hint);
        t.setInputType(InputType.TYPE_CLASS_TEXT | (key?InputType.TYPE_TEXT_VARIATION_PASSWORD:
                InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS));
        t.setImportantForAutofill(View.IMPORTANT_FOR_AUTOFILL_NO);
        t.setText(value);
        panel.addView(t,new LinearLayout.LayoutParams(-1,dp(48)));
        return t;
    }

    private void menu(){
        playing=false;
        disconnect();
        surface=null;
        getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        getWindow().setDecorFitsSystemWindows(true);
        getWindow().getInsetsController().show(WindowInsets.Type.systemBars());
        WindowManager.LayoutParams params=getWindow().getAttributes();
        params.preferredRefreshRate=0;
        params.layoutInDisplayCutoutMode=WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_DEFAULT;
        getWindow().setAttributes(params);
        ScrollView root=new ScrollView(this);
        root.setBackgroundColor(0xff101b2c);
        LinearLayout panel=new LinearLayout(this);
        panel.setOrientation(LinearLayout.VERTICAL);
        panel.setPadding(dp(24),dp(15),dp(24),dp(14));
        root.addView(panel,new FrameLayout.LayoutParams(Math.min(getResources().getDisplayMetrics().widthPixels,dp(560)),
                     -2,Gravity.CENTER_HORIZONTAL));
        panel.addView(text("Pixel Stream",26,0xff65e3cf));
        panel.addView(text("Введите локальный адрес ПК и код из pair.txt",14,0xffb7cede));
        EditText ip=field(panel,"IPv4 компьютера",host,false);
        EditText key=field(panel,"Код сопряжения",code,true);
        LinearLayout settings=new LinearLayout(this);
        show=new CheckBox(this);
        show.setText("Диагностика");
        show.setChecked(diagnostics);
        settings.addView(show);
        resume=new CheckBox(this);
        resume.setText("Автоподключение");
        resume.setChecked(prefs.getBoolean("auto",false));
        settings.addView(resume);
        panel.addView(settings);
        CheckBox display=new CheckBox(this);
        display.setText("Показывать метрики поверх игры");
        display.setChecked(overlay);
        panel.addView(display);
        Button button=new Button(this);
        button.setText("Подключиться");
        button.setAllCaps(false);
        button.setBackgroundTintList(android.content.res.ColorStateList.valueOf(0xff65e3cf));
        button.setTextColor(0xff101b2c);
        panel.addView(button,new LinearLayout.LayoutParams(-1,dp(48)));
        button.setOnClickListener(v->{
            String a=ip.getText().toString().trim(), k=key.getText().toString().trim();
            try{Channel.address(a);}catch(Exception ex){ip.setError("Нужен локальный IPv4");return;}
            try{Channel.secret(k);}catch(Exception ex){key.setError("Проверьте 43 символа кода");return;}
            prefs.edit().putString("address",a).putString("pair",k).putBoolean("stats",show.isChecked())
                        .putBoolean("hud",display.isChecked())
                        .putBoolean("auto",resume.isChecked()).apply();
            open(a,k,show.isChecked());
        });
        setContentView(root);
    }

    protected final void open(String address,String token,boolean stats){
        host=address; code=token; diagnostics=stats;
        overlay=lab() || prefs.getBoolean("hud",stats);
        playing=true;
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        getWindow().setDecorFitsSystemWindows(false);
        WindowManager.LayoutParams lp=getWindow().getAttributes();
        lp.preferredRefreshRate=120f;
        lp.layoutInDisplayCutoutMode=WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_ALWAYS;
        getWindow().setAttributes(lp);
        getWindow().getInsetsController().setSystemBarsBehavior(WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE);
        getWindow().getInsetsController().hide(WindowInsets.Type.systemBars());
        stage=new FrameLayout(this);
        stage.setBackgroundColor(Color.BLACK);
        view=new SurfaceView(this);
        stage.addView(view,new FrameLayout.LayoutParams(-1,-1,Gravity.CENTER));
        hud=text("",11,0xffeefaff);
        hud.setVisibility(View.GONE);
        hud.setPadding(dp(8),dp(5),dp(8),dp(5));
        hud.setBackgroundColor(0xac0b1621);
        FrameLayout.LayoutParams placement=new FrameLayout.LayoutParams(-2,-2,Gravity.TOP|Gravity.RIGHT);
        placement.setMargins(dp(12),dp(8),dp(16),dp(6));
        stage.addView(hud,placement);
        view.setOnTouchListener((v,e)->{
            if(e.getActionMasked()==0) v.requestUnbufferedDispatch(e);
            return session==null || session.touch(e,v.getWidth(),v.getHeight());
        });
        view.getHolder().addCallback(new SurfaceHolder.Callback(){
            public void surfaceCreated(SurfaceHolder h) {
                if(!playing || h!=view.getHolder()) return;
                surface=h.getSurface();
                surface.setFrameRate(120,Surface.FRAME_RATE_COMPATIBILITY_DEFAULT);
                connect();
            }
            public void surfaceChanged(SurfaceHolder h,int f,int w,int ht){}
            public void surfaceDestroyed(SurfaceHolder h) {
                if(h==view.getHolder()){surface=null;disconnect();}
            }
        });
        setContentView(stage);
    }

    private void connect(){
        if(session==null && playing && foreground && surface!=null && surface.isValid()){
            session=new Session(this,surface,host,code);
            new Thread(session,"stream").start();
        }
    }

    private void disconnect(){
        if(session!=null){session.cancel();session.stop();session=null;}
    }

    protected void onResume(){super.onResume();foreground=true;connect();}
    protected void onPause(){foreground=false;disconnect();super.onPause();}
    public void onBackPressed(){
        if(!playing){super.onBackPressed();return;}
        Session current=session;
        if(current==null || !current.connected()){menu();return;}
        current.cancel();
        boolean high=current.panelTiming();
        AlertDialog.Builder options=new AlertDialog.Builder(this).setTitle("Pixel Stream")
                .setMultiChoiceItems(new String[]{"Показывать метрики поверх игры",
                                high?"Ровный показ · 120 Гц":"Ровный показ кадров"},
                        new boolean[]{overlay,high?sync120:smooth},(d,which,on)->{
                    if(session!=current) return;
                    if(which==0){
                        overlay=on;
                        prefs.edit().putBoolean("hud",on).apply();
                        if(statMessage) updateHud();
                    }else if(high){
                        sync120=on;
                        prefs.edit().putBoolean("sync120",on).apply();
                    }else{
                        smooth=on;
                        prefs.edit().putBoolean("smooth",on).apply();
                    }
                })
                .setNegativeButton("Продолжить",null)
                .setNeutralButton("Отключиться",(d,which)->menu());
        if(current.canRefocus()) options.setPositiveButton("Вернуть фокус",(d,which)->{
            if(session==current && current.canRefocus()) current.refocus();
        });
        options.show();
    }
    public void onWindowFocusChanged(boolean focused){
        super.onWindowFocusChanged(focused);
        if(!focused && session!=null) session.cancel();
    }

    void resize(Session src,int width,int height) throws InterruptedException {
        CountDownLatch latch=new CountDownLatch(1);
        runOnUiThread(()->{
            if(session==src){
                double k=Math.min((double)stage.getWidth()/width,(double)stage.getHeight()/height);
                if(k>0) view.setLayoutParams(new FrameLayout.LayoutParams((int)Math.round(k*width),
                        (int)Math.round(k*height),Gravity.CENTER));
            }
            latch.countDown();
        });
        latch.await(1,TimeUnit.SECONDS);
    }

    private void updateHud(){
        hud.setVisibility(hud.length()==0 || (statMessage && !overlay)?View.GONE:View.VISIBLE);
    }

    void status(Session src,String message,boolean stat){
        runOnUiThread(()->{
            if(session!=src) return;
            statMessage=stat;
            hud.setText(message);
            updateHud();
        });
    }

    void ready(Session src){status(src,"",true);}

    void notice(Session src,String message){
        runOnUiThread(()->{
            if(session==src) Toast.makeText(this,message,Toast.LENGTH_SHORT).show();
        });
    }
}
