# Photowall on one VPS

Proposed 22 December 2026. Target volume is zero to four bookings per month. No active event needs migration. Keep existing local photos, captions and indexes untouched. Use synthetic data until the isolation and recovery checks pass.

**Audit on 23 December 2026.** [Phases 1–4 passed the local milestone](hosting-audit.md). Continue with synthetic data until the resource and deployment checks in phases 5 and 6 pass.

**First milestone** — Run two events on the same machine. Upload the same filename to each, show different photos on their walls, export each archive, close one event and remove its folder while the other keeps working. Prove this locally before renting a server.

## Architecture

Install the code once. Give each live event a private directory, a distinct unprivileged Linux user and a systemd service running one Gunicorn worker. Caddy routes each explicitly configured hostname to its own private Unix socket. The main domain can serve a small landing page. There is no default event.

```text
alpha.events.example.com  →  Caddy  →  socket A  →  worker A  →  /var/lib/photowall/events/<id-a>/
bravo.events.example.com  →  Caddy  →  socket B  →  worker B  →  /var/lib/photowall/events/<id-b>/
                                                   shared read-only application release
```

This fits the current code. In [photowall.py](../photowall.py), paths, PINs, signing key, metadata and scan caches live at process scope. The beta adds a thumbnail cache. Browser code uses absolute URLs such as `/list` and `/upload`. Keeping one configuration per process avoids changing global state during requests and rewriting all the browser paths. The cost is a worker per open event, including export time. All events still share disk, network and host failures. Start with **two overlapping events maximum** for testing and measure before raising that limit.

