#!/bin/bash
# Screen-off test of the Android app in an emulator (see .github/workflows/android-test.yml).
set -x
PKG=io.github.htkim98debug.routeguard
adb install -r app-test.apk
for p in ACCESS_FINE_LOCATION ACCESS_COARSE_LOCATION POST_NOTIFICATIONS; do adb shell pm grant $PKG android.permission.$p; done
adb shell dumpsys deviceidle whitelist +$PKG
adb shell cmd media_session volume --stream 3 --set 12 || true
adb shell settings put system screen_off_timeout 600000
adb shell input keyevent KEYCODE_WAKEUP; adb shell wm dismiss-keyguard
adb logcat -c
adb shell am start -n $PKG/.MainActivity
sleep 20
adb shell dumpsys activity services $PKG | head -20
node scripts/android_drive.js; rc=$?
echo "=== RouteGuard native log"; adb logcat -d -s RouteGuard:* | tail -150
echo "=== page and freezer messages"; adb logcat -d | grep -iE "freez|cgroup|chromium.*(hidden|background)|ActivityManager.*$PKG|sandboxed_process" | tail -40
echo "=== crash and kill messages"; adb logcat -d -b crash | tail -60
adb logcat -d -b all | grep -iE "AndroidRuntime|has died|Killing [0-9]+:$PKG|$PKG.*(died|killed|crash|ANR)|am_kill|am_proc_died|lowmemorykiller|chromium.*(crash|fatal)|SIG(SEGV|ABRT)" | tail -40
echo "=== location"; adb shell dumpsys location | grep -iE "$PKG|routeguard" | head -20
echo "=== vibrations"; adb shell dumpsys vibrator_manager | grep -iE "routeguard|$PKG|ignored|usage" | tail -30
echo "=== audio focus"; adb shell dumpsys audio | grep -iE "focus|$PKG" | tail -20
echo "=== TTS engines"; adb shell cmd package query-services -a android.intent.action.TTS_SERVICE | grep -i packageName | head
exit $rc
