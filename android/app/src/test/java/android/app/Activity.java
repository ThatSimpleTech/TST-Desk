package android.app;

import android.content.Context;
import android.content.Intent;
import android.os.Bundle;

public class Activity extends Context {
    /** What it was started with, and whether it has ended itself. */
    public Intent intent;
    public boolean finished;

    protected void onCreate(Bundle saved) { }
    public Intent getIntent() { return intent; }
    public void finish() { finished = true; }
    public void setShowWhenLocked(boolean shows) { }
    public android.view.Window getWindow() { return new android.view.Window(); }
}
