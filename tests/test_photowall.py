import errno
import io
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import time
import zlib
from html import escape, unescape
from html.parser import HTMLParser
from http.client import HTTPConnection
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import unquote
import zipfile

import pytest
from PIL import Image
from werkzeug.datastructures import FileStorage

import photowall


ADMIN_HEADERS = {"X-Admin-Pin": "moderator"}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    metadb_path = tmp_path / "metadata_index.json"

    monkeypatch.setattr(photowall, "DATA_DIR", tmp_path)
    monkeypatch.setattr(photowall, "UPLOAD_DIR", upload_dir)
    monkeypatch.setattr(photowall, "PHOTO_DIR", upload_dir)
    monkeypatch.setattr(photowall, "PHOTO_READONLY", False)
    monkeypatch.setattr(photowall, "PHOTO_RECURSIVE", False)
    monkeypatch.setattr(photowall, "PHOTO_SCAN_TTL", 0)
    monkeypatch.setattr(photowall, "ALLOW_UPLOAD", False)
    monkeypatch.setattr(photowall, "UPLOAD_PIN", "")
    monkeypatch.setattr(photowall, "ADMIN_PIN", ADMIN_HEADERS["X-Admin-Pin"])
    monkeypatch.setattr(photowall, "VIEW_PIN", "")
    monkeypatch.setattr(photowall, "EVENT_EXPIRES_AT", None)
    monkeypatch.setattr(photowall, "METADB_PATH", metadb_path)
    monkeypatch.setattr(photowall, "_metadb", {})
    monkeypatch.setattr(photowall, "_scan_cache", {})

    photowall.app.config.update(TESTING=True)
    with photowall.app.test_client() as test_client:
        yield test_client


def _small_jpeg_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (2, 2), color=(255, 0, 0)).save(buf, format="JPEG")
    return buf.getvalue()


def _seed_image(name: str, data: bytes | None = None) -> None:
    (photowall.UPLOAD_DIR / name).write_bytes(data or _small_jpeg_bytes())


def test_home_wall_and_slideshow_render(client):
    assert client.get("/").status_code == 200
    assert client.get("/wall").status_code == 200
    assert client.get("/slideshow").status_code == 200


@pytest.mark.parametrize("path", ["/", "/wall?sort=taken&order=asc", "/admin"])
def test_guest_navigation_groups_presentation_modes_and_organizer(client, monkeypatch, path):
    monkeypatch.setattr(photowall, "ALLOW_UPLOAD", True)
    monkeypatch.setattr(photowall, "DEFAULT_UI_LANGUAGE", "en")
    if path == "/admin":
        client.post("/admin", data={"pin": "moderator"})
    html = client.get(path).get_data(as_text=True)
    nav = re.search(r'<nav class="view-nav"[^>]*>(.*?)</nav>', html, re.DOTALL).group(1)
    if path.startswith("/wall"):
        assert 'aria-label="Add photos" href="/"' in nav
    else:
        assert 'href="/wall"' in nav
    present = re.search(r'<details class="menu present">(.*?)</details>', nav, re.DOTALL).group(1)
    assert 'href="/wall?display=1"' in present and "The latest 12 photos together" in present
    assert 'href="/slideshow"' in present and "One photo at a time" in present
    more = re.search(r'<details class="menu more">(.*?)</details>', nav, re.DOTALL).group(1)
    assert 'href="/admin"' in more
    assert "data-theme-toggle" in more and 'action="/language' in more
    assert ('href="/admin" aria-current="page"' in more) == (path == "/admin")


@pytest.mark.parametrize("path", ["/slideshow?interval=8&shuffle=1", "/wall?display=1"])
def test_presentation_switch_preserves_current_view_and_settings(client, path):
    html = client.get(path).get_data(as_text=True)
    modes = re.search(r'<div class="modes"[^>]*>(.*?)</div>', html, re.DOTALL).group(1)
    assert modes.count('aria-current="page"') == 1
    assert f'href="{path}" aria-current="page"' in unescape(modes)
    other = "/slideshow" if path.startswith("/wall") else "/wall?display=1"
    assert f'href="{other}"' in modes
    assert 'href="/wall"' in html
    assert html.count('id="fullscreen"') == 1


def test_closed_uploads_keep_gallery_navigation_without_upload_action(client):
    assert 'href="/wall"' in client.get("/").get_data(as_text=True)
    wall = client.get("/wall").get_data(as_text=True)
    assert 'aria-label="Add photos"' not in wall
    assert 'class="wordmark" href="/"' in wall


@pytest.mark.parametrize(
    ("path", "display_markup"),
    [
        ("/wall?display=1", 'class="projector"'),
        ("/slideshow?interval=8", 'id="slide"'),
    ],
)
def test_view_pin_preserves_requested_display(client, monkeypatch, path, display_markup):
    monkeypatch.setattr(photowall, "VIEW_PIN", "viewer")
    locked = client.get(path).get_data(as_text=True)
    assert display_markup not in locked
    form = re.search(r'<form\b[^>]*\baction="(/enter[^"]*)"', locked)
    assert form

    signed_in = client.post(form.group(1), data={"pin": "viewer"}, follow_redirects=True)
    assert signed_in.status_code == 200
    assert signed_in.request.full_path.removesuffix("?") == path
    assert display_markup in signed_in.get_data(as_text=True)


def test_language_toggle_preserves_display_query_and_view_access(client, monkeypatch):
    monkeypatch.setattr(photowall, "DEFAULT_UI_LANGUAGE", "en")
    monkeypatch.setattr(photowall, "VIEW_PIN", "viewer")
    path = "/slideshow?interval=8&shuffle=1"
    locked = client.get(path).get_data(as_text=True)
    form = re.search(r'<form\b[^>]*\baction="(/language[^"]*)"', locked)
    assert form
    switched = client.post(
        unescape(form.group(1)), data={"language": "sv"}, follow_redirects=True
    )
    assert switched.request.full_path == path
    assert switched.headers["Content-Language"] == "sv"
    assert switched.vary == {"Cookie", "X-View-Pin"}
    assert switched.headers["Cache-Control"] == "private, no-store"
    assert '<html lang="sv">' in switched.get_data(as_text=True)
    assert "Privat galleri" in switched.get_data(as_text=True)
    assert client.get("/list").status_code == 403

    client.post("/enter", data={"pin": "viewer"})
    assert "Bildspel" in client.get(path).get_data(as_text=True)
    changed_back = client.post("/language", query_string={"next": path}, data={"language": "en"})
    assert changed_back.status_code == 303
    assert changed_back.headers["Location"] == path
    assert client.get("/list").status_code == 200
    assert client.get(path).headers["Content-Language"] == "en"


