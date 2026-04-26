const CACHE_NAME = "private-chat-v4";
const ASSETS = ["/static/manifest.json", "/static/shortcut.jpg"];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE_NAME).then((cache) => cache.addAll(ASSETS)));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((key) => key !== CACHE_NAME).map((key) => caches.delete(key)))
    )
  );
});

self.addEventListener("fetch", (event) => {
  event.respondWith(
    caches.match(event.request).then((cached) => cached || fetch(event.request).catch(() => cached))
  );
});

self.addEventListener("push", (event) => {
  let payload = {};
  try {
    payload = event.data ? event.data.json() : {};
  } catch (e) {
    payload = { body: event.data ? event.data.text() : "Pesan baru" };
  }

  const title = payload.title || "Private Chat";
  const options = {
    body: payload.body || "Ada aktivitas baru.",
    icon: payload.icon || "/static/shortcut.jpg",
    badge: payload.badge || "/static/shortcut.jpg",
    tag: payload.tag || "private-chat",
    renotify: true,
    requireInteraction: !!payload.requireInteraction,
    vibrate: payload.kind === "alarm" ? [500, 200, 500, 200, 900] : [180, 80, 180],
    data: {
      url: payload.url || "/",
      kind: payload.kind || "general",
    },
  };
  event.waitUntil(self.registration.showNotification(title, options));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const targetUrl = (event.notification.data && event.notification.data.url) || "/";

  event.waitUntil(
    clients.matchAll({ type: "window", includeUncontrolled: true }).then((windowClients) => {
      for (const client of windowClients) {
        const sameOrigin = client.url.startsWith(self.location.origin);
        if (sameOrigin && "focus" in client) {
          client.postMessage({ type: "focus-chat", url: targetUrl });
          return client.focus();
        }
      }
      if (clients.openWindow) return clients.openWindow(targetUrl);
      return null;
    })
  );
});
