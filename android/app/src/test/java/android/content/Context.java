package android.content;

import java.io.File;
import java.util.HashMap;
import java.util.Map;
import java.util.function.Consumer;

/**
 * A small Android in memory, for the tests of the alerts' own Android side
 * (AlertPhoneTest). The classes in this folder stand in front of android.jar's
 * empty ones and have only what the alerts touch. The public fields are for the tests.
 */
public class Context {
    public static final int RECEIVER_NOT_EXPORTED = 4;

    public static File folder;
    public static final Map<Class<?>, Object> services = new HashMap<>();
    public static Consumer<Intent> onBroadcast;
    public static Consumer<Intent> onActivity;
    /** Null while Android wouldn't let the app start a service. */
    public static Consumer<Intent> onService;
    public static final android.content.res.Resources resources = new android.content.res.Resources();

    public Context getApplicationContext() { return this; }
    public File getFilesDir() { return folder; }
    public String getPackageName() { return "com.thatsimpletech.tstdesk"; }
    public android.content.res.Resources getResources() { return resources; }

    @SuppressWarnings("unchecked")
    public final <T> T getSystemService(Class<T> type) { return (T) services.get(type); }

    public void sendBroadcast(Intent intent) { onBroadcast.accept(intent); }
    public void startActivity(Intent intent) { onActivity.accept(intent); }

    public ComponentName startForegroundService(Intent intent) {
        if (onService == null) throw new IllegalStateException("not from the background");
        onService.accept(intent);
        return null;
    }
}
