# Local event hosting audit, 23 December 2026

The first four phases of the [hosting plan](event-hosting-plan.md) were already integrated at `834a500`. The audited application and operator revision is `9809592`. The two-event milestone passed on disposable Linux storage with synthetic images.

| Phase | Findings and verification |
| --- | --- |
| 1 · Standalone (`a47d322`) | The reviewed beta changes keep generic branding, viewer ZIPs, opt-in public uploads and read-only library browsing. Fixed an unconditional PIN hint. Both Docker layouts passed with two events, 250 photos and 25 upload clients per event. All four ZIPs matched the originals. No labeled test resources remained. |
| 2 · Isolation (`723f080`) | Two Linux users could access only their own event data, credentials and sockets. Identical filenames produced distinct originals, thumbnails, captions, metadata and archives before and after restart. The organizer rehearsal now uses synthetic captions to identify files after hosted renaming. A separate two-worker run over Unix sockets passed with 12 photos and three clients per event. |
| 3 · Access (`9256776`) | Repeated organizer sign-in left the earlier cookie usable after sign-out. Reauthentication now retires the previous grant in that browser. Tests cover replay, rotation, scheduled boundaries, pending writes, media variants and transfer cutoffs. The VM denied export at final cutoff with the timer stopped. |
| 4 · Operations (`834a500`) | Cleanup previously marked a change pending before checking the registry, allowing state or cutoff discrepancies that a preview rejected. Real removal and retries now refuse the same discrepancies. Reconciliation also recovers a stopped Caddy service. The VM exercised failed publication, rollback, interrupted creation and deletion, two reboots and repeated retries. The other event retained its service, sentinel and working export. |

## Reproduce the main checks

Run from the checkout on Linux with Docker and KVM. The [standalone rehearsal](standalone-rehearsal.md), [worker contract](hosted-contract.md) and [operator runbook](event-operations.md) describe the fixtures and prerequisites.

```bash
.venv/bin/python -m pytest
node --test tests/*.test.cjs
docker build -t photowall:hosting-audit .
docker run --rm -i --network none --user 0:0 photowall:hosting-audit python - < tests/hosted_linux.py
.venv/bin/python deploy/staging_compare.py photowall:hosting-audit --cycles 1
bash tests/hosted_vm.sh
```

All 236 Python tests and both JavaScript test files passed. The Docker and VM checks passed. The VM used local TLS and a synthetic release ID. The browser and projector observations in the phase 1 record are from the earlier rehearsal.

## Remaining release risks

* Reservations do not enforce runtime quotas. Metadata writes can leave a damaged index after interruption. ZIP generation still blocks the event worker. The standalone workload does not establish hosted capacity or projector latency during export. The current hosted limit of 120 uploads per minute also affects a 250-photo burst.
* Guests can download originals containing GPS data. Downloaded copies cannot be recalled.
* Public DNS and TLS, physical devices, venue networking, off-host recovery, backup expiry and external alerts remain unverified. Keep real bookings gated on phases 5 and 6.
