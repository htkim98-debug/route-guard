"""Adjust the Android project that `npx cap add android` generates for Route Guard.

Run from android-app/ after `npx cap add android`:  python3 ../scripts/patch_android.py
- version code from the build number, so a new APK installs over the old one;
- release signing from the keystore at android/app/release.jks (password in KS_PASS);
- no code shrinking (keeps every plugin class);
- Google Play billing for the trial and purchase;
- a name for the "Route Guard is running" notification channel;
- an older plugin build file made to work with the current Android build tools.
"""
import os, re, sys

def edit(path, fn):
    s = open(path).read(); t = fn(s)
    if t == s: sys.exit(f"patch_android: nothing changed in {path}")
    open(path, 'w').write(t)

run = os.environ.get('GITHUB_RUN_NUMBER', '1')

def app_gradle(s):
    s = re.sub(r'versionCode \d+', f'versionCode {run}', s)
    s = re.sub(r'versionName "[^"]*"', f'versionName "1.{run}"', s)
    s = s.replace('minifyEnabled true', 'minifyEnabled false')
    s = s.replace('    buildTypes {', '''    signingConfigs {
        release {
            storeFile file('release.jks')
            storePassword System.getenv('KS_PASS')
            keyAlias 'routeguard'
            keyPassword System.getenv('KS_PASS')
        }
    }
    buildTypes {''', 1)
    s = s.replace("            minifyEnabled false\n", "            minifyEnabled false\n            signingConfig signingConfigs.release\n", 1)
    # Google Play billing: free trial, then the one-time purchase (native/Licence.java)
    s = s.replace('dependencies {', "dependencies {\n    implementation 'com.android.billingclient:billing:8.0.0'", 1)
    return s
edit('android/app/build.gradle', app_gradle)

edit('android/app/src/main/res/values/strings.xml', lambda s: s.replace('</resources>',
    '    <string name="capacitor_background_geolocation_notification_channel_name">Route Guard running</string>\n</resources>'))

bg = 'node_modules/@capacitor-community/background-geolocation/android/build.gradle'
s = open(bg).read()
if "'proguard-android.txt'" in s:
    open(bg, 'w').write(s.replace("'proguard-android.txt'", "'proguard-android-optimize.txt'"))
# Route Guard's own native code (wake lock during a trip, battery settings).
import shutil
src_dir = 'android/app/src/main/java/io/github/htkim98debug/routeguard'
for f in ('MainActivity.java', 'RouteGuardPlugin.java', 'Licence.java'):
    shutil.copy(os.path.join('native', f), os.path.join(src_dir, f))
edit('android/app/src/main/AndroidManifest.xml', lambda s: s.replace(
    '<uses-permission android:name="android.permission.INTERNET" />',
    '<uses-permission android:name="android.permission.INTERNET" />\n'
    '    <uses-permission android:name="android.permission.WAKE_LOCK" />\n'
    '    <uses-permission android:name="android.permission.REQUEST_IGNORE_BATTERY_OPTIMIZATIONS" />\n'
    '    <queries><intent><action android:name="android.intent.action.TTS_SERVICE" /></intent></queries>'))

print('patch_android: done, versionCode', run)
