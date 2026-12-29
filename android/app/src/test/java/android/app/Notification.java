package android.app;

import android.content.Context;
import android.graphics.drawable.Icon;
import android.os.Bundle;
import java.util.ArrayList;
import java.util.List;

public class Notification {
    public final String channel;
    public final Bundle extras = new Bundle();
    public final List<Action> actions = new ArrayList<>();
    public String title;
    public String line;
    public String whole;
    public PendingIntent opens;
    public PendingIntent wiped;

    private Notification(String channel) { this.channel = channel; }

    public static class Action {
        public final String title;
        public final PendingIntent actionIntent;
        public boolean unlocks;

        private Action(String title, PendingIntent intent) {
            this.title = title;
            this.actionIntent = intent;
        }

        public static final class Builder {
            private final Action made;

            public Builder(Icon icon, CharSequence title, PendingIntent intent) { made = new Action(title.toString(), intent); }
            public Builder setAuthenticationRequired(boolean unlocks) { made.unlocks = unlocks; return this; }
            public Action build() { return made; }
        }
    }

    public abstract static class Style { }

    public static class BigTextStyle extends Style {
        private String text;

        public BigTextStyle bigText(CharSequence text) { this.text = text.toString(); return this; }
    }

    public static class Builder {
        private final Notification made;

        public Builder(Context context, String channel) { made = new Notification(channel); }
        public Builder setContentTitle(CharSequence title) { made.title = title.toString(); return this; }
        public Builder setContentText(CharSequence line) { made.line = line == null ? null : line.toString(); return this; }
        public Builder setStyle(Style style) { made.whole = ((BigTextStyle) style).text; return this; }
        public Builder setContentIntent(PendingIntent opens) { made.opens = opens; return this; }
        public Builder setDeleteIntent(PendingIntent wiped) { made.wiped = wiped; return this; }
        public Builder addAction(Action action) { made.actions.add(action); return this; }
        public Bundle getExtras() { return made.extras; }
        public Notification build() { return made; }

        // Taken, and of no matter to these tests.
        public Builder setSmallIcon(int icon) { return this; }
        public Builder setOngoing(boolean stays) { return this; }
        public Builder setShowWhen(boolean shows) { return this; }
        public Builder setLocalOnly(boolean only) { return this; }
        public Builder setSubText(CharSequence text) { return this; }
        public Builder setAutoCancel(boolean leaves) { return this; }
        public Builder setVisibility(int visibility) { return this; }
        public Builder setPublicVersion(Notification covered) { return this; }
        public Builder setOnlyAlertOnce(boolean once) { return this; }
    }
}