def test_language_default_and_swedish_archive(client, monkeypatch):
    monkeypatch.setattr(photowall, "DEFAULT_UI_LANGUAGE", "sv")
    assert "Uppladdningen är stängd" in client.get("/").get_data(as_text=True)
    assert "Logga in som arrangör" in client.get("/admin").get_data(as_text=True)
    archive_response = client.get("/download", headers=ADMIN_HEADERS)
    with zipfile.ZipFile(io.BytesIO(archive_response.get_data())) as archive:
        gallery = archive.read("index.html").decode("utf-8")
    assert '<html lang="sv">' in gallery
    assert "Evenemangsfoton" in gallery
    assert archive_response.vary == {"Cookie", "X-Admin-Pin"}


def test_moderated_photo_disappears_from_media_list_and_new_zip(client, monkeypatch):
    monkeypatch.setattr(photowall, "VIEW_PIN", "viewer")
    monkeypatch.setattr(photowall, "ADMIN_PIN", "moderator")
    monkeypatch.setattr(photowall, "PHOTO_SCAN_TTL", 30)
    _seed_image("remove.jpg")
    _seed_image("keep.jpg")
    client.post("/enter", data={"pin": "viewer"})
    before = client.get("/list").get_json()["items"]
    assert {photo["name"] for photo in before} == {"remove.jpg", "keep.jpg"}

    rejected = client.post("/delete", json={"name": "remove.jpg"}, headers={"X-Admin-Pin": "viewer"})
    assert rejected.status_code == 403
    assert client.get("/uploads/remove.jpg").status_code == 200
    removed = client.post("/delete", json={"name": "remove.jpg"}, headers={"X-Admin-Pin": "moderator"})
    assert removed.status_code == 204

    assert client.get("/uploads/remove.jpg").status_code == 404
    assert [photo["name"] for photo in client.get("/list").get_json()["items"]] == ["keep.jpg"]
    with zipfile.ZipFile(io.BytesIO(client.get("/download").get_data())) as archive:
        assert set(archive.namelist()) == {"keep.jpg", "index.html"}


def test_admin_sign_in_unlocks_view_delete_and_export_with_one_pin(client, monkeypatch):
    monkeypatch.setattr(photowall, "VIEW_PIN", "viewer")
    _seed_image("sample.jpg")
    locked = client.get("/admin")
    assert locked.status_code == 200
    assert "Organizer sign-in" in locked.get_data(as_text=True)
    assert locked.cache_control.private and locked.cache_control.no_store
    assert client.post("/admin", data={"pin": "viewer"}).status_code == 403
    assert client.get("/list").status_code == 403
    assert client.get("/download", headers={"X-View-Pin": "viewer"}).status_code == 200
    assert client.get("/download", headers=ADMIN_HEADERS).status_code == 200
    assert client.post("/admin", data={"pin": "moderator"}).status_code == 303

    page = client.get("/admin").get_data(as_text=True)
    assert 'href="/download"' in page
    assert client.get("/list").status_code == 200
    assert client.get("/uploads/sample.jpg").status_code == 200
    assert client.get("/download").status_code == 200
    assert client.post("/delete", json={"name": "sample.jpg"}).status_code == 403
    assert client.post("/admin/sign-out").status_code == 403
    with client.session_transaction() as session:
        csrf = session["admin_csrf"]
        assert "view_ok" not in session
    assert client.post("/delete", json={"name": "sample.jpg"}, headers={"X-CSRF-Token": csrf}).status_code == 204
    assert client.post("/admin/sign-out", data={"csrf": csrf}).status_code == 303
    assert client.get("/download").status_code == 403
    assert client.get("/list").status_code == 403


def test_admin_access_is_unavailable_without_admin_pin(client, monkeypatch):
    monkeypatch.setattr(photowall, "VIEW_PIN", "viewer")
    monkeypatch.setattr(photowall, "ADMIN_PIN", "")
    assert 'href="/admin"' not in client.get("/", headers={"X-View-Pin": "viewer"}).text
    assert client.get("/admin").status_code == 403
    assert client.get("/download", headers=ADMIN_HEADERS).status_code == 403


def test_rotating_admin_pin_revokes_existing_admin_session(client, monkeypatch):
    monkeypatch.setattr(photowall, "VIEW_PIN", "viewer")
    assert client.post("/admin", data={"pin": "moderator"}).status_code == 303
    monkeypatch.setattr(photowall, "ADMIN_PIN", "new-moderator")
    assert client.get("/download").status_code == 403
    assert "Organizer sign-in" in client.get("/admin").get_data(as_text=True)


def test_admin_session_uses_secure_cookie_in_https_and_expires(client, monkeypatch):
    monkeypatch.setattr(photowall, "VIEW_PIN", "viewer")
    monkeypatch.setitem(photowall.app.config, "SESSION_COOKIE_SECURE", True)
    now = int(time.time())
    monkeypatch.setattr(photowall, "time", SimpleNamespace(time=lambda: now, strftime=time.strftime))
    https = "https://localhost"
    signed_in = client.post("/admin", data={"pin": "moderator"}, base_url=https)
    assert signed_in.status_code == 303
    cookie = signed_in.headers["Set-Cookie"]
    assert all(flag in cookie for flag in ("Secure", "HttpOnly", "SameSite=Lax"))
    assert "moderator" not in cookie
    assert client.get("/download", base_url=https).status_code == 200

    now += photowall.ADMIN_SESSION_SECONDS
    expired = client.get("/download", base_url=https)
    assert expired.status_code == 403
    assert expired.cache_control.private and expired.cache_control.no_store


def test_language_preference_rejects_unknown_language_and_external_redirect(client):
    assert client.post("/language", data={"language": "other"}).status_code == 400
    switched = client.post("/language?next=//external.example", data={"language": "sv"})
    assert switched.status_code == 303
    assert switched.headers["Location"] == "/wall"


def test_readiness_probes_event_storage(client, monkeypatch, tmp_path):
    monkeypatch.setattr(photowall, "VIEW_PIN", "viewer")
    monkeypatch.setattr(photowall, "EVENT_EXPIRES_AT", 0)
    ready = client.get("/readyz")
    assert ready.status_code == 204
    assert ready.headers["Cache-Control"] == "no-store"
    assert list(tmp_path.iterdir()) == [photowall.UPLOAD_DIR]
    assert list(photowall.UPLOAD_DIR.iterdir()) == []

    monkeypatch.setattr(photowall, "PHOTO_DIR", tmp_path / "missing")
    unavailable = client.get("/readyz")
    assert unavailable.status_code == 503
    assert unavailable.headers["Cache-Control"] == "no-store"


def test_readiness_checks_existing_caption_storage(upload_client, tmp_path):
    (tmp_path / "captions").write_text("not a directory")
    assert upload_client.get("/readyz").status_code == 503


