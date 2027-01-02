# update-center

A small self-hosted web dashboard for keeping a home-lab fleet of Linux VMs up to date: OS packages, Docker Compose stacks, well-known apps, and Proxmox snapshots, from one page, with workflows, schedules and email reports.

Stdlib-only Python 3 (no dependencies, no database) plus a single `index.html`. It runs in a tiny Debian LXC, SSHes into the VMs and talks to the Proxmox API for snapshots, VM lookup and power actions.

```
┌─────────────────────────────┐        SSH (key)        ┌───────────────┐
│  update-center LXC (:8088)  │ ──────────────────────► │ Linux VMs     │
│  update_center.py + UI      │   apt / dnf / zypper    │ (qemu + lxc)  │
│  config.json, logs, state   │   docker compose        └───────────────┘
└──────────────┬──────────────┘
               │ Proxmox API (token)
               ▼
        Proxmox VE (snapshots, power, VM list, guest-agent IP)
```

## Features

- **Dashboard**: hosts, online status, pending updates, reboot flag, stacks count, snapshots, last run; the row of the host currently being processed is highlighted; selecting a workflow filters the table to its hosts.
- **OS updates**: Debian/Ubuntu (`apt-get clean` → `apt-get update` → `apt-get upgrade --with-new-pkgs`), Alma/RHEL (`dnf`, optional package excludes), SUSE (`zypper`); after the upgrade the host is always rebooted when *allow reboot* is on (the update-center host itself is never restarted by a workflow, the app runs inside it).
- **Docker Compose**: stacks are discovered automatically from Docker labels (`com.docker.compose.project`), then `pull` → `down` → `up -d --remove-orphans --wait`. Optional per-host **Docker user** so compose runs as a non-root user (`su - <user>`); `autoupdate: "false"` label opts a stack out.
- **Well-known apps**: per-host optional update commands: Pi-hole (`pihole -up`), Tailscale, Node-RED/Homebridge (npm global), OctoPrint (pip), Fluxer (`rexctl upgrade` as the `fluxer` user).
- **Workflows**: ordered lists of steps per host, reorderable by drag & drop or ↑/↓, with optional schedule (daily/weekly/monthly/advanced cron) and a per-workflow email toggle. Step actions:
  `update` (snapshot + update + always reboot when `allow_reboot` is on) · `update_nosnap` (update + always reboot, no snapshot) · `delete existing snapshots` · `graceful shutdown + offline snapshot (stays off)` · `reboot (graceful)` · `shutdown` · `power off (PVE stop)` · `power on (PVE start, waits for SSH)` · `apt clean + autoremove` (Debian/Ubuntu hosts; skipped elsewhere).
- **Proxmox integration**: snapshots before updates (with blockers detection for PCI passthrough/RDM), snapshot pruning, offline snapshots, start/stop/reboot, VM list and guest-agent IP lookup for the Add-host wizard.
- **Notifications**: HTML emails (plain-text fallback) for per-host results and workflow summaries, test button, optional per-workflow suppression.
- **Security**: single password login (changeable in-app), optional CIDR access allow-list, audit log, dashboard password stored only as a PBKDF2 hash, Proxmox token and SMTP password encrypted at rest with a separate `secrets.key` (0600), host root key auth only (passwords used once for key setup and never stored).

## Requirements

| Where | Needs |
|---|---|
| Proxmox VE | 8.x or 9.x. A user, role and API token (see below). |
| LXC (app host) | Debian 12/13, ~512 MB RAM, 1 core, `python3`, `openssh-server`, `sudo` (installed by the deploy scripts). |
| Target VMs | Linux with SSH server and the app's public key in `/root/.ssh/authorized_keys` (the Add-host wizard can install it from a one-time root password). |
| Optional | `qemu-guest-agent` in VMs (auto-fills the IP during Add-host); Docker + Compose plugin on hosts you update; `fluxer` user with `rexctl` for Fluxer; SMTP account for notifications. |
| Workstation (deploy) | `bash`, `ssh`/`scp`. |

### Proxmox user, role and token

Run on the PVE node as root. The role needs read access, snapshot create/delete/rollback, power management and guest-agent visibility. On PVE 9 the guest-agent privilege is `VM.GuestAgent.Audit` (on PVE 8 it is `VM.Monitor`).

```bash
# 1. user + role
pveum user add updatecenter@pam
pveum role add UpdateCenter -privs "Sys.Audit VM.Audit VM.PowerMgmt VM.Snapshot VM.Snapshot.Rollback VM.GuestAgent.Audit"
# 2. permission on the root path (covers /vms, /nodes, ...)
pveum acl modify / --users updatecenter@pam --roles UpdateCenter
# 3. API token, privilege separation OFF so the token inherits the user's ACL
pveum user token add updatecenter@pam updatecenter --privsep 0
```

