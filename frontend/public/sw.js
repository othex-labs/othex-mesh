/* Service worker for PWA installability, the offline screen and Web Push notifications. */

// Othex: keep the app shell (the page and its built files) so it opens fast,
// and show a plain offline screen when the server can't be reached.
// Only the shell is kept: never the API, live updates or message history.
// The cache is versioned by the built file names, so each new build gets a
// fresh cache and the old one is removed.
// Othex: kept name: installed apps find their offline copy under it (CONTRIBUTING.md, "Names that stay").
const OTHEX_SHELL_PREFIX = "othex-shell-";
const OTHEX_LAST_ONLINE_KEY = "othex-last-online";

function othexScope() {
  return self.registration.scope;
}

function othexShellAssets(html) {
  const found = new Set();
  const re = /(?:src|href)="\.?\/?(assets\/[^"?#]+)"/g;
  let m;
  while ((m = re.exec(html))) found.add(m[1]);
  return [...found].sort();
}

function othexVersionOf(assets) {
  // Built file names carry content hashes; a short FNV-1a of the list names the cache.
  let h = 0x811c9dc5;
  const text = assets.join("|");
  for (let i = 0; i < text.length; i += 1) {
    h ^= text.charCodeAt(i);
    h = Math.imul(h, 0x01000193) >>> 0;
  }
  return h.toString(36);
}

async function othexRefreshShell(html) {
  const assets = othexShellAssets(html);
  if (assets.length === 0) return; // the sign-in page, not the app
  const name = OTHEX_SHELL_PREFIX + othexVersionOf(assets);
  const names = await caches.keys();
  if (!names.includes(name)) {
    const cache = await caches.open(name);
    const base = othexScope();
    const urls = [...assets, "favicon.svg", "favicon-96x96.png"].map((a) => base + a);
    await Promise.all(
      urls.map((u) =>
        fetch(u, { cache: "no-cache" })
          .then((r) => (r.ok ? cache.put(u, r) : undefined))
          .catch(() => {}),
      ),
    );
  }
  await Promise.all(
    names.filter((n) => n.startsWith(OTHEX_SHELL_PREFIX) && n !== name).map((n) => caches.delete(n)),
  );
}

async function othexCurrentShell() {
  const names = (await caches.keys()).filter((n) => n.startsWith(OTHEX_SHELL_PREFIX));
  return names.length ? caches.open(names[names.length - 1]) : null;
}

function othexOfflinePage() {
  const html = `<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover, interactive-widget=resizes-content" />
<meta name="theme-color" content="#0c0c0e" />
<title>Othex Mesh - can't reach the server</title>
<style>
  html, body { margin: 0; min-height: 100%; background: #0c0c0e; color: #96969c;
    font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; font-weight: 400; }
  main { box-sizing: border-box; max-width: 26rem; margin: 0 auto; padding: 18vh 1.5rem 2rem; }
  h1 { font-size: 1.25rem; font-weight: 500; margin: 0 0 0.75rem; }
  p { margin: 0 0 0.75rem; line-height: 1.5; }
  .muted { color: #85858c; font-size: 0.875rem; }
  button { margin-top: 1rem; min-height: 44px; width: 100%; border: 0; border-radius: 10px;
    background: #173b41; color: #8ccbd3; font: inherit; font-weight: 500; cursor: pointer; }
  button:focus-visible { outline: 2px solid #8ccbd3; outline-offset: 2px; }
  html.light, html.light body { background: #f4f4f5; color: #3f3f46; }
  html.light .muted { color: #5f5f66; }
</style>
<script>
  (function () {
    // Same theme as the app: Othex light, or Follow system on a light system.
    var theme = "";
    // Othex: kept name: the app stores the theme under it (CONTRIBUTING.md, "Names that stay").
    try { theme = localStorage.getItem("remoteterm-theme") || ""; } catch (e) {}
    var light = theme === "othex-light" ||
      (theme === "follow-os" && window.matchMedia("(prefers-color-scheme: light)").matches);
    if (light) document.documentElement.className = "light";
  })();
</script></head>
<body><main>
  <h1>Can't reach the server</h1>
  <p>Othex Mesh needs the server to show your messages. Check your connection, then try again.</p>
  <p class="muted" id="last">No connection has been recorded on this device yet.</p>
  <button type="button" id="retry">Retry</button>
</main>
<script>
  (function () {
    var last = Number(localStorage.getItem("${OTHEX_LAST_ONLINE_KEY}")) || 0;
    if (last > 0) {
      document.getElementById("last").textContent =
        "Last connected " + new Date(last).toLocaleString() + ".";
    }
    document.getElementById("retry").addEventListener("click", function () {
      location.reload();
    });
    window.addEventListener("online", function () { location.reload(); });
  })();
</script>
</body></html>`;
  return new Response(html, {
    status: 503,
    headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store" },
  });
}