def test_public_photo_keeps_immutable_cache(client):
    _seed_image("public.jpg")
    response = client.get("/uploads/public.jpg")
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "public, max-age=604800, immutable"


def test_tile_thumbnail_follows_original_access_orientation_and_replacement(client, monkeypatch):
    monkeypatch.setattr(photowall, "VIEW_PIN", "viewer")
    path = photowall.UPLOAD_DIR / "portrait.jpg"
    exif = Image.Exif()
    exif[274] = 6
    Image.new("RGB", (1600, 1000), "red").save(path, exif=exif)
    original = path.read_bytes()
    url = "/uploads/portrait.jpg?v=123"
    tile = url + "&size=tile"
    headers = {"X-View-Pin": "viewer"}

    assert client.get(tile).status_code == 403
    preview = client.get(tile, headers=headers)
    assert preview.status_code == 200
    assert len(preview.data) < len(original)
    assert preview.headers["Cache-Control"] == "private, no-store"
    with Image.open(io.BytesIO(preview.data)) as image:
        assert image.size == (400, 640)
    assert client.get(url, headers=headers).data == original

    Image.new("RGB", (1600, 1000), "blue").save(path)
    replacement = client.get(tile, headers=headers)
    with Image.open(io.BytesIO(replacement.data)) as image:
        assert image.size == (640, 400)
        assert image.getpixel((0, 0))[2] > 200

    assert client.post("/delete", json={"name": path.name}, headers=ADMIN_HEADERS).status_code == 204
    assert client.get(tile, headers=headers).status_code == 404


def test_tile_thumbnail_preserves_transparent_and_animated_originals(client):
    transparent = photowall.UPLOAD_DIR / "transparent.png"
    animated = photowall.UPLOAD_DIR / "animated.gif"
    Image.new("RGBA", (800, 600), (0, 0, 0, 0)).save(transparent)
    Image.new("RGB", (800, 600), "red").save(
        animated, save_all=True, append_images=[Image.new("RGB", (800, 600), "blue")], duration=100,
    )
    for path in (transparent, animated):
        assert client.get(f"/uploads/{path.name}?size=tile").data == path.read_bytes()


@pytest.mark.parametrize("library_mode", [False, True])
def test_private_photo_access_including_range_and_revalidation(client, monkeypatch, tmp_path, library_mode):
    monkeypatch.setattr(photowall, "VIEW_PIN", "viewer")
    photo = _small_jpeg_bytes()
    if library_mode:
        library = tmp_path / "library"
        folder = library / "folder"
        folder.mkdir(parents=True)
        (folder / "private.jpg").write_bytes(photo)
        monkeypatch.setattr(photowall, "PHOTO_DIR", library)
        monkeypatch.setattr(photowall, "PHOTO_READONLY", True)
        url = "/uploads/folder/private.jpg"
    else:
        _seed_image("private.jpg", photo)
        url = "/uploads/private.jpg"

    view_header = {"X-View-Pin": "viewer"}
    original = client.get(url, headers=view_header)
    assert original.status_code == 200
    assert original.data == photo
    assert original.headers["Cache-Control"] == "private, no-store"
    assert {"Cookie", "X-View-Pin"} <= set(original.vary)

    cache_headers = {"If-None-Match": original.headers["ETag"]}
    range_headers = {"Range": "bytes=0-3"}
    for headers in ({}, {"X-View-Pin": "wrong"}, cache_headers, range_headers):
        denied = client.get(url, headers=headers)
        assert denied.status_code == 403
        assert denied.headers["Cache-Control"] == "private, no-store"
        assert denied.data == b"Forbidden"
    assert client.head(url).status_code == 403

    assert client.post("/enter", data={"pin": "viewer"}).status_code == 303
    assert client.get(url + "?v=123").data == photo
    for headers, status, expected_bytes in ((cache_headers, 304, b""), (range_headers, 206, photo[:4])):
        response = client.get(url, headers=headers)
        assert response.status_code == status
        assert response.headers["Cache-Control"] == "private, no-store"
        assert response.data == expected_bytes


def test_authorized_upload_stops_at_event_deadline(client, monkeypatch):
    monkeypatch.setattr(photowall, "VIEW_PIN", "viewer")
    monkeypatch.setattr(photowall, "UPLOAD_PIN", "uploader")
    monkeypatch.setattr(photowall, "ALLOW_UPLOAD", True)
    monkeypatch.setattr(photowall, "EVENT_EXPIRES_AT", 1234)
    monkeypatch.setattr(photowall, "_now", lambda: 1234)
    response = client.post("/upload", headers={"X-Upload-Pin": "uploader"},
                           data={"file": (io.BytesIO(_small_jpeg_bytes()), "late.jpg")})
    assert response.status_code == 410
    assert not list(photowall.UPLOAD_DIR.iterdir())


def test_viewer_access_ends_at_event_deadline(client, monkeypatch):
    monkeypatch.setattr(photowall, "VIEW_PIN", "viewer")
    deadline = time.time() + 60
    now = deadline - 1
    monkeypatch.setattr(photowall, "EVENT_EXPIRES_AT", deadline)
    monkeypatch.setattr(photowall, "time", SimpleNamespace(time=lambda: now, strftime=time.strftime))
    _seed_image("event.jpg")

    denied_zip = client.get("/download")
    assert denied_zip.status_code == 403
    assert denied_zip.headers["Cache-Control"] == "private, no-store"
    assert client.post("/enter", data={"pin": "viewer"}).status_code == 303
    for page, script in (("/wall", "wall.js"), ("/slideshow", "slideshow.js")):
        response = client.get(page)
        assert response.status_code == 200
        assert f"/static/{script}" in response.get_data(as_text=True)
    listing = client.get("/list")
    assert listing.headers["Cache-Control"] == "no-store"
    item = listing.json["items"][0]
    original = client.get(item["url"])
    tile_url = f"{item['url']}?v={item['ts']}&size=tile"
    assert original.status_code == 200
    assert client.get(tile_url).data == original.data
    archive = client.get("/download")
    assert archive.status_code == 200
    assert archive.headers["Cache-Control"] == "private, no-store"

    now = deadline
    with photowall.app.test_client() as guest:
        for viewer in (client, guest):
            for path in ("/", "/wall", "/slideshow", "/dirs", "/list", "/download", item["url"], tile_url):
                expired = viewer.get(path)
                assert expired.status_code == 410
                assert expired.cache_control.no_store
                assert expired.data == b"Event has expired."
        for headers in (
            {"X-View-Pin": "viewer", "If-None-Match": original.headers["ETag"]},
            {"X-View-Pin": "viewer", "Range": "bytes=0-3"},
        ):
            assert guest.get(tile_url, headers=headers).status_code == 410
        assert guest.post("/enter", data={"pin": "viewer"}).status_code == 410
    assert (photowall.UPLOAD_DIR / "event.jpg").exists()


