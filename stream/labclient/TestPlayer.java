package dev.local.pixelstream;

import android.os.*;
import android.view.*;
import android.graphics.*;
import android.util.Log;

// This file is compiled only into the local loopback test APK.
public final class TestPlayer extends Player {
    private long down;
    private int generation;
    private final Bitmap marker=Bitmap.createBitmap(4,4,Bitmap.Config.ARGB_8888);
    protected boolean lab(){return true;}
    protected void onCreate(Bundle b){
        super.onCreate(b);
        getWindow().clearFlags(WindowManager.LayoutParams.FLAG_SECURE);
        String code=getIntent().getStringExtra("lab");
        if(code!=null) open("127.0.0.1",code,true);
    }
    void ready(Session src){
        super.ready(src);
        if(!getIntent().getBooleanExtra("scope",false)) return;
        runOnUiThread(()->{
            final int run=++generation;
            int[] actions={0,261,2,2,262,1,0,261,3};
            int[] counts={1,2,2,2,2,1,1,2,2};
            for(int i=0;i<actions.length;i++){
                final int j=i;
                view.postDelayed(()->{ if(run==generation) event(actions[j],counts[j],j); },1200+i*110);
            }
            if(getIntent().getBooleanExtra("latency",false)){
                view.postDelayed(()->measure(0,run),3300);
            }
        });
    }

    private void measure(int index,int run){
        if(index==60 || generation!=run || !view.isAttachedToWindow()) return;
        long start=System.nanoTime();
        boolean white=index%2==0;
        event(white?0:1,1,0);
        inspect(index,run,white,start);
    }

    private void inspect(int index,int run,boolean white,long start){
        if(generation!=run || !view.isAttachedToWindow() || !view.getHolder().getSurface().isValid()) return;
        // A SurfaceView's buffer is owned by MediaCodec and uses video dimensions.
        int w=getIntent().getIntExtra("videoWidth",1496),h=getIntent().getIntExtra("videoHeight",672);
        Rect crop=new Rect(w*3/100,h*89/100,w*5/100,h*94/100);
        PixelCopy.request(view,crop,marker,result->{
            double elapsed=(System.nanoTime()-start)/1e6;
            int green=Color.green(marker.getPixel(2,2));
            boolean ok=result==PixelCopy.SUCCESS && (white?green>192:green<25);
            if(ok || elapsed>450){
                Log.i("PixelStream","sample="+index+" ok="+(ok?1:0)+" ms="+elapsed+" green="+green+" code="+result);
                view.postDelayed(()->measure(index+1,run),100+index%7*3);
            }else{
                view.postDelayed(()->inspect(index,run,white,start),2);
            }
        },view.getHandler());
    }
    private void event(int action,int count,int step){
        long now=SystemClock.uptimeMillis();
        if(action==0) down=now;
        MotionEvent.PointerProperties[] props=new MotionEvent.PointerProperties[count];
        MotionEvent.PointerCoords[] xy=new MotionEvent.PointerCoords[count];
        for(int i=0;i<count;i++){
            props[i]=new MotionEvent.PointerProperties();
            props[i].id=i==0?4:9;
            props[i].toolType=MotionEvent.TOOL_TYPE_FINGER;
            xy[i]=new MotionEvent.PointerCoords();
            xy[i].x=(view.getWidth()-1)*(i==0?.2f+.01f*step:.8f-.01f*step);
            xy[i].y=(view.getHeight()-1)*.675f;
            xy[i].pressure=1;
            xy[i].size=.1f;
        }
        MotionEvent e=MotionEvent.obtain(down,now,action,count,props,xy,0,0,1,1,0,0,InputDevice.SOURCE_TOUCHSCREEN,0);
        view.dispatchTouchEvent(e);
        e.recycle();
    }
}
