// Drives the Route Guard app in the emulator (see scripts/android_test.sh).
const { _android: android } = require('playwright');
const { execSync } = require('child_process');
const sh = c => execSync(c, { stdio: 'pipe' }).toString().trim();
const sleep = ms => new Promise(r => setTimeout(r, ms));
(async () => {
  const [device] = await android.devices();
  const webview = await device.webView({ pkg: 'io.github.htkim98debug.routeguard' });
  const page = await webview.page();
  console.log('page:', page.url());
  console.log('native:', await page.evaluate(() => typeof NATIVE !== 'undefined' && NATIVE),
              'plugins:', await page.evaluate(() => Object.keys((window.Capacitor || {}).Plugins || {}).join(',')));
  // A straight 3 km test route heading north from a point in Sydney
  const lat0 = -33.80, lon0 = 151.00, dLat = 1 / 111320, dLon = 1 / (111320 * Math.cos(33.8 * Math.PI / 180));
  await page.evaluate(([lat0, lon0, dLat]) => {
    const pts = []; for (let m = 0; m <= 3000; m += 20) pts.push([lat0 + m * dLat, lon0]);
    const route = { id: 'test', bus: 'T1', dest: 'North', pts };
    window.__rg.start('T1', false, [route], route);
  }, [lat0, lon0, dLat]);
  const fix = (m, side) => sh(`adb emu geo fix ${(lon0 + side * dLon).toFixed(6)} ${(lat0 + m * dLat).toFixed(6)}`);
  let m = 0;
  for (let i = 0; i < 6; i++, m += 12) { fix(m, 0); await sleep(1000); }
  console.log('--- screen off at', m, 'm');
  sh('adb shell input keyevent KEYCODE_SLEEP');
  await sleep(1500);
  console.log('screen:', sh('adb shell dumpsys power | grep -m1 mWakefulness='));
  for (let i = 0; i < 15; i++, m += 12) { fix(m, 0); await sleep(1000); }
  console.log('--- off the route (45 m to the side) at', m, 'm', new Date().toISOString());
  for (let i = 0; i < 10; i++, m += 8) { fix(m, 45); await sleep(1000); }
  console.log('--- back on the route, driving on for 90 s', new Date().toISOString());
  for (let i = 0; i < 90; i++, m += 12) { fix(m, 0); await sleep(1000); }
  console.log('--- off the route again', new Date().toISOString());
  for (let i = 0; i < 10; i++, m += 8) { fix(m, 45); await sleep(1000); }
  console.log('screen still:', sh('adb shell dumpsys power | grep -m1 mWakefulness='));
  console.log('app pid now:', sh('adb shell pidof io.github.htkim98debug.routeguard || echo none'));
  const log = await page.evaluate(() => window.__rg.tripText(window.__rg.trip()));
  console.log('=== TRIP LOG\n' + String(log).split('GPS TRACK')[0]);
  sh('adb shell input keyevent KEYCODE_WAKEUP');
  await device.close();
})().catch(e => { console.error('drive failed:', e); process.exit(1); });
