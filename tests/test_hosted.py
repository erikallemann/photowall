import importlib.util
import io
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import zipfile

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


def credentials(event_id):
    return dict(id=event_id, VIEW_PIN=secrets.token_urlsafe(16), UPLOAD_PIN=secrets.token_urlsafe(16),
                ADMIN_PIN=secrets.token_urlsafe(16), SECRET_KEY=secrets.token_hex(32))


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
    data = credentials(event.id)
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
    event = hosted.Event(**{**registry(), "uid": os.geteuid()})
    for folder in hosted.SUBDIRS:
        (event.data_dir / folder).mkdir(parents=True, mode=0o700)
    event.data_dir.chmod(0o700)
    pins = hosted.Credentials(*(secrets.token_urlsafe(18) for _ in range(4)))
    monkeypatch.setattr(hosted, "read_event", lambda *args: event)
    monkeypatch.setattr(hosted, "load_event", lambda *args: (event, pins))
    monkeypatch.setattr(os, "environ", {"PHOTOWALL_MODE": "hosted", "ALLOW_UPLOAD": "1"})
    spec = importlib.util.spec_from_file_location("photowall", ROOT / "photowall.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.app.testing = True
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


def test_hosted_upload_and_export(worker, monkeypatch):
    monkeypatch.setattr(worker, "_now", lambda: 1800000000)
    client = worker.app.test_client()
    assert client.get("/readyz").status_code == 204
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
    assert item["cap"] == "Hälsning" and item["ts"] == 1800000000000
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
    assert all(not list((worker.DATA_DIR / folder).iterdir()) for folder in hosted.SUBDIRS)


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
        path.rmdir()
    path.symlink_to(tmp_path)
    assert client.get("/readyz").status_code == 503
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
