package android.app;

public class NotificationChannel {
    public final String id;
    public int importance;

    public NotificationChannel(String id, CharSequence name, int importance) {
        this.id = id;
        this.importance = importance;
    }

    public int getImportance() { return importance; }
}