@pytest.mark.parametrize(
    ("path", "title", "css_path"),
    [
        ("/", "Upload Photos", "/static/upload_disabled.css"),
        ("/wall", "Gallery", "/static/wall.css"),
        ("/slideshow", "Slideshow", "/static/slideshow.css"),
        ("/admin", "Admin Photowall", "/static/admin.css"),
    ],
)
def test_pages_render_expected_html_and_css_links(client, path, title, css_path):
    if path == "/admin":
        client.post("/admin", data={"pin": "moderator"})
    response = client.get(path)

    assert response.status_code == 200
    assert response.mimetype == "text/html"
    html = response.get_data(as_text=True)
    assert f"<title>{title}</title>" in html
    assert f'href="{css_path}"' in html


@pytest.mark.parametrize(
    "css_path",
    [
        "/static/wall.css",
        "/static/upload_form.css",
        "/static/admin.css",
        "/static/slideshow.css",
        "/static/upload_disabled.css",
        "/static/locked.css",
    ],
)
def test_extracted_css_files_are_served(client, css_path):
    response = client.get(css_path)

    assert response.status_code == 200
    assert response.mimetype == "text/css"
    assert response.get_data(as_text=True).strip()


def test_upload_enabled_home_page_links_upload_form_css(client, monkeypatch):
    monkeypatch.setattr(photowall, "ALLOW_UPLOAD", True)

    response = client.get("/")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert '<form id="uploadForm"' in html
    assert 'accept="image/jpeg,image/png,image/gif,image/webp,.jpg,.jpeg,.png,.gif,.webp"' in html
    assert f'data-max-bytes="{photowall.MAX_BYTES}"' in html
    assert 'href="/static/upload_form.css"' in html
    assert 'src="/static/upload_form.js"' in html


def test_admin_page_links_admin_javascript(client):
    client.post("/admin", data={"pin": "moderator"})
    response = client.get("/admin")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert 'src="/static/admin.js"' in html


def test_slideshow_page_links_slideshow_javascript(client):
    response = client.get("/slideshow")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert 'src="/static/slideshow.js"' in html


def test_wall_page_links_wall_javascript(client):
    response = client.get("/wall")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert 'src="/static/wall.js"' in html


def test_upload_form_javascript_is_served(client):
    response = client.get("/static/upload_form.js")

    assert response.status_code == 200
    assert response.mimetype in {"application/javascript", "text/javascript"}
    js = response.get_data(as_text=True)
    assert "fetch('/upload'" in js
    assert "X-Upload-Pin" in js
    assert "Upload successful!" in js


def test_admin_javascript_is_served(client):
    response = client.get("/static/admin.js")

    assert response.status_code == 200
    assert response.mimetype in {"application/javascript", "text/javascript"}
    js = response.get_data(as_text=True)
    assert "/list" in js
    assert "/delete" in js
    assert "X-CSRF-Token" in js


def test_slideshow_javascript_is_served(client):
    response = client.get("/static/slideshow.js")

    assert response.status_code == 200
    assert response.mimetype in {"application/javascript", "text/javascript"}
    js = response.get_data(as_text=True)
    assert "/list" in js
    assert "setInterval" in js
    assert "next" in js
    assert "prev" in js


def test_wall_javascript_is_served(client):
    response = client.get("/static/wall.js")

    assert response.status_code == 200
    assert response.mimetype in {"application/javascript", "text/javascript"}
    js = response.get_data(as_text=True)
    assert "/list" in js
    assert "/dirs" in js
    assert "localStorage" in js
    assert "refresh" in js
    assert "viewer" in js
    assert "next" in js
    assert "prev" in js


def test_locked_view_page_links_locked_css(client, monkeypatch):
    monkeypatch.setattr(photowall, "VIEW_PIN", "secret")

    response = client.get("/wall")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "Private gallery" in html
    assert 'href="/static/locked.css"' in html


@pytest.mark.parametrize("pin_payload", [{"data": {"pin": "viewer"}}, {"json": {"pin": "viewer"}}])
@pytest.mark.parametrize(
    "target",
    [
        "https://example.invalid/",
        "slideshow",
        "//example.invalid/",
        r"/\example.invalid/",
        "/%2Fexample.invalid/",
        "/%5Cexample.invalid/",
        "/%252Fexample.invalid/",
        "/\t/slideshow",
    ],
)
def test_enter_pin_uses_wall_for_unsafe_redirect(client, monkeypatch, target, pin_payload):
    monkeypatch.setattr(photowall, "VIEW_PIN", "viewer")

    response = client.post("/enter", query_string={"next": target}, **pin_payload)

    assert response.status_code == 303
    assert response.headers["Location"] == "/wall"
    with client.session_transaction() as session:
        assert session["view_ok"] is True


@pytest.mark.parametrize(
    ("target", "location"),
    [
        (None, "/wall"),
        ("/slideshow?dir=party%2Fday%201#photos", "/slideshow?dir=party%2Fday%201#photos"),
        ("/photos/caf%C3%A9", "/photos/caf%C3%A9"),
    ],
)
def test_enter_pin_preserves_local_redirect(client, monkeypatch, target, location):
    monkeypatch.setattr(photowall, "VIEW_PIN", "viewer")
    query = {"next": target} if target is not None else {}

    response = client.post("/enter", query_string=query, data={"pin": "viewer"})

    assert response.status_code == 303
    assert response.headers["Location"] == location


def test_list_returns_json_items(client):
    _seed_image("1700000000000-abcdef-party.jpg")

    response = client.get("/list")

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    data = response.get_json()
    assert data["items"] == [
        {
            "name": "1700000000000-abcdef-party.jpg",
            "url": "/uploads/1700000000000-abcdef-party.jpg",
            "ts": 1700000000000,
            "tk": None,
            "cap": "",
        }
    ]


@pytest.fixture()
def upload_client(client, monkeypatch):
    monkeypatch.setattr(photowall, "ALLOW_UPLOAD", True)
    return client


def _upload_photo(client, data, name="party.jpg", *, content_type=None, headers=None, caption="hello there"):
    file = (io.BytesIO(data), name)
    if content_type is not None:
        file += (content_type,)
    return client.post("/upload", data={"file": file, "caption": caption}, headers=headers)


