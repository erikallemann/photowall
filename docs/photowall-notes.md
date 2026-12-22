# Photowall Project Summary (for AI agent / future session)

This document summarizes the **Photowall** photo wall built with Flask, Gunicorn, and Caddy on Ubuntu (user-level systemd). It captures architecture, behavior, endpoints, deploy, operations, and constraints so another agent can assist without reading the full chat history.

For commercial hosting, see the [MVP assessment](mvp-assessment.md) and [implementation plan](mvp-implementation-plan.md). This document describes the current standalone service and its operational behavior.

---

## 1) Purpose & Scope

* **Problem**: Easy, anonymous photo uploads at an event and live display on a wall and slideshow.
* **Solution**: Minimal Flask app with local file storage, auto-sorted gallery, fullscreen viewer, and slideshow. Admin can delete images. Uploads can be pinned or disabled.
* **Current state (latest)**: **Uploads disabled by default**. New endpoint to **download all images as a ZIP**. Optional **VIEW_PIN** to lock the wall and slideshow behind a simple landing page.
* **Optional library mode**: Set `PHOTO_ROOT` to browse an existing folder (optionally recursive) and use EXIF taken-time sorting without importing/copying photos.

---

## 2) Deployment Topology

* **Domain**: `example.com` (served by Caddy with TLS, adjust to your domain).
* **App**: Flask app `photowall.py` running via **Gunicorn** bound to `127.0.0.1:8081` (user-level systemd service), reverse-proxied by **Caddy** on 443.
* **Data storage**: Local folder `~/photowall/uploads/` with images and a sibling `captions/` folder for upload captions. Lightweight EXIF cache in `metadata_index.json` at app root.
  * When `PHOTO_ROOT` is set, the *browsed* folder becomes the source of images; the app defaults to **read-only** and can scan recursively.

---

## 3) Directory Layout (server)

```
~/photowall/
  photowall.py           # Flask app (single file)
  .venv/                 # Python virtualenv
  uploads/               # Image files (source of truth)
  captions/              # UTF-8 upload captions, keyed by photo filename
  metadata_index.json    # Cache of parsed EXIF/IPTC taken-time
```

---

## 4) Application Internals

### Tech

* Python 3.10+, Flask, Gunicorn, Pillow (PIL) for EXIF/IPTC/XMP parsing.
* Storage uses local files.

### Storage & Filenames

* Upon upload (when enabled), files are saved as:

  * `TIMESTAMPMS-randhex-<basename>__optional_caption.ext`
  * Example: `1756651339565-3fcfcd-IMG_9722__hej.jpeg`
* **Captions** are stored as UTF-8 text files in `captions/`. The filename suffix provides a fallback for older uploads.
* **Upload time** is extracted from the filename prefix when present, else file mtime.
* **Taken time** parsed from EXIF/IPTC/XMP via Pillow and cached in `metadata_index.json` (`{"taken_ms": <epoch_ms>}` per filename).

### Routes (HTTP)

* `GET /` — Upload page (currently shows **uploads disabled** notice with links to Wall, Slideshow, ZIP).
* `GET /wall` — Photo wall, two layouts, sorting controls, lightbox viewer with swipe/keys.
* `GET /slideshow` — Fullscreen slideshow, keyboard shortcuts, periodic list refresh.
* `GET /admin` — Organizer sign-in or the authenticated moderation grid. Submit the admin PIN with `POST /admin`.
* `GET /list` — JSON listing of images: `[{name,url,ts,tk,cap}]`.

  * Query: `limit` (default 200, capped), `sort=upload|taken`, `order=asc|desc` (default desc), optional `before` ms.
  * `ts` = upload timestamp (ms) when filenames follow the upload convention; otherwise falls back to file mtime. `tk` = taken timestamp (ms, may be null). `cap` = saved caption or the older caption from the filename.
