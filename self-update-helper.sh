#!/bin/bash
# Root-owned helper installed by deploy.sh / deploy-remote.sh (path: /usr/local/libexec/uc-self-update).
# The update-center service user may run ONLY this file via sudo; it validates every argument
# and then performs the self-update of the container itself (OS packages + docker compose stacks + selected apps).
set -uo pipefail

# Special mode: workflow "apt cleanup" step (no update, no reboot)
if [ "${1:-}" = "apt-cleanup" ]; then
  shift
  [ "$#" -eq 0 ] || { echo "refusing extra arguments"; exit 2; }
  if ! command -v apt-get >/dev/null 2>&1; then
    echo "apt-get not found — skipping apt cleanup (not a Debian/Ubuntu host)"
    exit 0
  fi
  echo "running apt-get clean"
  apt-get -q clean || true
  echo "running apt-get autoremove"
  DEBIAN_FRONTEND=noninteractive apt-get -qy autoremove
  rc=$?
  echo "apt cleanup done rc=$rc"
  exit $rc
fi

ALLOW_REBOOT=1
RECREATE=1
EXCLUDE_PKGS=""
DOCKER_USER=""
APPS=""

for arg in "$@"; do
  case "$arg" in
    ALLOW_REBOOT=*) ALLOW_REBOOT="${arg#*=}" ;;
    RECREATE=*)     RECREATE="${arg#*=}" ;;
    EXCLUDE_PKGS=*) EXCLUDE_PKGS="${arg#*=}" ;;
    DOCKER_USER=*)  DOCKER_USER="${arg#*=}" ;;
    APPS=*)         APPS="${arg#*=}" ;;
    *) echo "refusing unknown argument"; exit 2 ;;
  esac
done

# strict validation — nothing from the caller is used unquoted
case "$ALLOW_REBOOT" in 0|1) ;; *) echo "bad ALLOW_REBOOT"; exit 2 ;; esac
case "$RECREATE" in 0|1) ;; *) echo "bad RECREATE"; exit 2 ;; esac
[[ "$EXCLUDE_PKGS" =~ ^[A-Za-z0-9@*_.:+,-]*$ ]] || { echo "bad EXCLUDE_PKGS"; exit 2; }
[[ "$DOCKER_USER" =~ ^([a-z_][a-z0-9_-]{0,31})?$ ]] || { echo "bad DOCKER_USER"; exit 2; }
for app in $APPS; do
  case "$app" in
    pihole|fluxer|tailscale|node-red|homebridge|octoprint) ;;
    *) echo "unknown app: $app"; exit 2 ;;
  esac
done

STATE=/var/lib/auto-update
mkdir -p "$STATE"
log() { echo "[$(date -Is)] $*"; }

run_docker() {
  if [ -n "$DOCKER_USER" ] && [ "$DOCKER_USER" != "root" ]; then
    local q; q=$(printf '%q ' docker "$@")
    su - "$DOCKER_USER" -c "$q"
  else
    docker "$@"
  fi
}
run_compose() { run_docker compose "$@"; }

log "OS update starting"
if command -v apt-get >/dev/null; then
  DEBIAN_FRONTEND=noninteractive apt-get -q clean
  DEBIAN_FRONTEND=noninteractive apt-get -q update
  DEBIAN_FRONTEND=noninteractive apt-get -qy --with-new-pkgs -o Dpkg::Options::=--force-confold upgrade
  [ -e /var/run/reboot-required ] && REBOOT_NEEDED=1 || REBOOT_NEEDED=0
elif command -v dnf >/dev/null; then
  if [ -n "$EXCLUDE_PKGS" ]; then dnf -qy upgrade --exclude="$EXCLUDE_PKGS"; else dnf -qy upgrade; fi
  needs-restarting -r >/dev/null 2>&1 && REBOOT_NEEDED=0 || REBOOT_NEEDED=1
elif command -v zypper >/dev/null; then
  zypper -q --non-interactive refresh
  zypper -q --non-interactive update
  zypper -q needs-rebooting >/dev/null 2>&1 && REBOOT_NEEDED=1 || REBOOT_NEEDED=0
else
  log "no supported package manager"; REBOOT_NEEDED=0
fi

