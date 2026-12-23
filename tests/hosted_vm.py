"""Offline systemd VM only. See docs/event-operations.md. Reboots twice."""
import io
import json
import os
import socket
import ssl
import subprocess
import time
import zipfile
from datetime import timedelta
from http.client import HTTPSConnection
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from werkzeug.datastructures import FileStorage
from werkzeug.test import encode_multipart

import hosted
from deploy import linux, registry
from deploy.registry import Operator, timestamp, utc

CHECKPOINT = Path("/root/rehearsal.json")
TIMER = "photowall-reconcile.timer"


def systemctl(*args):
    subprocess.run(["systemctl", *args], check=True)


def request(row, path, status=200, body=None, **headers):
    host = row["hostname"]
    conn = HTTPSConnection(host)
    try:
        with socket.create_connection(("127.0.0.1", 443), timeout=5) as sock:
            conn.sock = ssl.create_default_context().wrap_socket(sock, server_hostname=host)
        conn.request("GET" if body is None else "POST", path, body=body, headers=headers)
        response = conn.getresponse()
        assert response.status == status, (path, response.status)
        return response.read()
    finally:
        conn.close()


def pins(row):
    return json.loads((hosted.CONFIG / row["id"] / "credentials.json").read_text())


def image(color):
    data = io.BytesIO()
    Image.new("RGB", (240, 180), color).save(data, format="JPEG")
    return data.getvalue()


def upload(row, color):
    boundary, body = encode_multipart(dict(caption="Hälsning " + color,
        file=FileStorage(io.BytesIO(image(color)), filename="same.jpg", content_type="image/jpeg")))
    request(row, "/upload", 201, body, **{"Content-Type": f"multipart/form-data; boundary={boundary}",
                                         "X-Upload-Pin": pins(row)["UPLOAD_PIN"]})


def verify(row, color, closed=False):
    view = {"X-View-Pin": pins(row)["VIEW_PIN"]}
    request(row, "/readyz", 404)
    if closed:
        request(row, "/wall", 410, **view)
        request(row, "/list", 410, **view)
    else:
        request(row, "/wall", **view)
        item, = json.loads(request(row, "/list", **view))["items"]
        assert item["cap"] == "Hälsning " + color
        assert request(row, item["url"], **view) == image(color)
    data = request(row, "/download", **{"X-Admin-Pin": pins(row)["ADMIN_PIN"]})
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        name, = set(archive.namelist()) - {"index.html"}
        assert archive.read(name) == image(color)
        assert "Hälsning " + color in archive.read("index.html").decode()


def first_boot():
    with Operator().locked() as op:
        assert not op.rows
        params = dict(domain="events.test", release="a" * 40, allow_upload=True,
                      max_photos=250, max_bytes=2**31, backup_until=None,
                      **hosted.rehearsal_schedule(timestamp(op.now - timedelta(minutes=5))))
        b = op.create("b", **params)
        op.change("publish", b["id"])
        upload(b, "blue")
        verify(b, "blue")
        sentinel = op.data / b["id"] / "tmp" / "sentinel"
        sentinel.write_bytes(b"safe")
        os.chown(sentinel, b["uid"], b["uid"])
        params.update(guest_until=timestamp(op.now + timedelta(seconds=55)),
                      final_until=timestamp(op.now + timedelta(seconds=65)))
        atomic = registry.atomic

        def interrupt(path, *args):
            atomic(path, *args)
            if path.name == "credentials.json":
                raise InterruptedError

        with patch.object(registry, "atomic", interrupt):
            try:
                op.create("a", **params)
                raise AssertionError("Creation did not stop")
            except InterruptedError:
                pass
        a, = [r for r in op.live() if r != b]
        return dict(a=a["id"], b=b["id"], params=params, stage=2)


