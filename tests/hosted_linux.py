"""Disposable container only. See docs/hosted-contract.md for the invocation."""

import io
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import time
import zipfile
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlencode

from PIL import Image
from werkzeug.test import encode_multipart
from werkzeug.datastructures import FileStorage

sys.path.insert(0, str(Path.cwd()))
import hosted


RELEASE = secrets.token_hex(20)
BASE = hosted.RELEASES / RELEASE


def private(path, uid, mode):
    os.chown(path, uid, uid)
    path.chmod(mode)


def operator_file(path, data, uid):
    path.write_text(json.dumps(data))
    os.chown(path, 0, uid)
    path.chmod(0o640)


class Worker:
    def __init__(self, uid, color, year):
        self.uid = uid
        self.id = hosted.new_event_id()
        self.host = f"{self.id}.events.example.com"
        self.root = hosted.STATE / "events" / self.id
        self.root.mkdir()
        private(self.root, uid, 0o700)
        for folder in hosted.SUBDIRS:
            (self.root / folder).mkdir()
            private(self.root / folder, uid, 0o700)
        self.socket = hosted.RUN / self.id / "app.sock"
        self.socket.parent.mkdir()
        private(self.socket.parent, uid, 0o700)
        self.registry = hosted.STATE / "registry" / f"{self.id}.json"
        operator_file(self.registry, dict(
            id=self.id, uid=uid, hostname=self.host, state="active", release=RELEASE,
            **hosted.rehearsal_schedule((datetime.now(timezone.utc) - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")),
            max_photos=250, max_bytes=2**31,
        ), uid)
        self.keys = hosted.CONFIG / self.id / "credentials.json"
        self.keys.parent.mkdir()
        credentials = hosted.new_credentials(self.id)
        self.view, self.upload, self.admin = (credentials[key] for key in ("VIEW_PIN", "UPLOAD_PIN", "ADMIN_PIN"))
        operator_file(self.keys, credentials, uid)
        self.env = dict(PATH=os.environ["PATH"], PHOTOWALL_MODE="hosted", PHOTOWALL_EVENT_ID=self.id,
                        PHOTOWALL_DATA_DIR=str(self.root), ALLOW_UPLOAD="1", PYTHONDONTWRITEBYTECODE="1")
        self.identity = dict(user=uid, group=uid, extra_groups=[], cwd=BASE, env=self.env)
        self.caption = "Hälsning " + color
        exif = Image.Exif()
        exif[36867] = f"{year}:01:01 00:00:00"
        photo = self.root / "uploads" / "same.jpg"
        Image.new("RGB", (1600, 1000), color).save(photo, exif=exif)
        self.original = photo.read_bytes()
        sidecar = self.root / "captions" / "same.jpg"
        sidecar.write_text(self.caption)
        for path in (photo, sidecar):
            private(path, uid, 0o600)

    def rejected(self, **overrides):
        identity = {**self.identity, "env": {**self.env, **overrides}}
        result = subprocess.run([sys.executable, "-c", "import photowall"], **identity,
                                capture_output=True, timeout=5)
        assert result.returncode and b"ModuleNotFoundError" not in result.stderr

    @contextmanager
    def running(self):
        process = subprocess.Popen(
            [sys.executable, "-m", "gunicorn", "--workers", "1", "--no-control-socket",
             "--bind", f"unix:{self.socket}", "--umask", "0077", "--log-level", "error",
             "--worker-tmp-dir", str(self.root / "tmp"), "photowall:app"], **self.identity)
        try:
            for _ in range(100):
                assert process.poll() is None, "worker failed to start"
                if self.socket.exists():
                    assert self.request("/readyz", status=204, headers={"Host": "localhost"}) == b""
                    break
                time.sleep(0.05)
            else:
                raise AssertionError("worker failed readiness")
            yield
        finally:
            process.terminate()
            process.wait(timeout=10)

    def request(self, path, status=200, cookie="", headers=None, body=None, login=False):
        conn = HTTPConnection(self.host, timeout=5)
        try:
            conn.sock = socket.socket(socket.AF_UNIX)
            conn.sock.settimeout(5)
            conn.sock.connect(str(self.socket))
            conn.request("GET" if body is None else "POST", path, body=body,
                         headers={"Cookie": cookie, **(headers or {})})
            resp = conn.getresponse()
            assert resp.status == status, (path, resp.status, status)
            data = resp.read()
            if login:
                cookie = resp.getheader("Set-Cookie").split(";")[0]
                if path == "/upload":
                    return cookie, resp.getheader("X-Upload-CSRF-Token")
                return cookie
            return data
        finally:
            conn.close()

    def populate(self):
        for path, pin in [("/enter", self.view), ("/admin", self.admin)]:
            cookie = self.request(path, 303, body=urlencode({"pin": pin}), login=True,
                                  headers={"Content-Type": "application/x-www-form-urlencoded"})
            if path == "/enter":
                self.viewer = cookie
            else:
                self.organizer = cookie
        boundary, body = encode_multipart(dict(caption=self.caption,
            file=FileStorage(io.BytesIO(self.original), filename="same.jpg", content_type="image/jpeg")))
        self.uploader, self.token = self.request("/upload", 201, body=body, login=True, headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}", "X-Upload-Pin": self.upload})
        self.items = json.loads(self.request("/list?sort=taken", cookie=self.viewer))["items"]
        assert len(self.items) == 2 and all(item["cap"] == self.caption for item in self.items)
        self.tile = self.request("/uploads/same.jpg?size=tile", cookie=self.viewer)
        assert len(self.tile) < len(self.original)

    def verify(self, other):
        self.request("/readyz", 404)
        self.request("/list", 403, cookie=self.viewer, headers={"Host": other.host})
        assert self.request("/uploads/same.jpg", cookie=self.viewer) == self.original
        assert self.request("/uploads/same.jpg?size=tile", cookie=self.viewer) == self.tile != other.tile
        assert json.loads(self.request("/list?sort=taken", cookie=self.viewer))["items"] == self.items
        index = json.loads((self.root / "metadata_index.json").read_text())
        assert set(index) == {item["name"] for item in self.items}
        assert index["same.jpg"]["taken_ms"] == self.items[0]["tk"] != other.items[0]["tk"]
        self.request("/list", 403, cookie=other.viewer)
        self.request("/list", 403, headers={"X-View-Pin": other.view})
        self.request("/upload", 403, headers={"X-Upload-Pin": other.upload}, body=b"")
        # A valid upload session reaches file validation (400 for an empty body).
        self.request("/upload", 400, cookie=self.uploader, body=b"",
                     headers={"X-Upload-CSRF-Token": self.token})
        self.request("/upload", 403, cookie=other.uploader, body=b"",
                     headers={"X-Upload-CSRF-Token": other.token})
        self.request("/download", 403, cookie=other.organizer)
        self.request("/download", 403, cookie=self.viewer)
        self.request("/download", 403, headers={"X-Admin-Pin": other.admin})
        with zipfile.ZipFile(io.BytesIO(self.request("/download", cookie=self.organizer))) as archive:
            assert set(archive.namelist()) == {"index.html", *index}
            assert all(archive.read(name) == self.original for name in index)
            gallery = archive.read("index.html").decode()
            assert self.caption in gallery and other.caption not in gallery
        assert not list((self.root / "exports").iterdir())

    def check_permissions(self, other):
        subprocess.run([sys.executable, "-c", """
import os, socket, sys
from pathlib import Path
root, keys, sock, *protected = map(Path, sys.argv[1:])
def denied(operation):
    try:
        operation()
    except PermissionError:
        return
    raise AssertionError('unexpected worker access')
denied(lambda: os.listdir(root))
denied(lambda: (root / 'uploads/same.jpg').read_bytes())
denied(lambda: (root / 'uploads/same.jpg').open('r+b'))
denied(lambda: (root / 'test').touch())
denied(keys.read_bytes)
with socket.socket(socket.AF_UNIX) as s:
    denied(lambda: s.connect(str(sock)))
for path in protected:
    denied(lambda: path.open('r+b'))
    denied(lambda: (path.parent / 'test').touch())
""", other.root, other.keys, other.socket, self.registry, self.keys, BASE / "photowall.py",
                        "/etc/caddy/Caddyfile", "/etc/systemd/system/photowall.service"],
                       **self.identity, check=True)


def main():
    if not Path("/.dockerenv").exists() or os.getuid() != 0 or not __debug__:
        raise SystemExit("Run inside a fresh disposable container")
    for path in (hosted.STATE, hosted.CONFIG, hosted.RUN, BASE):
        path.mkdir(parents=True)
    for folder in ("registry", "events"):
        (hosted.STATE / folder).mkdir()
    for path in (Path("/etc/caddy/Caddyfile"), Path("/etc/systemd/system/photowall.service")):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch(exist_ok=False)
    for name in ("photowall.py", "hosted.py"):
        shutil.copyfile(name, BASE / name)
    for name in ("templates", "static"):
        shutil.copytree(name, BASE / name)
    a, b = Worker(12001, "red", 2024), Worker(12002, "blue", 2025)
    a.rejected(PHOTO_ROOT=str(b.root))
    a.rejected(PHOTOWALL_DATA_DIR="")
    a.rejected(PHOTOWALL_DATA_DIR=str(b.root))
    a.rejected(PHOTOWALL_EVENT_ID=b.id, PHOTOWALL_DATA_DIR=str(b.root))
    a.rejected(SECRET_KEY=secrets.token_hex())
    a.root.chmod(0o755)
    a.rejected()
    a.root.chmod(0o700)
    a.registry.chmod(0o660)
    a.rejected()
    a.registry.chmod(0o640)
    print("Invalid startup and shared storage rejected", flush=True)
    for restart in (False, True):
        with a.running(), b.running():
            if not restart:
                a.populate()
                b.populate()
            for worker, sibling in ((a, b), (b, a)):
                worker.check_permissions(sibling)
                worker.verify(sibling)
            original = a.registry.read_bytes()
            a.registry.write_bytes(b"{")
            a.request("/download", 503, cookie=a.organizer)
            a.request("/delete", 503, body=json.dumps({"name": "same.jpg"}),
                      headers={"X-Admin-Pin": a.admin})
            assert (a.root / "uploads" / "same.jpg").read_bytes() == a.original
            b.verify(a)
            a.registry.write_bytes(original)
            if restart:
                updated = json.loads(a.keys.read_text())
                updated["VIEW_PIN"] = hosted.new_credentials(a.id)["VIEW_PIN"]
                operator_file(a.keys, updated, a.uid)
                a.request("/list", 503, cookie=a.viewer)
                a.request("/download", 503, cookie=a.organizer)
                b.verify(a)
        print("Two-user isolation passed", "after restart" if restart else "before restart", flush=True)
    with a.running():
        a.request("/list", 403, cookie=a.viewer)
        a.request("/download", 403, cookie=a.organizer)
        a.request("/upload", 403, cookie=a.uploader, body=b"", headers={"X-Upload-CSRF-Token": a.token})
        a.request("/list", 403, headers={"X-View-Pin": a.view})
        a.request("/list", headers={"X-View-Pin": updated["VIEW_PIN"]})
    print("Credential rotation revoked all previous sessions", flush=True)


if __name__ == "__main__":
    main()