`pveum` prints the token secret once. The string you paste into the app is:

```
updatecenter@pam!updatecenter=<secret>
```

Notes:
- If you prefer `--privsep 1`, the ACL must be granted **to the token** (`pveum acl modify / --tokens 'updatecenter@pam!updatecenter' --roles UpdateCenter`).
- Removing a token drops its token ACL rows, not the user ACL, with `privsep 0` the user ACL is enough and nothing breaks.
- Check `/etc/pve/user.cfg` (grep for `acl:` and your user) if the token authenticates but sees no VMs.

## Installation

### Option A, create the LXC from the Proxmox host

1. Edit the variables at the top of `deploy.sh` (CTID, IP, bridge, gateway, storage, template).
2. On the PVE node: `bash deploy.sh`.

### Option B, deploy into an existing Debian LXC from your workstation

```bash
./deploy-remote.sh root@192.168.100.190
```

Both scripts install the app to `/opt/update-center`, config to `/etc/update-center/config.json`, logs/state to `/var/lib/update-center/logs`, install the root-owned self-update helper (`/usr/local/libexec/uc-self-update`, the only command the service user may run via sudo), generate an SSH key, create a **random dashboard password** (printed when a new `config.json` is created) and enable the systemd service (`http://<ct-ip>:8088`).

First steps after install:

1. Open `http://<ct-ip>:8088` and log in with the password printed by the deploy script (fresh installs get a random password; if you copied `config.json` by hand, the placeholder is `CHANGE-ME`), change it in **Settings → Change dashboard password**.
2. **Settings → Proxmox API**: URL (`https://<pve-ip>:8006`), token string, *Test connection* (should report the number of VMs visible), optionally *Keep snapshots*, *Snapshot prefix*, TLS verification.
3. **Settings → SMTP**: server/port/user/app password/from/to, tick *enabled* and the events you want, *Send test email*.
4. **Add host**: pick a VM (vmid, node, name, IP from the guest agent are filled automatically), *Test connection* / *Install SSH key* with the root password if the key isn't there yet, optionally set the **Docker user**, tick apps, Finish.

Later deploys of a newer version: `./deploy-remote.sh root@<ct-ip>` keeps the existing `config.json`.

### Configuration file

`/etc/update-center/config.json`, see `config.example.json`. Most values are editable in the Settings panel; example:

```json
{
  "listen_port": 8088,
  "tls_cert": "", "tls_key": "",
  "auth": { "password": "CHANGE-ME" },
  "ssh_key": "/etc/update-center/id_ed25519",
  "ssh_user": "root",
  "log_dir": "/var/lib/update-center/logs",
  "allow_cidrs": ["192.168.100.0/24"],
  "smtp": { "enabled": false, "host": "smtp.gmail.com", "port": 587, "tls": "starttls",
            "user": "you@gmail.com", "password": "app-password",
            "from": "you@gmail.com", "to": ["you@gmail.com"],
            "notify": ["ok", "failed", "batch"] },
  "pve": { "url": "https://192.168.100.10:8006", "token": "user@pam!tokenid=secret",
           "verify_tls": false, "snapshot_prefix": "pre-update", "keep_snapshots": 2 },
  "hosts": []
}
```

Plaintext values are only an *input* form: you may write `auth.password`, `smtp.password` and `pve.token` when creating the file by hand, and the app replaces them on first start with `auth.password_hash` (PBKDF2-SHA256) and encrypted `smtp.password_enc` / `pve.token_enc` (key in `/etc/update-center/secrets.key`, 0600). After that, `config.json` never contains the plaintext password, token or SMTP password again.

Per-host fields (managed by the UI): `id`, `name`, `ssh`, `vmid`, `node`, `type` (`qemu`/`lxc`), `self`, `allow_reboot`, `exclude_pkgs`, `docker_user`, `depends_on`, `postboot`, `verify_services`, `apps`.

## How an update runs

1. Optional Proxmox snapshot (`<prefix>-YYYYMMDD-HHMMSS`, old ones pruned beyond *keep snapshots*; skipped when PCI/RDM passthrough blocks it).
2. The script `/usr/local/sbin/auto-update.sh` is pushed to the host and executed over SSH as root:
   - package upgrade with the distro's package manager: Debian/Ubuntu run `apt-get clean`, `apt-get update`, `apt-get upgrade --with-new-pkgs` (installs new dependency packages such as kernel images/headers, no removals); `dnf upgrade` with `exclude_pkgs`; `zypper update`,
   - compose stacks discovered via Docker labels → `pull` → `down` → `up -d --remove-orphans --wait` (as `docker_user` when configured, otherwise root),
   - selected app update commands,
   - reboot when *allow reboot* is on (always, not only when the OS asks for it).
