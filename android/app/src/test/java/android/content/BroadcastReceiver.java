package android.content;

import java.util.concurrent.atomic.AtomicInteger;

public abstract class BroadcastReceiver {
    /** How many broadcasts have asked for more time and are not done yet. */
    public static final AtomicInteger waiting = new AtomicInteger();

    public abstract void onReceive(Context context, Intent intent);

    public final PendingResult goAsync() {
        waiting.incrementAndGet();
        return new PendingResult();
    }

    public static class PendingResult {
        public final void finish() { waiting.decrementAndGet(); }
    }
}
