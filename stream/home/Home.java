package dev.local.streamhome;

import android.app.Activity;
import android.graphics.Color;
import android.os.Bundle;
import android.view.Gravity;
import android.widget.TextView;

public final class Home extends Activity {
    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        TextView view = new TextView(this);
        view.setBackgroundColor(Color.rgb(13, 18, 30));
        view.setTextColor(Color.rgb(115, 230, 215));
        view.setGravity(Gravity.CENTER);
        view.setTextSize(23);
        view.setText("Pixel Stream");
        setContentView(view);
    }
}