3. If a reboot happened the app waits for the host to go **down**, then to answer SSH again; otherwise it just checks reachability.
4. Post-boot services are started (`postboot`, e.g. `mysqld` on a Zabbix appliance), `verify_services` must report `active`.
5. The host is probed (OS, pending updates, stacks, reboot flag), state is written, notifications are sent, audit log records the run.

`update` steps reboot **every time** after the package upgrade (as long as *allow reboot* is on for the host), regardless of whether the OS flagged a reboot as required, so a following `apt clean + autoremove` step runs on the freshly booted system. Exception: the **update-center host itself** (`self`) is never rebooted by a workflow (that would kill the running app/process); its packages and stacks still update. The `apt clean + autoremove` action runs `apt-get clean` and `apt-get -y autoremove` on Debian/Ubuntu hosts and logs a skip on hosts without `apt-get`.

Snapshots are not rolled back automatically, use the snapshot button in the dashboard if a host misbehaves; `delete existing snapshots` is available as a workflow step.

## Workflows and schedules

- A workflow is an ordered list of `(host, action)` steps. Steps can be dragged or moved with ↑/↓; new steps append at the end.
- Optional schedule with plain choices (daily / weekly / monthly) or a raw 5-field cron (`minute hour day month weekday`, container local time, weekday 0/7 = Sunday). A background thread runs matching workflows once per minute.
- Each workflow has an email toggle; the global SMTP switch and *Notify on* checkboxes still apply.
- The default workflow (`_default`) updates every host, in dependency order.
- Steps run **sequentially**; if a step ends in `failed` the remaining steps of that workflow are marked `skipped` and the workflow stops. Each step produces its own run log (visible via **⋯ → Last run log** / the workflow run output).

### Workflow steps in detail

Editor labels are shown in quotes; the internal action name follows.

- **`update`, "update (snapshot + always reboot)"**
  1. Takes a Proxmox snapshot of the VM named `<snapshot_prefix>-YYYYMMDD-HHMMSS` (`pre-update` by default) and waits until Proxmox reports the snapshot task finished; old snapshots beyond *keep snapshots* are pruned (newest first). Skipped with a log note when the VM cannot be snapshotted (PCI/RDM passthrough) or no `vmid`/Proxmox is configured.
  2. Installs `/usr/local/sbin/auto-update.sh` on the host over SSH (the update-center host itself uses the root-owned helper instead) and runs it: distro package upgrade (`apt-get clean` → `apt-get update` → `apt-get upgrade --with-new-pkgs` on Debian/Ubuntu, `dnf` with `exclude_pkgs`, `zypper`), discover and update all Docker Compose stacks (`pull` → `down` → `up -d --remove-orphans --wait`, as `docker_user` when set, skipping stacks labelled `autoupdate: "false"`), then the host's selected app updates (Pi-hole, Fluxer, Tailscale, Node-RED, Homebridge, OctoPrint).
  3. **Reboots the host every time** when *allow reboot* is on for that host (even if the OS did not flag a reboot as needed); if *allow reboot* is off it logs a skip. The app then waits for the host to go down and come back over SSH (15 min timeout). On the **update-center host itself** (`self`) the reboot is always disabled, the app runs inside that container, so restarting it would kill the running workflow; packages/stacks are still updated and the log says `self-update: container reboot disabled`.
  4. Starts `postboot` services (e.g. `mysqld` on the Zabbix appliance), checks `verify_services` are `active`, probes OS/updates/stacks state and records the run (email notification if enabled).
  - The snapshot is **not** rolled back automatically, use the dashboard snapshot button to roll back. The snapshot stays available for the workflow's following steps (e.g. `apt clean + autoremove` runs on the freshly rebooted system).
- **`update_nosnap`, "update (no snapshot + always reboot)"**
  - Same as `update` (package upgrade, compose stacks, apps, **always reboot** when *allow reboot* is on, except `self`, which is never rebooted, postboot/verify/probe) but **takes no Proxmox snapshot** first. Useful for hosts without snapshot capability or when you manage snapshots yourself.
- **`delsnap`, "delete existing snapshots"**
  - Deletes all Proxmox snapshots of that VM (pre-update and offline ones), newest first, waiting for each delete task; logs each deleted snapshot. Succeeds immediately with a log note if the VM has no snapshots. Requires a configured `vmid` and Proxmox API access.
- **`offline_snapshot`, "graceful shutdown + offline snapshot (stays off)"**
  - Gracefully shuts the VM down via the Proxmox API (`shutdown`, waits up to 5 min for `stopped`), takes an offline snapshot, and **leaves the VM powered off** for the next steps (e.g. another host that needs this service stopped). Pair it with `start` later in the workflow.