def second_boot(state):
    with Operator().locked() as op:
        a, b = op.get(state["a"]), op.get(state["b"])
        assert a["state"] == "staged"
        before = pins(a)
        for _ in range(2):
            assert op.create("a", **state["params"]) == a and pins(a) == before
        verify(b, "blue")
        baseline = linux.CADDY.read_bytes()
        with patch.object(linux, "routes", return_value="invalid {\n"):
            try:
                op.system.proxy([a, b])
                raise AssertionError("Caddy accepted an invalid fragment")
            except RuntimeError:
                pass
        assert linux.CADDY.read_bytes() == baseline
        verify(b, "blue")
        with patch.object(op.system, "verify", side_effect=RuntimeError("probe failed")):
            try:
                op.change("publish", a["id"])
                raise AssertionError("Unexpected activation")
            except RuntimeError as error:
                assert str(error) == "probe failed"
        assert linux.CADDY.read_bytes() == baseline
        verify(b, "blue")
        op.reconcile()
        upload(a, "red")
        verify(a, "red")
        request(a, "/list", 403, **{"X-View-Pin": pins(b)["VIEW_PIN"]})
        request(a, "/list", 404, Host="unknown.events.test")
        systemctl("stop", f"photowall-{a['id']}.service")
        verify(b, "blue")
        op.reconcile()
        verify(a, "red")
        systemctl("stop", "caddy.service")
        op.reconcile()
        verify(a, "red")
        verify(b, "blue")
        print("PASS stopped worker and Caddy recovery")
        print("PASS HTTPS isolation, rollback, same-name uploads and both ZIPs")
        op.change("suspend", a["id"])
        assert linux.CADDY.read_bytes() == baseline
        op.change("rotate", a["id"])
        op.change("publish", a["id"])
        request(a, "/list", 403, **{"X-View-Pin": before["VIEW_PIN"]})
        op.change("close", a["id"])
        verify(a, "red", closed=True)
        verify(b, "blue")
        print("PASS suspend, rotate, early close and organizer export")
    time.sleep(max(0, utc(a["final_until"]).timestamp() - time.time() + 0.1))
    request(a, "/download", 410, **{"X-Admin-Pin": pins(a)["ADMIN_PIN"]})
    with Operator(dry=True).locked() as op:
        op.change("purge", a["id"])
        assert pins(a)
    with Operator().locked() as op:
        bad = op.data / a["id"] / "uploads" / "bad"
        bad.symlink_to(op.data / b["id"])
        try:
            op.change("purge", a["id"])
            raise AssertionError("Unsafe cleanup")
        except ValueError:
            pass
        assert bad.is_symlink()
        verify(b, "blue")
        bad.unlink()
        unlink = Path.unlink

        def interrupt(path):
            unlink(path)
            if path.parent.name == "uploads":
                raise InterruptedError

        with patch.object(Path, "unlink", interrupt):
            try:
                op.change("purge", a["id"])
                raise AssertionError("Deletion did not stop")
            except InterruptedError:
                pass
        verify(b, "blue")
        print("PASS timer-independent cutoff, safe refusal and interrupted purge")
    return dict(state, stage=3)


def third_boot(state):
    with Operator().locked() as op:
        a, b = state["a"], op.get(state["b"])
        assert "deleted_at" in op.get(a)
        for _ in range(2):
            op.change("purge", a)
            op.reconcile()
        assert not any(path.exists() for path in (*op.paths(a), hosted.RUN / a))
        assert not linux.lookup(linux.pwd.getpwnam, linux.username(a))
        assert not linux.lookup(linux.grp.getgrnam, linux.username(a))
        assert list(linux.UNITS.glob("photowall-*.service")) == [linux.UNITS / f"photowall-{b['id']}.service"]
        assert (op.data / b["id"] / "tmp" / "sentinel").read_bytes() == b"safe"
        verify(b, "blue")
        print("PASS two reboots, repeated retries, only B remains and sentinel survived")


def main():
    if not __debug__ or "pwtest=1" not in Path("/proc/cmdline").read_text().split():
        raise SystemExit("Use only in the disposable test VM")
    os.umask(0o077)
    if not CHECKPOINT.exists():
        state = first_boot()
        systemctl("enable", TIMER)
    else:
        state = json.loads(CHECKPOINT.read_text())
        for _ in range(45):
            result = subprocess.check_output(["systemctl", "show", "photowall-reconcile.service",
                                              "-p", "ExecMainStatus", "-p", "ExecMainExitTimestampMonotonic"])
            if b"TimestampMonotonic=0\n" not in result and b"ExecMainStatus=0\n" in result:
                break
            time.sleep(1)
        else:
            raise RuntimeError("Timer reconciliation failed")
        systemctl("stop", TIMER)
        if state["stage"] == 3:
            third_boot(state)
            systemctl("poweroff")
            return
        state = second_boot(state)
    CHECKPOINT.write_text(json.dumps(state))
    print("Rebooting disposable test VM")
    systemctl("reboot")


if __name__ == "__main__":
    main()
