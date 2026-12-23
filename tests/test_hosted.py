import importlib.util
import io
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import zipfile
from dataclasses import replace

import pytest
from PIL import Image

if sys.platform != "linux":
    pytest.skip("Linux worker contract", allow_module_level=True)

import hosted
ROOT = Path(__file__).resolve().parents[1]


def registry():
    return dict(id=hosted.new_event_id(), uid=11001, hostname="alpha.events.example.com",
                release=secrets.token_hex(20), state="active", opens_at="2027-01-01T10:00:00Z",
                guest_until="2027-01-02T10:00:00Z", final_until="2027-01-03T10:00:00Z",
                max_photos=250, max_bytes=2**31)


@pytest.mark.parametrize("env", [
    {"PHOTOWALL_MODE": "hosted"},
    {"PHOTOWALL_MODE": "hostedd"},
    {"PHOTOWALL_EVENT_ID": "invalid"},
])
def test_bad_mode_never_creates_default_uploads(tmp_path, env):
    (tmp_path / "photowall.py").write_bytes((ROOT / "photowall.py").read_bytes())
    proc = subprocess.run([sys.executable, "-c", "import photowall"], env={**env, "PYTHONPATH": str(ROOT)},
                          cwd=tmp_path, capture_output=True)
    assert proc.returncode and b"ValueError" in proc.stderr
    assert not (tmp_path / "uploads").exists()


@pytest.mark.parametrize("bad_id", [None, "", "a" * 31, "A" * 32, "../outside", "0" * 32 + "/x"])
def test_validate_identity_before_lookup(monkeypatch, bad_id):
    monkeypatch.setattr(hosted, "_operator_json", lambda *args: pytest.fail("unexpected lookup"))
    with pytest.raises(ValueError):
        hosted.read_event(bad_id, 11001)


@pytest.mark.parametrize("change", [
    {"id": "../other"}, {"state": "suspended"}, {"uid": 11002}, {"max_bytes": True},
    {"max_photos": -1}, {"release": "../release"}, {"hostname": "*.example.com"},
    {"hostname": "a..com"}, {"opens_at": "2027-01-01"}, {"guest_until": "2027-01-03T10:00:00Z"},
    {"opens_at": "2027-01-02T10:00:00Z"}, {"final_until": "2027-01-01T10:00:00Z"},
    {"final_until": "2027-01-04T10:00:00"}, {"path": "/tmp"}, {"opens_at": 1},
])
def test_bad_registry_entry(monkeypatch, change):
    record = registry()
    monkeypatch.setattr(hosted, "_operator_json", lambda *args: {**record, **change})
    with pytest.raises(ValueError):
        hosted.read_event(record["id"], record["uid"])


def test_duplicate_registry_key():
    with pytest.raises(ValueError):
        json.loads('{"id": 0, "id": 1}', object_pairs_hook=hosted._unique_object)


@pytest.mark.parametrize("change", [
    {"ADMIN_PIN": "change-me"}, {"VIEW_PIN": ""}, {"UPLOAD_PIN": "123456789012"},
    {"ADMIN_PIN": "default-password"}, {"SECRET_KEY": "0" * 64}, {"id": "wrong"},
    {"VIEW_PIN": None}, {"SECRET_KEY": None}, "missing", "same pin", "same secret",
])
def test_bad_credentials(monkeypatch, change):
    event = hosted.Event(**registry())
    data = hosted.new_credentials(event.id)
    if change == "missing":
        del data["SECRET_KEY"]
    elif change == "same pin":
        data["ADMIN_PIN"] = data["VIEW_PIN"]
    elif change == "same secret":
        data["VIEW_PIN"] = data["SECRET_KEY"]
    else:
        data.update(change)
    monkeypatch.setattr(hosted, "_operator_json", lambda *args: data)
    with pytest.raises(ValueError):
        hosted._credentials(event)


