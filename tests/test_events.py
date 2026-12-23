import json
import os
import sys
from datetime import datetime, timedelta, timezone

import pytest

if sys.platform != "linux":
    pytest.skip("Linux event operator", allow_module_level=True)

import hosted
from deploy import registry as events


NOW = datetime(2027, 1, 1, 12, tzinfo=timezone.utc)
PARAMS = dict(domain="events.test", release="a" * 40, allow_upload=True,
              max_bytes=1024, max_photos=20, backup_until="2027-01-10T00:00:00Z",
              **hosted.rehearsal_schedule("2027-01-01T10:00:00Z"))


def create(op, reference="one", **changes):
    return op.create(reference, **{**PARAMS, **changes})


@pytest.fixture
def op(tmp_path):
    with events.Operator(tmp_path, now=NOW).locked() as operator:
        yield operator


def test_recover_create_and_idempotent_retry(tmp_path, monkeypatch):
    save = events.atomic
    def interrupt(path, *args):
        save(path, *args)
        if path.name == "credentials.json":
            raise InterruptedError
    with events.Operator(tmp_path, now=NOW).locked() as op:
        monkeypatch.setattr(events, "atomic", interrupt)
        with pytest.raises(InterruptedError):
            create(op)
        row, = op.live()
        keys = op.config / row["id"] / "credentials.json"
        original = keys.read_bytes()
    with events.Operator(tmp_path, now=NOW).locked() as op:
        op.reconcile()
        for _ in range(2):
            assert create(op)["id"] == row["id"]
            assert keys.read_bytes() == original
        with pytest.raises(ValueError, match="Conflicting"):
            create(op, allow_upload=False)
        assert len(op.live()) == 1
        assert original.decode() not in json.dumps(events.report(row, NOW))


@pytest.mark.parametrize("change", [
    {"opens_at": "bad"}, {"guest_until": PARAMS["final_until"]},
    {"final_until": PARAMS["opens_at"]}, {"max_bytes": -1}, {"max_bytes": 2**31+1},
    {"max_photos": 0}, {"domain": "*.example.com"}, {"release": "../bad"},
    {"backup_until": PARAMS["opens_at"]},
])
def test_validate_before_allocating(op, change):
    with pytest.raises(ValueError):
        create(op, **change)
    assert not op.rows and not list(op.data.iterdir())


def test_limits_include_export_and_exclude_endpoint(op, monkeypatch):
    first = create(op)
    second = create(op, "two")
    assert first["uid"] != second["uid"]
    with pytest.raises(ValueError, match="overlapping"):
        create(op, "three", **hosted.rehearsal_schedule(first["guest_until"]))
    monkeypatch.setattr(events, "BUDGET", 2048)
    later = hosted.rehearsal_schedule(first["final_until"])
    with pytest.raises(ValueError, match="budget"):
        create(op, "three", **later)
    monkeypatch.setattr(events, "BUDGET", 3072)
    create(op, "three", **later)


