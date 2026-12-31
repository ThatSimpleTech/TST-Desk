package android.service.notification;

import android.app.Notification;

public class StatusBarNotification {
    private final Notification notice;

    public StatusBarNotification(Notification notice) { this.notice = notice; }
    public Notification getNotification() { return notice; }
}
