package android.app;

import android.content.Context;
import android.content.Intent;
import android.os.IBinder;

public abstract class Service extends Context {
    public static final int START_STICKY = 1;
    public static final int START_NOT_STICKY = 2;

    /** Android ends the app when a service that was started for the front never gets there. */
    public Notification front;
    public boolean stopped;

    public void onCreate() { }
    public void onDestroy() { }
    public abstract IBinder onBind(Intent intent);
    public int onStartCommand(Intent intent, int flags, int id) { return START_STICKY; }
    public final void startForeground(int id, Notification notice) { front = notice; }
    public final void startForeground(int id, Notification notice, int type) { front = notice; }

    public final synchronized void stopSelf() {
        if (stopped) return;
        stopped = true;
        onDestroy();
    }
}
