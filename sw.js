// Route Guard service worker: only used to show alert notifications, which make the phone
// vibrate even when the screen is off (Chrome ignores navigator.vibrate on a hidden page).
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));
self.addEventListener('notificationclick', e => {
  e.notification.close();
  e.waitUntil(self.clients.matchAll({type: 'window', includeUncontrolled: true}).then(cs => cs[0] && cs[0].focus()));
});