@pytest.fixture()
def worker(tmp_path, monkeypatch):
    # Exercise the app using real storage. Operator ownership and UID checks run
    # separately in the disposable two-user Linux test.
    monkeypatch.setattr(hosted, "STATE", tmp_path)
    record = registry()
    keys = hosted.new_credentials(record["id"])
    monkeypatch.setattr(hosted, "_operator_json",
                        lambda path, uid: (keys if path.name == "credentials.json" else record).copy())
    event = replace(hosted.read_event(record["id"], record["uid"]), uid=os.geteuid())
    monkeypatch.setattr(hosted, "read_event", lambda *args: event)
    for folder in hosted.SUBDIRS:
        (event.data_dir / folder).mkdir(parents=True, mode=0o700)
    event.data_dir.chmod(0o700)
    pins = hosted._credentials(event)
    monkeypatch.setattr(hosted, "load_event", lambda *args: (event, pins))
    monkeypatch.setattr(os, "environ", {"PHOTOWALL_MODE": "hosted", "ALLOW_UPLOAD": "1"})
    spec = importlib.util.spec_from_file_location("photowall", ROOT / "photowall.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.app.config.update(TESTING=True, SERVER_NAME=event.hostname, PREFERRED_URL_SCHEME="https")
    module.keys = keys
    module.clock = event.opens_at.timestamp()
    monkeypatch.setattr(module, "_now", lambda: module.clock)
    try:
        yield module
    finally:
        module.STORE.close()


@pytest.fixture()
def client(worker):
    with worker.app.test_client() as client:
        assert client.post("/admin", data={"pin": worker.ADMIN_PIN}).status_code == 303
        yield client


def test_reject_second_writer(worker):
    with pytest.raises(BlockingIOError):
        hosted.EventStore(worker.EVENT)


def test_hosted_upload_and_export(worker):
    worker.clock += 60
    client = worker.app.test_client()
    assert client.get("/readyz", base_url="http://localhost").status_code == 204
    assert client.post("/enter", data={"pin": worker.VIEW_PIN}).status_code == 303
    for route in ("/", "/wall"):
        assert 'href="/download"' not in client.get(route).text
    assert client.get("/download").status_code == 403
    assert client.get("/download", headers={"X-View-Pin": worker.VIEW_PIN}).status_code == 403
    photo = io.BytesIO()
    Image.new("RGB", (1024, 800), "red").save(photo, format="JPEG")
    photo.seek(0)
    data = {"file": (io.BytesIO(photo.read()), "../../outside.jpg"), "caption": "Hälsning"}
    response = client.post("/upload", headers={"X-Upload-Pin": worker.UPLOAD_PIN}, data=data)
    assert response.status_code == 201
    item, = client.get("/list?sort=taken").json["items"]
    assert item["cap"] == "Hälsning" and item["ts"] == worker.clock * 1000
    assert "outside" not in item["name"]
    assert client.get(item["url"]).data == photo.getvalue()
    assert client.get(item["url"], headers={"Range": "bytes=0-4"}).data == photo.getvalue()[:5]
    assert len(client.get(item["url"] + "?size=tile").data) < len(photo.getvalue())
    with zipfile.ZipFile(io.BytesIO(client.get("/download", headers={"X-Admin-Pin": worker.ADMIN_PIN}).data)) as zf:
        assert zf.read(item["name"]) == photo.getvalue()
    assert client.post("/admin", data={"pin": worker.ADMIN_PIN}).status_code == 303
    assert 'href="/download"' in client.get("/admin").text
    assert client.get("/download").status_code == 200
    assert client.post("/delete", headers={"X-Admin-Pin": worker.ADMIN_PIN},
                       json={"name": item["name"]}).status_code == 204
    assert client.get(item["url"]).status_code == 404
    assert json.loads(worker.METADB_PATH.read_text()) == {}
    assert all(not list((worker.DATA_DIR / folder).iterdir()) for folder in ("uploads", "captions", "exports"))
    assert len(list((worker.DATA_DIR / "tmp").glob("admin-*"))) == 1


@pytest.mark.parametrize("kind", ["symlink", "fifo", "directory", "hardlink", "caption"])
def test_refuse_unsafe_media_during_use_and_cleanup(worker, client, tmp_path, kind):
    sentinel = tmp_path / "outside"
    sentinel.write_bytes(b"untouched")
    sentinel.chmod(0o600)
    path = worker.UPLOAD_DIR / "photo.jpg"
    if kind == "symlink":
        path.symlink_to(sentinel)
    elif kind == "directory":
        path.mkdir()
    elif kind == "fifo":
        os.mkfifo(path)
    elif kind == "hardlink":
        path.hardlink_to(sentinel)
    else:
        path.touch(mode=0o600)
        worker._caption_path(path.name).symlink_to(sentinel)
    if kind != "caption":
        for suffix in ("", "?size=tile"):
            assert client.get("/uploads/photo.jpg" + suffix).status_code == 503
    assert client.get("/list").status_code == 503
    assert client.get("/download").status_code == 503
    assert not list((worker.DATA_DIR / "exports").iterdir())
    assert client.post("/delete", headers={"X-Admin-Pin": worker.ADMIN_PIN},
                       json={"name": path.name}).status_code == 503
    assert path.exists() and sentinel.read_bytes() == b"untouched"


@pytest.mark.parametrize("target", ["uploads", "captions", "tmp", "exports", "metadata_index.json"])
def test_refuse_replaced_storage(worker, client, target, tmp_path):
    path = worker.DATA_DIR / target
    if path.exists():
        path.rename(tmp_path / "displaced")
    path.symlink_to(tmp_path)
    assert client.get("/readyz", base_url="http://localhost").status_code == 503
    assert client.get("/download").status_code == 503


def test_paths_stay_flat(worker, client):
    assert client.get("/list?dir=../other").status_code == 400
    assert client.get("/dirs?base=/").status_code == 400
    assert client.get("/uploads/../other.jpg").status_code == 404
    assert client.post("/delete", headers={"X-Admin-Pin": worker.ADMIN_PIN},
                       json={"name": "../other.jpg"}).status_code == 400
    with pytest.raises(hosted.UnsafeStorage):
        worker.STORE.remove("uploads", "../other.jpg")


def test_changed_registry_blocks_export_and_removal(worker, client, monkeypatch):
    photo = worker.UPLOAD_DIR / "photo.jpg"
    photo.touch(mode=0o600)
    monkeypatch.setattr(hosted, "read_event", lambda *args: hosted.Event(**registry()))
    assert client.get("/download").status_code == 503
    assert client.post("/delete", headers={"X-Admin-Pin": worker.ADMIN_PIN},
                       json={"name": photo.name}).status_code == 503
    assert photo.exists()


def photo_data():
    stream = io.BytesIO()
    Image.new("RGB", (4, 4), "blue").save(stream, "PNG")
    stream.seek(0)
    return {"file": (stream, "test.png"), "caption": "Summer"}


def private(response, status):
    assert response.status_code == status
    assert response.cache_control.private and response.cache_control.no_store


def csrf(client):
    with client.session_transaction() as session:
        return session["admin_csrf"]


def test_rehearsal_defaults_and_independent_credentials():
    start = "2027-01-01T10:00:00Z"
    assert hosted.rehearsal_schedule(start) == dict(opens_at=start, guest_until="2027-01-02T10:00:00Z",
                                                final_until="2027-01-03T10:00:00Z")
    assert hosted.rehearsal_schedule(start, 72)["final_until"] == "2027-01-05T10:00:00Z"
    with pytest.raises(ValueError):
        hosted.rehearsal_schedule(start, 0)
    first, second = [hosted.new_credentials(hosted.new_event_id()) for _ in range(2)]
    assert len(set(first.values()) | set(second.values())) == 10


@pytest.mark.parametrize("boundary", ["opens_at", "guest_until", "final_until"])
@pytest.mark.parametrize("offset", [-0.01, 0, 0.01])
def test_scheduled_access_with_new_and_existing_sessions(worker, boundary, offset):
    cutoff = getattr(worker.EVENT, boundary).timestamp()
    worker.clock = cutoff - 1
    existing = worker.app.test_client()
    viewer = worker.app.test_client()
    private(existing.post("/admin", data={"pin": worker.ADMIN_PIN}), 303)
    if boundary == "guest_until":
        private(viewer.post("/enter", data={"pin": worker.VIEW_PIN}), 303)
        token = viewer.post("/upload", headers={"X-Upload-Pin": worker.UPLOAD_PIN},
                            data=photo_data()).headers["X-Upload-CSRF-Token"]
    worker.clock = cutoff + offset
    before, after = {"opens_at": ("setup", "live"), "guest_until": ("live", "export"),
                     "final_until": ("export", "closed")}[boundary]
    period = before if offset < 0 else after
    live = period == "live"
    new = worker.app.test_client()
    private(new.get("/readyz", base_url="http://localhost"), 204)
    private(new.get("/readyz"), 404)
    private(new.post("/enter", data={"pin": worker.VIEW_PIN}), 303 if live else 410)
    private(new.get("/download"), 403 if live else 410)
    private(new.get("/admin"), 410 if period == "closed" else 200)
    private(new.post("/admin", data={"pin": worker.ADMIN_PIN}), 410 if period == "closed" else 303)
    if boundary == "guest_until":
        private(viewer.get("/list"), 200 if live else 410)
        private(viewer.post("/upload", headers={"X-Upload-CSRF-Token": token},
                            data=photo_data()), 201 if live else 410)
    for organizer in (existing, new):
        page = organizer.get("/admin")
        private(page, 410 if period == "closed" else 200)
        assert ("Test image" in page.text) == (period == "setup")
        assert ("admin.js" in page.text) == live
        assert ('href="/download"' in page.text) == (period in ("live", "export"))
        if not live:
            assert "/wall" not in page.text and "/list" not in page.text
        private(organizer.get("/download"), 200 if period in ("live", "export") else 410)
        for path in ("/", "/wall", "/slideshow", "/dirs", "/list"):
            private(organizer.get(path), 200 if live else 410)
        private(organizer.post("/admin/sign-out", data={"csrf": csrf(organizer) if period != "closed" else ""}),
                410 if period == "closed" else 303)
    script = worker.app.test_client()
    headers = {"X-Admin-Pin": worker.ADMIN_PIN, "X-View-Pin": worker.VIEW_PIN, "X-Upload-Pin": worker.UPLOAD_PIN}
    private(script.get("/download", headers=headers), 200 if period in ("live", "export") else 410)
    private(script.post("/upload", headers=headers, data=photo_data()), 201 if live else 410)
    private(script.post("/delete", headers=headers, json={"name": "missing.jpg"}), 404 if live else 410)
    private(script.post("/rescan", headers=headers), 200 if live else 410)
    private(script.post("/language", data={"language": "sv"}), 303 if live else 410)
    private(script.get("/static/wall.js"), 200 if live else 410)
    for asset in ("theme.js", "guest.css", "locked.css", "mark.svg"):
        private(script.get("/static/" + asset), 410 if period == "closed" else 200)


def test_every_route_requires_an_explicit_method_and_host(worker):
    worker.app.add_url_rule("/future", "future", lambda: "unexpected")
    client = worker.app.test_client()
    private(client.get("/future"), 404)
    for rule in worker.app.url_map.iter_rules():
        path = rule.rule.replace("<path:filename>", "image.jpg")
        for method in ("OPTIONS", "PUT", "TRACE", "DELETE", "PATCH"):
            private(client.open(path, method=method), 404)
    for headers in ({"Host": "bravo.events.example.com"}, {"Host": worker.EVENT.hostname + ":5000"},
                    {"Origin": "https://bravo.events.example.com"}, {"Origin": "null"},
                    {"Sec-Fetch-Site": "same-site"}):
        private(client.post("/admin", data={"pin": worker.ADMIN_PIN}, headers=headers), 403)
    private(client.get("/readyz", base_url="http://localhost", environ_overrides={"REMOTE_ADDR": "192.0.2.1"}), 404)
    private(client.get("/list", headers={"Sec-Fetch-Site": "same-site", "X-View-Pin": worker.VIEW_PIN}), 403)
    login = client.post("/enter?next=//other.example/", data={"pin": worker.VIEW_PIN},
                        headers={"Origin": "https://" + worker.EVENT.hostname})
    private(login, 303)
    assert login.location == "/wall"
    cookie = login.headers["Set-Cookie"]
    assert cookie.startswith("__Host-") and all(flag in cookie for flag in ("Secure", "HttpOnly", "SameSite=Strict", "Path=/"))
    assert "Domain=" not in cookie


def test_media_policy_includes_gps_originals_and_protects_all_variants(worker):
    path = worker.UPLOAD_DIR / "original.jpg"
    exif = Image.Exif()
    exif[34853] = {1: "N", 2: (59, 20, 0)}
    Image.new("RGB", (24, 24), "green").save(path, exif=exif)
    path.chmod(0o600)
    guest = worker.app.test_client()
    worker.clock = worker.EVENT.guest_until.timestamp() - 1
    private(guest.post("/enter", json={"pin": worker.VIEW_PIN}), 303)
    assert "GPS" in guest.get("/").text
    assert "slideshow.js" in guest.get("/slideshow").text
    for route in ("/", "/wall", "/slideshow", "/dirs", "/list", "/admin"):
        assert str(worker.DATA_DIR) not in guest.get(route).text
    item, = guest.get("/list").json["items"]
    for suffix in ("?v=1", "?v=1&size=tile", ""):
        source = item["url"] + suffix
        photo = guest.get(source)
        private(photo, 200)
        assert photo.data == path.read_bytes()
        assert Image.open(io.BytesIO(photo.data)).getexif().get_ifd(34853)[1] == "N"
        for headers, status in (({}, 200), ({"Range": "bytes=0-4"}, 206),
                                ({"If-None-Match": photo.headers["ETag"]}, 304)):
            private(guest.get(source, headers=headers), status)
            private(worker.app.test_client().get(source, headers=headers), 403)
            worker.clock += 1
            for method in (guest.head, guest.get):
                private(method(source, headers={**headers, "X-View-Pin": worker.VIEW_PIN}), 410)
            worker.clock -= 1


def test_upload_session_and_organizer_writes_require_csrf(worker, client):
    private(client.post("/upload", data=photo_data()), 403)
    upload = client.post("/upload", data=photo_data(), headers={"X-Upload-Pin": worker.UPLOAD_PIN})
    private(upload, 201)
    token = upload.headers["X-Upload-CSRF-Token"]
    for headers in ({}, {"X-Upload-CSRF-Token": "invalid"}, {"X-Admin-Pin": worker.ADMIN_PIN}):
        private(client.post("/upload", data=photo_data(), headers=headers), 403)
    private(client.post("/upload", data=photo_data(), headers={"X-Upload-CSRF-Token": token}), 201)
    name = client.get("/list").json["items"][0]["name"]
    for path in ("/delete", "/rescan"):
        for headers in ({}, {"X-CSRF-Token": token}, {"X-CSRF-Token": csrf(client), "Origin": "https://other.example"}):
            private(client.post(path, headers=headers, json={"name": name}), 403)
    private(client.post("/rescan", headers={"X-CSRF-Token": csrf(client)}), 200)
    private(client.post("/delete", headers={"X-CSRF-Token": csrf(client)}, json={"name": name}), 204)
    private(client.post("/admin/sign-out"), 403)
    cookie = client.get_cookie("__Host-photowall", domain=worker.EVENT.hostname)
    private(client.post("/admin/sign-out", data={"csrf": csrf(client)}), 303)
    client.set_cookie(cookie.key, cookie.value, domain=worker.EVENT.hostname)
    private(client.get("/download"), 403)
    private(client.get("/list"), 403)


@pytest.mark.parametrize("key", ["VIEW_PIN", "UPLOAD_PIN", "ADMIN_PIN", "SECRET_KEY"])
def test_rotation_blocks_running_worker_and_invalidates_replayed_sessions(worker, client, key, monkeypatch):
    private(client.post("/enter", data={"pin": worker.VIEW_PIN}), 303)
    response = client.post("/upload", data=photo_data(), headers={"X-Upload-Pin": worker.UPLOAD_PIN})
    token = response.headers["X-Upload-CSRF-Token"]
    worker.keys[key] = hosted.new_credentials(worker.EVENT.id)[key]
    private(client.get("/list"), 503)
    private(client.get("/download"), 503)
    new = hosted._credentials(worker.EVENT)
    monkeypatch.setattr(worker, "credentials", new)
    monkeypatch.setattr(worker.app, "secret_key", new.signing_key)
    private(client.get("/list"), 403)
    private(client.get("/download"), 403)
    private(client.post("/upload", data=photo_data(), headers={"X-Upload-CSRF-Token": token}), 403)


def test_session_ages_are_independent(worker, client):
    private(client.post("/enter", data={"pin": worker.VIEW_PIN}), 303)
    worker.clock += 10
    response = client.post("/upload", data=photo_data(), headers={"X-Upload-Pin": worker.UPLOAD_PIN})
    token = response.headers["X-Upload-CSRF-Token"]
    worker.clock += worker.HOSTED_SESSION_SECONDS - 10
    private(client.get("/list"), 403)
    private(client.get("/download"), 403)
    private(client.post("/upload", data=photo_data(), headers={"X-Upload-CSRF-Token": token}), 201)
    worker.clock += 10
    private(client.post("/upload", data=photo_data(), headers={"X-Upload-CSRF-Token": token}), 403)


def test_organizer_reauthentication_retires_previous_cookie(worker, client):
    domain = worker.EVENT.hostname
    old = client.get_cookie("__Host-photowall", domain=domain)
    private(client.post("/admin", data={"pin": worker.ADMIN_PIN}), 303)
    private(client.get("/download"), 200)
    private(client.post("/admin/sign-out", data={"csrf": csrf(client)}), 303)
    client.set_cookie(old.key, old.value, domain=domain)
    private(client.get("/download"), 403)


def test_suspension_denies_all_public_routes_without_a_timer(worker, client, monkeypatch):
    monkeypatch.setattr(hosted, "read_event", lambda *args: replace(worker.EVENT, state="suspended"))
    for route in ("/", "/list", "/admin", "/download", "/static/guest.css"):
        private(client.get(route), 503)
    private(client.post("/upload", headers={"X-Upload-Pin": worker.UPLOAD_PIN}, data=photo_data()), 503)
    private(client.get("/readyz", base_url="http://localhost"), 204)


def test_unauthorized_requests_do_not_parse_files_or_build_archives(worker, monkeypatch):
    client = worker.app.test_client()
    monkeypatch.setattr(worker.HostedRequest, "_load_form_data", lambda *args: pytest.fail("parsed upload"))
    monkeypatch.setattr(worker, "_build_zip", lambda *args: pytest.fail("built ZIP"))
    private(client.get("/download"), 403)
    private(client.post("/upload", data=photo_data()), 403)
    worker.clock = worker.EVENT.guest_until.timestamp()
    private(client.post("/upload", data=photo_data(), headers={"X-Upload-Pin": worker.UPLOAD_PIN}), 410)
    worker.clock -= 1
    monkeypatch.setattr(worker, "ALLOW_UPLOAD", False)
    private(client.post("/upload", data=photo_data(), headers={"X-Upload-Pin": worker.UPLOAD_PIN}), 403)
    assert str(worker.DATA_DIR) not in client.get("/", headers={"X-View-Pin": worker.VIEW_PIN}).text
    worker.clock = worker.EVENT.final_until.timestamp()
    private(client.get("/download", headers={"X-Admin-Pin": worker.ADMIN_PIN}), 410)
    private(client.post("/upload", data=photo_data(), headers={"X-Upload-Pin": worker.UPLOAD_PIN}), 410)


def test_deadline_after_staging_removes_caption_and_temporary_file(worker, monkeypatch):
    client = worker.app.test_client()
    original = worker._recheck_hosted_access

    def advance_after_caption():
        if worker.STORE.names("captions"):
            worker.clock = worker.EVENT.guest_until.timestamp()
        original()

    monkeypatch.setattr(worker, "_recheck_hosted_access", advance_after_caption)
    private(client.post("/upload", data=photo_data(), headers={"X-Upload-Pin": worker.UPLOAD_PIN}), 410)
    assert all(not worker.STORE.names(folder) for folder in hosted.SUBDIRS)
    assert not worker.METADB_PATH.exists()


def test_final_cutoff_during_archive_build(worker, client, monkeypatch):
    worker.clock = worker.EVENT.final_until.timestamp() - 1

    def finish_too_late(target):
        target.write(b"private")
        worker.clock += 1

    monkeypatch.setattr(worker, "_build_zip", finish_too_late)
    response = client.get("/download", headers={"X-Admin-Pin": worker.ADMIN_PIN})
    private(response, 410)
    assert b"private" not in response.data
    assert not worker.STORE.names("exports")


@pytest.mark.parametrize("path", ["/uploads/photo.jpg", "/download"])
def test_outstanding_transfers_stop_at_cutoff(worker, path):
    with worker.STORE.open("uploads", "photo.jpg", "xb") as file:
        file.write(os.urandom(64000))
    client = worker.app.test_client()
    worker.clock = (worker.EVENT.final_until if path == "/download" else worker.EVENT.guest_until).timestamp() - 1
    response = client.get(path, buffered=False, headers={"X-View-Pin": worker.VIEW_PIN, "X-Admin-Pin": worker.ADMIN_PIN})
    private(response, 200)
    iterator = iter(response.response)
    assert 0 < len(next(iterator)) < response.content_length
    worker.clock += 1
    assert list(iterator) == []
    response.close()


@pytest.mark.parametrize("role,path", [("view", "/list"), ("admin", "/download"), ("upload", "/upload")])
def test_pin_throttle_includes_headers_and_forms(worker, role, path):
    worker.pin_failures[role] = hosted.MinuteLimit(2)
    client = worker.app.test_client()
    method = client.post if role == "upload" else client.get
    header = f"X-{role}-Pin"
    for _ in range(2):
        private(method(path, headers={header: "wrong"}), 403)
    private(method(path, headers={header: "wrong"}), 429)
    if role != "upload":
        private(client.post("/enter" if role == "view" else "/admin", data={"pin": "wrong"}), 429)
    worker.clock += 60
    private(method(path, headers={header: "wrong"}), 403)


def test_upload_limit_includes_pin_and_session(worker):
    worker.upload_limit = hosted.MinuteLimit(1)
    client = worker.app.test_client()
    response = client.post("/upload", data=photo_data(), headers={"X-Upload-Pin": worker.UPLOAD_PIN})
    headers = {"X-Upload-CSRF-Token": response.headers["X-Upload-CSRF-Token"]}
    private(client.post("/upload", data=photo_data(), headers=headers), 429)
    worker.clock += 60
    private(client.post("/upload", data=photo_data(), headers=headers), 201)
