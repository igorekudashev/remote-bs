package dev.local.pixelstream;

import android.graphics.Bitmap;
import android.graphics.Color;
import android.graphics.Rect;
import android.os.SystemClock;
import android.view.MotionEvent;
import android.view.PixelCopy;
import android.view.SurfaceView;
import java.util.Arrays;
import java.util.Locale;

// Observes the marker on our scope surface only. No generated events or frame storage.
final class ManualTiming {
    private final SurfaceView view;
    private final Rect rect;
    private final int[] samples=new int[120];
    private int count, ignored, generation;
    private boolean armed, measuring;
    private volatile boolean closed;
    volatile String label="Отклик · дождитесь чёрной метки";

    ManualTiming(SurfaceView v,int width,int height){
        view=v;
        rect=new Rect(width*3/100,height*89/100,width*5/100,height*94/100);
        black();
    }

    void stop(){closed=true;}

    void event(int action,long time){
        if(closed || action==MotionEvent.ACTION_MOVE || action==MotionEvent.ACTION_POINTER_UP) return;
        generation++;
        if(measuring) ignored++;
        measuring=false;
        if(action==MotionEvent.ACTION_DOWN && armed){
            measuring=true;
            armed=false;
            read(generation,true,time,Bitmap.createBitmap(4,4,Bitmap.Config.ARGB_8888));
        }else{
            armed=false;
            if(action==MotionEvent.ACTION_UP || action==MotionEvent.ACTION_CANCEL) black();
            if(action==MotionEvent.ACTION_DOWN) ignored++;
        }
    }

    private void black(){
        int g=generation;
        view.postDelayed(()->{
            if(!closed && g==generation) read(g,false,SystemClock.uptimeMillis(),
                    Bitmap.createBitmap(4,4,Bitmap.Config.ARGB_8888));
        },90);
    }

    private void read(int g,boolean white,long start,Bitmap marker){
        if(closed || generation!=g || !view.isAttachedToWindow() || !view.getHolder().getSurface().isValid()) return;
        try{
            PixelCopy.request(view,new Rect(rect),marker,result->{
                if(closed || generation!=g) return;
                long dt=SystemClock.uptimeMillis()-start;
                int green=Color.green(marker.getPixel(2,2));
                if(dt>=0 && dt<=500 && result==PixelCopy.SUCCESS && (white?green>192:green<25)){
                    if(white){
                        measuring=false;
                        samples[count++%samples.length]=(int)dt;
                    }else armed=true;
                    summary();
                }else if(dt<0 || dt>=500){
                    if(white){ measuring=false; ignored++; }
                    label="Отклик · нет метки, отпустите экран";
                    if(!white) view.postDelayed(()->{
                        if(!closed && g==generation) black();
                    },700);
                }else view.postDelayed(()->read(g,white,start,marker),white?3:12);
            },view.getHandler());
        }catch(IllegalArgumentException ex){
            measuring=false;
            label="Отклик · поверхность недоступна";
        }
    }

    private void summary(){
        if(count==0){
            label="Отклик · нажмите и держите 0,5 с";
            return;
        }
        int n=Math.min(count,samples.length);
        int[] values=Arrays.copyOf(samples,n);
        Arrays.sort(values);
        label=String.format(Locale.US,"Отклик до кадра · %d   P50 %d   P95 %d мс   Пропуск %d",
                n,values[(n-1)/2],values[(95*n+99)/100-1],ignored);
    }
}
