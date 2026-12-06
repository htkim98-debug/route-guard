package io.github.htkim98debug.routeguard;

import android.annotation.SuppressLint;
import android.content.Context;
import android.content.Intent;
import android.net.Uri;
import android.os.Build;
import android.os.PowerManager;
import android.provider.Settings;
import android.webkit.WebView;
import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;

/**
 * Keeps a trip running with the screen off.
 * - A partial wake lock keeps the CPU on during a trip, so each GPS fix is checked and the
 *   voice / vibration alerts play even while the phone is locked in a pocket.
 * - The page's renderer keeps "important" priority when the app is not visible.
 * - Helps the driver turn off battery optimisation for the app.
 */
@CapacitorPlugin(name = "RouteGuard")
public class RouteGuardPlugin extends Plugin {
    private PowerManager.WakeLock wake;

    @Override
    public void load() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            getActivity().runOnUiThread(() -> {
                WebView w = getBridge().getWebView();
                if (w != null) w.setRendererPriorityPolicy(WebView.RENDERER_PRIORITY_IMPORTANT, false);
            });
        }
    }

    @PluginMethod
    public void startTrip(PluginCall call) {
        if (wake == null) {
            PowerManager pm = (PowerManager) getContext().getSystemService(Context.POWER_SERVICE);
            wake = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "RouteGuard:trip");
            wake.setReferenceCounted(false);
        }
        wake.acquire(8 * 60 * 60 * 1000L);   // a shift at most; released when the trip stops
        call.resolve(status());
    }

    @PluginMethod
    public void stopTrip(PluginCall call) {
        if (wake != null && wake.isHeld()) wake.release();
        call.resolve(status());
    }

    @PluginMethod
    public void getStatus(PluginCall call) {
        call.resolve(status());
    }

    @SuppressLint("BatteryLife")
    @PluginMethod
    public void askBattery(PluginCall call) {
        try {
            Intent i = new Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS);
            i.setData(Uri.parse("package:" + getContext().getPackageName()));
            getActivity().startActivity(i);
        } catch (Exception e) {
            try {
                getActivity().startActivity(new Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS));
            } catch (Exception ignored) {}
        }
        call.resolve();
    }

    private JSObject status() {
        PowerManager pm = (PowerManager) getContext().getSystemService(Context.POWER_SERVICE);
        JSObject o = new JSObject();
        o.put("awake", wake != null && wake.isHeld());
        o.put("batteryFree", pm.isIgnoringBatteryOptimizations(getContext().getPackageName()));
        return o;
    }
}