def _image_bytes(image_format, size=(2, 2), frame_count=1):
    buf = io.BytesIO()
    first = Image.new("RGB", size, color="red")
    options = {}
    if frame_count > 1:
        colors = ("red", "blue", "green")
        frames = [Image.new("RGB", size, color=colors[frame % len(colors)]) for frame in range(1, frame_count)]
        options = {
            "save_all": True,
            "append_images": frames,
            "duration": 100,
        }
    first.save(buf, format=image_format, **options)
    return buf.getvalue()


def _assert_no_upload(client):
    assert list(photowall.UPLOAD_DIR.iterdir()) == []
    assert client.get("/list").get_json()["items"] == []
    assert not photowall.METADB_PATH.exists()


def test_uploads_are_disabled_by_default(client):
    assert _upload_photo(client, _small_jpeg_bytes()).status_code == 403
    _assert_no_upload(client)


def test_public_upload_page_keeps_gallery_locked(upload_client, monkeypatch):
    monkeypatch.setattr(photowall, "VIEW_PIN", "viewer")
    monkeypatch.setattr(photowall, "PUBLIC_UPLOAD_PAGE", False)
    assert 'id="uploadForm"' not in upload_client.get("/").get_data(as_text=True)

    monkeypatch.setattr(photowall, "PUBLIC_UPLOAD_PAGE", True)
    assert 'id="uploadForm"' in upload_client.get("/").get_data(as_text=True)
    assert 'href="/download"' not in upload_client.get("/").text
    assert upload_client.get("/download").status_code == 403
    monkeypatch.setattr(photowall, "UPLOAD_PIN", "uploader")
    assert _upload_photo(upload_client, _small_jpeg_bytes()).status_code == 403
    headers = {"X-Upload-Pin": "uploader"}
    assert _upload_photo(upload_client, _small_jpeg_bytes(), headers=headers).status_code == 201
    assert upload_client.get("/list").status_code == 403

    monkeypatch.setattr(photowall, "ALLOW_UPLOAD", False)
    assert 'id="uploadForm"' not in upload_client.get("/").get_data(as_text=True)


@pytest.mark.parametrize("external_library", [False, True])
def test_uploads_require_a_writable_local_library(upload_client, monkeypatch, tmp_path, external_library):
    if external_library:
        library_dir = tmp_path / "library"
        library_dir.mkdir()
        monkeypatch.setattr(photowall, "PHOTO_DIR", library_dir)
    else:
        monkeypatch.setattr(photowall, "PHOTO_READONLY", True)

    assert _upload_photo(upload_client, _small_jpeg_bytes()).status_code == 403
    _assert_no_upload(upload_client)
    assert list(photowall.PHOTO_DIR.iterdir()) == []


def test_upload_pin_is_required_only_when_configured(upload_client, monkeypatch):
    assert "You’ll need the upload PIN." not in upload_client.get("/").text
    monkeypatch.setattr(photowall, "UPLOAD_PIN", "uploader")
    assert "You’ll need the upload PIN." in upload_client.get("/").text
    photo = _small_jpeg_bytes()

    assert _upload_photo(upload_client, photo).status_code == 403
    assert _upload_photo(upload_client, photo, headers={"X-Upload-Pin": "wrong"}).status_code == 403
    _assert_no_upload(upload_client)
    assert _upload_photo(upload_client, photo, headers={"X-Upload-Pin": "uploader"}).status_code == 201


def test_upload_pin_unlocks_browser_session_with_csrf_protection(upload_client, monkeypatch):
    monkeypatch.setattr(photowall, "UPLOAD_PIN", "uploader")
    photo = _small_jpeg_bytes()

    page = upload_client.get("/").get_data(as_text=True)
    assert '<div id="uploadPinField">' in page
    assert 'data-upload-csrf=""' in page

    first = _upload_photo(upload_client, photo, headers={"X-Upload-Pin": "uploader"})
    assert first.status_code == 201
    assert first.get_data(as_text=True) == "OK"
    assert first.headers["Cache-Control"] == "no-store"
    token = first.headers["X-Upload-CSRF-Token"]
    with upload_client.session_transaction() as session:
        assert session["upload_csrf"] == token
        assert "uploader" not in session.values()

    page = upload_client.get("/")
    assert page.headers["Cache-Control"] == "private, no-store"
    assert "Cookie" in page.vary
    assert f'data-upload-csrf="{token}"' in page.get_data(as_text=True)
    assert '<div id="uploadPinField" hidden>' in page.get_data(as_text=True)
    assert "You’ll need the upload PIN." not in page.text

    headers = {"X-Upload-CSRF-Token": token}
    assert _upload_photo(upload_client, photo).status_code == 403
    assert _upload_photo(upload_client, photo, headers={"X-Upload-CSRF-Token": "wrong"}).status_code == 403
    fresh_browser = photowall.app.test_client()
    assert _upload_photo(fresh_browser, photo, headers=headers).status_code == 403
    assert _upload_photo(upload_client, photo, headers=headers).status_code == 201
    assert len(list(photowall.UPLOAD_DIR.iterdir())) == 2


def test_rotating_upload_pin_revokes_existing_upload_session(upload_client, monkeypatch):
    monkeypatch.setattr(photowall, "UPLOAD_PIN", "uploader")
    photo = _small_jpeg_bytes()
    first = _upload_photo(upload_client, photo, headers={"X-Upload-Pin": "uploader"})
    token = first.headers["X-Upload-CSRF-Token"]

    monkeypatch.setattr(photowall, "UPLOAD_PIN", "new-pin")
    assert '<div id="uploadPinField">' in upload_client.get("/").get_data(as_text=True)
    assert _upload_photo(upload_client, photo, headers={"X-Upload-CSRF-Token": token}).status_code == 403
    assert _upload_photo(upload_client, photo, headers={"X-Upload-Pin": "new-pin"}).status_code == 201


@pytest.mark.parametrize(
    ("image_format", "ext"),
    [("JPEG", ".jpg"), ("JPEG", ".jpeg"), ("PNG", ".png"), ("GIF", ".gif"), ("WEBP", ".webp")],
)
def test_upload_accepts_supported_formats(upload_client, image_format, ext):
    photo = _image_bytes(image_format)
    response = _upload_photo(upload_client, photo, "party" + ext)

    assert response.status_code == 201
    assert response.data == b"OK"
    saved, = photowall.UPLOAD_DIR.iterdir()
    assert saved.suffix == ext
    assert saved.stem.endswith("party__hello_there")
    assert saved.read_bytes() == photo
    assert upload_client.get(f"/uploads/{saved.name}").data == photo


def _jpeg_with_auxiliary_bytes(primary_size, auxiliary_size):
    output = io.BytesIO()
    primary = Image.new("RGB", primary_size, "#405c54")
    auxiliary = Image.new("L", auxiliary_size, 145)
    primary.save(output, format="MPO", save_all=True, append_images=[auxiliary])
    return output.getvalue()


