# Photowall

Photowall is a lightweight Flask application for collecting photos during an event and displaying them on a shared wall, slideshow, and moderation console. Uploads land on disk, EXIF capture times are parsed for smarter sorting, and optional PIN codes gate the upload and admin APIs.

## Features

- Choose multiple photos, preview up to three, then add a shared caption and the upload PIN if required. Each photo has a 10 MB limit.
- Browse the **Gallery** in rows or columns. Open a photo for its timestamp and uncropped view. Swipe or use the arrow keys to browse.
- Use **Present** (the screen icon on phones) for the **Live grid** of the latest 12 uploads or a **Slideshow** showing one photo at a time. Both support full screen.
- Open **More** (•••) to change language (Swedish or English), switch light and dark themes, or reach organizer sign-in when enabled. The browser remembers language and theme.
- Organizer sign-in at `/admin` for reviewing photos, confirming removal and downloading the archive.
- ZIP export of uploaded photos with an offline gallery and captions.

## Quick start (local)

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
export FLASK_APP=photowall:app
export PORT=8081            # optional, defaults to 8081
export ADMIN_PIN=secret     # optional but recommended
export ALLOW_UPLOAD=1       # turn uploads on (default is 0/disabled)
flask run --host=0.0.0.0 --port=$PORT
```

Uploaded files are stored under `uploads/`. The folder is ignored by git and ships empty; keep an eye on disk usage in production.

## Keeping event photos

Viewers can download the ZIP from the wall options or `/download`. Organizers can also export from `/admin`. Extract the ZIP and open `index.html` in a browser.
Keep it alongside the extracted photos. The gallery works without a server or
internet connection and includes thumbnails, existing upload captions, a photo
viewer, keyboard navigation, a five-second slideshow, and full-screen viewing
where the browser supports it. Use Left/Right to browse, Space while the photo
is focused to play/pause, and Escape to close the viewer (leave full screen first
if necessary).

The ZIP preserves image files and filenames. Its gallery shows captions with
their original Unicode text where available and reads older captions from the
filenames. Keep `captions/` alongside `uploads/` when backing up the app's data
directory. The exported gallery opens without a PIN, so share the ZIP only with
its intended recipients.

## Configuration

Standalone mode is the default. The separate [hosted worker contract](docs/hosted-contract.md) is for synthetic Linux tests only. Hosted workers enforce scheduled access and organizer-only ZIPs. The [local event operator](docs/event-operations.md) provisions isolated workers, manages Caddy routes and schedules automatic removal. Upload quotas and public deployment trials are still pending.

### Standalone environment variables

- `ADMIN_PIN` – signs in to `/admin` for photo viewing, moderation and export. Scripts use `X-Admin-Pin` on `/delete`, `/rescan`, and `/download`.
- `UPLOAD_PIN` – optional guest upload gate. The first successful PIN-protected upload unlocks further uploads in that browser session. Scripts can keep sending `X-Upload-Pin` on `/upload`.
- `VIEW_PIN` – gates the viewer pages, photo lists, direct image URLs, and ZIP export. Enter the PIN once per browser session or use `X-View-Pin` for programmatic requests.
- `SECRET_KEY` – use an independent random signing secret shared by all workers. A single-process preview can use the generated process-local key.
- `PHOTOWALL_SECURE_COOKIES` – set to `1` for an HTTPS deployment to send the session cookie with the `Secure` flag.
- `EVENT_EXPIRES_AT` – optional viewer and upload cutoff for a PIN-protected event, for example `2026-12-01T20:00:00Z`. Requires `VIEW_PIN` and a separate, securely generated `SECRET_KEY`. At that time, viewer pages, PIN entry, lists, photos, uploads and ZIP export return HTTP 410. File deletion is a separate operation.
- `PHOTOWALL_PUBLIC_UPLOAD_PAGE=1` – lets guests open the home page without the viewer PIN while uploads are enabled. Gallery access still requires the viewer PIN, and uploads still require `UPLOAD_PIN` if configured.
- `ALLOW_UPLOAD` – set to `1/true/on` to enable uploads; otherwise `/upload` returns HTTP 403.
- `PHOTOWALL_DATA_DIR` – writable directory for uploads, captions, the metadata index and temporary ZIP exports. Defaults to the application directory. Relative paths resolve from the application directory. The container uses `/data`.
- `PHOTOWALL_LANGUAGE` – default UI language (`en` or `sv`, defaults to `en`). Guests can switch with **Svenska** or **English**. ZIP galleries use the language selected when downloaded.
- `PHOTO_ROOT` – optional folder to *browse* instead of `uploads/` (supports absolute paths like `/mnt/n/erik/dropbox/storage/pics/`). When set, the app defaults to recursive scanning and becomes read-only by default.
- `PHOTO_RECURSIVE` – set to `1/true/on` to scan `PHOTO_ROOT` recursively (default: `1` when `PHOTO_ROOT` is set, else `0`).
- `PHOTO_READONLY` – set to `0/false/off` to allow deletes/uploads when `PHOTO_ROOT` points at `uploads/` (default: read-only when `PHOTO_ROOT` points elsewhere).
- `PHOTO_SKIP_HIDDEN` – set to `0/false/off` to include dotfiles/dotfolders (default: `1`).
- `PHOTO_SCAN_TTL` – cache filesystem scans for N seconds to reduce load on large trees (default `30`, set to `0` to disable).
- `PORT` – listen port when running the Flask development server (`default=8081`). Gunicorn users can pick any port in their unit file.

## Directory layout

```
photowall/
├── photowall.py          # Flask app routes and helpers
├── templates/            # HTML templates with inline JS
├── static/               # CSS files
├── requirements.txt      # minimal dependency set
├── uploads/              # runtime file storage (empty placeholder)
├── docs/
│   └── photowall-notes.md# extended architecture & ops notes
├── deploy/
│   ├── caddy/
│   │   └── Caddyfile.example
│   └── systemd/
│       ├── photowall.env.example
│       └── photowall.service
└── README.md
```

## Production deployment

1. Install system dependencies (Python 3.10+, Caddy or another reverse proxy).
2. Create a dedicated virtualenv and install requirements.
3. Configure a systemd **user** service for Gunicorn (see `deploy/systemd/photowall.service`).
4. Copy `deploy/systemd/photowall.env.example` to `~/.config/systemd/user/photowall.env` and adjust secrets.
5. Reload and start the service:

```bash
systemctl --user daemon-reload
systemctl --user enable --now photowall
journalctl --user -u photowall -f
```

6. Point your TLS-terminating proxy (e.g. Caddy or Nginx) at `127.0.0.1:8081`. An example Caddyfile lives in `deploy/caddy/Caddyfile.example`. For protected events, route all media through Flask and bypass CDN caching. See the [private media deployment notes](docs/photowall-notes.md#private-media-and-expiry).

## API overview

| Route | Method | Description |
| --- | --- | --- |
| `/` | GET | Upload page (shows a disabled notice when `ALLOW_UPLOAD` is false). |
| `/wall` | GET | Masonry/grid gallery with auto refresh and lightbox viewer. |
| `/wall?display=1` | GET | Live grid of up to 12 recent uploads, newest first. |
| `/slideshow` | GET | Fullscreen slideshow; supports `interval`, `shuffle`, `sort`, `order`, `hint` query params. |
| `/admin` | GET, POST | Organizer sign-in and moderation grid. The admin PIN starts a browser session for viewing, removal and export. |
| `/upload` | POST | Multipart upload (`file`, optional `caption`); requires `UPLOAD_PIN` if set. |
| `/delete` | POST | JSON body `{"name": "filename"}`; header `X-Admin-Pin`. |
| `/rescan` | POST | Rebuild EXIF cache; header `X-Admin-Pin`. |
| `/list` | GET | JSON listing, supports `limit`, `order`, `sort`, `before`. |
| `/download` | GET | Streams a ZIP archive of `uploads/` (disabled when browsing an external `PHOTO_ROOT`). |
| `/uploads/<filename>` | GET | Serves stored assets. PIN-protected responses use `private, no-store`. Public assets remain cacheable. |

## Hosted events

See the [standalone release rehearsal](docs/standalone-rehearsal.md) for the tested release, synthetic workload and device checklist.

The [single-VPS implementation plan](docs/event-hosting-plan.md) describes the proposed folder per event, branch integration, access controls and release tests. The setup above runs one standalone instance. The [earlier MVP assessment](docs/mvp-assessment.md) and [hosting comparison](docs/mvp03-staging.md) provide background.

## License

This project is licensed under the MIT License. See [LICENSE](LICENSE).