**DNS choice.** Add a wildcard DNS record for `*.events.example.com` pointing at the VPS, or explicit records for the two test hosts. The apex record alone will not cover them. Configure [Caddy HTTPS](https://caddyserver.com/docs/automatic-https) for exact generated hostnames only. No wildcard certificate or certificate issuance for arbitrary incoming names. Use random, non-identifying labels. Treat every hostname as public knowledge. A path-based URL such as `/e/alpha/` would require prefix-aware links, redirects, cookies and browser storage, and would put events on one browser origin.

Keep Flask, Pillow, Gunicorn, file storage and the current UI. Defer the [Fly comparison](mvp03-live-runbook.md), a database, online checkout and a mail server. For the pilot, an operator creates events from the command line and gives the organizer the guest link, separate credentials and deadlines. Keep a working standalone deployment and read-only library mode throughout.

## 1. Establish the release baseline

Branch inventory checked against `origin` on 22 December. Recheck ancestry and branch tips before integrating. Use small reviewed changes from current main and keep unrelated history out of the release.

| Source | Action |
| --- | --- |
| `main` at `e6829ee` | Keep private media checks, bounded image validation, writable data directory, readiness and staging harness. These are already integrated. |
| `codex/beta-guest-design` at `8650912` | Review its 21 commits in order. This tip descends from main. Bring forward the tested guest UI, projector and Swedish support, multi-upload, moderation, organizer access, phone JPEG handling, captions and thumbnails. Preserve dependencies between commits. Review event-specific branding separately and keep the generic default. |
| Earlier `matildasdag-*` branches and the parallel public-upload, wall-order and caption branches | Much of this work is ancestral or patch-equivalent to the beta. Compare remaining differences, especially general versus event-specific layout defaults. Avoid replaying overlapping patches. Leave the two [pre-library upload branches](branch-review.md) out. |
| `codex/beta-rehearsal` at `a3919b3` | Port the configurable client count, one-event mode and device checks into the current harness and a generic runbook. Preserve the beta's organizer ZIP assertions. Omit past event hosts and handoff instructions. |
| `codex/commercial-feasibility` at `56c86ed` | Business context only. No runtime dependency. |

**First PR.** Start from current main. Review and reapply the gallery, projector, slideshow timing and language changes from `3e83507` and `2e01276`. Verify that the standalone upload, admin and download contracts remain intact. No hosting or payment code belongs in this step.

Continue in focused PRs, using the following review points in the beta history. Check dependencies and rerun tests at each step.

1. Through `aeb981d`, review the theme, batch upload, moderation and navigation changes. Isolate event-specific text from generic behavior.
2. Review `6db2adc` separately. Main allows a viewer to download the ZIP. The beta requires an organizer session or `X-Admin-Pin`. Preserve the existing standalone contract by default, including the download link and scripts. Carry the organizer-only rule into hosted mode in step 2. Test PIN and no-PIN setups.
3. Through `1a7e75b`, integrate phone JPEG validation, picker filtering and upload sessions. Through `8650912`, review thumbnails, navigation, projector changes, Unicode captions and batch preview. Keep the public upload page opt-in. Reconcile the rehearsal harness last.

Run `.venv/bin/python -m pytest` and, with the beta tests present, `node --test tests/*.test.cjs`. The unmodified beta passed 113 Python tests and both JavaScript test files during planning. Repeat after integration. Check library browsing and read-only mode, Unicode captions in the offline ZIP, phone uploads, projector refresh, moderation and private media. Record the tested release commit. Keep this PR separate from event provisioning.

## 2. Define the hosted event contract

Add an explicit hosted mode in `photowall.py`. Keep the existing environment-driven standalone mode. In hosted mode, refuse to start with missing or inconsistent settings, an external `PHOTO_ROOT`, shared storage, default PINs or a missing independent signing secret. Never silently fall back to the checkout's `uploads/`. Use the real clock in production and a controllable clock in tests.

```text
/opt/photowall/releases/<commit>/           shared code and pinned virtualenv
/etc/photowall/events/<id>/                operator-owned configuration and private credentials
/var/lib/photowall/registry/<id>.json      operator-owned state, hostname, release, UTC times, limits
/var/lib/photowall/events/<id>/            PHOTOWALL_DATA_DIR, private to this event
    uploads/   captions/   metadata_index.json   tmp/   exports/
/run/photowall/<id>/app.sock               only the service and proxy need access
```

Generate immutable random IDs internally. Validate the ID format before looking up an existing registry entry. Never derive paths, service names or shell commands from customer text, filenames or incoming host headers. Keep display names separate. Restrict each worker to its own storage and credentials. It must not be able to edit the registry, proxy configuration, sibling sockets, deployment files or service definitions. Keep credentials, raw media and full request logs out of Git and agent reports.

**Acceptance.** Use two temporary roots with identical filenames and different image bytes, captions and PINs. Verify independent metadata, thumbnails, ZIPs and sessions after process restart. On Linux, explicitly check that user A cannot read or modify B's directory or connect to B's socket. Reject paths outside the event root, symlinks, non-regular files and malformed registry entries, including during export and cleanup.

## 3. Enforce access and deadlines in the application

Today `EVENT_EXPIRES_AT` closes the gallery and ZIP together. Both reviewed versions still accepted an authorized upload after that cutoff. Write the regression test first. In hosted mode, use a single [deny-by-default authorization policy](https://cheatsheetseries.owasp.org/cheatsheets/Authorization_Cheat_Sheet.html) for every route and HTTP method. Authorize before parsing an upload or building an archive. Recheck before publishing new files. A stopped cleanup timer must never extend access.

| UTC period | Guest | Organizer |
| --- | --- | --- |
| Before scheduled opening | No access to event content | Sign in and check setup using synthetic content only |
| Opening up to guest cutoff | View with viewer access. Upload only with upload access and `ALLOW_UPLOAD=1`. | View, moderate and export. Require authorized writes for delete and rescan. |
| Guest cutoff up to final cutoff | Return 410 on all event content and writes, including direct media | Allow sign-in, sign-out and private export only. Provide a download page independent of the gallery. |
| At or after final cutoff | No event access | No event access. Deny new requests immediately and stop outstanding transfers during teardown. |

Offer a scheduled start so hosts can prepare in advance. Use 24 or 72 hours plus a 24-hour organizer export window as **test defaults**. Reject unordered times. Define cutoffs as exclusive and test just before, at and after each with new and existing sessions. A suspended event denies access regardless of time. Keep `/readyz` private and independent of guest status.

* Generate distinct credentials per role and event. Keep `X-Admin-Pin` for authorized scripts. Use secure, HTTP-only, host-only session cookies, short lifetimes, credential rotation and CSRF checks on cookie-authorized changes. Rate-limit PIN attempts and uploads. Check cross-host requests, session replay and stale grants after rotation.
* Cover `/dirs`, `/list`, direct originals, tiles, range and conditional responses, uploads, moderation, rescan, exports and redirects. Suppress filesystem paths in hosted HTML and JSON. Keep protected responses and denials private and uncached. Preserve public standalone media caching and `/list` no-store.
* Decide before real use whether guests may receive originals with GPS metadata. The beta can fall back to an original for previews. Test the chosen policy on the slideshow, tiles and direct links. Warn hosts that downloaded copies and offline ZIPs leave service control.

## 4. Provision and retire events locally

Build a small operator CLI under `deploy/` in two changes. First implement the file-backed registry and dry runs against a disposable root. Then add the Linux service template, Caddy configuration generator and systemd timer. The CLI verbs below are proposed interfaces. There is no public management API.

1. **Create and inspect.** Validate times, storage budget and overlap before allocation. Reserve the ID and hostname under a lock. Write configuration and state via a temporary file and atomic rename. Repeating an operation with the same creation reference must return the existing event or report conflicting parameters. Never overwrite an event or rotate credentials as a side effect of retrying.
2. **Publish.** Start one isolated service and check its private readiness endpoint. Generate exact routes from the registry, [validate and reload Caddy](https://caddyserver.com/docs/command-line), then check the correct event over HTTPS before handoff. Unknown hosts must never reach an event. Restore the last working routes if activation fails. Record incomplete operations for retry.
3. **Suspend, rotate and close.** Allow an operator to suspend one event immediately, rotate access and invalidate its sessions. Closing guest access must retain the agreed export window. Reconcile on boot and periodically, including after interrupted writes, unavailable services and failed proxy reloads.
4. **Purge and verify.** At final cutoff, disable routing, stop the worker and any export job, verify the recorded ID and owned paths, then remove only that event's files, credentials and service resources. Fail closed on ambiguous ownership. Provide a dry run. Keep a minimal deletion record outside the event folder for retries and restore checks. Track backup expiry separately. Alert if primary cleanup is more than one hour overdue.

**Local milestone test.** Complete the two-event exercise at the top of this plan on a disposable Linux VM. Interrupt creation and deletion, restart the VM, retry each operation twice and confirm there are no duplicate services or orphaned folders. Include a sibling sentinel file that must survive every purge. Test app deadlines with the timer disabled. Verify that a failed A deployment, rollback or deletion leaves B usable.

## 5. Bound resource use and test failures

* Preserve JPG, PNG, GIF and WebP validation, 10 MiB per photo and the inclusive 10 MiB + 64 KiB multipart cap in Flask and at the proxy. Use [private upload storage](https://cheatsheetseries.owasp.org/cheatsheets/File_Upload_Cheat_Sheet.html). Test 250 photos or 2 GiB of originals, whichever comes first. Serialize quota checks with publication and deletion. Reconcile counters from files after restart. Reserve space for both events, temporary uploads, exports, logs and system headroom. Reject extra work before exhausting the disk.
* Start with one synchronous writer per event and `PHOTO_SCAN_TTL=0`. Replace non-atomic index writes and silent failures with atomic replacement, error reporting and rebuild from originals. Preserve caption sidecars. Invalidate cached lists and thumbnails on changes. Test interrupted uploads, malformed indexes, a full disk and simultaneous last-slot uploads.
* [Local quota exports](mvp03-staging.md#quota-rehearsal-on-the-merged-branch) took 50–69 seconds including transfer. A synchronous ZIP can stall that event. Build at most one archive per event in a bounded separate job, with a private temporary path and a validated snapshot of filenames. Invalidate stale archives after changes, including moderation. Check authorization and deadlines again at download. Measure whether serving the download itself delays polling. Clean interrupted builds on restart and at purge.
* Reuse [the staging harness](../deploy/staging_compare.py) against both hosts with 25 simultaneous clients each. Compare uploaded and archived bytes. Require zero cross-event data, zero missing acknowledged uploads under normal operation and an upload visible on the real projector within 20 seconds during the test, including while exporting. Record CPU, memory, disk peak, latency and errors. If necessary, restrict hosted exports to the grace period and retest before promising live export.

## 6. Rehearse on a clean VPS

Only after local acceptance, deploy a pinned release over SSH to one test VPS. Automate the fresh-host setup, dependency installation, dedicated users, firewall, TLS, log rotation, monitoring, timer and rollback. Review dependency versions against supported releases and security notices, then test upgrades on synthetic events. Keep signing keys and backup credentials outside the checkout. Record the deployed revision and retain the prior release until rollback is proven.

**Do not copy the existing examples unchanged.** [The Caddy example](../deploy/caddy/Caddyfile.example) sets an upstream upload PIN. Remove that override and pass the client's own credential through. Route all private media through Flask. [The sample service](../deploy/systemd/photowall.service) uses four workers with two threads each. Supply a separate hosted template with the single-writer settings tested above. Restrict service access to the proxy administration interface.

| Before inviting guests | Evidence required |
| --- | --- |
| Public path | Repeat the two-event tests through real DNS and TLS. Check iPhone Safari, Android Chrome, venue Wi-Fi, mobile data, projector, PIN failures, organizer moderation and offline ZIP reopening. Verify direct backend and raw storage access are unavailable. |
| Failure recovery | Back up independently of the VPS. Rebuild on a fresh machine from the repository, separate secrets and backups. Verify originals and captions, reapply deletion and moderation records before opening routes, and prove expired photos stay absent. Measure time to recover and acknowledged data lost. The earlier 60-minute recovery and 15-minute loss targets are unproven. |
| Deletion and support | Verify retention for provider snapshots, off-host copies, logs and archives. Document what expires when, who responds during a live failure, how to suspend an event and how to roll back one release without restoring deleted content. |
| Operations | Use deterministic checks and external alerts for availability, disk, certificate expiry, missed backups and overdue cleanup. Have an agent review redacted reports weekly, draft fixes and summarize interventions. Keep deploys, restores and exceptional deletion under operator control. Exercise an outage with the agent offline. |

**Release decision.** Start with one supervised pilot after these checks. Measure human minutes per month, incidents, actual hosting costs and organizer requests. Revisit automated sales and handoff only after a host can independently access, run and export an event and the operator can recover or retire it reliably.