def test_upload_accepts_12_megapixel_jpeg_with_auxiliary_image(upload_client, monkeypatch):
    photo = _jpeg_with_auxiliary_bytes((4032, 3024), (1008, 756))
    # Charge each embedded image its own area instead of using the primary size twice.
    monkeypatch.setattr(photowall, "MAX_TOTAL_PIXELS", 13_000_000)
    response = _upload_photo(upload_client, photo, "phone.jpeg", content_type="image/jpeg")
    assert response.status_code == 201
    saved, = photowall.UPLOAD_DIR.iterdir()
    assert saved.suffix == ".jpeg"
    assert upload_client.get(f"/uploads/{saved.name}").data == photo
    preview = upload_client.get(f"/uploads/{saved.name}?size=tile")
    with Image.open(io.BytesIO(preview.data)) as image:
        assert image.size == (640, 480)


@pytest.mark.parametrize(("frame_limit", "total_limit"), [(15, 100), (16, 19)])
def test_upload_checks_auxiliary_jpeg_pixel_budgets(upload_client, monkeypatch, frame_limit, total_limit):
    monkeypatch.setattr(photowall, "MAX_FRAME_PIXELS", frame_limit)
    monkeypatch.setattr(photowall, "MAX_TOTAL_PIXELS", total_limit)
    photo = _jpeg_with_auxiliary_bytes((2, 2), (4, 4))
    assert _upload_photo(upload_client, photo, "phone.jpeg").status_code == 413
    _assert_no_upload(upload_client)


def test_upload_rejects_damaged_auxiliary_jpeg(upload_client):
    photo = _jpeg_with_auxiliary_bytes((4, 4), (2, 2))[:-10]
    assert _upload_photo(upload_client, photo, "phone.jpeg").status_code == 400
    _assert_no_upload(upload_client)


def _png_with_size(size):
    png = _image_bytes("PNG")
    # Add a private ancillary chunk with a valid CRC before IEND.
    data = b"paDd" + bytes(size - len(png) - 12)
    chunk = struct.pack(">I", len(data) - 4) + data + struct.pack(">I", zlib.crc32(data))
    return png[:-12] + chunk + png[-12:]


@pytest.mark.parametrize(("extra_bytes", "status"), [(0, 201), (1, 413)])
def test_upload_file_size_boundary(upload_client, extra_bytes, status):
    photo = _png_with_size(10 * 1024 * 1024 + extra_bytes)
    response = _upload_photo(upload_client, photo, "party.png", caption="x" * 40)

    assert response.status_code == status
    if status == 201:
        saved, = photowall.UPLOAD_DIR.iterdir()
        assert saved.read_bytes() == photo
    else:
        _assert_no_upload(upload_client)


def test_gunicorn_upload_request_size_boundary(tmp_path):
    shutil.copy2(photowall.__file__, tmp_path)
    data_dir = tmp_path / "event-data"
    try:
        listener = socket.socket()
        with listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            port = listener.getsockname()[1]
            fd = listener.fileno()
            server = subprocess.Popen(
                [sys.executable, "-m", "gunicorn", "--bind", f"fd://{fd}", "photowall:app"],
                cwd=tmp_path, pass_fds=(fd,),
                env={
                    "PATH": os.defpath,
                    "ALLOW_UPLOAD": "1",
                    "PHOTOWALL_DATA_DIR": str(data_dir),
                    "XDG_RUNTIME_DIR": str(tmp_path),
                },
            )
    except OSError as exc:
        if exc.errno in (errno.EACCES, errno.EPERM):
            pytest.skip(f"Gunicorn HTTP test requires a loopback listener: {exc}")
        raise

    boundary = "gunicorn-smoke"
    file_header = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="party.png"\r\n'
        "Content-Type: image/png\r\n\r\n"
    ).encode()
    caption_header = f'\r\n--{boundary}\r\nContent-Disposition: form-data; name="caption"\r\n\r\n'.encode()
    closing = f"\r\n--{boundary}--\r\n".encode()
    headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    try:
        photo = _png_with_size(10 * 1024 * 1024)
        cap = 10_551_296
        padding = b"x" * (cap - len(file_header + photo + caption_header + closing))
        body = file_header + photo + caption_header + padding + closing
        assert len(body) == cap
        for chunked in (False, True):
            for extra in (b"", b"x"):
                expected = 413 if extra else 201
                payload = body[:-len(closing)] + extra + closing if extra else body
                connection = HTTPConnection("127.0.0.1", port, timeout=15)
                try:
                    if chunked:
                        chunks = (payload[i:i + 65536] for i in range(0, len(payload), 65536))
                        try:
                            connection.request("POST", "/upload", chunks, headers, encode_chunked=True)
                        except (BrokenPipeError, ConnectionResetError):
                            # Gunicorn can send 413 before the final chunk terminator.
                            if not extra:
                                raise
                    elif extra:
                        # A declared oversized body must be rejected before reading any data.
                        connection.request("POST", "/upload", headers={**headers, "Content-Length": str(len(payload))})
                    else:
                        connection.request("POST", "/upload", body, headers)
                    response = connection.getresponse()
                    assert response.status == expected, f"chunked={chunked}, body size={len(payload)}"
                    response.read()
                finally:
                    connection.close()

        saved = list((data_dir / "uploads").iterdir())
        assert len(saved) == 2
        assert all(path.read_bytes() == photo for path in saved)
        assert (data_dir / "metadata_index.json").is_file()
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()


def test_oversized_request_is_rejected_before_multipart_is_read(upload_client):
    class UnreadableBody(io.BytesIO):
        def read(self, size=-1):
            pytest.fail("Oversized request body was read")

        def readinto(self, buffer):
            pytest.fail("Oversized request body was read")

    response = upload_client.post(
        "/upload",
        environ_overrides={
            "CONTENT_LENGTH": str(photowall.MAX_UPLOAD_REQUEST_BYTES + 1),
            "CONTENT_TYPE": "multipart/form-data; boundary=example",
            "wsgi.input": UnreadableBody(),
        },
    )

    assert response.status_code == 413
    _assert_no_upload(upload_client)


def test_streamed_request_is_bounded_without_content_length(upload_client):
    boundary = "example"
    body = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="party.jpg"\r\n'
        "Content-Type: image/jpeg\r\n\r\n"
    ).encode() + bytes(photowall.MAX_UPLOAD_REQUEST_BYTES) + f"\r\n--{boundary}--\r\n".encode()
    stream = io.BytesIO(body)
    response = upload_client.post(
        "/upload",
        environ_overrides={
            "CONTENT_LENGTH": None,
            "CONTENT_TYPE": f"multipart/form-data; boundary={boundary}",
            "HTTP_TRANSFER_ENCODING": "chunked",
            "wsgi.input": stream,
            "wsgi.input_terminated": True,
        },
    )

    assert response.status_code == 413
    assert stream.tell() == photowall.MAX_UPLOAD_REQUEST_BYTES + 1
    _assert_no_upload(upload_client)


