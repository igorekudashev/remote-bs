package dev.local.scope;

import android.app.Activity;
import android.content.Context;
import android.graphics.*;
import android.media.*;
import android.os.Bundle;
import android.util.Log;
import android.view.*;

public final class Scope extends Activity {
    private AudioTrack audio;

    public void onCreate(Bundle b) {
        super.onCreate(b);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        getWindow().setDecorFitsSystemWindows(false);
        getWindow().getDecorView();
        getWindow().getInsetsController().hide(WindowInsets.Type.systemBars());
        WindowManager.LayoutParams lp = getWindow().getAttributes();
        lp.preferredRefreshRate = 120f;
        getWindow().setAttributes(lp);
        setContentView(new Monitor(this,getIntent().getBooleanExtra("motion",false)));
        if (getIntent().getBooleanExtra("tone", false)) {
            short[] wave = new short[48000];
            for (int i=0; i<wave.length; i++) wave[i] = (short)(620*Math.sin(2*Math.PI*440*i/48000));
            audio = new AudioTrack.Builder().setAudioAttributes(new AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_GAME).build()).setAudioFormat(new AudioFormat.Builder()
                    .setSampleRate(48000).setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                    .setChannelMask(AudioFormat.CHANNEL_OUT_MONO).build())
                    .setBufferSizeInBytes(wave.length*2).setTransferMode(AudioTrack.MODE_STATIC).build();
            audio.write(wave,0,wave.length);
            audio.setLoopPoints(0,wave.length,-1);
            audio.play();
        }
    }

    protected void onDestroy() {
        if (audio != null) audio.release();
        super.onDestroy();
    }

    // Two independently moving textures keep bitrate tests from measuring a mostly static grid.
    static final class Field {
        private final BitmapShader texture;
        private final Paint brush=new Paint(Paint.FILTER_BITMAP_FLAG);
        private final Matrix transform=new Matrix();
        Field(boolean foreground) {
            Bitmap tile=Bitmap.createBitmap(768,768,Bitmap.Config.ARGB_8888);
            Canvas b=new Canvas(tile);
            java.util.Random rand=new java.util.Random(foreground?73:12);
            if(!foreground) b.drawColor(0xff10263d);
            Paint p=new Paint(Paint.ANTI_ALIAS_FLAG);
            for(int i=0;i<(foreground?340:3600);i++){
                float x=rand.nextInt(768), y=rand.nextInt(768);
                float r=foreground?2+rand.nextInt(8):4+rand.nextInt(19);
                int k=rand.nextInt(48);
                if(foreground) p.setColor(Color.argb(135,62+k,145+k,193+k));
                else p.setColor(Color.rgb(13+k/2,36+k,53+k));
                b.drawRoundRect(x-r,y-r,x+r,y+r,r*.4f,r*.4f,p);
            }
            texture=new BitmapShader(tile,Shader.TileMode.REPEAT,Shader.TileMode.REPEAT);
            brush.setShader(texture);
        }
        void draw(Canvas c,float x,float y) {
            transform.setTranslate(x%768,y%768);
            texture.setLocalMatrix(transform);
            c.drawPaint(brush);
        }
    }

    static final class Monitor extends View {
        final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);
        final float[] x = new float[32], y = new float[32];
        int mask, count, frames;
        String label = "Коснитесь экрана";
        private final Field ground,particles;
        Monitor(Context c,boolean motion) {
            super(c);
            ground=motion?new Field(false):null;
            particles=motion?new Field(true):null;
        }
        public boolean onTouchEvent(MotionEvent event) {
            int code=event.getActionMasked(), n=event.getPointerCount();
            mask=0;
            StringBuilder ids=new StringBuilder();
            for(int i=0;i<n;i++) {
                int id=event.getPointerId(i);
                x[id]=event.getX(i);
                y[id]=event.getY(i);
                ids.append(id).append(" ");
                if (code!=MotionEvent.ACTION_CANCEL && !((code==1 || code==6) && event.getActionIndex()==i))
                    mask|=1<<id;
            }
            if (code!=2) {
                label=MotionEvent.actionToString(event.getAction())+"   id "+ids;
                Log.i("TouchScope","event="+code+" count="+n+" ids="+ids+" x="+(int)x[event.getPointerId(0)]+" y="+(int)y[event.getPointerId(0)]);
            }
            count++;
            invalidate();
            return true;
        }

        protected void onDraw(Canvas c) {
            int w=getWidth(), h=getHeight();
            float d=h/560f;
            if(ground!=null){
                float t=(System.nanoTime()%64_000_000_000L)*1e-9f;
                ground.draw(c,t*492,t*264);
                particles.draw(c,-t*684,t*432);
            }else c.drawColor(mask!=0 ? 0xff143842 : 0xff101b2c);
            paint.setColor(0xff244358);
            for (int i=1;i<20;i++) c.drawLine(i*w/20f,0,i*w/20f,h,paint);
            for (int i=1;i<10;i++) c.drawLine(0,i*h/10f,w,i*h/10f,paint);
            paint.setColor(0xff65e3cf);
            float line=w*((System.nanoTime()/1000000L)%2500)/2500f;
            c.drawRect(line,0,line+3*d,h,paint);
            paint.setColor(mask==0 ? Color.BLACK : Color.WHITE);
            c.drawRect(.02f*w,.87f*h,.06f*w,.96f*h,paint);
            paint.setColor(0xff65e3cf);
            paint.setTextSize(15*d);
            paint.setTypeface(Typeface.MONOSPACE);
            c.drawText("PIXEL STREAM   /   ИСТОЧНИК ANDROID",40*d,55*d,paint);
            paint.setColor(0xfff0f7ff);
            paint.setTextSize(29*d);
            c.drawText(label,40*d,110*d,paint);
            paint.setTextSize(18*d);
            c.drawText("Кадр "+(++frames)+"    Событий "+count+"    Касаний "+Integer.bitCount(mask),40*d,148*d,paint);
            paint.setStyle(Paint.Style.STROKE);
            paint.setStrokeWidth(3*d);
            paint.setColor(0xff55748c);
            c.drawCircle(.2f*w,.675f*h,87*d,paint);
            c.drawCircle(.8f*w,.675f*h,87*d,paint);
            paint.setStyle(Paint.Style.FILL);
            for (int id=0;id<32;id++) if ((mask&(1<<id))!=0) {
                paint.setColor((id&1)==0 ? 0xff65e3cf : 0xffffb471);
                c.drawCircle(x[id],y[id],39*d,paint);
                paint.setColor(0xff101b2c);
                c.drawText(""+id,x[id]-6*d,y[id]+6*d,paint);
            }
            postInvalidateOnAnimation();
        }
    }
}
