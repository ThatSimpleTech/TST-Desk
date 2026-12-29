package android.content;

import android.net.Uri;
import android.os.Bundle;

public class Intent {
    public static final int FLAG_RECEIVER_FOREGROUND = 0x10000000;
    public static final String ACTION_VIEW = "android.intent.action.VIEW";
    public static final String ACTION_BOOT_COMPLETED = "android.intent.action.BOOT_COMPLETED";
    public static final String ACTION_MY_PACKAGE_REPLACED = "android.intent.action.MY_PACKAGE_REPLACED";

    public final Class<?> target;
    public final Bundle extras = new Bundle();
    private String action;
    private Uri data;

    public Intent() { this.target = null; }
    public Intent(String action) { this.target = null; this.action = action; }
    public Intent(Context context, Class<?> target) { this.target = target; }

    public Intent setAction(String action) { this.action = action; return this; }
    public String getAction() { return action; }
    public Intent setData(Uri data) { this.data = data; return this; }
    public Uri getData() { return data; }
    public Intent setPackage(String name) { return this; }
    public Intent addFlags(int flags) { return this; }
    public Intent putExtra(String name, String value) { extras.putString(name, value); return this; }
    public Intent putExtras(Intent from) { extras.values.putAll(from.extras.values); return this; }
    public String getStringExtra(String name) { return extras.getString(name); }

    /** What Android compares (filterEquals). The extras are not in it. */
    public String same() { return action + " " + data + " " + target; }
}