@pytest.mark.parametrize(
    ("image_format", "ext", "trim"),
    [("JPEG", ".jpg", 10), ("PNG", ".png", 4), ("GIF", ".gif", 1), ("WEBP", ".webp", 4)],
)
def test_upload_rejects_truncated_supported_images(upload_client, image_format, ext, trim):
    photo = _image_bytes(image_format)[:-trim]
    assert _upload_photo(upload_client, photo, "party" + ext).status_code == 400
    _assert_no_upload(upload_client)


@pytest.mark.parametrize(
    ("image_format", "filename", "content_type"),
    [
        ("PNG", "party.jpg", None),
        ("JPEG", "party.jpg", "image/png"),
        ("JPEG", "party.txt", None),
        ("BMP", "party.jpg", None),
        (None, "party.png", None),
    ],
)
def test_upload_rejects_mislabeled_or_unsupported_images(upload_client, image_format, filename, content_type):
    photo = _image_bytes(image_format) if image_format else b"broken image"
    assert _upload_photo(upload_client, photo, filename, content_type=content_type).status_code == 400
    _assert_no_upload(upload_client)


def test_upload_allows_generic_content_type(upload_client):
    response = _upload_photo(upload_client, _small_jpeg_bytes(), content_type="application/octet-stream")
    assert response.status_code == 201


def test_upload_rejects_excess_pixels_in_one_frame(upload_client):
    photo = _image_bytes("PNG", size=(5001, 5000))
    assert _upload_photo(upload_client, photo, "party.png").status_code == 413
    _assert_no_upload(upload_client)


@pytest.mark.parametrize(("image_format", "ext"), [("GIF", ".gif"), ("PNG", ".png"), ("WEBP", ".webp")])
def test_animated_upload_frame_limit(upload_client, image_format, ext):
    over_limit = _image_bytes(image_format, frame_count=photowall.MAX_FRAMES + 1)
    assert _upload_photo(upload_client, over_limit, "party" + ext).status_code == 413
    _assert_no_upload(upload_client)

    at_limit = _image_bytes(image_format, frame_count=photowall.MAX_FRAMES)
    assert _upload_photo(upload_client, at_limit, "party" + ext).status_code == 201
    saved, = photowall.UPLOAD_DIR.iterdir()
    assert saved.read_bytes() == at_limit


def test_upload_rejects_excess_pixels_across_frames(upload_client, monkeypatch):
    monkeypatch.setattr(photowall, "MAX_TOTAL_PIXELS", 7)
    photo = _image_bytes("GIF", frame_count=2)
    assert _upload_photo(upload_client, photo, "party.gif").status_code == 413
    _assert_no_upload(upload_client)


def test_upload_rejects_apng_with_undeclared_frames(upload_client):
    photo = bytearray(_image_bytes("PNG", frame_count=2))
    control = photo.index(b"acTL")
    struct.pack_into(">I", photo, control + 4, 1)
    struct.pack_into(">I", photo, control + 12, zlib.crc32(photo[control:control + 12]))

    assert _upload_photo(upload_client, photo, "party.png").status_code == 400
    _assert_no_upload(upload_client)


def test_upload_rejects_gif_frames_outside_the_canvas(upload_client):
    photo = bytearray(_image_bytes("GIF", frame_count=2))
    descriptor = photo.rindex(b"\x21\xf9\x04") + 8
    assert photo[descriptor] == ord(",")
    struct.pack_into("<H", photo, descriptor + 5, 3)  # widen the second frame beyond the canvas

    assert _upload_photo(upload_client, photo, "party.gif").status_code == 400
    _assert_no_upload(upload_client)


def test_upload_disconnect_during_multipart(upload_client):
    body = (
        b'--example\r\nContent-Disposition: form-data; name="file"; filename="party.jpg"\r\n'
        b"Content-Type: image/jpeg\r\n\r\n" + _small_jpeg_bytes()
    )
    response = upload_client.post(
        "/upload",
        environ_overrides={
            "CONTENT_LENGTH": str(len(body) + 20),
            "CONTENT_TYPE": "multipart/form-data; boundary=example",
            "wsgi.input": io.BytesIO(body),
        },
    )

    assert response.status_code == 400
    _assert_no_upload(upload_client)


def test_upload_cleans_up_after_interrupted_staging(upload_client, monkeypatch):
    def interrupted_save(self, destination):
        destination.write(b"partial image")
        destination.flush()
        stage = Path(destination.name)
        assert stage.parent == photowall.UPLOAD_DIR
        assert stage.exists()
        reader = photowall.app.test_client()
        assert reader.get("/list").get_json()["items"] == []
        assert reader.get(f"/uploads/{stage.name}").status_code == 404
        raise OSError("staging interrupted")

    monkeypatch.setattr(FileStorage, "save", interrupted_save)
    with pytest.raises(OSError, match="staging interrupted"):
        _upload_photo(upload_client, _small_jpeg_bytes())
    _assert_no_upload(upload_client)


def test_download_returns_zip_for_default_uploads_folder(client):
    _seed_image("1700000000000-abcdef-party.jpg")

    response = client.get("/download")

    assert response.status_code == 200
    assert response.mimetype == "application/zip"
    assert response.headers["Content-Disposition"].startswith("attachment;")

    with zipfile.ZipFile(io.BytesIO(response.data)) as zf:
        assert zf.namelist() == ["1700000000000-abcdef-party.jpg", "index.html"]
        assert zf.read("1700000000000-abcdef-party.jpg") == _small_jpeg_bytes()


@pytest.mark.parametrize("caption", ["  Räksmörgås_你好 👩🏽‍🤝‍👩🏼 & <3  ", "😀" * 41, "Här... 📷"])
def test_upload_preserves_unicode_caption_in_list_and_zip(upload_client, monkeypatch, caption):
    photo = _small_jpeg_bytes()
    expected = caption.strip()[:40]
    monkeypatch.setattr(photowall, "ADMIN_PIN", "moderator")
    admin_headers = {"X-Admin-Pin": "moderator"}
    assert _upload_photo(upload_client, photo, caption=caption).status_code == 201

    monkeypatch.setattr(photowall, "_metadb", {})
    item, = upload_client.get("/list?sort=taken").get_json()["items"]
    assert item["cap"] == expected
    assert upload_client.get(item["url"]).data == photo

    response = upload_client.get("/download", headers=admin_headers)
    with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
        assert set(archive.namelist()) == {item["name"], "index.html"}
        assert archive.read(item["name"]) == photo
        assert f"<figcaption>{escape(expected)}</figcaption>" in archive.read("index.html").decode("utf-8")

    assert upload_client.post("/delete", json={"name": item["name"]}, headers=admin_headers).status_code == 204
    assert not list((photowall.DATA_DIR / "captions").iterdir())


