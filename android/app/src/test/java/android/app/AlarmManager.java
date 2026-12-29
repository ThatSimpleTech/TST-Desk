package android.app;

public class AlarmManager {
    public volatile PendingIntent next;

    public void setExactAndAllowWhileIdle(int type, long at, PendingIntent wakes) { next = wakes; }
    public void setAndAllowWhileIdle(int type, long at, PendingIntent wakes) { next = wakes; }
    public void cancel(PendingIntent wakes) { next = null; }
}