def test_dry_runs_are_read_only(tmp_path):
    with events.Operator(tmp_path, dry=True, now=NOW).locked() as op:
        create(op)
    assert not list(tmp_path.iterdir())
    with events.Operator(tmp_path, now=NOW).locked() as op:
        ident = create(op)["id"]
    def snapshot():
        return {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    before = snapshot()
    with events.Operator(tmp_path, dry=True, now=NOW + timedelta(days=3)).locked() as op:
        op.change("purge", ident)
        op.reconcile()
    assert before == snapshot()


def test_suspend_close_rotate_and_retry(op, monkeypatch):
    row = create(op)
    ident = row["id"]
    registry, config, _ = op.paths(ident)
    original = json.loads((config / "credentials.json").read_text())
    op.change("publish", ident)
    assert json.loads(registry.read_text())["state"] == "active"
    op.change("suspend", ident)
    assert json.loads(registry.read_text())["state"] == "suspended"
    with monkeypatch.context() as patch:
        def fail(*args):
            raise RuntimeError
        patch.setattr(op.system, "service", fail)
        with pytest.raises(RuntimeError):
            op.change("rotate", ident)
    replacement = json.loads((config / "credentials.json").read_text())
    assert all(original[k] != replacement[k] for k in original if k != "id")
    op.reconcile()
    assert json.loads((config / "credentials.json").read_text()) == replacement
    op.change("publish", ident)
    op.change("close", ident)
    entry = json.loads(registry.read_text())
    assert entry["guest_until"] == events.timestamp(NOW)
    assert entry["final_until"] == PARAMS["final_until"]
    with pytest.raises(ValueError, match="window"):
        op.change("purge", ident)


@pytest.mark.parametrize("damage", ["symlink", "hardlink", "registry", "directory", "fifo", "mode", "keys"])
def test_purge_fails_closed(op, damage):
    row = create(op)
    ident = row["id"]
    reg, config, data = op.paths(ident)
    sentinel = op.data / "sentinel"
    sentinel.write_bytes(b"safe")
    sentinel.chmod(0o600)
    file = data / "uploads" / "same.jpg"
    if damage == "symlink":
        file.symlink_to(sentinel)
    elif damage == "hardlink":
        os.link(sentinel, file)
    elif damage == "registry":
        reg.write_text(json.dumps({**json.loads(reg.read_text()), "uid": 30001}))
    elif damage == "directory":
        file.mkdir()
    elif damage == "fifo":
        os.mkfifo(file)
    elif damage == "mode":
        data.chmod(0o755)
    elif damage == "keys":
        (config / "credentials.json").write_text("{}")
    op._now = events.utc(row["final_until"])
    with pytest.raises(ValueError):
        op.change("purge", ident)
    assert sentinel.read_bytes() == b"safe" and reg.exists() and config.exists() and data.exists()


@pytest.mark.parametrize("field", ["state", "guest_until"])
def test_purge_retries_reject_same_registry_drift_as_preview(op, field):
    row = create(op)
    ident = row["id"]
    op.change("publish", ident)
    op.change("close", ident)
    registry, config, data = op.paths(ident)
    entry = json.loads(registry.read_text())
    entry[field] = "suspended" if field == "state" else row["guest_until"]
    registry.write_text(json.dumps(entry))
    op._now = events.utc(row["final_until"])
    for dry in (True, False, False):
        op.dry = dry
        with pytest.raises(ValueError, match="Mismatched registry"):
            op.change("purge", ident)
        assert registry.exists() and config.exists() and data.exists()
        status = events.report(row, op.now)
        assert status["state"] == "purging" and status["pending"]
        assert status["routed"] == dry

    # A stopped event still reserves storage, but no longer needs a worker.
    for reference in ("two", "three"):
        later = create(op, reference, **hosted.rehearsal_schedule(row["final_until"]))
        op.change("publish", later["id"])


def test_resume_partial_purge_with_sentinel(tmp_path, monkeypatch):
    with events.Operator(tmp_path, now=NOW).locked() as op:
        a = create(op)
        ident = a["id"]
        b = create(op, "two", **hosted.rehearsal_schedule(PARAMS["opens_at"], 72))
        sentinel = op.data / b["id"] / "uploads" / "sentinel"
        sentinel.write_bytes(b"hello")
        op._now = events.utc(a["final_until"])
        unlink = events.Path.unlink
        def interrupt(path):
            unlink(path)
            raise InterruptedError
        with monkeypatch.context() as patch:
            patch.setattr(events.Path, "unlink", interrupt)
            with pytest.raises(InterruptedError):
                op.change("purge", ident)
    with events.Operator(tmp_path, now=op.now).locked() as op:
        for _ in range(2):
            op.reconcile()
            receipt = op.change("purge", ident)
            assert receipt.keys() == events.DELETED
            assert receipt["backup_until"] == PARAMS["backup_until"]
            assert not any(p.exists() for p in op.paths(ident))
            assert sentinel.read_bytes() == b"hello"
        with pytest.raises(ValueError, match="retired"):
            create(op)


def test_overdue_cleanup_alert_and_sibling(op, monkeypatch, capsys):
    a = create(op)
    b = create(op, "two", **hosted.rehearsal_schedule(PARAMS["opens_at"], 72))
    op.change("publish", b["id"])
    calls = []
    monkeypatch.setattr(op.system, "verify", lambda row: calls.append(row["id"]))
    (op.data / a["id"] / "unexpected").touch()
    op._now = events.utc(a["final_until"]) + timedelta(seconds=3601)
    with pytest.raises(ValueError, match="incomplete"):
        op.reconcile()
    assert "ALERT cleanup overdue " + a["id"] in capsys.readouterr().err
    assert calls == [b["id"]]


def test_concurrent_cli_create_and_inspect(tmp_path):
    import subprocess
    command = [sys.executable, "-m", "deploy.events", "--root", str(tmp_path)]
    create_args = ["create", "--reference", "booking", "--domain", "events.test",
                   "--opens-at", "2098-01-01T10:00:00Z", "--release", "a" * 40]
    jobs = [subprocess.Popen(command + create_args, stdout=subprocess.PIPE) for _ in range(3)]
    reports = [json.loads(job.communicate(timeout=10)[0]) for job in jobs]
    assert all(job.returncode == 0 for job in jobs)
    assert reports[0] == reports[1] == reports[2]
    ident = reports[0]["id"]
    result = subprocess.check_output(command + ["inspect", ident])
    assert not any(key in result for key in (b"PIN", b"SECRET", b"reference", b"rotate_from"))
    assert not json.loads(result)["allow_upload"]


def test_failed_readiness_and_activation_leave_sibling_routed(op, monkeypatch):
    a, b = create(op), create(op, "two")
    routed = []
    monkeypatch.setattr(op.system, "proxy", lambda rows: routed.append([r["id"] for r in rows]))
    op.change("publish", b["id"])
    for failure in ("service", "verify"):
        with monkeypatch.context() as patch:
            def fail(row, action=None):
                if row == a and action != "stop":
                    raise RuntimeError("unavailable")
            patch.setattr(op.system, failure, fail)
            with pytest.raises(RuntimeError, match="unavailable"):
                op.change("publish", a["id"])
            assert routed[-1] == [b["id"]]
            assert a["pending"] and not a["routed"]
    op.reconcile()
    assert set(routed[-1]) == {a["id"], b["id"]}
    assert not a["pending"] and a["routed"]


@pytest.mark.parametrize("fail_at", ["validate", "reload"])
def test_failed_proxy_restores_previous_fragment(op, monkeypatch, tmp_path, fail_at):
    from deploy import linux
    a, b = create(op), create(op, "two")
    config = tmp_path / "photowall.caddy"
    original = linux.routes([b])
    config.write_text(original)
    monkeypatch.setattr(linux, "CADDY", config)
    monkeypatch.setattr(hosted, "_operator_dir", lambda path: None)
    monkeypatch.setattr(linux, "regular", lambda *args: None)
    monkeypatch.setattr(linux, "atomic", lambda path, text, *args: path.write_text(text))
    observed = []

    def proxy(*args):
        observed.append(config.read_text())
        if fail_at in args and observed[-1] != original:
            raise RuntimeError("failure")

    monkeypatch.setattr(linux, "run", proxy)
    with pytest.raises(RuntimeError):
        linux.Linux().proxy([a, b])
    assert observed[-1] == original == config.read_text()
    assert a["hostname"] in observed[0] and b["hostname"] in observed[0]
    assert "X-Upload-Pin" not in observed[0] and "*" not in observed[0]
