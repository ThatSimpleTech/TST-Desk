package android.app;

import android.content.Context;
import android.content.Intent;
import java.util.HashMap;
import java.util.Map;

/** Two for the same intent (Intent.same) are one, and FLAG_UPDATE_CURRENT puts the newer extras into it. */
public class PendingIntent {
    public static final int FLAG_UPDATE_CURRENT = 1 << 27;
    public static final int FLAG_IMMUTABLE = 1 << 26;
    private static final Map<String, PendingIntent> all = new HashMap<>();

    public Intent intent;
    public final boolean opensActivity;

    private PendingIntent(Intent intent, boolean opensActivity) {
        this.intent = intent;
        this.opensActivity = opensActivity;
    }

    private static synchronized PendingIntent get(int code, Intent intent, int flags, boolean opensActivity) {
        String key = opensActivity + " " + code + " " + intent.same();
        PendingIntent one = all.computeIfAbsent(key, k -> new PendingIntent(intent, opensActivity));
        if ((flags & FLAG_UPDATE_CURRENT) != 0) one.intent = intent;
        return one;
    }

    public static PendingIntent getBroadcast(Context context, int code, Intent intent, int flags) { return get(code, intent, flags, false); }
    public static PendingIntent getActivity(Context context, int code, Intent intent, int flags) { return get(code, intent, flags, true); }

    public void send() { (opensActivity ? Context.onActivity : Context.onBroadcast).accept(intent); }
}
