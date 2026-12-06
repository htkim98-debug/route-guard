package io.github.htkim98debug.routeguard;

import android.annotation.SuppressLint;
import android.content.Context;
import android.content.Intent;
import android.media.AudioAttributes;
import android.media.AudioFocusRequest;
import android.media.AudioManager;
import android.media.ToneGenerator;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.PowerManager;
import android.os.VibrationAttributes;
import android.os.VibrationEffect;
import android.os.Vibrator;
import android.os.VibratorManager;
import android.provider.Settings;
import android.speech.tts.TextToSpeech;
import android.speech.tts.UtteranceProgressListener;
import android.util.Log;
import android.webkit.WebView;
import com.getcapacitor.JSArray;
import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicInteger;

/**
 * Keeps a trip working with the screen off, the way navigation apps do.
 * - A partial wake lock keeps the CPU on from Start to Stop.
 * - Voice is spoken by Android's own speech engine as navigation guidance (with audio focus),
 *   beeps play on the alarm sound channel and vibration is sent as an alarm vibration: Android
 *   lets all three through while the phone is locked, unlike sound or vibration from the page.
 * - The page's renderer keeps "important" priority when the app is not visible.
 * - Helps the driver turn off battery optimisation for the app.
 */
@CapacitorPlugin(name = "RouteGuard")
public class RouteGuardPlugin extends Plugin {
    private static final String TAG = "RouteGuard";
    private static final AudioAttributes VOICE = new AudioAttributes.Builder()
        .setUsage(AudioAttributes.USAGE_ASSISTANCE_NAVIGATION_GUIDANCE)
        .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build();
    private static final AudioAttributes ALARM = new AudioAttributes.Builder()
        .setUsage(AudioAttributes.USAGE_ALARM)
        .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION).build();

    private PowerManager.WakeLock wake;
    private TextToSpeech tts;
    private volatile int ttsState = 0;          // 0 starting, 1 ready, -1 failed
    private final Map<String, PluginCall> speaking = new ConcurrentHashMap<>();
    private final AtomicInteger seq = new AtomicInteger();
    private AudioFocusRequest focus;
    private final Handler main = new Handler(Looper.getMainLooper());

    @Override
    public void load() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            getActivity().runOnUiThread(() -> {
                WebView w = getBridge().getWebView();
                if (w != null) w.setRendererPriorityPolicy(WebView.RENDERER_PRIORITY_IMPORTANT, false);
            });
            focus = new AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_MAY_DUCK)
                .setAudioAttributes(VOICE).build();
        }
        startVoice();
    }

    private void startVoice() {
        ttsState = 0;
        tts = new TextToSpeech(getContext(), status -> {
            if (status != TextToSpeech.SUCCESS) { ttsState = -1; Log.w(TAG, "voice engine failed: " + status); return; }
            int r = tts.setLanguage(new Locale("en", "AU"));
            if (r < 0) r = tts.setLanguage(Locale.UK);
            if (r < 0) tts.setLanguage(Locale.US);
            tts.setAudioAttributes(VOICE);
            tts.setSpeechRate(0.95f);
            tts.setOnUtteranceProgressListener(new UtteranceProgressListener() {
                @Override public void onStart(String id) { Log.i(TAG, "voice start " + id); }
                @Override public void onDone(String id) { finished(id, null); }
                @Override public void onError(String id) { finished(id, "speech error"); }
                @Override public void onError(String id, int code) { finished(id, "speech error " + code); }
                @Override public void onStop(String id, boolean interrupted) { finished(id, null); }
            });
            ttsState = 1;
            Log.i(TAG, "voice engine ready");
        });
    }

    private void finished(String id, String err) {
        Log.i(TAG, "voice end " + id + (err != null ? " " + err : ""));
        PluginCall c = speaking.remove(id);
        if (speaking.isEmpty()) abandonFocus();
        if (c == null) return;
        if (err == null) c.resolve(); else c.reject(err);
    }

    private AudioManager audio() { return (AudioManager) getContext().getSystemService(Context.AUDIO_SERVICE); }
    private void abandonFocus() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O && focus != null) audio().abandonAudioFocusRequest(focus);
    }

    @PluginMethod
    public void speak(PluginCall call) {
        String text = call.getString("text", "");
        if (ttsState != 1) {
            if (ttsState == -1) startVoice();
            call.reject("voice engine not ready"); return;
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O && focus != null) audio().requestAudioFocus(focus);
        String id = "rg" + seq.incrementAndGet();
        for (PluginCall old : speaking.values()) old.resolve();   // replaced by the new message
        speaking.clear();
        speaking.put(id, call);
        Bundle p = new Bundle();
        p.putFloat(TextToSpeech.Engine.KEY_PARAM_VOLUME, 1f);
        int r = tts.speak(text, TextToSpeech.QUEUE_FLUSH, p, id);
        Log.i(TAG, "voice say " + id + " (" + r + "): " + text);
        if (r != TextToSpeech.SUCCESS) { speaking.remove(id); call.reject("speak failed " + r); }
    }

    @PluginMethod
    public void stopSpeaking(PluginCall call) {
        if (tts != null) tts.stop();
        for (PluginCall c : speaking.values()) c.resolve();
        speaking.clear(); abandonFocus();
        call.resolve();
    }

    @PluginMethod
    public void vibrate(PluginCall call) {
        JSArray arr = call.getArray("pattern");
        long[] t;
        try {
            int n = arr == null ? 0 : arr.length();
            t = new long[n + 1]; t[0] = 0;
            for (int i = 0; i < n; i++) t[i + 1] = arr.getLong(i);
        } catch (Exception e) { call.reject("bad pattern"); return; }
        Vibrator v = Build.VERSION.SDK_INT >= Build.VERSION_CODES.S
            ? ((VibratorManager) getContext().getSystemService(Context.VIBRATOR_MANAGER_SERVICE)).getDefaultVibrator()
            : (Vibrator) getContext().getSystemService(Context.VIBRATOR_SERVICE);
        if (v == null || !v.hasVibrator()) { call.reject("no vibrator"); return; }
        long sum = 0; for (long x : t) sum += x;
        if (sum <= 0) { v.cancel(); call.resolve(); return; }
        VibrationEffect fx = VibrationEffect.createWaveform(t, -1);
        if (Build.VERSION.SDK_INT >= 33) v.vibrate(fx, VibrationAttributes.createForUsage(VibrationAttributes.USAGE_ALARM));
        else v.vibrate(fx, ALARM);
        Log.i(TAG, "vibrate " + sum + " ms");
        call.resolve();
    }

    @PluginMethod
    public void beep(PluginCall call) {
        int times = call.getInt("times", 3);
        main.post(() -> {
            try {
                ToneGenerator g = new ToneGenerator(AudioManager.STREAM_ALARM, ToneGenerator.MAX_VOLUME);
                for (int i = 0; i < times; i++) main.postDelayed(() -> g.startTone(ToneGenerator.TONE_PROP_BEEP2, 250), i * 350L);
                main.postDelayed(g::release, times * 350L + 400);
                Log.i(TAG, "beep x" + times);
            } catch (Exception e) { Log.w(TAG, "beep failed", e); }
        });
        call.resolve();
    }

    @PluginMethod
    public void startTrip(PluginCall call) {
        if (wake == null) {
            PowerManager pm = (PowerManager) getContext().getSystemService(Context.POWER_SERVICE);
            wake = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "RouteGuard:trip");
            wake.setReferenceCounted(false);
        }
        wake.acquire(8 * 60 * 60 * 1000L);   // a shift at most; released when the trip stops
        Log.i(TAG, "trip start");
        call.resolve(status());
    }

    @PluginMethod
    public void stopTrip(PluginCall call) {
        if (wake != null && wake.isHeld()) wake.release();
        Log.i(TAG, "trip stop");
        call.resolve(status());
    }

    @PluginMethod
    public void ping(PluginCall call) {
        Log.i(TAG, "page alive " + call.getString("note", ""));
        call.resolve();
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
        AudioManager am = audio();
        JSObject o = new JSObject();
        o.put("awake", wake != null && wake.isHeld());
        o.put("batteryFree", pm.isIgnoringBatteryOptimizations(getContext().getPackageName()));
        o.put("voice", ttsState == 1 ? "ready" : ttsState == 0 ? "starting" : "failed");
        o.put("mediaVol", am.getStreamVolume(AudioManager.STREAM_MUSIC) + "/" + am.getStreamMaxVolume(AudioManager.STREAM_MUSIC));
        o.put("alarmVol", am.getStreamVolume(AudioManager.STREAM_ALARM) + "/" + am.getStreamMaxVolume(AudioManager.STREAM_ALARM));
        return o;
    }

    @Override
    protected void handleOnDestroy() {
        if (tts != null) tts.shutdown();
        if (wake != null && wake.isHeld()) wake.release();
    }
}
