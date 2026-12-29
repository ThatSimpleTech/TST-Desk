package android.app;

/** The phone's lock. */
public class KeyguardManager {
    public boolean locked;

    /** Set while an app waits for the unlock: the test answers it. */
    public KeyguardDismissCallback asked;

    public boolean isKeyguardLocked() { return locked; }
    public boolean isDeviceLocked() { return locked; }
    public void requestDismissKeyguard(Activity activity, KeyguardDismissCallback answer) { asked = answer; }

    public abstract static class KeyguardDismissCallback {
        public void onDismissError() { }
        public void onDismissSucceeded() { }
        public void onDismissCancelled() { }
    }
}
