"""Read-only operator contract and flat, private storage for a single Linux worker."""

import fcntl
import hmac
import json
import os
import re
import secrets
import shutil
import stat
import tempfile
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field, fields
from datetime import datetime, timedelta, timezone
from pathlib import Path

STATE = Path("/var/lib/photowall")
CONFIG = Path("/etc/photowall/events")
RUN = Path("/run/photowall")
RELEASES = Path("/opt/photowall/releases")
SUBDIRS = ("uploads", "captions", "tmp", "exports")


def new_event_id() -> str:
    return secrets.token_hex(16)


def rehearsal_schedule(opens_at, guest_hours=24):
    """Return registry fields for a scheduled 24 or 72 hour rehearsal."""
    _require(guest_hours in (24, 72), "Expected a 24 or 72 hour rehearsal")
    guest = _utc(opens_at) + timedelta(hours=guest_hours)
    return dict(opens_at=opens_at, guest_until=guest.strftime("%Y-%m-%dT%H:%M:%SZ"),
                final_until=(guest + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ"))


def new_credentials(event_id):
    _require(_matches("[0-9a-f]{32}", event_id), "Invalid event ID")
    return dict(id=event_id, VIEW_PIN=secrets.token_urlsafe(16), UPLOAD_PIN=secrets.token_urlsafe(16),
                ADMIN_PIN=secrets.token_urlsafe(16), SECRET_KEY=secrets.token_hex(32))


class MinuteLimit:
    """Bounded rolling window shared by all clients of this single-worker event."""

    def __init__(self, maximum):
        self.times = deque(maxlen=maximum)

    def full(self, now):
        while self.times and self.times[0] <= now - 60:
            self.times.popleft()
        return len(self.times) == self.times.maxlen

    def record(self, now):
        self.times.append(now)


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _unique_object(pairs):
    result = dict(pairs)
    _require(len(result) == len(pairs), "Duplicate configuration key")
    return result


def _operator_dir(path):
    # Check every component, including the parents of the registry and release.
    for directory in (*reversed(path.parents), path):
        info = directory.lstat()
        _require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022,
                 "Expected operator-owned directory")


def _operator_json(path, gid):
    _operator_dir(path.parent)
    info = path.lstat()
    _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == 0
             and info.st_gid == gid and stat.S_IMODE(info.st_mode) == 0o640,
             "Expected private operator-owned file")
    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_object)
    _require(isinstance(data, dict), "Expected configuration object")
    return data