def test_upload_removes_caption_if_photo_publication_fails(upload_client, monkeypatch):
    caption_dir = photowall.DATA_DIR / "captions"

    def fail_publish(path, target):
        assert len(list(caption_dir.iterdir())) == 1
        raise OSError("Could not publish test photo")

    monkeypatch.setattr(Path, "replace", fail_publish)
    with pytest.raises(OSError, match="Could not publish test photo"):
        _upload_photo(upload_client, _small_jpeg_bytes(), caption="Räksmörgås 📷")
    assert not list(caption_dir.iterdir())
    assert not list(photowall.UPLOAD_DIR.iterdir())


def test_download_gallery_has_local_links_and_escaped_captions(client):
    names = [
        '1700000000000-abcdef-party__Hello_&_"friends".jpg',
        'special #?% café.png',
        'photo__<img_src=x_onerror=alert(1)>.gif',
        'javascript:photo.webp',
        "a" * 243 + "__legacy.jpg",
    ]
    for name in names:
        _seed_image(name)
    (photowall.UPLOAD_DIR / "ignored.txt").write_text("not a photo")
    (photowall.UPLOAD_DIR / "nested").mkdir()

    class GalleryParser(HTMLParser):
        def __init__(self):
            super().__init__()
            self.links = []
            self.images = []
            self.scripts = []

        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            if tag == "a" and attrs.get("class") == "photo-link":
                self.links.append(attrs["href"])
            if tag == "img" and "src" in attrs:
                self.images.append(attrs)
            if tag == "script":
                self.scripts.append(attrs)

    response = client.get("/download")
    with zipfile.ZipFile(io.BytesIO(response.data)) as zf:
        assert set(zf.namelist()) == {*names, "index.html"}
        html = zf.read("index.html").decode("utf-8")
        parser = GalleryParser()
        parser.feed(html)
        assert [unquote(link[2:]) for link in parser.links] == sorted(names)
        assert all(link.startswith("./") for link in parser.links)
        assert [img["src"] for img in parser.images] == parser.links
        assert all("onerror" not in img for img in parser.images)
        assert parser.scripts == [{}]
        assert '<img src=x onerror=alert(1)>' not in html
        assert 'Hello &amp; &#34;friends&#34;' in html
        assert 'fetch(' not in html
        for name in names:
            assert zf.read(name) == _small_jpeg_bytes()


def test_download_empty_gallery(client):
    response = client.get("/download")
    with zipfile.ZipFile(io.BytesIO(response.data)) as zf:
        assert zf.namelist() == ["index.html"]
        assert "No photos in this export." in zf.read("index.html").decode("utf-8")


def test_download_still_requires_view_access(client, monkeypatch):
    monkeypatch.setattr(photowall, "VIEW_PIN", "private")
    assert client.get("/download").status_code == 403


def test_download_still_rejects_external_photo_root(client, monkeypatch, tmp_path):
    monkeypatch.setattr(photowall, "PHOTO_DIR", tmp_path / "external")
    assert client.get("/download").status_code == 409


@pytest.mark.parametrize("admin_pin", ["", "organizer"])
@pytest.mark.parametrize("view_pin", ["", "viewer"])
def test_standalone_viewer_zip_links_and_scripts(client, monkeypatch, admin_pin, view_pin):
    monkeypatch.setattr(photowall, "ADMIN_PIN", admin_pin)
    monkeypatch.setattr(photowall, "VIEW_PIN", view_pin)
    _seed_image("event.jpg")
    if view_pin:
        assert client.get("/download").status_code == 403
        assert 'href="/download"' not in client.get("/wall").text
    headers = {"X-View-Pin": view_pin} if view_pin else {}
    for path in ("/", "/wall"):
        assert 'href="/download"' in client.get(path, headers=headers).text
    monkeypatch.setattr(photowall, "ALLOW_UPLOAD", True)
    assert 'href="/download"' in client.get("/", headers=headers).text
    with zipfile.ZipFile(io.BytesIO(client.get("/download", headers=headers).data)) as archive:
        assert archive.read("event.jpg") == (photowall.UPLOAD_DIR / "event.jpg").read_bytes()
    if view_pin:
        client.post("/enter", data={"pin": view_pin})
        assert client.get("/download").status_code == 200


def test_standalone_admin_scripts(client, monkeypatch):
    monkeypatch.setattr(photowall, "ADMIN_PIN", "organizer")
    monkeypatch.setattr(photowall, "VIEW_PIN", "viewer")
    _seed_image("event.jpg")
    for path, expected in (("/rescan", 200), ("/delete", 204)):
        payload = {"name": "event.jpg"}
        assert client.post(path, headers={"X-View-Pin": "viewer"}, json=payload).status_code == 403
        response = client.post(path, headers={"X-Admin-Pin": "organizer"}, json=payload)
        assert response.status_code == expected


def test_library_folders_remain_read_only_and_use_filename_captions(client, tmp_path, monkeypatch):
    root = tmp_path / "library"
    album = root / "Album A"
    album.mkdir(parents=True)
    name = "test__Old_caption.jpg"
    (album / name).write_bytes(_small_jpeg_bytes())
    (root / "second.jpg").write_bytes(_small_jpeg_bytes())
    (tmp_path / "captions").mkdir()
    (tmp_path / "captions" / name).write_text("different upload", encoding="utf-8")
    monkeypatch.setattr(photowall, "PHOTO_DIR", root)
    monkeypatch.setattr(photowall, "PHOTO_RECURSIVE", True)
    monkeypatch.setattr(photowall, "PHOTO_READONLY", True)
    monkeypatch.setattr(photowall, "ALLOW_UPLOAD", True)

    assert client.get("/dirs").json["dirs"] == ["Album A"]
    assert len(client.get("/list").json["items"]) == 2
    listing = client.get("/list?dirs=Album%20A&sort=taken").json
    assert listing["readonly"]
    item, = listing["items"]
    assert item["cap"] == "Old caption"
    assert client.get(item["url"] + "?size=tile").data == _small_jpeg_bytes()
    assert 'id="uploadForm"' not in client.get("/").text
    assert 'href="/download"' not in client.get("/wall").text
    assert client.get("/download", headers=ADMIN_HEADERS).status_code == 409
    assert client.post("/delete", json={"name": "second.jpg"}, headers=ADMIN_HEADERS).status_code == 409
    assert (root / "second.jpg").exists()
