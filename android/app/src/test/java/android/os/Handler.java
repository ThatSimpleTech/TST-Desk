package android.os;

/** Nothing in these tests is so slow that a broadcast's patience ends. */
public class Handler {
    public Handler(Looper looper) { }
    public final boolean postDelayed(Runnable work, long ms) { return true; }
}
