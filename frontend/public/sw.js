/**
 * Miootz service worker — precache-free build (Vite hashes assets).
 * Push notifications + offline outbox + stale-while-revalidate for read-only API GETs.
 */

const scopePath = new URL(self.registration?.scope || self.location.origin).pathname.replace(/\/$/, '');
const room = /^\/(squad|matchday)$/.test(scopePath) ? scopePath : '';

self.addEventListener('install', (event) => {
  event.waitUntil(self.skipWaiting());
});

self.addEventListener('activate', (event) => {
  event.waitUntil(Promise.all([caches.delete('miootz-api-swr-v1'), self.clients.claim()]));
});

self.addEventListener('push', (event) => {
  if (room) return;
  let data = {};
  try {
    data = event.data ? event.data.json() : {};
  } catch {
    /* ignore */
  }
  const title = data.title || 'Miootz';
  const body = data.body || '';
  const url = data.url || '/';
  const actions = data.actions || [];

  // Map backend action descriptors to Web Notification action format.
  // Each action gets an { action, title } entry; the url is stored in a
  // lookup so the notificationclick handler can resolve it.
  const actionMap = {};
  const notifActions = actions.map((a, i) => {
    const key = `action-${i}`;          // unique action ID for the browser
    actionMap[key] = a.url || url;       // full URL to open on tap
    return { action: key, title: a.title };
  });

  event.waitUntil(
    self.registration.showNotification(title, {
      body,
      icon: '/favicon.svg',
      badge: '/favicon.svg',
      actions: notifActions,
      ...(data.tag ? { tag: data.tag } : {}),
      data: { url, actionMap, messageId: data.message_id },
    })
  );
});

self.addEventListener('notificationclick', (event) => {
  if (room) return;
  event.notification.close();

  let urlPath = '/';
  try {
    const data = event.notification.data || {};
    urlPath = data.url || '/';
    // If the user tapped an action button, resolve its URL
    if (event.action && data.actionMap && data.actionMap[event.action]) {
      // A signup hold lives in the fragment so the server never sees it in the URL.
      const fullUrl = new URL(data.actionMap[event.action], self.location.origin);
      urlPath = fullUrl.pathname + fullUrl.search + fullUrl.hash;
    }
  } catch {
    /* ignore */
  }
  // Fallback: check event.data (some browsers pass it differently)
  if (!urlPath || urlPath === '/') {
    try {
      const payload = event.data ? event.data.json() : {};
      urlPath = (payload && payload.url) || '/';
    } catch { /* ignore */ }
  }

  const target = new URL(urlPath, self.location.origin);
  const token = target.origin === self.location.origin && target.pathname === '/meetup-reservation'
    ? new URLSearchParams(target.hash.slice(1)).get('hold') : null;
  // Start reserving immediately. The page retries the same idempotent request
  // in case the worker could not reach the API.
  const reserve = token ? fetch('/api/meetups/signup-hold', {
    method: 'POST', credentials: 'omit',
    headers: { 'Content-Type': 'application/json', 'X-Miootz': '1' }, body: JSON.stringify({ token }),
  }).catch(() => {}) : Promise.resolve();
  // Chat pushes always open a fresh, full-screen window (the chat dialog
  // fills it); other notifications reuse an open window if there is one.
  const isChat = /\/chat(\?|$)/.test(urlPath);
  event.waitUntil(Promise.all([
    reserve,
    isChat
      ? self.clients.openWindow(urlPath)
      : self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then((clientList) => {
        if (clientList.length) {
          const client = clientList[0];
          const winUrl = new URL(client.url);
          if (winUrl.origin === self.location.origin) {
            return client.navigate(urlPath).then(() => client.focus());
          }
          return client.focus();
        }
        return self.clients.openWindow(urlPath);
      }),
  ]));
});

const OFFLINE_DB_NAME = 'miootz-offline';
const OFFLINE_DB_VERSION = 1;

function openOfflineDb() {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open(OFFLINE_DB_NAME, OFFLINE_DB_VERSION);
    req.onerror = () => reject(req.error);
    req.onsuccess = () => resolve(req.result);
    req.onupgradeneeded = (e) => {
      const db = e.target.result;
      if (!db.objectStoreNames.contains('cache')) {
        db.createObjectStore('cache');
      }
      if (!db.objectStoreNames.contains('outbox')) {
        db.createObjectStore('outbox', { keyPath: 'id' });
      }
    };
  });
}

function deleteOutboxId(db, id) {
  return new Promise((resolve, reject) => {
    const tx = db.transaction('outbox', 'readwrite');
    tx.objectStore('outbox').delete(id);
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error);
  });
}

async function processOutboxFromSw() {
  const db = await openOfflineDb();
  const items = await new Promise((resolve, reject) => {
    const tx = db.transaction('outbox', 'readonly');
    const q = tx.objectStore('outbox').getAll();
    q.onsuccess = () => resolve(q.result);
    q.onerror = () => reject(q.error);
  });

  const origin = self.location.origin;
  const response = await fetch(`${origin}/api/me`, { credentials: 'include', cache: 'no-store' });
  if (!response.ok) return;
  const userId = (await response.json()).user?.id;
  if (!Number.isInteger(userId)) return;

  for (const item of items) {
    if (item.userId !== userId) continue;
    try {
      if (item.type === 'chat') {
        const r = await fetch(`${origin}/api/meetups/${item.meetupId}/chat`, {
          method: 'POST',
          credentials: 'include',
          headers: { 'Content-Type': 'application/json', 'X-Miootz': '1', 'X-Miootz-User': String(userId) },
          body: JSON.stringify({ message: item.message }),
        });
        if (r.ok) {
          const dbw = await openOfflineDb();
          await deleteOutboxId(dbw, item.id);
        }
      } else if (item.type === 'rating') {
        const r = await fetch(`${origin}/api/ratings/`, {
          method: 'POST',
          credentials: 'include',
          headers: { 'Content-Type': 'application/json', 'X-Miootz': '1', 'X-Miootz-User': String(userId) },
          body: JSON.stringify({
            meetup_id: item.meetupId,
            ratee_id: item.rateeId,
            score: item.score,
          }),
        });
        if (r.ok) {
          const dbw = await openOfflineDb();
          await deleteOutboxId(dbw, item.id);
        }
      }
    } catch (err) {
      console.warn('Miootz outbox sync failed for item', item?.id, err);
    }
  }
}

self.addEventListener('sync', (event) => {
  if (!room && event.tag === 'miootz-outbox') {
    event.waitUntil(processOutboxFromSw());
  }
});
