"""Adjust the Android project that `npx cap add android` generates for Route Guard.

Run from android-app/ after `npx cap add android`:  python3 ../scripts/patch_android.py
- version code from the build number, so a new APK installs over the old one; the Google Play bundle
  (PLAY_BUNDLE=1) takes its version from android-app/play-version.properties;
- APK signing from the keystore at android/app/release.jks (password in KS_PASS); the bundle is
  signed with the upload key in android/keystore.properties;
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
    # the APK (installed by hand) counts up with the build number, so a new one installs over the old;
    # the bundle for Google Play (PLAY_BUNDLE=1) has its own version, from android-app/play-version.properties
    s = re.sub(r'versionCode \d+', f"versionCode(System.getenv('PLAY_BUNDLE') ? playVersion['versionCode'] as Integer : {run})", s)
    s = re.sub(r'versionName "[^"]*"', f"versionName(System.getenv('PLAY_BUNDLE') ? playVersion['versionName'] : \"1.{run}\")", s)
    s = s.replace('android {', '''def playVersion = new Properties()
rootProject.file('../play-version.properties').withInputStream { playVersion.load(it) }
// the upload key for Google Play: android/keystore.properties (written by the build from GitHub secrets)
def uploadKey = new Properties()
def uploadKeyFile = rootProject.file('keystore.properties')
if (uploadKeyFile.exists()) uploadKeyFile.withInputStream { uploadKey.load(it) }

android {''', 1)
    s = s.replace('minifyEnabled true', 'minifyEnabled false')
    s = s.replace('    buildTypes {', '''    signingConfigs {
        release {
            storeFile file('release.jks')
            storePassword System.getenv('KS_PASS')
            keyAlias 'routeguard'
            keyPassword System.getenv('KS_PASS')
        }
        upload {
            if (uploadKeyFile.exists()) {
                storeFile rootProject.file(uploadKey['storeFile'])
                storePassword uploadKey['storePassword']
                keyAlias uploadKey['keyAlias']
                keyPassword uploadKey['keyPassword']
            }
        }
    }
    buildTypes {''', 1)
    s = s.replace("            minifyEnabled false\n", "            minifyEnabled false\n            signingConfig(System.getenv('PLAY_BUNDLE') ? signingConfigs.upload : signingConfigs.release)\n", 1)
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
def manifest(s):
    s = s.replace(
        '<uses-permission android:name="android.permission.INTERNET" />',
        '<uses-permission android:name="android.permission.INTERNET" />\n'
        '    <uses-permission android:name="android.permission.WAKE_LOCK" />\n'
        # Google Play: Play Console lets in-app products (route_guard_unlock) be made only for an app that asks for this
        '    <uses-permission android:name="com.android.vending.BILLING" />\n'
        '    <uses-permission android:name="android.permission.REQUEST_IGNORE_BATTERY_OPTIMIZATIONS" />\n'
        # the notification plugin asks for exact alarms, which Google Play allows only for alarm and calendar
        # apps: Route Guard only shows its notifications at once, never at a set time
        '    <uses-permission android:name="android.permission.SCHEDULE_EXACT_ALARM" tools:node="remove" />\n'
        '    <queries><intent><action android:name="android.intent.action.TTS_SERVICE" /></intent></queries>')
    if 'xmlns:tools=' not in s:
        s = s.replace('<manifest xmlns:android="http://schemas.android.com/apk/res/android"',
                      '<manifest xmlns:android="http://schemas.android.com/apk/res/android"'
                      ' xmlns:tools="http://schemas.android.com/tools"', 1)
    assert 'xmlns:tools=' in s, 'manifest: no tools namespace'
    return s
edit('android/app/src/main/AndroidManifest.xml', manifest)

print('patch_android: done, versionCode', run)
