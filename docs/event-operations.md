# Local hosted events

[Phase 4](event-hosting-plan.md#4-provision-and-retire-events-locally) is for synthetic events on an isolated Linux test machine. Use the existing [worker contract](hosted-contract.md) for access rules and guest privacy. There is no management endpoint. Standalone deployments need none of these steps.

## Rehearse locally

Run `bash tests/hosted_vm.sh` from the checkout on x86-64 Linux with Docker and KVM. The build downloads Debian packages and uses the project's pinned runtime and the Caddy 2 image. It leaves local Docker images tagged `photowall:vm-base` and `photowall:vm`. The test container has access to `/dev/kvm`, no network and no host mounts. It boots a disposable Debian guest with systemd, a sparse 7 GiB disk, two virtual CPUs and 1 GiB RAM. Only the guest reboots. The test uses an internal CA and a synthetic release ID. No DNS records or external credentials are needed.

The test interrupts creation and deletion after durable writes, boots twice with the reconciliation timer enabled and retries each operation twice. It checks same-name uploads with different bytes, wall data, ZIPs, blocked hosts, failed Caddy validation, rollback on a failed HTTPS check, worker recovery, suspension, credential rotation and early closure. It stops the timer for the final cutoff, refuses a symlink during cleanup and checks the surviving event's sentinel, files, service and export. Success ends with `PASS two reboots`. Run the [two-user permission test](hosted-contract.md#reproduce-the-isolation-check) separately.

For an unprivileged file-only rehearsal, use an empty private directory outside the checkout. The following commands create real files and synthetic credentials there. User creation, services, proxy changes and probes are simulated. Put `--dry-run` before a verb for a read-only preview. A preview ID is never reserved.

```bash
root=$(mktemp -d)
release=$(git rev-parse HEAD)
opens=$(date -u -d '1 minute ago' +%FT%TZ)
.venv/bin/python -m deploy.events --root "$root" create --reference rehearsal-1 \
    --domain events.test --release "$release" --opens-at "$opens" --allow-upload
.venv/bin/python -m deploy.events --root "$root" list
```

## Install in a dedicated test VM

Use a fresh machine with systemd, Python 3.11 or newer, `useradd`, `runuser`, and Caddy 2 installed as the `caddy` service with its own user and group. Reserve UIDs and GIDs 30000–39999 exclusively for this tool. Use a dedicated Caddy installation. The setup replaces its main configuration. Do not apply it to a shared server. Run the following as root from a trusted checkout of the exact release.

```bash
release=$(git rev-parse HEAD)
base=/opt/photowall/releases/$release
install -d -m 0755 "$base" /opt/photowall/operator /etc/photowall/events \
    /var/lib/photowall/events /var/lib/photowall/registry /etc/systemd/system/caddy.service.d
install -d -m 0700 /var/lib/photowall/operator
git archive "$release" hosted.py photowall.py static templates deploy | tar -x -C "$base"
chmod -R go-w "$base"
python3 -m venv "$base/.venv"
"$base/.venv/bin/python" -m pip install -r "$base/deploy/requirements-container.txt"
cp -r "$base/hosted.py" "$base/deploy" /opt/photowall/operator/
install -m 0644 "$base"/deploy/systemd/photowall-reconcile.* /etc/systemd/system/
install -m 0644 "$base/deploy/caddy/hosted.conf" /etc/systemd/system/caddy.service.d/
install -m 0644 "$base/deploy/caddy/Caddyfile.hosted" /etc/caddy/Caddyfile
install -m 0644 /dev/null /etc/caddy/photowall.caddy
```

For offline testing, put `local_certs` and `skip_install_trust` on separate lines in the Caddyfile global block. Set `SSL_CERT_FILE` for the CLI and the reconciliation service to the Caddy user's local CA root certificate, normally `/var/lib/caddy/.local/share/caddy/pki/authorities/local/root.crt`. The VM test demonstrates this setup. Caddy creates the CA on first issuance. Without local certificates, exact event hostnames need working DNS and a trusted certificate. HTTPS verification connects to loopback with the real hostname and certificate checks. It does not test external reachability.

```bash
systemctl daemon-reload
systemctl restart caddy.service
systemctl enable --now photowall-reconcile.timer
cd /opt/photowall/operator
python3 -B -m deploy.events list
```

## Operate

Run as root from `/opt/photowall/operator`. Keep the operator and its unit template fixed while events are allocated. Worker code is pinned separately for each event. Use an opaque unique reference and keep the original creation arguments for retries.

```bash
python3 -B -m deploy.events create --reference rehearsal-1 --domain events.test \
    --release "$release" --opens-at 2027-01-01T10:00:00Z --allow-upload
```

Choose current dates. All times are whole UTC seconds. The default is 24 hours of guest access plus 24 hours for export. Specify both `--guest-until` and `--final-until` to override. Optionally record planned backup expiry with `--backup-until`. An omitted value means unknown. Uploads require explicit opt-in. The default reservations are 250 photos and 2 GiB per event. Lower them with `--max-photos` and `--max-bytes`. The operator admits at most two overlapping opening-to-final intervals and two published services including setup. All unpurged reservations together must fit within 4 GiB and currently free space. These checks cover allocation only. Phase 5 covers runtime quotas, disk headroom and concurrent export jobs.

Use the returned 32-character ID as `$id`. Each command prints JSON without credentials. Repeating creation returns the existing event, rejects changed parameters or reports a retired reference. A successful creation leaves the event staged.

```bash
python3 -B -m deploy.events publish "$id"
python3 -B -m deploy.events inspect "$id"
python3 -B -m deploy.events suspend "$id"
python3 -B -m deploy.events rotate "$id"
python3 -B -m deploy.events publish "$id"
python3 -B -m deploy.events close "$id"
python3 -B -m deploy.events reconcile
```

* Publish starts one synchronous Gunicorn worker. It checks private readiness, loads exact routes through Caddy's private admin socket, then checks the event's organizer sign-in page over HTTPS. Hand off only after successful publication with `routed` true and `pending` false. Read the three role PINs privately from `/etc/photowall/events/$id/credentials.json`. Share them separately with the intended recipients. Keep the signing key private.
* Suspend blocks access and stops the service. Publish resumes it. Rotate replaces all PINs and the signing key, invalidating sessions. It preserves suspension. Each new completed rotation is intentional. Use reconcile to recover an interrupted operation.
* Close during the live period ends guest access immediately and preserves the original final cutoff. Before opening, use suspend. Close never shortens the organizer's agreed export period.
* The root-only journal in `/var/lib/photowall/operator` holds reservations and pending changes under a directory lock. Never edit generated registry entries, credentials, routes or units directly. A failed new publication restores accepted routes and leaves the operation pending for retry. The timer runs at boot and one minute after each run. It recreates transient units and socket directories, checks services, restarts a stopped dedicated Caddy service when applying routes, retries failed operations and removes expired events. A stopped timer does not extend application access.

## Retirement and recovery

At or after the final cutoff, preview and manually retry with the commands below. The timer may already have completed cleanup.

```bash
python3 -B -m deploy.events --dry-run purge "$id"
python3 -B -m deploy.events purge "$id"
journalctl -u photowall-reconcile.service
```

At final cutoff the CLI reports `purging` and `pending` until deletion starts. Cleanup withdraws routing, stops the entire service control group including synchronous exports, checks that the UID is idle and validates the registry, account, files, ownership and service resources before removal. A stopped and unrouted expired event retains its storage reservation until cleanup succeeds.

Registry discrepancies, unrecognized layouts or ambiguous ownership stop deletion. Inspect the reported event on the machine, resolve the discrepancy against trusted records and run reconcile again. A failed run exits nonzero. Cleanup more than one hour overdue emits `ALERT cleanup overdue` to stderr and the service journal. External alert delivery remains a deployment task.

The journal keeps only the ID, hashed creation reference, deletion time and planned backup expiry. Retain these receipts independently and compare IDs before restoring any backup. Never restore a retired event or reuse its credentials. The expiry field does not delete backup copies or certify their removal. Downloaded photos and archives remain outside service control.
