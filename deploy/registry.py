"""File-backed operator journal, worker configuration and reconciliation."""
import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import sys
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import hosted
from hosted import _require as check, _utc as utc

MAX_BYTES = 2 ** 31
BUDGET = 2 * MAX_BYTES
ID = r"[0-9a-f]{32}"
DELETED = {"id", "reference", "deleted_at", "backup_until"}
FIELDS = {"uid", "hostname", "release", "opens_at", "guest_until", "final_until",
          "max_photos", "max_bytes", "id"}
CONTROL = {"state", "reference", "backup_until", "allow_upload", "closed_at",
           "routed", "pending", "rotate_from"}
STATES = ("creating", "staged", "active", "suspended", "purging", "deleting")


def timestamp(now):
    return now.strftime("%Y-%m-%dT%H:%M:%SZ")


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def present(path):
    return os.path.lexists(path)


def regular(path, uid, gid, mode, device=None):
    info = path.lstat()
    check(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == uid
          and info.st_gid == gid and stat.S_IMODE(info.st_mode) == mode
          and (device is None or info.st_dev == device), "Unsafe file ownership or type")


def directory(path, uid, gid, mode):
    info = path.lstat()
    check(stat.S_ISDIR(info.st_mode) and info.st_uid == uid and info.st_gid == gid
          and stat.S_IMODE(info.st_mode) == mode, "Unsafe directory ownership or type")


def sync_dir(path):
    fd = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def discard_staging(path):
    tmp = path.with_name("." + path.name + ".new")
    if present(tmp):
        info = tmp.lstat()
        check(info.st_uid == os.geteuid() and stat.S_ISREG(info.st_mode) and info.st_nlink == 1,
              "Unsafe staging file")
        tmp.unlink()
    return tmp


def atomic(path, content, gid, mode):
    # All writers hold the operator lock. A killed writer can leave one private
    # staging file, never a partial live document.
    tmp = discard_staging(path)
    with tmp.open("xb") as stream:
        os.fchmod(stream.fileno(), 0o600)
        stream.write(content.encode())
        stream.flush()
        os.fchown(stream.fileno(), -1, gid)
        os.fchmod(stream.fileno(), mode)
        os.fsync(stream.fileno())
    os.replace(tmp, path)
    sync_dir(path.parent)


def load(path, gid, mode=0o640):
    regular(path, os.geteuid(), gid, mode)
    value = json.loads(path.read_text(), object_pairs_hook=hosted._unique_object)
    check(isinstance(value, dict), "Invalid JSON record")
    return value


def worker_entry(row):
    entry = {key: row[key] for key in FIELDS}
    if row["closed_at"] is not None:
        entry["guest_until"] = row["closed_at"]
    entry["state"] = "active" if row["state"] == "active" else "suspended"
    return entry


def validate(row, ident):
    check(re.fullmatch(ID, ident) and row.get("id") == ident, "Invalid event identity")
    check(hosted._matches("[0-9a-f]{64}", row.get("reference")), "Invalid reference")
    if row["backup_until"] is not None:
        utc(row["backup_until"])
    if row.keys() == DELETED:
        utc(row["deleted_at"])
        return
    check(row.keys() == FIELDS | CONTROL and row["state"] in STATES, "Invalid operator record")
    check(all(type(row[k]) is bool for k in ("allow_upload", "routed", "pending")),
          "Invalid control flags")
    check(row["rotate_from"] is None or (row["pending"] and hosted._matches(
        "[0-9a-f]{64}", row["rotate_from"])), "Invalid rotation")
    entry = worker_entry(row)
    event = hosted.parse_event(dict(entry, state="active"), ident, row["uid"])
    check(event.guest_until <= utc(row["guest_until"]) < event.final_until and
          (row["backup_until"] is None or utc(row["backup_until"]) >= event.final_until),
          "Invalid cutoffs")
    check(30000 <= event.uid < 40000 and event.hostname.startswith(ident + ".")
          and event.max_bytes <= MAX_BYTES and event.max_photos <= 250, "Invalid allocation")


class Sandbox:
    """A disposable root never touches system users, services or networking."""
    def available(self, uid, ident):
        return True

    def account(self, row, action):
        pass

    def service(self, row, action):
        pass

    def proxy(self, rows):
        pass

    def verify(self, row):
        pass


