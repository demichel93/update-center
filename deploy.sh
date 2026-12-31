#!/bin/bash
# Run ON the Proxmox host as root. Creates the LXC, pushes the app, starts the service.
# Edit the variables first.
set -euo pipefail

CTID=190                       # unused LXC id
HOSTNAME=update-center
BRIDGE=vmbr0
IP=192.168.100.190/24
GW=192.168.100.1
STORAGE=local-lvm              # a storage that supports rootfs
DEBIAN_MAJOR=${DEBIAN_MAJOR:-13}   # Debian 13 (trixie) template
APP_DIR="$(cd "$(dirname "$0")" && pwd)"
SSH_SRC_IP="192.168.100.145"   # your workstation, allowed to ssh in for the initial push

echo "-> resolving debian-${DEBIAN_MAJOR} template"
TEMPLATE=$(pveam list local | awk '/debian-'"$DEBIAN_MAJOR"'-standard/{print $1}' | head -1 | cut -d/ -f2)
if [ -z "$TEMPLATE" ]; then
  pveam update >/dev/null
  TEMPLATE=$(pveam available --section system | awk '/debian-'"$DEBIAN_MAJOR"'-standard/{print $2}' | head -1)
  [ -n "$TEMPLATE" ] || { echo "no debian-${DEBIAN_MAJOR} template available"; exit 1; }
  pveam download local "$TEMPLATE"
fi
echo "   using $TEMPLATE"

echo "-> creating CT $CTID"
pct create "$CTID" "local:vztmpl/$TEMPLATE" \
  --hostname "$HOSTNAME" --cores 1 --memory 512 --swap 256 \
  --rootfs "$STORAGE:4" --net0 "name=eth0,bridge=$BRIDGE,ip=$IP,gw=$GW" \
  --unprivileged 1 --features nesting=1 --onboot 1 --start 1

echo "-> installing packages inside CT"
pct exec "$CTID" -- bash -c 'apt-get -qq update && apt-get -qq -y install openssh-server python3 sudo >/dev/null'
pct exec "$CTID" -- bash -c 'mkdir -p /opt/update-center /etc/update-center /var/lib/update-center/logs'
pct exec "$CTID" -- bash -c 'id -u update-center >/dev/null 2>&1 || useradd -r -d /var/lib/update-center -s /usr/sbin/nologin update-center'
pct exec "$CTID" -- bash -c 'echo "update-center ALL=(root) NOPASSWD: /usr/local/libexec/uc-self-update" > /etc/sudoers.d/update-center; chmod 440 /etc/sudoers.d/update-center'

echo "-> generating ssh key for the service user"
pct exec "$CTID" -- bash -c '[ -f /etc/update-center/id_ed25519 ] || ssh-keygen -t ed25519 -N "" -f /etc/update-center/id_ed25519 >/dev/null'

echo "-> pushing app files"
pct push "$CTID" "$APP_DIR/update_center.py" /opt/update-center/update_center.py
pct push "$CTID" "$APP_DIR/index.html"       /opt/update-center/index.html
[ -f "$APP_DIR/VERSION" ] && pct push "$CTID" "$APP_DIR/VERSION" /opt/update-center/VERSION
pct push "$CTID" "$APP_DIR/config.example.json" /etc/update-center/config.json
pct push "$CTID" "$APP_DIR/update-center.service" /etc/systemd/system/update-center.service

echo "-> installing root-owned self-update helper"
pct exec "$CTID" -- mkdir -p /usr/local/libexec
pct push "$APP_DIR/self-update-helper.sh" /usr/local/libexec/uc-self-update
pct exec "$CTID" -- bash -c 'chown root:root /usr/local/libexec/uc-self-update; chmod 755 /usr/local/libexec/uc-self-update; rm -f /var/lib/update-center/self-update.sh'

GEN_PW=$(python3 -c 'import secrets;print(secrets.token_urlsafe(12))' 2>/dev/null || openssl rand -base64 16 | tr -d '/+=')
pct exec "$CTID" -- sed -i "s/CHANGE-ME/${GEN_PW}/" /etc/update-center/config.json

pct exec "$CTID" -- bash -c 'chown -R update-center:update-center /opt/update-center /etc/update-center /var/lib/update-center; chmod 700 /etc/update-center; chmod 600 /etc/update-center/id_ed25519 /etc/update-center/config.json; systemctl daemon-reload && systemctl enable update-center && systemctl restart update-center'

echo
echo "Dashboard: http://${IP%/*}:8088"
echo "Generated dashboard password: ${GEN_PW}"
echo "1. edit /etc/update-center/config.json inside the CT (pve enter $CTID)"
echo "2. add the CT public key below to /root/.ssh/authorized_keys on every VM:"
pct exec "$CTID" -- cat /etc/update-center/id_ed25519.pub
echo "3. restart: pct exec $CTID -- systemctl restart update-center"
