package android.net;

import java.util.List;
import java.util.concurrent.CopyOnWriteArrayList;

public class ConnectivityManager {
    /** Who wants to hear of a change. */
    public final List<NetworkCallback> listeners = new CopyOnWriteArrayList<>();

    public Network getActiveNetwork() { return null; }
    public NetworkCapabilities getNetworkCapabilities(Network network) { return null; }
    public void registerNetworkCallback(NetworkRequest request, NetworkCallback listener) { listeners.add(listener); }
    public void registerDefaultNetworkCallback(NetworkCallback listener) { listeners.add(listener); }
    public void unregisterNetworkCallback(NetworkCallback listener) { listeners.remove(listener); }

    public static class NetworkCallback {
        public void onAvailable(Network network) { }
        public void onLost(Network network) { }
    }
}
