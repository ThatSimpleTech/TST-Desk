package android.os;

import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;

public class Bundle {
    public final Map<String, Object> values = new ConcurrentHashMap<>();

    public void putString(String name, String value) { if (value != null) values.put(name, value); }
    public String getString(String name) { return (String) values.get(name); }
    public void putBoolean(String name, boolean value) { values.put(name, value); }
    public boolean getBoolean(String name) { return Boolean.TRUE.equals(values.get(name)); }
}
