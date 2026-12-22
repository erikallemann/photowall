# Hosted worker contract

[Phase 2 of the hosting plan](event-hosting-plan.md#2-define-the-hosted-event-contract) covers a single worker and its private files. Use synthetic data only. The worker validates the schedule and limits but **does not enforce deadlines or quotas**. Provisioning, routing and event removal are still pending. The standalone service and container defaults remain unchanged.

## Starting a worker

Use one unprivileged Linux UID per event with a matching private primary GID, no additional groups and no elevated capabilities. Run one synchronous Gunicorn worker without preloading the app. Use a private Unix socket, a restrictive umask and the event's `tmp/` for Gunicorn's worker temporary directory. The worker holds an exclusive lock on its data directory for its lifetime. Stop it before restarting with a new configuration.

Set `PHOTOWALL_MODE=hosted`, `PHOTOWALL_EVENT_ID=<id>` and `PHOTOWALL_DATA_DIR=/var/lib/photowall/events/<id>`. Set `ALLOW_UPLOAD=1` to accept uploads. The default is `0`. The usual language preference is available. Scan caching is disabled and session cookies require HTTPS. Leave standalone PINs, signing key, library settings, public upload page and `EVENT_EXPIRES_AT` unset.

Generate each ID once with `hosted.new_event_id()`. Its 32 lowercase hexadecimal characters identify the registry record, credentials, data directory and socket directory. Keep any display name separate. A request hostname never selects the event.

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

The credentials object has exactly `id`, `VIEW_PIN`, `UPLOAD_PIN`, `ADMIN_PIN` and `SECRET_KEY`. Generate the three PINs independently for each event with `secrets.token_urlsafe(16)` and the signing secret separately with `secrets.token_hex(32)`. The worker rejects missing, duplicate and placeholder credentials. It binds the session signing key to the event ID. The operator is responsible for unique UIDs and fresh credentials across events.

## Storage and downloads

Hosted uploads use generated filenames and separate Unicode caption files. Storage accepts private mode 0600 regular files with a single link, flat names and no symlinks. The worker uses directory descriptors to open files, stage uploads and remove photos. Multipart bodies and ZIPs use private temporary files. Export and photo deletion recheck the registry against the startup record. Restart after correcting any inconsistent settings.

Only an organizer session or `X-Admin-Pin` can download the ZIP. Viewer access still permits downloading individual originals, including their embedded metadata. Use the [standalone instructions](../README.md#configuration) for external libraries, public media or viewer ZIPs.

## Reproduce the isolation check

Run from the checkout with Docker on Linux. The image includes the application files. The command streams the test script into a fresh container. It uses no host mounts or network. The setup process runs as container root and drops privileges separately for each Gunicorn server and filesystem probe.

```bash
docker build -t photowall:contract-test .
docker run --rm -i --network none --user 0:0 photowall:contract-test python - < tests/hosted_linux.py
```

The check uses different synthetic photos with the same filename, verifies both workers before and after restart, and tests both directions of data, credential and socket isolation. It also checks denial of writes to operator files, invalid startup settings, and export and removal with a damaged registry. The proxy and service files are permission fixtures. No live proxy, TLS, systemd deployment or event purge is exercised.