self.addEventListener("install", (event) => {
  self.skipWaiting();
  event.waitUntil(
    fetch(othexScope(), { cache: "no-cache" })
      .then((r) => (r.ok ? r.text() : ""))
      .then((html) => othexRefreshShell(html))
      .catch(() => {}),
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(self.clients.claim());
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;
  const url = req.url;
  const base = othexScope();
  if (!url.startsWith(base)) return;

  if (req.mode === "navigate") {
    event.respondWith(
      fetch(req)
        .then((res) => {
          if (res.status >= 502 && res.status <= 504) return othexOfflinePage();
          const type = res.headers.get("Content-Type") || "";
          if (res.ok && type.includes("text/html")) {
            const copy = res.clone();
            event.waitUntil(copy.text().then(othexRefreshShell).catch(() => {}));
          }
          return res;
        })
        .catch(() => othexOfflinePage()),
    );
    return;
  }

  // Built files only (their names change with every build). Everything else,
  // the API and live updates included, goes straight to the network.
  if (!url.startsWith(base + "assets/")) return;
  // A cache that fails to open or read (storage evicted, quota, private
  // mode) counts as a miss: the file still comes from the network.
  event.respondWith(
    (async () => {
      let cache = null;
      try {
        cache = await othexCurrentShell();
        const hit = cache ? await cache.match(req) : undefined;
        if (hit) return hit;
      } catch {
        cache = null;
      }
      const res = await fetch(req);
      if (res.ok && cache) {
        try {
          cache.put(req, res.clone()).catch(() => {});
        } catch {
          // a full or broken cache only means no copy is kept
        }
      }
      return res;
    })(),
  );
});

// Othex: a channel key is the channel's secret, and the system keeps
// notifications, so tags and links name a channel by its ref instead:
// "ref-" + the first 8 hex of SHA-256 over the key in upper case (the same ref
// as src/othex/channelRef.ts). The app maps a ref back to its channel on click.
// Exactly 32 hex characters: contact public keys (64) stay as they are.
const OTHEX_CHANNEL_KEY_RE = /(^|[^0-9A-Fa-f])([0-9A-Fa-f]{32})(?![0-9A-Fa-f])/g;

async function othexChannelRef(key) {
  try {
    const subtle = (self.crypto || globalThis.crypto).subtle;
    const digest = await subtle.digest("SHA-256", new TextEncoder().encode(key.toUpperCase()));
    const hex = [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
    return "ref-" + hex.slice(0, 8);
  } catch {
    return "ref-hidden"; // never fall back to the key itself
  }
}

async function othexHideChannelKeys(text) {
  const s = String(text || "");
  const refs = new Map();
  for (const m of s.matchAll(OTHEX_CHANNEL_KEY_RE)) {
    if (!refs.has(m[2])) refs.set(m[2], await othexChannelRef(m[2]));
  }
  return refs.size ? s.replace(OTHEX_CHANNEL_KEY_RE, (_all, before, key) => before + refs.get(key)) : s;
}

self.addEventListener("push", (event) => {
  let data = {};
  try {
    data = event.data ? event.data.json() : {};
  } catch {
    data = { title: "New message", body: event.data?.text() || "" };
  }

  const title = data.title || "New message";
  event.waitUntil(
    Promise.all([othexHideChannelKeys(data.tag), othexHideChannelKeys(data.url_hash)]).then(
      ([tag, urlHash]) => {
        const options = {
          body: data.body || "",
          icon: "./favicon-256x256.png",
          badge: "./favicon-96x96.png",
          tag: tag || "meshcore-push",
          data: { url_hash: urlHash || "" },
        };

        // Othex: message alerts carry a "kind" (see app/othex/push_alerts.py)
        if (data.kind) {
          return othexInTurn(options.tag, () => othexShowAlert(data, title, options));
        }
        return self.registration.showNotification(title, options);
      },
    ),
  );
});

// Othex: how a message alert shows.
// - The app is on screen and in use: no notification, the page plays its own chime.
// - On screen but another window is in use: a silent notification (the page chimes).
// - Closed or in the background: a notification with the device's sound.
// A newer message in the same conversation replaces the older notification and
// sounds again (renotify), at most every few seconds for direct messages and
// mentions, and every 20 seconds for channel chatter.
const OTHEX_RESOUND_MS = { dm: 3000, mention: 3000, test: 0 };
const OTHEX_CHANNEL_RESOUND_MS = 20000;
// One conversation's alerts are shown one after another, so two pushes that
// arrive together cannot both read the old notification and both sound.
const othexTurns = new Map();
const othexSounded = new Map();

function othexInTurn(tag, run) {
  const key = String(tag || "");
  const next = (othexTurns.get(key) || Promise.resolve()).catch(() => {}).then(run);
  othexTurns.set(key, next);
  next
    .finally(() => {
      if (othexTurns.get(key) === next) othexTurns.delete(key);
    })
    .catch(() => {});
  return next;
}

async function othexShowAlert(data, title, options) {
  const kind = String(data.kind);
  let silent = false;
  if (kind !== "test") {
    const windows = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    const base = self.registration.scope;
    const ours = windows.filter((c) => c.url.startsWith(base));
    if (ours.some((c) => c.focused && c.visibilityState === "visible")) return;
    silent = ours.some((c) => c.visibilityState === "visible");
  }

  const now = Date.now();
  let lastSound = othexSounded.get(options.tag) || 0;
  let replacing = false;
  try {
    const existing = await self.registration.getNotifications({ tag: options.tag });
    replacing = existing.length > 0;
    for (const n of existing) lastSound = Math.max(lastSound, Number(n.data?.sounded_at) || 0);
  } catch {
    // older browsers: treat as new
  }
  const gap = kind in OTHEX_RESOUND_MS ? OTHEX_RESOUND_MS[kind] : OTHEX_CHANNEL_RESOUND_MS;
  const sounds = !silent && (!replacing || now - lastSound >= gap);
  const important = kind === "dm" || kind === "mention";
  if (sounds) othexSounded.set(options.tag, now);
  if (othexSounded.size > 200) othexSounded.delete(othexSounded.keys().next().value);

  return self.registration.showNotification(title, {
    ...options,
    renotify: replacing && sounds,
    silent: !sounds,
    vibrate: sounds ? (important ? [120, 80, 120] : [90]) : undefined,
    timestamp: now,
    data: { ...options.data, kind, sounded_at: sounds ? now : lastSound },
  });
}

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const urlHash = event.notification.data?.url_hash || "";
  // Use the SW registration scope as the base URL so subpath deployments
  // (e.g. archworks.co/meshcore/) navigate correctly.
  const base = self.registration.scope;

  event.waitUntil(
    clients
      .matchAll({ type: "window", includeUncontrolled: true })
      .then((windowClients) => {
        // Focus an existing tab if one is open
        for (const client of windowClients) {
          if (client.url.startsWith(base)) {
            client.focus();
            if (urlHash) {
              client.navigate(base + urlHash);
            }
            return;
          }
        }
        // Otherwise open a new tab
        return clients.openWindow(base + (urlHash || ""));
      })
  );
});
