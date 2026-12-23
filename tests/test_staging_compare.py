import json
import sys

import pytest

from deploy import staging_compare as staging


@pytest.mark.parametrize("args", [
    ["--event-url", "http://example.test"],
    ["--event-url", "https://example.test/wall"],
    ["--event-url", "https://example.test", "--alpha-url", "https://other.test"],
    ["image", "--event-url", "https://example.test"],
    ["--alpha-url", "https://example.test"],
    ["image", "--guest-clients", "0"],
    ["image", "--guest-clients", "251"],
])
def test_invalid_rehearsal_arguments(monkeypatch, args):
    for role in ("VIEW", "UPLOAD", "ADMIN"):
        monkeypatch.setenv(f"PW_ALPHA_{role}_PIN", role)
    monkeypatch.setattr(sys, "argv", ["staging_compare.py", *args])
    with pytest.raises(SystemExit) as exc:
        staging.main()
    assert exc.value.code == 2


@pytest.mark.parametrize("organizer_only", [False, True])
def test_single_event_rehearsal(monkeypatch, capsys, organizer_only):
    args = ["--event-url", "https://example.test", "--photos", "2", "--guest-clients", "4"]
    if organizer_only:
        args.append("--organizer-only-zip")
    monkeypatch.setattr(sys, "argv", ["staging_compare.py", *args])
    for role in ("View", "Upload", "Admin"):
        monkeypatch.setenv(f"PW_ALPHA_{role.upper()}_PIN", role)
    monkeypatch.setattr(staging, "gallery", lambda seed, count, quota: [b"one", b"two"])
    files = {}
    captions = {}
    downloads = []

    def request(endpoint, method, path, *, role=None, credential=None, body=None, output=None, **kwargs):
        assert endpoint.origin == "https://example.test"
        if path == "/download":
            downloads.append((role, credential is not None))
        if not role or credential is not None or (organizer_only and path == "/download" and role == "View"):
            return staging.RequestResult(403, b"", 0)
        if path.startswith("/list?"):
            items = [{"name": name, "url": "/" + name, "cap": captions.get(name, "")}
                     for name in list(files)]
            return staging.RequestResult(200, json.dumps({"items": items}).encode(), 0)
        if path == "/upload":
            assert method == "POST" and role == "Upload"
            name = body.split(b'filename="')[1].split(b'"')[0].decode()
            stored = staging.uuid4().hex + ".png" if organizer_only else "test-" + name
            if b'name="caption"' in body:
                captions[stored] = body.split(b'name="caption"\r\n\r\n')[1].split(b"\r\n")[0].decode()
            files[stored] = body.split(b'Content-Type: image/png\r\n\r\n')[1].split(b"\r\n")[0]
            return staging.RequestResult(201, b"", 0)
        if path == "/download":
            with staging.ZipFile(output, "w") as archive:
                archive.writestr("index.html", "")
                for name, data in files.items():
                    archive.writestr(name, data)
            return staging.RequestResult(200, b"", 0.3, 0.1)
        return staging.RequestResult(200, files[path[1:]], 0)

    monkeypatch.setattr(staging.Endpoint, "request", request)
    staging.main()
    metrics = json.loads(capsys.readouterr().out)
    assert metrics["upload_clients_per_event"] == 2
    assert metrics["zips"]["alpha"]["first_byte_seconds"] == 0.1
    assert downloads == [
        (None, False), ("View", True), ("Admin", True), ("View", False),
    ] + ([("Admin", False)] if organizer_only else [])