- **`reboot`, "reboot (graceful)"**
  - Issues `sync; systemctl reboot` over SSH, waits for the host to go down and answer SSH again (15 min). Does not depend on pending updates. Refused for the update-center host itself (`cannot reboot the update-center host from a workflow`), it cannot restart its own LXC mid-workflow; restart that container manually from Proxmox if ever needed (self-update never reboots it either).
- **`shutdown`, "shutdown (graceful)"**
  - Graceful ACPI/hypervisor shutdown via Proxmox (`shutdown`), waits up to 5 min for the VM to stop; leaves it powered off. SSH is not used. Avoid on the update-center host itself, stopping the app's LXC kills the dashboard mid-workflow.
- **`stop`, "power off (PVE stop)"**
  - Immediate hard power-off via Proxmox (`stop`), waits up to 3 min for `stopped`. Like pulling the plug, use `shutdown` for a clean stop. Same warning: don't target the update-center host itself.
- **`start`, "power on (PVE start)"**
  - Starts the VM via Proxmox (`start`), waits up to 5 min for `running`, then (for non-self hosts) waits up to 10 min for SSH to become reachable. Fails the step if the VM never becomes reachable.
- **`apt_cleanup`, "apt clean + autoremove"**
  - Runs `apt-get clean` and `apt-get -y autoremove` (non-interactive) on the host over SSH and logs the output. Intended to follow a reboot of an update step so the previous kernel is only removed after the new one booted successfully. On hosts without `apt-get` (e.g. AlmaLinux/Zabbix) it logs `apt-get not found, skipping` and succeeds. On the update-center LXC it runs through the root helper (`uc-self-update apt-cleanup`). Any non-zero exit marks the step failed.

**Proxmox API steps** (`delsnap`, `offline_snapshot`, `shutdown`, `stop`, `start`, and the snapshot part of `update`) require a configured Proxmox URL/token and the host to have a `vmid`. **SSH steps** (`update`, `update_nosnap`, `reboot`, `apt_cleanup`, the script part of `update`) require root SSH key access from the app to the host; the update-center host itself (`self`) runs the update and apt-cleanup commands locally through the root-owned helper instead of SSH.

## Security notes

- Set `"cookie_secure": true` in `config.json` when serving behind an HTTPS reverse proxy (cookies are marked `Secure` automatically when `tls_cert`/`tls_key` are set).

- Everything is served over HTTP unless you set `tls_cert`/`tls_key`; put it behind a reverse proxy if you need TLS.
- `allow_cidrs` restricts which client networks may open the dashboard; a list that would lock out the saving client is refused.
- The Proxmox token, SMTP password and SSH key live on the LXC in `/etc/update-center` (mode 0700/0600, owned by the service user).
- Secrets in `config.json` are not stored in plaintext: the SMTP password and Proxmox API token are encrypted (`smtp.password_enc`, `pve.token_enc`, AES-like HMAC-SHA256 stream + HMAC tag, stdlib only) with a random 32-byte key in `/etc/update-center/secrets.key` (mode 0600). The dashboard password is stored only as a salted PBKDF2-HMAC-SHA256 hash (`auth.password_hash`, 200k iterations). Plaintext values are migrated automatically on first start; keep `secrets.key` with your config backups, if it is lost, re-enter the token/password in Settings.
- The app never stores VM root passwords (only used for a one-time key install).
- Logs and audit trail: `/var/lib/update-center/logs/` (`run-*.log`, `audit.jsonl`, `state.json`).

## Limitations

- Linux targets only (apt/dnf/zypper). Windows VMs can exist in Proxmox but are not updated by this tool.
- Docker Compose operations require Docker + Compose v2 on the target host.
- No automatic rollback on failed update (snapshot is kept for manual rollback).
- Single Proxmox node/cluster endpoint; no multi-cluster support.
- The update-center host itself (`self`) is never rebooted or stopped by workflows, the app runs inside that container; restart it manually from Proxmox if needed.

## Development

- Layout: `update_center.py` (HTTP server, scheduler, Proxmox/SSH/mail logic, embedded host script), `index.html` (dashboard, no build step), `self-update-helper.sh` (root-owned helper installed as `/usr/local/libexec/uc-self-update`), `deploy.sh` / `deploy-remote.sh`, `update-center.service`, `config.example.json`, `CHANGELOG.md`, `VERSION`, `LICENSE`, `DESIGN.md` (visual direction, palette and dials).
- Run locally: `UC_CONFIG=/path/to/config.json UC_PORT=18088 python3 update_center.py` and open `http://127.0.0.1:18088`.
- Everything changed is versioned: bump `VERSION`, add a `CHANGELOG.md` entry, commit, tag `vX.Y.Z`.

## License

MIT, see [LICENSE](LICENSE).
