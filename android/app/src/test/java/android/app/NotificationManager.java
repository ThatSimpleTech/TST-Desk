package android.app;

import android.service.notification.StatusBarNotification;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.Map;

/** Keeps what is up. A channel's importance is the person's from its making on, as on Android. */
public class NotificationManager {
    public static final int IMPORTANCE_NONE = 0;
    public static final int IMPORTANCE_HIGH = 4;

    /** By tag. The app's own notices without one stand under their number. */
    public final Map<String, Notification> up = new LinkedHashMap<>();
    public final Map<String, NotificationChannel> channels = new HashMap<>();
    public volatile boolean enabled = true;

    public synchronized void createNotificationChannel(NotificationChannel channel) { channels.putIfAbsent(channel.id, channel); }
    public synchronized NotificationChannel getNotificationChannel(String id) { return channels.get(id); }
    public boolean areNotificationsEnabled() { return enabled; }

    public void notify(int id, Notification notice) { notify(String.valueOf(id), id, notice); }
    public void cancel(int id) { cancel(String.valueOf(id), id); }

    /** Android drops what comes on a channel that the person has turned off. */
    public synchronized void notify(String tag, int id, Notification notice) {
        if (enabled && channels.get(notice.channel).importance != IMPORTANCE_NONE) up.put(tag, notice);
    }

    public synchronized void cancel(String tag, int id) { up.remove(tag); }
    public synchronized void cancelAll() { up.clear(); }
    public synchronized Notification shown(String tag) { return up.get(tag); }

    public synchronized StatusBarNotification[] getActiveNotifications() {
        return up.values().stream().map(StatusBarNotification::new).toArray(StatusBarNotification[]::new);
    }
}
