# Hosted worker contract

[Phases 2 and 3 of the hosting plan](event-hosting-plan.md#3-enforce-access-and-deadlines-in-the-application) cover a single worker, its private files and scheduled access. Use synthetic data only. The worker enforces deadlines without a cleanup timer. Use the [local event operator](event-operations.md) for provisioning, routing and automatic removal. Quota enforcement is still pending.

## Starting a worker

Use one unprivileged Linux UID per event with a matching private primary GID, no additional groups and no elevated capabilities. Run one synchronous Gunicorn worker without preloading the app. Use a private Unix socket, a restrictive umask and the event's `tmp/` for Gunicorn's worker temporary directory. The worker holds an exclusive lock on its data directory for its lifetime. Stop it before restarting with a new configuration.

Set `PHOTOWALL_MODE=hosted`, `PHOTOWALL_EVENT_ID=<id>` and `PHOTOWALL_DATA_DIR=/var/lib/photowall/events/<id>`. Set `ALLOW_UPLOAD=1` to accept uploads. The default is `0`. The usual language preference is available. Scan caching is disabled and session cookies require HTTPS. Leave standalone PINs, signing key, library settings, public upload page and `EVENT_EXPIRES_AT` unset.

Generate each ID once with `hosted.new_event_id()`. Its 32 lowercase hexadecimal characters identify the registry record, credentials, data directory and socket directory. Keep any display name separate. A request hostname never selects the event. Forward only HTTPS requests with the original event Host to its socket. Leave all client PIN headers intact. Keep the socket private and exclude `/readyz` from public routing. Probe it directly over the socket with `Host: localhost`. This storage check returns 204 regardless of the schedule. The public event Host receives 404.

## Operator files

Use root ownership for operator directories and their ancestors. Other users must have no write permission. Keep the release, virtualenv, service units and proxy configuration read-only to all event users. Pre-create the following paths outside the checkout.

| Path | Contract |
| --- | --- |
| `/opt/photowall/releases/<release>/` | Shared application including `photowall.py`, `hosted.py`, templates and static files. Use the full 40-character lowercase Git commit ID. |
| `/var/lib/photowall/registry/<id>.json` | Root-owned, mode 0640, event group. Exact fields below. |
| `/etc/photowall/events/<id>/credentials.json` | Root-owned, mode 0640, event group. Keep secrets out of the registry, logs and source control. |
| `/var/lib/photowall/events/<id>/` | Event user, mode 0700. Pre-create `uploads/`, `captions/`, `tmp/` and `exports/` with the same permissions on the same filesystem. The app creates `metadata_index.json` as needed. |
| `/run/photowall/<id>/` | Event user, mode 0700 for isolated tests or 0710 for proxy traversal with a dedicated proxy group. Restrict `app.sock` to the service and intended proxy. |

The registry is a JSON object with exactly these fields and no duplicate keys.

* `id`, `uid`, `release` must match the configured event, positive numeric Linux UID and running release.
* `hostname` is a lowercase DNS name with no port, wildcard or path. Only `state` equal to `active` can start.
* `opens_at`, `guest_until`, `final_until` are strictly increasing UTC strings in `YYYY-MM-DDTHH:MM:SSZ` form.
* `max_photos` and `max_bytes` are positive JSON integers.

Generate the credentials object once with `hosted.new_credentials(event_id)`. It contains exactly `id`, `VIEW_PIN`, `UPLOAD_PIN`, `ADMIN_PIN` and `SECRET_KEY`. The worker rejects missing, duplicate and placeholder credentials. Assign unique UIDs and fresh credentials to each event.

## Access windows

Use `hosted.rehearsal_schedule("2027-01-01T10:00:00Z")` for the three UTC registry fields. The default allows guests for 24 hours. Pass `guest_hours=72` for a longer test. Both give organizers another 24 hours to export. The opening instant is included and both cutoffs are exclusive. Choose an opening time appropriate for the test. The worker uses the system clock.

| Period | Available actions |
| --- | --- |
| Before opening | Sign in at `/admin` to check the hostname, upload setting, synthetic test image and UTC schedule. Event photos and ZIPs remain inaccessible. |
| From opening to guest cutoff | Viewers can browse and retrieve individual originals. Uploads require separate upload access and `ALLOW_UPLOAD=1`. Organizers can view, moderate, rescan and export. |
| From guest cutoff to final cutoff | Event content and writes return 410. Organizers can sign in or out at `/admin` and download the ZIP there without opening the gallery. |
| From final cutoff | All public event routes return 410. The private storage probe remains available. |

The worker checks the registry and credentials on each event request. Suspension, unexpected changes or unreadable settings block the running worker with 503. For managed events use the operator's `suspend` and `rotate` commands. They keep the worker files synchronized with the operator journal. Changing even one PIN invalidates **all** existing session cookies. Never restore old credentials to resume service.

Hosted sessions use a Secure, HttpOnly, host-only cookie with SameSite Strict. Each grant lasts up to one hour. Re-enter the PIN when a projector session expires. Organizer sign-out revokes that session, including copied cookies, by deleting its private marker in `tmp/`. Expired markers are removed at the next organizer login. A copied, unexpired cookie is a bearer credential until revocation or cutoff.

Scripts can use `X-View-Pin` to read, `X-Upload-Pin` to upload and `X-Admin-Pin` for export, delete and rescan. Browser writes using cookies require the upload or organizer CSRF token. PIN failures are limited to 20 per role in a rolling minute, including form and header attempts. Authorized upload requests are limited to 120 per minute. Limits are shared across this event, return 429 when exhausted and reset on worker restart. Busy events can exhaust the allowance for other guests.

## Storage and downloads

Hosted uploads use generated filenames and separate Unicode caption files. Storage accepts private mode 0600 regular files with a single link, flat names and no symlinks. The worker uses directory descriptors to open files, stage uploads and remove photos. Multipart bodies and ZIPs use private temporary files. The worker rechecks access before publishing a photo, deleting it or sending a completed ZIP. It stops yielding original and archive bytes at the applicable cutoff or session expiry. Already buffered bytes may still arrive. The operator must stop the worker and disable routing during teardown.

**Tell organizers and guests before uploading.** Authorized viewers receive original files, including embedded GPS data. Slideshows and direct links use originals, and tiles may fall back to them. Remove sensitive metadata before uploading. Only an organizer session or `X-Admin-Pin` can download the ZIP. Downloads and offline archives remain outside service control after expiry. Use the [standalone instructions](../README.md#configuration) for external libraries, public media or viewer ZIPs.

## Reproduce the isolation check

Run from the checkout with Docker on Linux. The image includes the application files. The command streams the test script into a fresh container. It uses no host mounts or network. The setup process runs as container root and drops privileges separately for each Gunicorn server and filesystem probe.

```bash
docker build -t photowall:contract-test .
docker run --rm -i --network none --user 0:0 photowall:contract-test python - < tests/hosted_linux.py
```

The check uses different synthetic photos with the same filename, verifies both workers before and after restart, and tests both directions of data, credential and socket isolation. It also checks denial of writes to operator files, invalid startup settings, public readiness denial, export and removal with a damaged registry, and session revocation after PIN rotation. The proxy and service files are permission fixtures. No live proxy, TLS, systemd deployment or event purge is exercised.
