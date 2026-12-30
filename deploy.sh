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
TEMPLATE=debian-12-standard_12.7-1_amd64.tar.zst   # `pveam list local` to check exact name
APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
SSH_SRC_IP="192.168.100.145"   # your workstation, allowed to ssh in for the initial push

echo "-> downloading template if needed"
pveam update >/dev/null
pveam list local | grep -q "$TEMPLATE" || pveam download local "$TEMPLATE"

echo "-> creating CT $CTID"
pct create "$CTID" "local:vztmpl/$TEMPLATE" \
  --hostname "$HOSTNAME" --cores 1 --memory 512 --swap 256 \
  --rootfs "$STORAGE:4" --net0 "name=eth0,bridge=$BRIDGE,ip=$IP,gw=$GW" \
  --unprivileged 1 --features nesting=1 --onboot 1 --start 1

echo "-> installing packages inside CT"
pct exec "$CTID" -- bash -c 'apt-get -qq update && apt-get -qq -y install openssh-server python3 >/dev/null'
pct exec "$CTID" -- bash -c 'mkdir -p /opt/update-center /etc/update-center /var/lib/update-center/logs'

echo "-> generating ssh key for the CT (root)"
pct exec "$CTID" -- bash -c '[ -f /etc/update-center/id_ed25519 ] || ssh-keygen -t ed25519 -N "" -f /etc/update-center/id_ed25519'

echo "-> pushing app files"
pct push "$CTID" "$APP_DIR/update_center.py" /opt/update-center/update_center.py
pct push "$CTID" "$APP_DIR/index.html"       /opt/update-center/index.html
pct push "$CTID" "$APP_DIR/config.example.json" /etc/update-center/config.json
pct push "$CTID" "$APP_DIR/update-center.service" /etc/systemd/system/update-center.service

pct exec "$CTID" -- bash -c 'systemctl daemon-reload && systemctl enable --now update-center'

echo
echo "Dashboard: http://${IP%/*}:8088"
echo "1. edit /etc/update-center/config.json inside the CT (pve enter $CTID)"
echo "2. add the CT public key below to /root/.ssh/authorized_keys on every VM:"
pct exec "$CTID" -- cat /etc/update-center/id_ed25519.pub
echo "3. restart: pct exec $CTID -- systemctl restart update-center"
