# Standalone release rehearsal

Use synthetic photos and disposable storage. Keep the checkout's existing photos, captions and index untouched. Run from the repository root with the project virtualenv.

## Automated checks

```bash
.venv/bin/python -m pytest
node --test tests/*.test.cjs
docker build --platform linux/amd64 -t photowall:rehearsal .
.venv/bin/python deploy/staging_compare.py photowall:rehearsal --cycles 1
```

The [Docker comparison](mvp03-staging.md) exercises two event processes in each layout with a loopback gateway. It includes a restart, deletion and gateway cutoff. The local harness removes its labeled containers, networks and volumes. Gateway cutoff tests do not establish application-level deadlines.

For an existing **empty disposable** HTTPS target, enable uploads, set distinct viewer, upload and admin PINs, use an independent signing secret and set `PHOTO_SCAN_TTL=0`. Use secure cookies over HTTPS. Supply the origin as `PW_ALPHA_URL` and load `PW_ALPHA_VIEW_PIN`, `PW_ALPHA_UPLOAD_PIN` and `PW_ALPHA_ADMIN_PIN` from private configuration. Keep secrets out of command arguments and reports.

```bash
.venv/bin/python deploy/staging_compare.py --event-url "$PW_ALPHA_URL" --photos 12 --guest-clients 3
```

For a pair, use `--alpha-url "$PW_ALPHA_URL" --beta-url "$PW_BETA_URL"` in place of `--event-url`. Supply the corresponding `PW_BETA_*` PINs and use distinct hostnames and credentials. Only the pair checks access across targets. URL runs leave their uploads on the targets. Retire the disposable data after verification and use fresh galleries for each run.

* The defaults are 250 photos and 25 upload clients per event. Each option accepts 1–250. Active upload clients are capped at the photo count. Two additional clients poll lists per event.
* Standalone viewers can download the ZIP. The harness rejects anonymous and wrong-PIN downloads on these protected fixtures, then verifies every archived original using the viewer PIN. Use `--organizer-only-zip` only against a target that already restricts exports to organizers. This requires HTTP 403 for a valid viewer and checks the archive using the admin PIN. The harness puts a unique label in each synthetic caption so it can match the listed and archived photos even when the worker replaces filenames.
* For a small [hosted rehearsal](hosted-contract.md), use `--organizer-only-zip --photos 12 --guest-clients 3` during the live window. Hosted workers allow 120 uploads per minute per event. The default 250-photo burst can hit this limit and the harness treats a 429 as a failure.
* Record upload and poll latency, last acknowledgement to complete lists, ZIP first byte, total time and bytes. Measure actual screen refresh separately. The default 30-second scan cache can delay new photos. A synchronous ZIP can stall other requests to the same worker.

## Browser and device checks

1. On iPhone Safari and Android Chrome, try venue Wi-Fi and mobile data. Check a fresh viewer session, a wrong PIN and a valid PIN. Verify the opt-in public upload page exposes only the upload form before viewer sign-in. Test disabled uploads separately.
2. Select multiple synthetic photos including a phone JPEG with an auxiliary image, an unsupported RAW/DNG and an oversized file. Check the preview and individual warnings. Export the RAW photo to JPEG and retry it. Add a shared caption such as **Hälsning 🌍 你好 & <3**. Check progress, retry after a wrong upload PIN and verify a second batch in the same session. For failures record the HTTP status and error text from the `/upload` response body. Omit cookies, PINs, original files and request logs.
3. In **More**, switch Swedish and English and toggle the theme. Check persistence, row ordering, saved columns, uniform crops and the uncropped viewer. In a separate read-only recursive library, select a subfolder, check capture-time sorting and confirm upload, removal and ZIP are unavailable.
4. Open **Present** on the projector. Check the latest 12 photos at `/wall?display=1`, both full-screen controls and legibility from the back of the room. Time a new upload through its first visible refresh. Watch two loops of three photos at `/slideshow?interval=6`. Switch languages and confirm the interval survives. Add a photo during playback and again while paused. Check that polling leaves a paused photo in place. Step both ways and return to the gallery.
5. Check viewer ZIP access in the gallery options and via `X-View-Pin`. In a fresh browser sign in at `/admin`, check export, then cancel and confirm removal. Check the next wall, grid and slideshow polls, direct image and tile URLs, and a fresh ZIP for the removal. Sign out. Without a separate viewer grant the protected ZIP must now return 403. Verify protected originals, tiles and denials use private, no-store caching.
6. Extract the archive, disconnect the network and open `index.html`. Check the caption, playback, keyboard controls and original bytes. Restart the disposable service and verify retained photos and captions. Keep `uploads/` and `captions/` together when backing up.

## Phase 1 record, 22 December 2026

Tested standalone application release [2b159e1](https://github.com/erikallemann/photowall/commit/2b159e14da70dd1eca5ecf6a3e58aaf4983f9393) with the phase 1 rehearsal harness. The general gallery defaults to left-to-right rows with optional cropping. The release keeps the Photowall name, viewer ZIP access and opt-in public upload form.

* Headless Chromium with temporary data and scan caching disabled verified a mobile-sized picker, synthetic multi-picture JPEG, RAW guidance, upload session, offline Unicode gallery, Swedish switching, moderation, sign-out and read-only folder selection. The full-screen grid showed the batch about 15 seconds after upload and reflected deletion on its next poll.
* Loopback HTTPS passed with one event, 12 photos and three clients. Both Docker layouts passed with two events, 250 photos and 25 upload clients per event, one startup cycle and the standard fixture. All four ZIPs matched the uploaded bytes. Upload p95 was 0.159–0.160 seconds and ZIP transfers including generation took 1.23–3.50 seconds. No labeled containers, networks or volumes remained.
* The organizer-only harness expectation was exercised with a simulated endpoint. Physical phones, venue equipment, public networking and the 2 GiB quota pass were outside this run.
