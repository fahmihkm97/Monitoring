const CACHE_NAME = "jaga-pangan-v5";
const PRECACHE_URLS = [
    "/static/monitoring.css?v=20261222-noscroll",
    "/static/monitoring.js?v=20261222-noscroll",
    "/pwa-icon-192.png?v=bgn1",
    "/pwa-icon-512.png?v=bgn1",
    "/pwa-icon-maskable-192.png?v=bgn1",
    "/pwa-icon-maskable-512.png?v=bgn1"
];

const OFFLINE_HTML = `<!DOCTYPE html>
<html lang="id">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Offline — Jaga Pangan</title>
    <style>
        body {
        margin: 0;
        min-height: 100vh;
        display: grid;
        place-items: center;
        background: #f4f7fd;
        color: #0f1c36;
        font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
        padding: 24px;
        }
        .box {
        max-width: 380px;
        width: 100%;
        background: #fff;
        border: 1px solid #d8e1f2;
        border-radius: 12px;
        padding: 24px;
        text-align: center;
        }
        h1 {
        margin: 0 0 8px;
        font-size: 18px;
        color: #0c2461;
        }
        p {
        margin: 0 0 18px;
        font-size: 13.5px;
        color: #5b677e;
        line-height: 1.5;
        }
        button {
        height: 38px;
        padding: 0 18px;
        border-radius: 8px;
        border: 1px solid #0f44b8;
        background: #1557e0;
        color: #fff;
        font-weight: 600;
        cursor: pointer;
        }
    </style>
    </head>
    <body>
    <div class="box">
        <h1>Tidak Ada Koneksi</h1>
        <p>Halaman monitoring gudang kering SPPG memerlukan koneksi internet agar pembacaan sensor tidak basi.</p>
        <button onclick="location.reload()">Coba Lagi</button>
    </div>
</body>
</html>`;

self.addEventListener("install", (event) => {
    self.skipWaiting();
    event.waitUntil(
        caches.open(CACHE_NAME).then(async (cache) => {
            await Promise.allSettled(PRECACHE_URLS.map((url) => cache.add(url)));
        })
    );
});

self.addEventListener("activate", (event) => {
    event.waitUntil(
        caches.keys()
            .then((keys) =>
                Promise.all(
                    keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k))
                )
            )
            .then(() => self.clients.claim())
    );
});

self.addEventListener("fetch", (event) => {
    const req = event.request;
    if (req.method !== "GET") return;

    const url = new URL(req.url);
    if (url.origin !== self.location.origin) return;

    // Data live, CSV, manifest, dan file service worker selalu lewat jaringan.
    if (
        url.pathname.includes("/api/") ||
        url.pathname.endsWith("/download-csv/") ||
        url.pathname.endsWith("/manifest.json") ||
        url.pathname.endsWith("/sw.js")
    ) {
        return;
    }

    // Navigasi halaman: network-first, fallback ke halaman offline.
    if (req.mode === "navigate") {
        event.respondWith(
            fetch(req).catch(
                () =>
                    new Response(OFFLINE_HTML, {
                        status: 503,
                        headers: { "Content-Type": "text/html; charset=utf-8" },
                    })
            )
        );
        return;
    }

    // Cache hanya untuk aset statis agar respons JSON polling dinamis tidak basi.
    const isStaticAsset =
        ["style", "script", "image", "font"].includes(req.destination) ||
        /\.(?:css|js|png|jpg|jpeg|svg|webp|ico|woff2?)$/i.test(url.pathname);
    if (!isStaticAsset) return;

    event.respondWith(
        fetch(req)
            .then((res) => {
                if (res && res.ok && res.type === "basic") {
                    const copy = res.clone();
                    caches.open(CACHE_NAME).then((cache) => cache.put(req, copy));
                }
                return res;
            })
            .catch(async () => {
                const cached =
                    (await caches.match(req)) ||
                    (await caches.match(req, { ignoreSearch: true }));
                return cached || Response.error();
            })
    );
});
