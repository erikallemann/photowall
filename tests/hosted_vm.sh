#!/bin/bash
# Run from the repository root. Only QEMU's disposable guest boots systemd.
set -euo pipefail

docker build -t photowall:vm-base .
docker build -t photowall:vm - <<'DOCKER'
FROM caddy:2-alpine AS caddy
FROM photowall:vm-base
USER root
WORKDIR /
COPY --from=caddy /usr/bin/caddy /usr/bin/caddy
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    linux-image-cloud-amd64 initramfs-tools systemd-sysv qemu-system-x86 e2fsprogs dbus && apt-get clean
DOCKER

boot=$(cat <<'BOOT'
mkdir /src
tar -xf - -C /src
mkdir /guest
cd /guest
cp -a /{etc,usr,var,bin,lib,lib64,sbin,root,home,boot} .
mkdir dev proc sys run tmp mnt srv opt media
chmod 1777 tmp
mkdir -p opt/photowall/{operator,releases}
cp -a /src/. opt/photowall/operator/
cp -a /src/. opt/photowall/releases/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/
ln -s /usr/local opt/photowall/releases/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/.venv
mkdir -p etc/caddy etc/systemd/system/caddy.service.d var/lib/photowall/{events,operator,registry} etc/photowall/events
chmod 700 var/lib/photowall/operator
chroot . useradd -m -d /var/lib/caddy -s /usr/sbin/nologin caddy
cp /src/deploy/caddy/hosted.conf etc/systemd/system/caddy.service.d/
sed '/admin unix/a\    local_certs\n    skip_install_trust' /src/deploy/caddy/Caddyfile.hosted > etc/caddy/Caddyfile
touch etc/caddy/photowall.caddy
cp /src/deploy/systemd/photowall-reconcile.* etc/systemd/system/
ln -sf /usr/local/bin/python3 usr/bin/python3
echo 'Environment=SSL_CERT_FILE=/var/lib/caddy/.local/share/caddy/pki/authorities/local/root.crt' >> etc/systemd/system/photowall-reconcile.service
cat > etc/systemd/system/caddy.service <<'CADDY'
[Service]
User=caddy
Group=caddy
AmbientCapabilities=CAP_NET_BIND_SERVICE
ExecStart=/usr/bin/caddy run --config /etc/caddy/Caddyfile
CADDY
cat > etc/systemd/system/check.service <<'TEST'
[Unit]
After=caddy.service
Wants=caddy.service
[Service]
Type=oneshot
TimeoutStartSec=15min
WorkingDirectory=/opt/photowall/operator
Environment=SSL_CERT_FILE=/var/lib/caddy/.local/share/caddy/pki/authorities/local/root.crt
ExecStart=/bin/bash /src-check
StandardOutput=tty
StandardError=tty
TTYPath=/dev/ttyS0
TEST
cat > src-check <<'TEST'
export PATH=/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
exec >/dev/ttyS0 2>&1
stty -F /dev/ttyS0 115200
/usr/local/bin/python -u -m tests.hosted_vm || {
 systemctl --failed --no-pager
 sleep 2
 systemctl poweroff
}
TEST
ln -sf /dev/null etc/systemd/system/serial-getty@ttyS0.service
ln -s ../check.service etc/systemd/system/multi-user.target.wants/check.service
: > etc/machine-id
echo pwtest > etc/hostname
echo '127.0.0.1 localhost pwtest' > etc/hosts
echo '/dev/vda / ext4 defaults 0 1' > etc/fstab
cd /
truncate -s 7G /guest.img
mkfs.ext4 -q -d /guest /guest.img
exec qemu-system-x86_64 \
    -machine accel=kvm -cpu host -m 1024 -smp 2 -nographic -nic none \
    -kernel /vmlinuz -initrd /initrd.img \
    -append "root=/dev/vda noresume rw console=ttyS0 quiet loglevel=3 panic=-1 pwtest=1" \
    -drive file=/guest.img,if=virtio,format=raw -device virtio-rng-pci
BOOT
)

# Send only the test and release files. Never mount host paths into the VM.
tar cf - hosted.py photowall.py static templates deploy/registry.py deploy/events.py \
    deploy/linux.py deploy/caddy deploy/systemd tests/hosted_vm.py |
    timeout 6m docker run --device=/dev/kvm --rm -i --network none photowall:vm bash -ec "$boot" |
    awk '{print; fflush()} /PASS two reboots/ {passed=1} END {exit !passed}'