* `POST /upload` — **Disabled by default**; returns `403` unless `ALLOW_UPLOAD=1` set.

  * When enabled, send one `file` and an optional `caption` as multipart form data. Include `X-Upload-Pin` if `UPLOAD_PIN` is configured. Uploads require a writable local `uploads/` library.
  * The file limit is 10 MiB (10,485,760 bytes). The inclusive request body limit is 10 MiB plus 64 KiB (10,551,296 bytes), including multipart headers, boundaries and fields. This applies to both fixed-length and chunked uploads. A reverse proxy with its own body cap needs to allow the multipart overhead too.
  * Pillow verifies and fully decodes JPEG (`.jpg` or `.jpeg`), PNG, GIF and WebP. The filename extension must match the decoded format. A supplied part media type must also match, with `application/octet-stream` accepted as a generic label. The limits are 25 million canvas pixels per frame, 100 frames and 60 million canvas pixels summed across frames.
  * Some phone JPEGs contain an embedded auxiliary image. Photowall validates each picture when Pillow reports a multi-picture JPEG and keeps the original bytes. Export RAW/DNG selections as JPEG before uploading.
  * Invalid images return `400` and exceeded limits return `413`. Validated originals are published atomically in `uploads/` and return `201 OK`. The app removes staging files when a request fails.
* `POST /delete` — Delete one file. Use an organizer session with a CSRF token or send `X-Admin-Pin`. Returns `204` on success.
* `POST /rescan` — Re-parse EXIF for all images. Uses the same authorization as deletion.
* `GET /download` — Viewers and organizers can export. Scripts may use `X-View-Pin` or `X-Admin-Pin`. Creates a ZIP of uploaded images plus a self-contained `index.html` gallery and streams it (temp file cleaned up after send). Extract the ZIP and open `index.html` locally for thumbnails, upload captions, keyboard navigation, slideshow, and full-screen viewing where supported. No network connection or server is needed. Original image bytes and filenames are preserved; no embedded metadata is written. The extracted gallery has no PIN gate. Disabled when browsing an external `PHOTO_ROOT`.
* `GET /uploads/<filename>` — Serves the original photo subject to viewer access. Wall and big-screen tiles request `size=tile` for a JPEG preview up to 640 pixels per side. Animation, transparency, and files without a smaller preview use the original. The process caches up to 64 preview results in memory. Preview and PIN-protected responses use `private, no-store`. The slideshow uses the original URL. The wall photo viewer shows the preview while loading the original, then keeps up to four recently opened originals in the tab.

### Sorting Logic

* UI options: **Uppladdad** (upload time) and **Tagen** (EXIF/IPTC taken time). Order asc/desc.
* If `tk` is missing, the wall uses `ts` and labels the timestamp as uploaded.

### Wall UI

* **Layouts**: Grid (default) orders photos left to right across each row. The column layout orders photos top to bottom.
* **Uniform tiles** uses a 4:3 preview crop. Cropping is off by default. Use `tiles=1` or save a preference to enable it. Open a photo to see the full frame and timestamp.
* **Lightbox**: tap/click to open; arrow keys or swipe left/right to navigate; swipe down or Esc to close; prevents background scroll whilst open.
* **Auto-refresh** checks the list every 15 s. The filesystem scan cache (default `PHOTO_SCAN_TTL=30`) can delay the appearance of new uploads.
* **Present** groups the live grid (`/wall?display=1`, latest 12 uploads) and slideshow (`/slideshow`). Both have a switch between modes and a link back to the gallery.

### Slideshow UI

* Query params: `interval=<secs>` (default 6), `shuffle=1`, `sort=upload|taken`, `order=asc|desc`, `hint=0` to hide help.
* Keyboard: Space (pause), arrows, F (fullscreen), R (refresh list), S (toggle shuffle), +/- to adjust speed.
* The active tab keeps its four most recently shown originals for quick stepping. A new photo loads when selected, and the previous photo stays on screen until the new one is ready.
* Refreshes list every 10 s. New images are incorporated smoothly.

### Admin UI

* `GET /admin` — Organizer sign-in or the authenticated moderation grid. Submit the admin PIN with `POST /admin`.

### Security Controls

* **PINs via env**: `UPLOAD_PIN` and `ADMIN_PIN`.
* **Uploads disabled** by default using `ALLOW_UPLOAD` flag. Return 403 when off.
* File type allowlist and size cap. Filenames use sanitized caption text. The gallery reads the full saved caption where available.
* Optional: image downscale and EXIF stripping (snippet suggested but not always enabled).