DOCKER_AVAILABLE=0
if command -v docker >/dev/null; then
  if ! run_docker info >/dev/null 2>&1; then
    log "WARNING: docker not reachable as ${DOCKER_USER:-root} — skipping stacks (is the user in the docker group?)"
  else
    log "docker reachable as ${DOCKER_USER:-root}"
    DOCKER_AVAILABLE=1
  fi
fi
if [ "$DOCKER_AVAILABLE" = 1 ]; then
  mapfile -t STACKS < <(
    run_docker ps -aq --filter label=com.docker.compose.project 2>/dev/null | while read -r c; do
      run_docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}{{"\t"}}{{index .Config.Labels "com.docker.compose.project.working_dir"}}{{"\t"}}{{index .Config.Labels "com.docker.compose.project.config_files"}}' "$c"
    done | sort -u)
  for row in "${STACKS[@]}"; do
    IFS=$'\t' read -r proj dir files <<< "$row"
    [ -n "${proj:-}" ] || continue
    IFS=, read -ra farr <<< "$files"
    skip=0; for f in "${farr[@]}"; do grep -qiE 'autoupdate:[[:space:]]*"?false' "$f" && skip=1; done
    [ "$skip" = 1 ] && { log "skip $proj (autoupdate:false)"; continue; }
    opts=(); for f in "${farr[@]}"; do opts+=(-f "$f"); done
    log "stack $proj: pull (user ${DOCKER_USER:-root})"
    if run_compose -p "$proj" --project-directory "$dir" "${opts[@]}" pull; then
      if [ "$RECREATE" = 1 ]; then run_compose -p "$proj" --project-directory "$dir" "${opts[@]}" down || true; fi
      run_compose -p "$proj" --project-directory "$dir" "${opts[@]}" up -d --remove-orphans --wait || log "FAILED stack $proj"
    else
      log "FAILED pull $proj"
    fi
  done
fi

if [ -n "$APPS" ]; then
  log "updating selected apps"
  for app in $APPS; do
    case "$app" in
      pihole)
        if command -v pihole >/dev/null 2>&1; then log "app pihole: updating"; pihole -up || log "FAILED app pihole"
        else log "app pihole: not installed, skipped"; fi ;;
      fluxer)
        if su - fluxer -c 'command -v rexctl' >/dev/null 2>&1; then
          log "app fluxer: updating"
          if su - fluxer -c 'test -d /home/fluxer/fluxer-container' 2>/dev/null; then
            su - fluxer -c 'rexctl upgrade --yes --dir /home/fluxer/fluxer-container' || log "FAILED app fluxer"
          else
            su - fluxer -c 'rexctl upgrade --yes' || log "FAILED app fluxer"
          fi
        elif command -v rexctl >/dev/null 2>&1; then
          log "app fluxer: updating"; rexctl upgrade --yes || log "FAILED app fluxer"
        else log "app fluxer: not installed, skipped"; fi ;;
      tailscale)
        if command -v tailscale >/dev/null 2>&1; then log "app tailscale: updating"; tailscale update --yes || log "FAILED app tailscale"
        else log "app tailscale: not installed, skipped"; fi ;;
      node-red)
        if command -v node-red >/dev/null 2>&1; then log "app node-red: updating"; npm update -g node-red || log "FAILED app node-red"
        else log "app node-red: not installed, skipped"; fi ;;
      homebridge)
        if command -v homebridge >/dev/null 2>&1; then log "app homebridge: updating"; npm update -g homebridge || log "FAILED app homebridge"
        else log "app homebridge: not installed, skipped"; fi ;;
      octoprint)
        if command -v octoprint >/dev/null 2>&1; then log "app octoprint: updating"; pip install --upgrade octoprint || log "FAILED app octoprint"
        else log "app octoprint: not installed, skipped"; fi ;;
    esac
  done
fi

date +%s > "$STATE/lastrun"
if [ "$ALLOW_REBOOT" = 1 ]; then
  log "reboot (always after update; detected need=$REBOOT_NEEDED), rebooting"; touch "$STATE/reboot-pending"; sync; systemctl reboot
else
  log "done (reboot skipped: allow_reboot is off; detected need=$REBOOT_NEEDED)"
fi
