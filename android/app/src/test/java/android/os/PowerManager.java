package android.os;

public class PowerManager {
    public boolean isIgnoringBatteryOptimizations(String app) { return true; }
    public WakeLock newWakeLock(int flags, String name) { return new WakeLock(); }

    public static class WakeLock {
        private volatile boolean held;

        public void acquire(long ms) { held = true; }
        public boolean isHeld() { return held; }
        public void release() { held = false; }
    }
}