---

## 5) Environment Variables

* `UPLOAD_PIN` — when set, use `X-Upload-Pin` on the first successful upload. The browser then sends its session cookie and `X-Upload-CSRF-Token`. Scripts can continue sending the PIN.
* `PHOTOWALL_PUBLIC_UPLOAD_PAGE=1` — allow the upload form before viewer sign-in when uploads are enabled. All other gates still apply.
* `PHOTOWALL_LANGUAGE` — default to English (`en`) or Swedish (`sv`).
* `ADMIN_PIN` — organizer sign-in PIN, also accepted as `X-Admin-Pin` on `/delete`, `/rescan`, and `/download`.
* `ALLOW_UPLOAD` — set to `1/true` to enable uploads; otherwise `/upload` returns 403.
* `PHOTO_ROOT` — optional folder to browse instead of `uploads/` (supports absolute paths like `/mnt/...`). Defaults to recursive scanning and read-only when set.
* `PHOTO_RECURSIVE` — set to `1/true` to scan `PHOTO_ROOT` recursively (default: `1` when `PHOTO_ROOT` is set).
* `PHOTO_READONLY` — set to `0/false` to allow mutations when browsing `uploads/` (default: read-only when `PHOTO_ROOT` points elsewhere).
* `PHOTO_SKIP_HIDDEN` — set to `0/false` to include dotfiles/dotfolders (default: `1`).
* `VIEW_PIN` — gates viewer pages, photo lists, direct images and ZIP export. Enter the PIN once per browser session or pass the `X-View-Pin` header for programmatic requests.
* `EVENT_EXPIRES_AT` — optional viewer and upload cutoff for a PIN-protected event. Set an ISO 8601 date/time with an explicit timezone, such as `2026-12-01T20:00:00Z`. Startup requires a valid date, a `VIEW_PIN`, and a `SECRET_KEY` distinct from the PINs.
* `SECRET_KEY` — set an independent random signing secret shared across workers. A single-process preview can use the generated process-local key.
* `PHOTOWALL_SECURE_COOKIES` — set to `1` when serving the app over HTTPS.
* `PORT` — optional, defaults to 8081.

> In systemd, these are typically placed in `~/.config/systemd/user/photowall.env` and referenced by the unit via `EnvironmentFile=`.

---

## 6) Systemd User Service (Gunicorn)

Example `~/.config/systemd/user/photowall.service`:

```ini
[Unit]
Description=Photowall (gunicorn)
After=network.target

[Service]
WorkingDirectory=%h/photowall
EnvironmentFile=%h/.config/systemd/user/photowall.env
ExecStart=%h/photowall/.venv/bin/gunicorn -w 4 --threads 2 \
  --timeout 120 --graceful-timeout 30 --keep-alive 5 \
  --max-requests 500 --max-requests-jitter 50 \
  -b 127.0.0.1:8081 photowall:app
Restart=on-failure

[Install]
WantedBy=default.target
```

Commands:

```bash
systemctl --user daemon-reload
systemctl --user restart photowall
systemctl --user status photowall --no-pager
journalctl --user -u photowall -f
```

Env file example `~/.config/systemd/user/photowall.env`:

```
ADMIN_PIN=moderate-me
UPLOAD_PIN=party-1234
ALLOW_UPLOAD=0
```

---

## 7) Caddy Reverse Proxy

Use the [checked-in Caddy example](../deploy/caddy/Caddyfile.example). It sends media requests to Flask.

The example overrides the upstream `X-Upload-Pin` header for standalone deployments. A commercial proxy must forward the guest's own credential for Flask to validate.

### Private media and expiry

