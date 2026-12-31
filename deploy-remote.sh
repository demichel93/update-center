#!/bin/bash
# Deploy update-center into an ALREADY CREATED LXC, from your workstation (no PVE host access needed).
# Usage: ./deploy-remote.sh root@192.168.100.190
set -euo pipefail

CT="${1:?usage: $0 root@<ct-ip>}"
APP_DIR="$(cd "$(dirname "$0")" && pwd)"

# one password prompt for the whole run: multiplex all ssh/scp over one ControlMaster socket
CTL="$(mktemp -u /tmp/uc-deploy-ctl.XXXXXX)"
SSH="ssh -o ControlMaster=auto -o ControlPath=$CTL -o ControlPersist=5m -o StrictHostKeyChecking=accept-new -o ConnectTimeout=10"
SCP="scp -o ControlPath=$CTL"
cleanup() { ssh -o ControlPath="$CTL" -O exit "$CT" >/dev/null 2>&1 || true; rm -f "$CTL"; }
trap cleanup EXIT

echo "-> authenticating (password asked once)..."
$SSH "$CT" true

echo "-> preparing CT (python3, sshd, sudo, user, dirs)"
$SSH "$CT" 'export DEBIAN_FRONTEND=noninteractive; apt-get -qq update && apt-get -qq -y install python3 openssh-server sudo >/dev/null; \
           id -u update-center >/dev/null 2>&1 || useradd -r -d /var/lib/update-center -s /usr/sbin/nologin update-center; \
           mkdir -p /opt/update-center /etc/update-center /var/lib/update-center/logs; \
           echo "update-center ALL=(root) NOPASSWD: /usr/local/libexec/uc-self-update" > /etc/sudoers.d/update-center; \
           chmod 440 /etc/sudoers.d/update-center'

echo "-> pushing files"
$SCP "$APP_DIR/update_center.py"     "$CT:/opt/update-center/update_center.py"
$SCP "$APP_DIR/index.html"           "$CT:/opt/update-center/index.html"
$SCP "$APP_DIR/VERSION"              "$CT:/opt/update-center/VERSION" 2>/dev/null || true
$SCP "$APP_DIR/update-center.service" "$CT:/etc/systemd/system/update-center.service"

echo "-> installing root-owned self-update helper"
$SSH "$CT" 'mkdir -p /usr/local/libexec; rm -f /var/lib/update-center/self-update.sh'
$SCP "$APP_DIR/self-update-helper.sh" "$CT:/usr/local/libexec/uc-self-update"
$SSH "$CT" 'chown root:root /usr/local/libexec/uc-self-update; chmod 755 /usr/local/libexec/uc-self-update'

echo "-> config (existing config.json kept)"
$SCP "$APP_DIR/config.example.json" "$CT:/opt/update-center/config.example.json"
GEN_OUT=$($SSH "$CT" 'if [ ! -f /etc/update-center/config.json ]; then cp /opt/update-center/config.example.json /etc/update-center/config.json; PW=$(python3 -c "import secrets;print(secrets.token_urlsafe(12))"); sed -i "s/CHANGE-ME/$PW/" /etc/update-center/config.json; echo "PASSWORD:$PW"; fi')
GEN_PW="${GEN_OUT#PASSWORD:}"

echo "-> ssh key + ownership for the service user"
$SSH "$CT" '[ -f /etc/update-center/id_ed25519 ] || ssh-keygen -t ed25519 -N "" -f /etc/update-center/id_ed25519 >/dev/null; \
           chown -R update-center:update-center /opt/update-center /etc/update-center /var/lib/update-center; \
           chmod 700 /etc/update-center; chmod 600 /etc/update-center/id_ed25519 /etc/update-center/config.json'

echo "-> enabling/restarting service"
$SSH "$CT" 'systemctl daemon-reload && systemctl enable update-center && systemctl restart update-center && sleep 1 && systemctl is-active update-center && grep -m1 . /opt/update-center/VERSION 2>/dev/null || true'

echo
echo "Dashboard: http://${CT#root@}:8088"
[ -n "$GEN_PW" ] && echo "Generated dashboard password: $GEN_PW"
echo "1) edit /etc/update-center/config.json in the CT (hosts + pve token)"
echo "2) add this public key to /root/.ssh/authorized_keys on every VM (or use the Setup SSH button):"
$SSH "$CT" 'cat /etc/update-center/id_ed25519.pub'
echo "3) ssh root@${CT#root@} 'systemctl restart update-center'"
