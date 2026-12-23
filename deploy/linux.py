"""Privileged Linux side effects for the local event operator."""
import grp
import os
import pwd
import socket
import ssl
import stat
import subprocess
import time
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from pathlib import Path

import hosted
from deploy.registry import atomic, check, directory, discard_staging, present, regular

UNITS = Path("/run/systemd/system")
CADDY = Path("/etc/caddy/photowall.caddy")
TEMPLATE = Path(__file__).parent / "systemd" / "photowall-event.service.in"


def run(*args):
    try:
        subprocess.run(args, timeout=30, check=True, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"{args[0]} {args[1]} failed") from exc


def username(ident):
    return "pw-" + ident[:24]


def service_text(row):
    return (TEMPLATE.read_text().replace("@ID@", row["id"])
            .replace("@RELEASE@", row["release"])
            .replace("@USER@", username(row["id"]))
            .replace("@UPLOAD@", str(int(row["allow_upload"]))))


def routes(rows):
    return "".join(f"""{row['hostname']} {{
    respond /readyz 404
    request_body {{
        max_size 10551296
    }}
    reverse_proxy unix//run/photowall/{row['id']}/app.sock
}}
""" for row in sorted(rows, key=lambda r: r["hostname"]))


def lookup(fn, key):
    try:
        return fn(key)
    except KeyError:
        return None


def idle(uid):
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            check(proc.stat().st_uid != uid, "Event user still running")
        except FileNotFoundError:
            pass


def probe(row, public):
    """Use loopback for HTTPS with the real hostname, SNI and CA verification."""
    host = row["hostname"] if public else "localhost"
    end = time.monotonic() + 15
    while True:
        conn = HTTPSConnection(host, timeout=3) if public else HTTPConnection(host, timeout=3)
        try:
            if public:
                with socket.create_connection(("127.0.0.1", 443), timeout=3) as sock:
                    conn.sock = ssl.create_default_context().wrap_socket(sock, server_hostname=host)
            else:
                conn.sock = socket.socket(socket.AF_UNIX)
                conn.sock.settimeout(3)
                conn.sock.connect(str(hosted.RUN / row["id"] / "app.sock"))
            conn.request("GET", "/admin" if public else "/readyz")
            response = conn.getresponse()
            # The worker accepts /admin only for its configured event Host.
            if public and response.status == 200 and b'action="/admin"' in response.read(65536):
                return
            if not public and response.status == 204:
                return
        except (OSError, HTTPException):
            pass
        finally:
            conn.close()
        if time.monotonic() >= end:
            raise RuntimeError("HTTPS verification failed" if public else "Private readiness failed")
        time.sleep(0.25)


class Linux:
    def available(self, uid, ident):
        name = username(ident)
        check(not present(hosted.RUN / ident) and not present(UNITS / f"photowall-{ident}.service"),
              "Unexpected event service resources")
        return not any((lookup(pwd.getpwuid, uid), lookup(grp.getgrgid, uid),
                        lookup(pwd.getpwnam, name), lookup(grp.getgrnam, name)))

    def account(self, row, action):
        name, uid = username(row["id"]), row["uid"]
        group, user = lookup(grp.getgrgid, uid), lookup(pwd.getpwuid, uid)
        check(group == lookup(grp.getgrnam, name) and user == lookup(pwd.getpwnam, name),
              "Conflicting Linux identity")
        if group:
            check(not group.gr_mem and not any(p.pw_gid == uid and p.pw_uid != uid
                                               for p in pwd.getpwall()), "Shared event group")
        if user:
            check(group and user.pw_gid == uid and user.pw_dir == "/nonexistent"
                  and user.pw_shell == "/usr/sbin/nologin" and os.getgrouplist(name, uid) == [uid],
                  "Unexpected event account")
        if action == "create":
            if not group:
                run("groupadd", "-g", str(uid), name)
            if not user:
                run("useradd", "-N", "-M", "-l", "-u", str(uid), "-g", name,
                    "-d", "/nonexistent", "-s", "/usr/sbin/nologin", name)
            self.account(row, "check")
        elif action == "remove":
            idle(uid)
            if user:
                run("userdel", name)
            if lookup(grp.getgrnam, name):
                run("groupdel", name)
            check(self.available(uid, row["id"]), "Account cleanup incomplete")
        elif action == "check":
            check(user and group, "Missing Linux account")

    def service(self, row, action):
        ident, uid = row["id"], row["uid"]
        unit = UNITS / f"photowall-{ident}.service"
        runtime = hosted.RUN / ident
        sock = runtime / "app.sock"
        text = service_text(row)
        hosted._operator_dir(UNITS)
        if present(unit):
            regular(unit, 0, 0, 0o644)
            check(unit.read_text() == text, "Unexpected service definition")
        if action in ("stop", "remove"):
            if present(unit):
                run("systemctl", "stop", unit.name)
            idle(uid)
        elif action in ("start", "restart"):
            hosted._operator_dir(hosted.RELEASES / row["release"])
            if not present(hosted.RUN):
                hosted.RUN.mkdir()
            hosted._operator_dir(hosted.RUN)
            if stat.S_IMODE(hosted.RUN.lstat().st_mode) == 0o700:
                hosted.RUN.chmod(0o755)
            if not present(runtime):
                runtime.mkdir()
            info = runtime.lstat()
            if stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and not any(runtime.iterdir()):
                runtime.chmod(0o710)
                os.chown(runtime, uid, grp.getgrnam("caddy").gr_gid)
            if not present(unit):
                atomic(unit, text, 0, 0o644)
                run("systemctl", "daemon-reload")
        if present(hosted.RUN):
            hosted._operator_dir(hosted.RUN)
        if present(runtime):
            directory(runtime, uid, grp.getgrnam("caddy").gr_gid, 0o710)
            check(set(os.listdir(runtime)) <= {"app.sock"}, "Unexpected socket directory")
            if present(sock):
                info = sock.lstat()
                check(stat.S_ISSOCK(info.st_mode) and info.st_uid == uid and info.st_nlink == 1,
                      "Unexpected socket")
        if action == "remove":
            discard_staging(unit)
            if present(sock):
                sock.unlink()
            if present(runtime):
                runtime.rmdir()
            if present(unit):
                unit.unlink()
                run("systemctl", "daemon-reload")
        elif action in ("start", "restart"):
            run("systemctl", action, unit.name)
            probe(row, False)

    def verify(self, row):
        probe(row, True)

    def proxy(self, rows):
        hosted._operator_dir(CADDY.parent)
        regular(CADDY, 0, 0, 0o644)
        previous = CADDY.read_text()
        candidate = routes(rows)
        cmd = ["runuser", "-u", "caddy", "--", "caddy"]
        config = ["--config", "/etc/caddy/Caddyfile"]
        reload = [*cmd, "reload", *config, "--address", "unix//run/caddy/admin.sock"]

        def activate():
            try:
                run(*reload)
            except RuntimeError:
                # A stopped proxy has no admin socket. A running proxy that
                # rejected the reload must instead take the rollback path.
                try:
                    run("systemctl", "is-active", "--quiet", "caddy.service")
                except RuntimeError:
                    run("systemctl", "start", "caddy.service")
                    return
                raise

        if previous == candidate:
            activate()
            return
        atomic(CADDY, candidate, 0, 0o644)
        try:
            run(*cmd, "validate", *config)
            activate()
        except Exception:
            atomic(CADDY, previous, 0, 0o644)
            activate()
            raise