- Configure `VIEW_PIN` before publishing the event. Set a stable, independently generated `SECRET_KEY` across workers so browser sessions work across requests.
- Route originals, wall tiles, slideshow images and ZIPs through Flask. Keep photo directories out of public file-server roots. Bypass caching for protected event hosts at the CDN and any other proxy, including URLs with query strings. Disable any image transformation or direct storage route that would serve copies outside the app's access checks. [Cloudflare cache rules](https://developers.cloudflare.com/cache/how-to/cache-rules/settings/)
- When converting a previously public instance, use a fresh event hostname for protected content, remove access through the old public hostname and purge its cached URLs, including query variants. Edge purge affects CDN copies. Previously downloaded files, browser copies and screenshots may still exist on viewers' devices. [Cloudflare cache invalidation](https://developers.cloudflare.com/cache/guides/invalidate-cache/)
- After `EVENT_EXPIRES_AT`, new viewer requests receive HTTP 410 even with a valid PIN or session. An open wall or slideshow shows the expiry message on its next successful poll. The cutoff also blocks uploads, including authorized uploads. Storage cleanup and any previously started downloads need to be managed separately.
- Verify the production hostname with a synthetic photo before an event. Load the wall, slideshow and ZIP with a valid PIN, then request the same URLs in a fresh session. Check for HTTP 403 and `private, no-store` on protected media denials. Check that neither response is a CDN cache hit. Set a short deadline and repeat with both sessions after it passes. Expect HTTP 410 and no image or ZIP bytes. Also check that no direct origin or static-file URL returns the photo.

Reload:

```bash
sudo caddy validate --config /etc/caddy/Caddyfile
sudo systemctl reload caddy
```

---

## 8) Logs

* **Caddy**: `/var/log/caddy/photowall_access.log` (if configured) or `journalctl -u caddy -f`.
* **Gunicorn (app)**: `journalctl --user -u photowall -f`. Add `--access-logfile -` to Gunicorn ExecStart to emit access logs.

---

## 9) Operations Quick Reference

* **Enable uploads**:

  ```bash
  echo 'ALLOW_UPLOAD=1' >> ~/.config/systemd/user/photowall.env
  systemctl --user daemon-reload && systemctl --user restart photowall
  ```
* **Disable uploads**: set `ALLOW_UPLOAD=0` (or unset) and restart service.
* **Admin delete** (curl):

  ```bash
  curl -i -X POST -H 'Content-Type: application/json' -H 'X-Admin-Pin: moderate-me' \
    --data '{"name":"<filename>"}' https://example.com/delete
  ```
* **Rescan EXIF**:

  ```bash
  curl -i -X POST -H 'X-Admin-Pin: moderate-me' https://example.com/rescan
  ```
* **ZIP download**: visit `https://example.com/download`.

---

## 10) Performance Tips

* Gunicorn: `-w 4 --threads 2` on a 1–2 vCPU VM is fine for 10–20 concurrent users.
* Keep protected photos behind Flask even when Caddy or a CDN serves the site.
* Optional downscale on upload to 2560px long edge and re-encode JPEG quality \~85 to reduce bandwidth.
* Client uses `loading="lazy"` and periodic JSON fetches (`no-store`) to minimize bytes.

---

## 11) Known Behaviors & Notes

* **Sorting**: If EXIF "taken" time is missing, UI falls back to upload time.
* **Layouts**: Both the row-ordered grid and the column layout support "Uniform tiles".
* **Lightbox**: Prevents background scroll by fixing body position; supports swipe and keyboard.
* **Slideshow**: Periodically refreshes list and integrates new images; supports shuffle and interval control.
* **Uploads disabled**: `/upload` returns 403 unless `ALLOW_UPLOAD=1`.

---

## 12) Future Enhancements (optional)

* Object storage + CDN, presigned uploads.
* GPS EXIF stripping by default; maintain only taken date.
* Rate limiting and abuse protection for public events.
* Event model (multi-event, per-event PINs, auto-purge window).
* Export manifest CSV in ZIP.
* Minimal analytics: uploads count, bytes, errors.

---

## 13) Recovery & Backup

* **Data to keep**: Back up `uploads/` and `captions/` together. Keep `metadata_index.json` to avoid rebuilding the taken-time cache.
* **Restore**: Copy the photo and caption directories back into the app's data directory. Run `/rescan` if the taken-time cache needs rebuilding.

---

### One-line Verification

```bash
# App up?
curl -I http://127.0.0.1:8081/
# Public pages
curl -I https://example.com/
curl -I https://example.com/wall
curl -I https://example.com/slideshow
# ZIP
curl -I https://example.com/download
```

**End of summary.**
