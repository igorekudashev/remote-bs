package dev.local.streamhome;

import android.app.Activity;
import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.content.res.ColorStateList;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.RippleDrawable;
import android.os.Bundle;
import android.view.Gravity;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.TextView;

public final class Home extends Activity {
    private static final String GAME = "com.supercell.brawlstars";
    private static final int INK = Color.rgb(13, 18, 30);
    private static final int MINT = Color.rgb(115, 230, 215);

    private int dp(int value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setGravity(Gravity.CENTER);
        root.setBackgroundColor(INK);
        TextView title = new TextView(this);
        title.setGravity(Gravity.CENTER);
        title.setTextColor(MINT);
        title.setTextSize(26);
        title.setText("Pixel Stream");
        root.addView(title);

        // The server owns startup. HOME only launches the game on a user's tap.
        Intent launch = getPackageManager().getLaunchIntentForPackage(GAME);
        if (launch != null) {
            Button open = new Button(this);
            open.setText("Brawl Stars");
            open.setAllCaps(false);
            open.setTypeface(Typeface.DEFAULT_BOLD);
            open.setTextSize(19);
            open.setTextColor(INK);
            GradientDrawable fill = new GradientDrawable();
            fill.setColor(MINT);
            fill.setCornerRadius(dp(14));
            open.setBackground(new RippleDrawable(ColorStateList.valueOf(0x330d121e), fill, null));
            open.setOnClickListener(v -> {
                try {
                    startActivity(launch);
                } catch (ActivityNotFoundException unavailable) {
                    open.setEnabled(false);
                }
            });
            LinearLayout.LayoutParams size = new LinearLayout.LayoutParams(dp(248),dp(60));
            size.topMargin = dp(24);
            root.addView(open, size);
        }
        setContentView(root);
    }
}