def _matches(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def _utc(value):
    _require(_matches(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", value),
             "Expected UTC timestamp")
    return datetime.fromisoformat(value[:-1] + "+00:00")


@dataclass(frozen=True)
class Event:
    id: str
    uid: int
    hostname: str
    release: str
    state: str
    opens_at: datetime
    guest_until: datetime
    final_until: datetime
    max_photos: int
    max_bytes: int

    @property
    def data_dir(self):
        return STATE / "events" / self.id

    def period(self, timestamp):
        now = datetime.fromtimestamp(timestamp, timezone.utc)
        if self.state != "active" or now >= self.final_until:
            return "closed"
        if now < self.opens_at:
            return "setup"
        return "live" if now < self.guest_until else "export"


def read_event(event_id, uid):
    _require(_matches("[0-9a-f]{32}", event_id), "Invalid event ID")
    entry = _operator_json(STATE / "registry" / f"{event_id}.json", uid)
    return parse_event(entry, event_id, uid)


def parse_event(entry, event_id, uid):
    entry = entry.copy()
    _require(entry.keys() == {f.name for f in fields(Event)} and entry["id"] == event_id,
             "Invalid registry fields or identity")
    for key in ("uid", "max_photos", "max_bytes"):
        _require(type(entry[key]) is int and entry[key] > 0, "Invalid registry number")
    _require(entry["uid"] == uid and entry["state"] == "active", "Inactive or mismatched event")
    _require(_matches("[0-9a-f]{40}", entry["release"]), "Invalid release")
    label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    _require(_matches(rf"(?:{label}\.)+[a-z]{{2,63}}", entry["hostname"])
             and len(entry["hostname"]) <= 253, "Invalid event hostname")
    for key in ("opens_at", "guest_until", "final_until"):
        entry[key] = _utc(entry[key])
    event = Event(**entry)
    _require(event.opens_at < event.guest_until < event.final_until, "Unordered event times")
    return event


@dataclass(frozen=True)
class Credentials:
    view: str = field(repr=False)
    upload: str = field(repr=False)
    admin: str = field(repr=False)
    signing_key: str = field(repr=False)


def _credentials(event):
    data = _operator_json(CONFIG / event.id / "credentials.json", event.uid)
    return parse_credentials(data, event.id, event.hostname)


def parse_credentials(data, event_id, hostname):
    _require(data.keys() == {"id", "VIEW_PIN", "UPLOAD_PIN", "ADMIN_PIN", "SECRET_KEY"}
             and data["id"] == event_id, "Invalid event credentials")
    pins = [data[key] for key in ("VIEW_PIN", "UPLOAD_PIN", "ADMIN_PIN")]
    for pin in pins:
        _require(_matches("[A-Za-z0-9_-]{12,64}", pin) and len(set(pin)) >= 8 and not pin.isdigit()
                 and not re.search("change.?me|default|password|example|replace.?me", pin, re.I),
                 "Invalid hosted PIN")
    key = data["SECRET_KEY"]
    _require(len(set(pins)) == 3 and _matches("[0-9a-f]{64}", key)
             and len(set(key)) >= 10 and key not in pins, "Expected independent credentials")
    # Rotating any role also invalidates old signed cookies across restarts.
    scope = "\0".join([event_id, hostname, *pins]).encode()
    signing_key = hmac.digest(bytes.fromhex(key), scope, "sha256").hex()
    return Credentials(*pins, signing_key)


def load_event(env, base):
    event = read_event(env.get("PHOTOWALL_EVENT_ID"), os.geteuid())
    _require(os.getegid() == event.uid and not set(os.getgroups()) - {event.uid},
             "Expected a dedicated event user and group")
    _require(base == RELEASES / event.release, "Wrong application release")
    _operator_dir(base)
    _require(env.get("PHOTOWALL_DATA_DIR") == str(event.data_dir), "Wrong event storage")
    _operator_dir(event.data_dir.parent)
    _operator_dir(RUN)
    runtime = (RUN / event.id).lstat()
    _require(stat.S_ISDIR(runtime.st_mode) and runtime.st_uid == event.uid
             and stat.S_IMODE(runtime.st_mode) in (0o700, 0o710), "Unsafe socket directory")
    _require(env.get("ALLOW_UPLOAD", "0") in ("0", "1"), "Invalid upload setting")
    _require(env.get("PHOTO_SCAN_TTL", "0") == "0" and env.get("PHOTOWALL_SECURE_COOKIES", "1") == "1",
             "Invalid hosted settings")
    for key in ("PHOTO_ROOT", "PHOTO_RECURSIVE", "PHOTO_READONLY", "PHOTO_SKIP_HIDDEN",
                "VIEW_PIN", "UPLOAD_PIN", "ADMIN_PIN", "SECRET_KEY", "EVENT_EXPIRES_AT",
                "PHOTOWALL_PUBLIC_UPLOAD_PAGE"):
        _require(not env.get(key), f"Standalone setting in hosted mode: {key}")
    return event, _credentials(event)


class UnsafeStorage(ValueError):
    pass


def _check(condition):
    if not condition:
        raise UnsafeStorage("Unsafe event storage")


def valid_leaf(name):
    return _matches(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,254}", name)


class EventStore:
    """Hold the exclusive event lock. Resolve flat names relative to checked directory FDs."""

    def __init__(self, event):
        self.event = event
        self.root = event.data_dir
        self.uid = event.uid
        self.fd = os.open(self.root, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            self.device = os.fstat(self.fd).st_dev
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.check_layout()
            for folder in SUBDIRS:
                self.names(folder)
        except Exception:
            self.close()
            raise

    def close(self):
        os.close(self.fd)

    def _directory(self, info):
        _check(stat.S_ISDIR(info.st_mode) and info.st_uid == self.uid
               and stat.S_IMODE(info.st_mode) == 0o700 and info.st_dev == self.device)

    def _regular(self, info):
        _check(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == self.uid
               and info.st_dev == self.device and stat.S_IMODE(info.st_mode) == 0o600)

    def check_registry(self, credentials):
        # A change, suspension or unreadable record closes the running worker.
        try:
            current = read_event(self.event.id, self.uid)
            _check(current == self.event and _credentials(current) == credentials)
        except ValueError as exc:
            raise UnsafeStorage("Invalid event configuration") from exc

    def start_admin_session(self, until, now):
        # Positive session markers let sign-out revoke a copied cookie even
        # across restarts. A missing marker always fails closed.
        for name in self.names("tmp"):
            match = re.fullmatch(r"admin-([0-9]+)-[0-9a-f]{32}", name)
            if match and int(match[1]) <= now:
                self.remove("tmp", name)
        marker = f"admin-{until}-{secrets.token_hex(16)}"
        with self.open("tmp", marker, "xb"):
            return marker

    def check_layout(self):
        info = self.root.lstat()
        self._directory(info)
        _check(os.path.samestat(info, os.fstat(self.fd)))
        _check(set(os.listdir(self.fd)) <= {*SUBDIRS, "metadata_index.json"})
        for folder in SUBDIRS:
            self._directory(os.stat(folder, dir_fd=self.fd, follow_symlinks=False))
        self.info("", "metadata_index.json", optional=True)

    @contextmanager
    def _dir(self, folder):
        if not folder:
            yield self.fd
            return
        _check(folder in SUBDIRS)
        fd = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=self.fd)
        try:
            self._directory(os.fstat(fd))
            yield fd
        finally:
            os.close(fd)

    def _stat(self, fd, name, optional=False):
        _check(valid_leaf(name))
        try:
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            if optional:
                return None
            raise
        self._regular(info)
        return info

    def info(self, folder, name, optional=False):
        with self._dir(folder) as fd:
            return self._stat(fd, name, optional)

    def names(self, folder):
        with self._dir(folder) as fd:
            names = os.listdir(fd)
            for name in names:
                self._stat(fd, name)
            return names

    def open(self, folder, name, mode="rb"):
        _check(valid_leaf(name))
        flags = {"rb": os.O_RDONLY, "xb": os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                 "wb": os.O_CREAT | os.O_WRONLY}[mode]
        with self._dir(folder) as fd:
            if mode != "xb":
                self._stat(fd, name, optional=mode == "wb")
            file_fd = os.open(name, flags | os.O_NONBLOCK | os.O_NOFOLLOW, 0o600, dir_fd=fd)
        stream = os.fdopen(file_fd, mode)
        try:
            self._regular(os.fstat(file_fd))
            if mode == "wb":
                stream.truncate()
            return stream
        except Exception:
            stream.close()
            raise

    def temporary(self, folder):
        with self._dir(folder) as fd:
            # TemporaryFile unlinks its name immediately, including on filesystems
            # without O_TMPFILE. Never spool multipart data or ZIPs in shared /tmp.
            return tempfile.TemporaryFile(dir=f"/proc/self/fd/{fd}")

    def remove(self, folder, name):
        with self._dir(folder) as fd:
            self._stat(fd, name)
            os.unlink(name, dir_fd=fd)

    def publish(self, name, source, caption, authorize):
        _check(valid_leaf(name))
        staged = secrets.token_hex(16)
        _check(self.info("uploads", name, optional=True) is None)
        _check(self.info("captions", name, optional=True) is None)
        sidecar_created = False
        with self.open("tmp", staged, "xb") as target:
            try:
                shutil.copyfileobj(source, target)
                target.flush()
                authorize()
                if caption:
                    with self.open("captions", name, "xb") as sidecar:
                        sidecar_created = True
                        sidecar.write(caption.encode())
                with self._dir("tmp") as tmp, self._dir("uploads") as uploads:
                    _check(os.path.samestat(self._stat(tmp, staged), os.fstat(target.fileno())))
                    _check(self._stat(uploads, name, optional=True) is None)
                    authorize()
                    os.rename(staged, name, src_dir_fd=tmp, dst_dir_fd=uploads)
            except Exception:
                if sidecar_created:
                    self.remove("captions", name)
                self.remove("tmp", staged)
                raise