class Operator:
    def __init__(self, root=None, dry=False, now=None):
        self._now = now
        self.dry = dry
        self.local = root is not None
        self.root = Path(root).absolute() if self.local else Path("/")
        self.state = self.root / hosted.STATE.relative_to("/")
        self.config = self.root / hosted.CONFIG.relative_to("/")
        self.data = self.state / "events"
        self.registry = self.state / "registry"
        self.journal = self.state / "operator"
        self.owner, self.group = os.geteuid(), os.getegid()
        if self.local:
            check(self.root.resolve() == self.root and self.root != Path("/"), "Use a disposable root")
            directory(self.root, self.owner, self.group, 0o700)
            self.system = Sandbox()
        else:
            check(self.owner == self.group == 0, "Run as root or use --root for simulation")
            from deploy.linux import Linux
            self.system = Linux()

    @property
    def now(self):
        return self._now or datetime.now(timezone.utc)

    @contextmanager
    def locked(self):
        # The state directory itself is the lock inode, even across record replacements.
        lock = self.root if self.local else self.state
        if not self.local:
            hosted._operator_dir(lock)
        fd = os.open(lock, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            for path in (self.data, self.registry, self.config, self.journal):
                mode = 0o700 if path == self.journal else 0o755
                if self.local:
                    for part in reversed((path, *path.parents)):
                        if not part.is_relative_to(self.root) or part == self.root:
                            continue
                        if present(part):
                            directory(part, self.owner, self.group, 0o700)
                        elif not self.dry:
                            part.mkdir(mode=0o700)
                else:
                    hosted._operator_dir(path)
                    directory(path, 0, 0, mode)
            self.rows = {}
            if self.journal.exists():
                for path in sorted(self.journal.iterdir()):
                    if re.fullmatch(rf"\.{ID}\.json\.new", path.name):
                        if not self.dry:
                            discard_staging(self.journal / path.name[1:-4])
                        continue
                    check(re.fullmatch(rf"{ID}\.json", path.name), "Unexpected operator file")
                    row = load(path, self.group, 0o600)
                    validate(row, path.stem)
                    self.rows[path.stem] = row
            for key, rows in (("uid", self.live()), ("reference", self.rows.values())):
                check(len({r[key] for r in rows}) == len(rows), "Conflicting reservations")
            yield self
        finally:
            os.close(fd)

    def live(self):
        return [r for r in self.rows.values() if "deleted_at" not in r]

    def save(self, row, **changes):
        row.update(changes)
        validate(row, row["id"])
        if not self.dry:
            atomic(self.journal / (row["id"] + ".json"), json.dumps(row), self.group, 0o600)
        self.rows[row["id"]] = row

    def get(self, ident):
        check(re.fullmatch(ID, ident) and ident in self.rows, "Invalid or unknown event ID")
        return self.rows[ident]

    def paths(self, ident):
        return self.registry / (ident + ".json"), self.config / ident, self.data / ident

    def create(self, reference, domain, **params):
        check(re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", reference), "Invalid creation reference")
        token = digest(reference)
        for row in self.rows.values():
            if row["reference"] == token:
                check("deleted_at" not in row, "Creation reference already retired")
                check(row["hostname"] == row["id"] + "." + domain and
                      all(row[k] == v for k, v in params.items()), "Conflicting creation parameters")
                if row["state"] == "creating":
                    self.prepare(row)
                return row

        ident = hosted.new_event_id()
        check(ident not in self.rows and not any(map(present, self.paths(ident))), "ID collision")
        active = self.live()
        taken = {r["uid"] for r in active}
        uid = next((i for i in range(30000, 40000)
                    if i not in taken and self.system.available(i, ident)), None)
        check(uid is not None, "No available event user")
        row = dict(id=ident, hostname=ident + "." + domain, uid=uid, reference=token,
                   state="creating", routed=False, pending=True, closed_at=None,
                   rotate_from=None, **params)
        validate(row, ident)
        check(utc(row["guest_until"]) > self.now, "Guest cutoff has passed")
        for start in [r["opens_at"] for r in active + [row]]:
            check(sum(r["opens_at"] <= start < r["final_until"] for r in active + [row]) <= 2,
                  "More than two overlapping events")
        free = shutil.disk_usage(self.root if self.local else self.data).free
        check(sum(r["max_bytes"] for r in active + [row]) <= min(BUDGET, free),
              "Storage budget exceeded")
        self.save(row)
        self.prepare(row)
        return row

    def ids(self, row):
        return (self.owner, self.group) if self.local else (row["uid"], row["uid"])

    def prepare(self, row):
        if self.dry:
            return
        self.system.account(row, "create")
        ident = row["id"]
        registry, config, data = self.paths(ident)
        uid, gid = self.ids(row)
        for path, owner, group, mode in [(config, self.owner, gid, 0o710),
                                         (data, uid, gid, 0o700),
                                         *((data / f, uid, gid, 0o700) for f in hosted.SUBDIRS)]:
            if not present(path):
                path.mkdir(mode=0o700)
            info = path.lstat()
            if (stat.S_ISDIR(info.st_mode) and info.st_uid == self.owner
                    and info.st_gid == self.group and not any(path.iterdir())):
                path.chmod(mode)
                os.chown(path, owner, group)
            directory(path, owner, group, mode)
            sync_dir(path.parent)
        keys = config / "credentials.json"
        if not present(keys):
            atomic(keys, json.dumps(hosted.new_credentials(ident)), gid, 0o640)
        hosted.parse_credentials(load(keys, gid), ident, row["hostname"])
        if not present(registry):
            atomic(registry, json.dumps(worker_entry(row)), gid, 0o640)
        check(load(registry, gid) == worker_entry(row), "Mismatched registry")
        self.save(row, state="staged", pending=False)

    def inspect_files(self, row, partial=False):
        registry, config, data = self.paths(row["id"])
        uid, gid = self.ids(row)
        current = credentials = None
        if not partial or present(registry):
            current = load(registry, gid)
            expected = worker_entry(row)
            check(current.get("state") in ("active", "suspended"), "Unexpected worker state")
            hosted.parse_event(dict(current, state="active"), row["id"], row["uid"])
            if row["pending"]:
                expected["state"] = current["state"]
                if current["guest_until"] == row["guest_until"]:
                    expected["guest_until"] = row["guest_until"]
            check(current == expected, "Mismatched registry")
        if not partial or present(config):
            directory(config, self.owner, gid, 0o710)
            check(set(os.listdir(config)) <= {"credentials.json", ".credentials.json.new"},
                  "Unexpected configuration file")
            keys = config / "credentials.json"
            if not partial or present(keys):
                credentials = load(keys, gid)
                hosted.parse_credentials(credentials, row["id"], row["hostname"])
        if not partial or present(data):
            directory(data, uid, gid, 0o700)
        return current, credentials

    def change(self, verb, ident):
        row = self.get(ident)
        if verb == "inspect":
            return row
        if verb == "purge":
            if "deleted_at" not in row:
                check(self.now >= utc(row["final_until"]), "Export window has not ended")
                self.purge(row)
            return self.get(ident)
        check("deleted_at" not in row and self.now < utc(row["final_until"]), "Event expired")
        check(row["state"] in ("staged", "active", "suspended"), "Incomplete creation or purge")
        _, credentials = self.inspect_files(row)
        changes = {}
        if verb == "publish":
            check(sum(r["state"] == "active" and r is not row
                      and (r["routed"] or self.now < utc(r["final_until"])) for r in self.live()) < 2,
                  "Two services already reserved")
            changes["state"] = "active"
        elif verb == "suspend":
            changes["state"] = "suspended"
        elif verb == "rotate" and not row["rotate_from"]:
            changes["rotate_from"] = digest(credentials["SECRET_KEY"])
        elif verb == "close" and not row["closed_at"]:
            if self.now < utc(row["guest_until"]):
                check(timestamp(self.now) > row["opens_at"], "Close after opening or suspend instead")
                changes["closed_at"] = timestamp(self.now)
        if changes and any(row[k] != v for k, v in changes.items()):
            self.save(row, pending=True, **changes)
        if not self.dry:
            self.apply(row)
        return row

    def routes(self, target=None, include=False):
        self.system.proxy([r for r in self.live() if
                           (include if r is target else r["routed"])
                           and r["state"] == "active" and self.now < utc(r["final_until"])])

    def apply(self, row):
        registry, config, _ = self.paths(row["id"])
        _, gid = self.ids(row)
        current, keys = self.inspect_files(row)
        if row["rotate_from"] == digest(keys["SECRET_KEY"]):
            keys = hosted.new_credentials(row["id"])
            atomic(config / "credentials.json", json.dumps(keys), gid, 0o640)
        if current != worker_entry(row):
            atomic(registry, json.dumps(worker_entry(row)), gid, 0o640)
        self.system.account(row, "check")
        active = row["state"] == "active"
        if active:
            try:
                self.system.service(row, "restart" if row["pending"] else "start")
                self.routes(row, True)
                self.system.verify(row)
            except Exception:
                if not row["routed"]:
                    try:
                        self.routes()
                    finally:
                        self.system.service(row, "stop")
                raise
        elif row["pending"] or row["state"] == "suspended":
            self.system.service(row, "stop")
            self.routes(row, False)
        if row["pending"] or row["routed"] != active:
            self.save(row, pending=False, routed=active, rotate_from=None)

    def removal_plan(self, row, partial):
        self.inspect_files(row, partial)
        registry, config, data = self.paths(row["id"])
        uid, gid = self.ids(row)
        files, dirs = [], []
        # The service and all processes under this UID must have stopped before
        # walking the flat layout. Reject even same-device bind mounts.
        if not self.local:
            for line in Path("/proc/self/mountinfo").read_text().splitlines():
                mount = Path(line.split()[4])
                check(not any(mount.is_relative_to(p) for p in (registry, config, data)),
                      "Unexpected event mount")
        if present(data):
            device = data.lstat().st_dev
            check(set(os.listdir(data)) <= {*hosted.SUBDIRS, "metadata_index.json"},
                  "Unexpected event layout")
            for name in hosted.SUBDIRS:
                folder = data / name
                if partial and not present(folder):
                    continue
                directory(folder, uid, gid, 0o700)
                check(folder.lstat().st_dev == device, "Unexpected filesystem")
                for path in folder.iterdir():
                    check(hosted.valid_leaf(path.name), "Unexpected file name")
                    regular(path, uid, gid, 0o600, device)
                    files.append(path)
                dirs.append(folder)
            index = data / "metadata_index.json"
            if present(index):
                regular(index, uid, gid, 0o600, device)
                files.append(index)
            dirs.append(data)
        for path in (config / "credentials.json", registry):
            if present(path):
                files.append(path)
            tmp = path.with_name("." + path.name + ".new")
            if present(tmp):
                info = tmp.lstat()
                check(stat.S_ISREG(info.st_mode) and info.st_uid == self.owner
                      and info.st_nlink == 1, "Unsafe staging file")
                files.append(tmp)
        if present(config):
            dirs.append(config)
        return files, dirs

    def purge(self, row):
        partial = row["state"] == "deleting"
        if self.now > utc(row["final_until"]) + timedelta(hours=1):
            print("ALERT cleanup overdue", row["id"], file=sys.stderr)
        if self.dry:
            self.system.service(row, "inspect")
        if not self.dry:
            if row["state"] == "creating":
                self.prepare(row)
            # Expiry already schedules a retry. Preserve the recorded worker
            # state until validation so a purge cannot mask registry drift.
            try:
                self.routes(row, False)
            finally:
                self.system.service(row, "stop")
            if row["routed"]:
                self.save(row, routed=False)
        self.system.account(row, "partial" if partial else "check")
        files, dirs = self.removal_plan(row, partial)
        if self.dry:
            return
        self.system.service(row, "remove")
        if not partial:
            self.save(row, state="deleting", pending=True, routed=False)
        for path in files:
            path.unlink()
        for path in dirs:
            path.rmdir()
        for path in (self.data, self.registry, self.config):
            sync_dir(path)
        self.system.account(row, "remove")
        self.save(dict(id=row["id"], reference=row["reference"], deleted_at=timestamp(self.now),
                       backup_until=row["backup_until"]))

    def reconcile(self):
        failed = []
        # Retire expired events first. Never let a failed activation block a sibling.
        for row in sorted(self.live(), key=lambda r: r["final_until"]):
            try:
                if self.now >= utc(row["final_until"]):
                    self.purge(row)
                elif row["state"] == "creating":
                    self.prepare(row)
                elif not self.dry:
                    self.apply(row)
            except (OSError, ValueError, RuntimeError) as error:
                print("Retry required", row["id"], error, file=sys.stderr)
                failed.append(row["id"])
        check(not failed, "Reconciliation incomplete")


def report(row, now):
    result = {k: v for k, v in row.items() if k not in ("reference", "rotate_from")}
    if "deleted_at" in row:
        result["state"] = "deleted"
    else:
        final = utc(row["final_until"])
        if now >= final and row["state"] != "deleting":
            result.update(state="purging", pending=True)
        result["cleanup_overdue"] = now > final + timedelta(hours=1)
    return result
