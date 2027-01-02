# Changelog

All notable changes to **update-center** are documented here.

## [v0.28.0] - 2026-12-31

### Changed
- antislop compliance pass:
  - Removed every em dash from UI strings, logs, README and CHANGELOG (colon/period wording instead).
  - Structure and semantics: page heading is `<h1>`, dialog titles are `<h2>`, added a `<footer>` landmark with version + GitHub link, table headers use `scope="col"`.
  - Login page: visible `Password` label, viewport meta, 16px control font, 44px button, `role="alert"` error.
  - Keyboard/accessibility: modal focus trap and focus restore to the trigger; toast announced with `role="status" aria-live="polite"`; pointer cursor base layer for selects/labels/checkboxes; `not-allowed` on disabled controls.
  - Mobile: table keeps all columns inside its scroll container with a visible scroll hint (no hidden columns), 44px touch targets for buttons/inputs/nav, wider gap between row actions.
  - States: persistent error bar (`#errbar`, role=alert) when `/api/state` fails, hidden again on success.
  - Motion/decoration: infinite active-row pulse replaced by a static tint; schedule pill uses the word "scheduled" instead of an emoji.
  - Direction recorded in `DESIGN.md` (vCenter-inspired dark console, dial ENERGY 1 / RHYTHM 1 / MOTION 1, palette, typography, shape, icon and logo-monogram decisions).
  - Comment cleanup in `update_center.py` (removed decorative separators, trimmed over-long notes, kept functional markers) and in `index.html`.

### Verified
- Python compile, JS syntax, duplicate-ID and inline-handler checks, `build_script()` injection still works, unslop detector 0, impeccable detect clean.
- Live browser check: login label, `<h1>Hosts</h1>`, footer version, Settings dialog Escape close, 375px viewport without overflow and with scroll hint visible.

## [v0.27.2] - 2026-12-31

### Changed
- README review: updated stale statements after the recent changes, OS updates feature bullet (apt clean/update/upgrade sequence + always reboot), self-host exception in the reboot explanation and in the `update_nosnap` step, `reboot`/`shutdown`/`stop` step notes about the update-center host itself, SSH vs local-helper clarification, Limitations bullet for the self host, and Development layout now lists `self-update-helper.sh` and `LICENSE`.

### Verified
- Docs only; statements checked against `do_update`/`run_workflow_batch` and the update/helper scripts.

## [v0.27.1] - 2026-12-31

### Fixed
- **Self-update killed the app/workflow**: updating the update-center host itself (`self`) after the always-reboot change passed `ALLOW_REBOOT=1` to the helper, which restarted the container mid-run, the update-center process died, the run was left `running` and marked `interrupted` after boot (workflow aborted). For `self`, `do_update()` now always passes `ALLOW_REBOOT=0` and logs `self-update: container reboot disabled (update-center runs inside this host)`; packages/compose stacks still update, no restart. README notes this for the `update` step.

### Verified
- Mocked `do_update` on a `self` host: Popen argv `['sudo','-n','/usr/local/libexec/uc-self-update','ALLOW_REBOOT=0']`, log line present, status `ok`; Python compile.

## [v0.27.0] - 2026-12-31

### Changed
- Debian/Ubuntu update sequence in `AUTO_UPDATE_SH` and `self-update-helper.sh` now follows the user's routine: `apt-get clean` → `apt-get update` → `apt-get upgrade --with-new-pkgs` (non-interactive, `--force-confold` kept). `--with-new-pkgs` matches `apt upgrade` semantics: new dependency packages (new kernel image/headers for `linux-image-amd64` metas) are installed, so kernel security updates are no longer left "kept back", without permitting package removals like `full-upgrade`. README updated for the new apt sequence.

### Verified
- Python compile, `bash -n self-update-helper.sh`, both scripts show the clean/update/upgrade lines; on nas-linux, `apt-get -s full-upgrade` earlier confirmed the previously held-back kernel metas require the new 6.1.0-61 image/headers, which `--with-new-pkgs upgrade` allows.

## [v0.26.3] - 2026-12-31

### Fixed
- **Update step reboot detection regression**: `do_update()` looked for the old script message `"reboot required, rebooting"` to decide whether a reboot happened, so after the always-reboot change it treated reboots as no-op, skipped waiting for the host to go down and come back, and marked the update `ok` while the VM was still going down, causing the following `apt clean + autoremove` step to fail with `ssh: connect ... Connection refused`. Detection now also matches `", rebooting"`, restoring the down/up wait (log: `waiting for host to go down...` → `host rebooted and reachable`).

### Verified
- Mocked `do_update` with the real script output line `reboot (always after update; detected need=0), rebooting` → `wait_reboot` called (1), `wait_ssh` not called, status `ok`, log shows `waiting for host to go down...` / `host rebooted and reachable`; Python compile.

## [v0.26.2] - 2026-12-31

### Changed
- README: added a "Workflow steps in detail" section describing every workflow action (`update`, `update_nosnap`, `delsnap`, `offline_snapshot`, `reboot`, `shutdown`, `stop`, `start`, `apt_cleanup`), what it does, waits/timeouts, reboot behaviour, Proxmox vs SSH requirements and self-host restrictions, plus a note that failed steps skip the rest of the workflow.

### Verified
- Docs only; action descriptions checked against `run_workflow_batch` and the update scripts.

## [v0.26.1] - 2026-12-31

### Changed
- Workflow editor label for `update_nosnap` now reads **"update (no snapshot + always reboot)"** (behaviour was already always-reboot; README clarified for both update actions).

### Verified
- JS syntax check clean, label checked in WF_ACTIONS; no backend logic changed.

## [v0.26.0] - 2026-12-31

### Added
- New workflow step **`apt clean + autoremove`** (`apt_cleanup`): runs `apt-get clean` and `apt-get -y autoremove` (non-interactive) on Debian/Ubuntu hosts over SSH; logs a skip and succeeds on hosts without `apt-get`. On the update-center host itself it runs through the root-owned helper (`uc-self-update apt-cleanup`, strict arg check). Shown in the workflow editor action list; included in backend action validation. Intended to be placed after an OS update/reboot.

### Changed
- **`update` / `update_nosnap` now always reboot after the package upgrade** when *allow reboot* is on for the host, no longer conditional on the OS reporting a required reboot (log line: `reboot (always after update; detected need=…)` or `reboot skipped: allow_reboot is off`). Same behaviour in the remote update script and the self-update helper.
- Workflow editor label for update changed to "update (snapshot + always reboot)"; README updated (workflow actions, how an update runs).

### Verified
- Mocked workflow batch: `apt_cleanup` remote command contains `apt-get -q clean` and `apt-get -qy autoremove`, run log shows step output and `finished rc=0`, status `ok`; non-zero rc → step `failed` and host recorded in `failed`. Helper: `apt-cleanup` on a non-apt host prints skip and exits 0; extra arguments rejected (exit 2). Both update scripts show the unconditional `ALLOW_REBOOT=1` reboot branch. Python compile, JS syntax, handler/id/wf-action drift clean, unslop 0, impeccable align 0, `bash -n` ok.

## [v0.25.1] - 2026-12-31

### Changed
- README updated for the secrets-at-rest behaviour: Security feature bullet, deploy-generated random password note, and configuration-file section explaining that plaintext `auth.password` / `smtp.password` / `pve.token` are only an input form replaced on first start by `auth.password_hash` and encrypted `smtp.password_enc` / `pve.token_enc`.

### Verified
- Docs only; no code changes.

## [v0.25.0] - 2026-12-31

### Security
- **Secrets no longer stored in plaintext in `config.json`**:
  - `smtp.password` and `pve.token` are encrypted at rest (`smtp.password_enc`, `pve.token_enc`) with a stdlib-only authenticated cipher (HMAC-SHA256 keystream + HMAC-SHA256 tag, random 16-byte nonce per save, `enc:v1:` prefix). The 32-byte key is generated automatically in `/etc/update-center/secrets.key` (mode 0600, next to `config.json`). Tampering or a wrong key is rejected; the server refuses to start with a clear message instead of silently using blanks.
  - The dashboard admin password is stored only as a salted **PBKDF2-HMAC-SHA256 hash** (`auth.password_hash`, 200,000 iterations) and never written back in plaintext; login, Basic auth and password change use constant-time verification.
  - Existing configs are migrated automatically on first start (plaintext fields are encrypted/hashed and removed from the file); every save rotates the encryption nonce.
  - `secrets.key` must be kept with config backups, if lost, re-enter the Proxmox token / SMTP password in Settings (the dashboard password must then be reset in `config.json`).

### Verified
- Migration test: plaintext config → disk contains only `password_enc`/`token_enc` and `auth.password_hash`, no plaintext; values round-trip in-process and in a fresh interpreter; two saves produce different ciphertexts decrypting to the same value; tampered ciphertext and wrong key both raise. API login with migrated hash, password change (new hash stored, old sessions 401, new cookie 200), settings save preserving encrypted SMTP password. Python compile, JS syntax, handler/id checks, unslop 0, impeccable align 0, deploy scripts `bash -n`.

## [v0.24.1] - 2026-12-31

### Added
- MIT `LICENSE` (Copyright 2026 Michał Demichelski); README links to it. Repository is now public.

### Verified
- File added, README link updated; no code changed.

## [v0.24.0] - 2026-12-31

### Security
- **Auth fails closed**: an empty/missing `auth.password` now refuses logins (`403`) and all `/api/*` return `401` instead of granting access; startup logs a warning when the password is empty or still `CHANGE-ME`.
- **No default password on deploy**: `deploy.sh` and `deploy-remote.sh` generate a random dashboard password when creating `config.json` and print it.
- **Password change rotates sessions**: changing the password clears all sessions and issues a fresh cookie to the caller; every other session is logged out.
- **Self-update helper is root-owned**: the service user can no longer write a script that root executes. New root-owned `/usr/local/libexec/uc-self-update` (installed by both deploy scripts, only sudoers target) validates its `KEY=VALUE` arguments strictly (reboot/recreate flags, package excludes regex, docker username regex, app names from a fixed whitelist) and performs the OS + compose + apps update itself. Old app-writable `self-update.sh` is removed on deploy.
- **CSRF tightened**: POSTs carrying a session cookie must have a same-origin `Origin` (or `Referer`); missing/`null` origins are accepted only for non-cookie (Basic/script) clients.
- **Content-Length validated** before reading the body: non-numeric, negative or oversized values are rejected (no uncaught errors, no blocking `read(-1)`).
- **Config validation**: `ssh` target, `node`, `exclude_pkgs`, `postboot` and `verify_services` are regex-validated on save; remote env prefix is shell-quoted and the self-update arguments are validated again by the root helper.
- **`/api/hosts/testssh`** only connects to targets resolving exclusively to private/loopback/link-local addresses (no internet probing from the CT).
- **Optional `cookie_secure: true`** in `config.json` for HTTPS reverse-proxy setups (Secure cookie is also set automatically when TLS is enabled).
- Session pruning runs on every authenticated request, not only on login.

### Fixed
- Inline `onclick` handlers carrying escaped values were replaced by `data-*` attributes + event listeners for row Update / ⋯ menu / snapshot rollback buttons (defense against XSS if a server-side validation gap opens).
- README: fixed the redacted `update...nter` example in the privsep-1 ACL line, documented the generated password, self-update helper and `cookie_secure`.

### Verified
- Live HTTP tests: unauth `/api/state` 401; login 200; cookie POST without Origin 403, with matching Origin 200, `Origin: null` 403; bad and negative `Content-Length` 400; password change 200 + old cookie 401 + new cookie 200; host save rejects ssh/exclude/postboot/node injection strings (400); testssh rejects `8.8.8.8` and allows `127.0.0.1` path; empty password → login 403, state 401.
- `bash -n` on `deploy.sh`, `deploy-remote.sh`, `self-update-helper.sh`; helper rejects bad `DOCKER_USER`/`EXCLUDE_PKGS` with exit 2; Python compile, JS syntax, handler/id checks, unslop 0, impeccable detect clean, measure align 0.

## [v0.23.2] - 2026-12-31

### Changed
- Left-panel navigation behaves consistently: **Settings** now opens as an overlay dialog above the Hosts view (hosts blurred behind, wide modal, Escape/backdrop closes) instead of pushing the page down; Workflows, Add host and Audit log were already overlays over Hosts. The active sidebar item follows what is open (`setNav`) and returns to **Hosts** when the dialog closes.

### Verified
- Browser: Settings opens as fixed overlay (`display:flex`, `position:fixed`, 733 px card at 780 viewport), Escape closes and nav returns to `nav_hosts`; audit active state checked; 390 px settings overlay has no horizontal overflow (`390/390`); Python compile, JS syntax, handler/id checks, unslop 0, impeccable detect clean, measure align 0.

## [v0.23.1] - 2026-12-31

### Fixed
- Impeccable detector findings from the redesign: table headers raised from 10.5px to 11px, brand mark text 10.5px → 11px, primary button hover darkened (`#145d99`, was 3.9:1 contrast), brand mark gradient darkened for white text, sidebar section label contrast raised (`#7a94ad`), same tweaks applied to the login page. Detector now reports 0 findings and 0 advisories.

### Verified
- `impeccable detect index.html` clean, `impeccable measure align` 0 findings, unslop detector 0, Python compile, JS syntax.

## [v0.23.0] - 2026-12-31

### Changed
- vCenter-style redesign: dark navy top bar with brand mark and connection pills, left navigation sidebar (Hosts / Workflows / Add host / Settings / Audit log), page heading, toolbar with workflow selector and Run workflow, summary as stat cards, Clarity-like data grid (blue accent `#3da9ff`, squared badges, blue primary buttons, 4 px radii, row hover/active in blue), restyled modals, run log and toasts; login page matches the same theme. Navigation collapses to a scrollable horizontal strip on small screens; table columns keep the mobile hiding rules and no longer force horizontal scrolling at 1280 px.

### Verified
- Python compile, JS syntax, handler/action/id checks, unslop detector 0, `impeccable measure align` 0 findings over 62 elements; screenshots at 375/768/1280/1920 inspected (phone fits 375 px exactly, no horizontal page scroll); live smoke login page + `/api/state`.

## [v0.22.3] - 2026-12-30

### Changed
- Email notifications are now traceable: `notify_run` / `notify_batch` return `(ok, msg)` and write `mail.sent`, `mail.failed` or `mail.skip` (with the reason: SMTP disabled, status/batch tick not selected) to the audit log. Update run logs gain a final `email notification: sent|skipped (…)|failed` line, visible in the run log and **Last run log** modal. The workflow editor shows a hint that the checkbox requires SMTP to be enabled in Settings.

### Verified
- Mocked `notify_run`/`notify_batch`: disabled → `mail.skip` "SMTP disabled", unticked status/batch → skip with reason, enabled → `mail.sent`; Python compile, JS syntax, unslop detector 0, impeccable align 0.

## [v0.22.2] - 2026-12-30

### Added
- `README.md`: overview, architecture, feature list, prerequisites (including the exact Proxmox user/role/token setup and the PVE 9 `VM.GuestAgent.Audit` privilege), installation with both deploy scripts, configuration reference, how an update runs, workflows/schedules, security notes, limitations and development notes.

## [v0.22.1] - 2026-12-30

### Verified
- Python compile, no unused module-level functions, no duplicate ids, all inline handlers defined, JS syntax, unslop detector 0, `impeccable measure align` 0 findings; live smoke: `/api/state` 200 with version/hosts/workflows; earlier mocks for start-wait and install-retry re-checked.

## [v0.22.0] - 2026-12-30

### Fixed
- **power on (PVE start)** workflow action now waits for SSH after the VM reports running (up to 10 min), so the following update step no longer starts before the guest is reachable.
- Update runs: if installing the script fails over SSH (host still booting), the app logs it, waits up to 5 min for SSH, retries the install, and fails the run with a clear error if it still can't connect. A script that exits non-zero without producing any output is now also treated as failure (previously a 255 ssh failure could be ignored).

### Verified
- Mocked start action: log shows `host is running` → `waiting for host to be reachable...` → `host reachable`, `wait_ssh(h, 600)` called; mocked update with install rc 255 then 0 retries and succeeds; Python compile, unslop detector 0.

## [v0.21.2] - 2026-12-30

### Fixed
- Reboot steps (workflow "reboot" and update runs that rebooted) raced past the reboot: the old wait only checked whether SSH answered, which it still did while the host was shutting down. Now the app waits for the host to **go down** first (`wait_reboot`: SSH must fail within 3 min), then for it to come back (up to 15 min). Update runs detect "reboot required, rebooting" in the script output and use the same two-phase wait.

### Verified
- Mocked `wait_reboot`: never-down → False, down-then-up → True; update-path reboot log lines; Python compile, unslop detector 0.

## [v0.21.1] - 2026-12-30

### Verified
- Python compile, no unused module-level functions, no duplicate ids, all inline handlers defined, every icon-only button has an aria-label, JS syntax, unslop detector 0, `impeccable measure align` 0 findings; workflow step rows (handle + up/down/remove) checked on 390 px phone, no horizontal overflow and readable wrapping; live smoke: workflow step order saved and returned unchanged, `notify_email` defaulting to `true`.

## [v0.21.0] - 2026-12-30

### Added
- Workflow steps can be reordered: each step has a numbered drag handle (`⠿`, HTML5 drag & drop) plus ↑ / ↓ buttons for touch/keyboard use; order saves with the workflow. "+ Add step" still appends, add anywhere then drag it into place.

### Verified
- Chromium: ↑ on step 3 swaps it with step 2 and renumbers; synthetic dragstart/dragover moves the first step to the end, no `dragging` class left behind; JS syntax, unslop detector 0, impeccable align 0.

## [v0.20.1] - 2026-12-30

### Verified
- Python compile, no unused module-level functions, no duplicate ids, every inline handler defined, workflow action lists match, JS syntax, unslop detector 0, `impeccable measure align` 0 findings; workflow editor checked on desktop and 390 px phone (notify checkbox visible/default on, no overflow); live smoke: `notify_email=false` persists and `/api/state` reports booleans for all workflows (including the default one).

## [v0.20.0] - 2026-12-30

### Added
- Per-workflow **"send email notifications for this workflow"** checkbox in the workflow editor (`notify_email`, default on). When off, that workflow suppresses both per-host run mails and its batch summary (manual, scheduled and workflow-editor runs all honour it); with it on, the global SMTP enabled + "Notify on" rules still apply.

### Verified
- Mocked workflow run: `notify=False` → 0 mails, `notify=True` → per-host ok mail + batch summary; workflow save persists `notify_email=false` and `/api/state` returns booleans for all workflows; Python compile, JS syntax, unslop detector 0, impeccable align 0.

## [v0.19.1] - 2026-12-30

### Verified
- Python compile, no unused module-level functions, duplicate ids none, all inline handlers defined, workflow action lists match backend/frontend, JS syntax, unslop detector 0, `impeccable measure align` 0 findings; host editor with Docker user field checked on desktop and 390 px phone (no overflow); live smoke: save with `docker_user=michalm` (200, reflected in `/api/state`), invalid username rejected (400).

## [v0.19.0] - 2026-12-30

### Added
- Per-host **Docker user** (`docker_user`, optional): when set, every docker command in the update script, stack discovery (`ps`/`inspect`) and `docker compose pull/down/up`, runs as that user via `su - <user> -c …`; empty/root keeps the old behaviour. The script logs which user it uses and warns if the user cannot reach the docker socket. Field is in the Add-host wizard and Edit-host dialog; username validated (`[a-z_][a-z0-9_-]*`).

### Verified
- Host save accepts `michalm`, rejects invalid usernames; generated script passes `bash -n`; `run_compose` quoting tested with spaces in project/path through a fake `su`/`docker`; Python compile, JS syntax, unslop detector 0, impeccable align 0.

## [v0.18.1] - 2026-12-30

### Verified
- Python compile, no unused module-level functions, no duplicate ids, every inline handler defined, backend `WORKFLOW_ACTIONS` and frontend `WF_ACTIONS` match exactly, JS syntax, unslop detector 0, `impeccable measure align` 0 findings; workflow editor shows the reboot action in Chromium; live smoke: workflow with `reboot` step saves (200).

## [v0.18.0] - 2026-12-30

### Added
- New workflow action **reboot (graceful)**: runs `sync; systemctl reboot` over SSH unconditionally, then waits up to 15 min for SSH to come back; fails the step if the host doesn't return. Refuses on the update-center host itself.

### Verified
- Mocked workflow: ssh reboot + wait_ssh called, step status ok, log lines as expected; Python compile, JS syntax, unslop detector 0.

## [v0.17.0] - 2026-12-30

### Fixed
- "offline snapshot" workflow action no longer powers the VM back on after the snapshot: it now leaves the VM off so a later workflow step (e.g. "power on (PVE start)") controls when it comes back. Label updated to "graceful shutdown + offline snapshot (stays off)".

### Verified
- Mocked workflow: `offline_snapshot` ends with VM state `stopped` and the log says the VM stays off; Python compile, JS syntax, unslop detector 0.

## [v0.16.2] - 2026-12-30

### Changed
- Workflow action label "update (snapshot + reboot)" → "update (snapshot, reboot if needed)" to reflect that a reboot only happens when the OS requires one.

### Verified
- JS syntax, unslop detector 0; no remaining references to the old label.

## [v0.16.1] - 2026-12-30

### Changed
- Inlined the single-use `run_snapshot_for` helper into `notify_run`.

### Verified
- Python compile, no unused module-level functions, no duplicate ids, every inline handler defined, JS syntax, unslop detector 0, `impeccable measure align` 0 findings; log modal checked on desktop and 390 px phone (no horizontal overflow); mail HTML still builds with snapshot row; live smoke login + `/api/hosts/webserver/lastlog`.

## [v0.16.0] - 2026-12-30

### Added
- Row menu item **Last run log**: opens a modal with the most recent run log for that host (log file `run-<id>-<host>.log`, resolved from the recorded `run_id` in `last_run`, falling back to the newest matching log file). New endpoint `GET /api/hosts/<id>/lastlog`. `last_run` now stores `run_id`.

### Verified
- `host_last_log` unit check (recorded run id, newest-file fallback, unknown host), live endpoint returns 200 with log text, row menu contains the new item, modal opens; JS syntax, unslop detector 0, impeccable align 0.

## [v0.15.1] - 2026-12-30

### Changed
- Removed the unused `_mail_style_ok` helper left over from the HTML mail work.

### Verified
- Python compile, no unused functions, no duplicate ids, JS syntax, unslop detector 0, `impeccable measure align` 0 findings; live smoke: login, `/api/state`, `/api/pve/test` (empty-token message), `/api/settings/test` (smtp message), workflow save validation.

## [v0.15.0] - 2026-12-30

### Added
- Running host highlight: while a batch/workflow or single update is running, the row of the host being processed gets a pulsing green tint, a left accent bar and a "working…" pill; it moves to the next host as the run progresses and disappears when done.

### Verified
- Chromium preview: with a running batch exactly one row is `row-active` and carries the pill; JS syntax, unslop detector 0, impeccable align 0.

## [v0.14.2] - 2026-12-30

### Fixed
- Workflow step rows overflowed the modal on phones (action select cut off); they now wrap onto a second line.

### Verified
- Python compile, no unused functions, no duplicate ids, JS syntax, unslop detector 0, `impeccable measure align` 0 findings, dependency batch test, live smoke (state, workflow save validation), phone screenshot of the schedule editor checked (no horizontal overflow).

## [v0.14.1] - 2026-12-30

### Changed
- Friendly schedule editor: "not scheduled / every day / every week / every month / advanced (cron)" picker with a time field, weekday dropdown, day-of-month number, plain-English preview ("Runs every Sunday at 03:30.") and a "No schedule" reset. Existing cron values are parsed back into the friendly form when recognized.

### Verified
- Chromium: weekly + monthly + custom round-trips build the expected cron (`30 3 * * 0`, `0 4 1 * *`, `*/15 * * * *`); JS syntax, unslop detector 0, impeccable align 0.

## [v0.14.0] - 2026-12-30

### Added
- Workflow schedules: the workflow editor has a 5-field cron field + **enabled** checkbox; a background thread runs matching workflows once per minute; schedules are validated on save and shown as a ⏱ pill in the workflow list.

### Verified
- cron matcher (weekday, step, list, invalid specs), workflow save validation, JS syntax, unslop detector 0, impeccable align 0.

## [v0.13.0] - 2026-12-30

### Added
- HTML email notifications (plain-text fallback kept): per-host run mail with a Host/Status/Snapshot table and the run log; batch summary mail with a Host/Status/Finished table and a failed/success footer; test email gets a small HTML card.

### Verified
- Generated HTML captured for a run mail and a batch mail (1600/1800 bytes); Python compile.

## [v0.12.3] - 2026-12-30

### Changed
- SMTP test button moved out of the ambiguous footer row: "Send test email" + its own status line now sit right under the SMTP fields; footer is just "Save settings" / "Close".

### Verified
- JS syntax, unslop detector 0, impeccable align 0.

## [v0.12.2] - 2026-12-30

### Added
- Dedicated **Send test email** button in Settings (no need to save or run a workflow). `/api/settings/test` now always returns HTTP 200 with `{ok, msg}` so the UI prints the real SMTP error instead of a generic failure.

### Verified
- Live call to `/api/settings/test` returns `{"ok": false, "msg": "smtp host/recipient missing"}` with HTTP 200; JS syntax and unslop detector clean.

## [v0.12.1] - 2026-12-30

### Fixed
- Sticky Actions-column CSS was declared after the media queries, so it overrode the `max-width:1100px` rule and covered host text on phones; rule moved above the media queries.

### Verified
- Python compile, no unused functions, no duplicate ids, JS syntax, unslop detector 0, `impeccable measure align` 0 findings, 375/1280 screenshots inspected, dependency batch test.

## [v0.12.0] - 2026-12-30

### Added
- Dashboard follows the selected workflow: the host table shows only hosts in that workflow, in workflow order, with each host's workflow steps listed in the row; the summary shows "N host(s) in <workflow> of M". Picking a workflow filters immediately.

### Verified
- Preview in Chromium: selecting a custom workflow reduces the table to its hosts and updates the summary; JS syntax, unslop detector 0, impeccable align 0.

## [v0.11.1] - 2026-12-30

### Fixed
- "offline snapshot" workflow action now performs a **graceful** power-off (PVE `shutdown`, waits up to 5 min) instead of a hard `stop`; renamed in the editor to "graceful shutdown + offline snapshot".

### Verified
- Python compile, JS syntax, unslop detector 0.

## [v0.11.0] - 2026-12-30

### Added
- New workflow action **"power off + offline snapshot"**: PVE stop → wait stopped → create snapshot (pending task) → PVE start → wait running. Available in the workflow editor (`offline_snapshot`).

### Verified
- Mocked stop/snapshot/start run logs the three steps and leaves the VM running; JS syntax clean.

## [v0.10.7] - 2026-12-30

### Fixed
- Fluxer's rexctl requires its new layout dir: update now runs `rexctl upgrade --yes --dir /home/fluxer/fluxer-container` when that folder exists.

## [v0.10.6] - 2026-12-30

### Fixed
- Fluxer detection/update now uses a login shell for the fluxer user (`su - fluxer -c ...`), so tools on the user's PATH are found.

## [v0.10.5] - 2026-12-30

### Fixed
- Fluxer app detection/update: `rexctl` lives in the `fluxer` user's environment, not root's PATH. Detect and update now run through `su - fluxer` when available, falling back to root.

## [v0.10.4] - 2026-12-30

### Fixed
- Stale host `node` values (e.g. `pve` instead of `proxmox01`) made Proxmox API calls fail with "hostname lookup 'pve' failed". Hosts' node is now resolved from `/cluster/resources` at startup and after every host save, and the corrected value is written back to config.

### Verified
- Mocked cluster resources remap `pve` → `proxmox01`; Python compile.

## [v0.10.3] - 2026-12-30

### Fixed
- Snapshot create/delete are Proxmox tasks; the app called them and never waited, so chained deletes failed silently ("snapshots are not being removed"). Now every snapshot POST/DELETE waits on its UPID task and reports the real task error; prune-after-create and the workflow's "delete existing snapshots" step delete newest-first and refresh the cache.

### Verified
- Mocked task polling (success + failure path), prune order and cache refresh; Python compile.

## [v0.10.2] - 2026-12-30

### Fixed
- Wizard "Install SSH key" could answer `unknown host` when the host ID contained characters the server strips (e.g. a dot): the client now sanitises the ID, uses the ID returned by `/api/hosts/save`, and treats `already exists` as success.

### Verified
- JS syntax and unslop detector clean.

## [v0.10.1] - 2026-12-30

### Changed
- Add-host wizard auto-flow: picking a VM fills IP (guest agent), runs the SSH key test, and jumps straight to the auth step when key auth already works, only pick, Next, Finish left.

### Verified
- JS syntax, unslop detector 0, impeccable align 0, Python compile.

## [v0.10.0] - 2026-12-30

### Added
- Add-host wizard asks Proxmox for the VM's IP: qemu via the guest agent (`agent/network-get-interfaces`), containers via `lxc/{vmid}/interfaces`; fills SSH host/IP automatically and reports why it failed (agent missing, token lacks `VM.GuestAgent.Audit`, VM stopped). Endpoint: `POST /api/pve/vmip`.

### Verified
- Mocked qemu/lxc responses parsed to `192.168.100.191` / `192.168.100.115`, JS syntax check clean.

## [v0.9.4] - 2026-12-30

### Changed
- Empty run log collapses to a compact box (320 px height only while there is output).

### Verified
- Python compile, no unused functions, JS syntax, unslop detector 0, `impeccable measure align` 0 findings, screenshots at 375/768/1280/1920 inspected, live smoke (state, `/api/pve/test` friendly timeout, settings token masked), dependency batch test.

## [v0.9.3] - 2026-12-30

### Fixed
- PVE URL normalisation: pasted URLs like `@url:`https://host:8006`` or bare `host:8006` become `https://host:8006`; normalised on save and automatically on startup (rewritten back to config).
- **Test connection** button in Settings → Proxmox API: `POST /api/pve/test` returns connected with VM count, or a friendly error; says explicitly when connected but 0 VMs are visible (ACL issue).

## [v0.9.2] - 2026-12-30

### Fixed
- Responsive table: below 1100 px the Actions column is no longer sticky (it was covering data); below 720 px VM/Stacks/Snapshots columns are hidden with a horizontal-scroll min-width; below 560 px only Host, Status and Actions remain (pending/reboot counts stay in the summary bar) so a 375 px phone view reads cleanly without overlap.

### Verified
- Chromium now available: `impeccable shot` at 375/768/1280/1920 and `impeccable measure align` (0 findings, 50 elements), unslop detector 0 findings, JS syntax, Python compile, batch test.

## [v0.9.1] - 2026-12-30

### Changed
- Cleanup: removed the leftover `details.menu` selector from the Escape handler (the row menu is now a fixed popup; Escape just hides `#rowmenu`).

### Verified
- Compile, dashboard JS syntax, detector 0 findings, dependency batch test, live smoke of state/audit/settings (PVE config persisted, token masked).

## [v0.9.0] - 2026-12-30

### Added
- Workflow action **delete existing snapshots**: deletes every snapshot on the host's VM (newest first, `current` excluded) before the next step; logs each deleted name; no snapshots is a success.

## [v0.8.0] - 2026-12-30

### Added
- **Proxmox API settings in the dashboard** (Settings → Proxmox API): URL, token (masked, blank keeps existing), verify TLS, timeout, snapshot prefix, keep snapshots, stored in `config.json` via `POST /api/settings/pve`; snapshot cache cleared on save; audit event `settings.pve`.
- Add-host wizard shows a friendly error ("Proxmox host unreachable…") plus a **Configure Proxmox** button that opens Settings; PVE error strings centralised in `pve_error_text()`.

## [v0.7.0] - 2026-12-30

### Added
- **Audit log**: append-only JSONL at `<log_dir>/audit.jsonl` (rotates to `.1` at 1 MB) recording logins/failed logins/logouts, host save/delete/apps/bootstrap, settings and password changes, SMTP test, workflow save/delete/run, batch runs, host update start and finish (ok/failed), snapshot rollbacks. `GET /api/audit?limit=N`, header **Audit log** button opens a modal table (time, event, detail), Escape closes.

## [v0.6.1] - 2026-12-30

### Added
- **Delete host** item in the row ⋯ menu, shown only when that host's checkbox on the left is ticked (confirm dialog; calls `POST /api/hosts/delete`, refuses if another host depends on it).

## [v0.6.0] - 2026-12-30

### Changed (impeccable polish pass)
- New palette (cooler neutrals, teal accent, tinted status pills), refined type scale and spacing, row hover, gradient-free flat surfaces, styled focus outline, selection colour, tabular numerals for data.
- Host table decluttered: per row only **Update** + **⋯** menu (Check status, Update without snapshot, Push update script, Applications, Edit host, Setup SSH key); menu is a fixed-position popup so the table's horizontal scroller no longer clips it.
- Summary line above the table (hosts / updates pending / reboot needed); empty-host state row; run log uses a proper panel card.
- Detector clean again (0 findings).

## [v0.5.0] - 2026-12-30

### Changed (UI treat from unslop-anything review)
- Visible `:focus-visible` outline on all controls; aria-labels on every input that had only a placeholder (settings CIDR, password change, wizard/bootstrap passwords, workflow picker, login password).
- Modals: shared `.modal` class, responsive width (`min(92vw, 600px)`), `role="dialog" aria-modal="true"`, Escape and backdrop click close them, first field focused on open.
- Header no longer wraps the title; workflow dropdown is not rebuilt on unchanged polls; "Check" shows "Checking…" while probing; empty run log shows an empty-state line; per-row Update is no longer the blue primary; em dashes removed from UI copy.
- Detector: 9 findings → 0.

## [v0.4.3] - 2026-12-30

### Docs
- unslop-anything UI review visit saved to `.unslop-anything/visits/2026-12-30-1255-dashboard.md` (score 16/24 Outpatient).

## [v0.4.2] - 2026-12-30

### Changed
- Workflow failure list deduplicated and sorted (host may appear in several steps).

### Verified
- Full check pass: Python compile, dashboard JS syntax, deploy script syntax, dependency batch test, workflow abort test (failed step → remaining skipped), live workflow save/run + state smoke.

## [v0.4.1] - 2026-12-30

### Added
- Workflow action **shutdown (graceful)**: Proxmox `/status/shutdown` (ACPI/guest agent) and waits up to 5 minutes for the host to stop; existing `stop` remains the hard power-off.

## [v0.4.0] - 2026-12-30

### Added
- **Workflows**: ordered step sequences across hosts with actions `update` (snapshot + reboot), `update_nosnap`, `stop` and `start` (Proxmox power actions with state polling). Implicit workflow `_default` = update all hosts; header workflow dropdown + Run workflow; Workflows editor modal (new/edit/delete, add/remove steps). Workflow aborts remaining steps on first failure (marked skipped). Endpoints: `GET` state includes `workflows`, `POST /api/workflows/save`, `POST /api/workflows/delete`, `POST /api/workflow/run`.

## [v0.3.1] - 2026-12-30

### Changed
- OS is auto-detected: probe result (`apt`→debian, `dnf`→alma, `zypper`→suse) is shown as the host's OS; OS selectors removed from the add-host wizard and edit form. Detected OS shown next to the host address.

## [v0.3.0] - 2026-12-30

### Performance
- `/api/state` no longer calls the Proxmox API on every dashboard poll: snapshot lists are refreshed by a background thread every 30 s, requests read the cache. Proxmox API timeout reduced from 30 s to 8 s (configurable via `pve.timeout`).
- Measured with an unreachable Proxmox host: `/api/state` 3–4 ms instead of blocking for up to 30 s per VM.

## [v0.2.9] - 2026-12-30

### Changed
- Deleting a host also clears its saved state and cached snapshot list.

### Verified
- Full check pass: Python compile, dashboard JS syntax, deploy script syntax, dependency batch test, host save/edit/delete and state/version smoke.

## [v0.2.8] - 2026-12-30

### Added
- **Add host wizard** (4 steps): pick a VM/container from the Proxmox API list (auto-fills vmid, node, type, name, id) or enter manually → details (ssh, os, self flag) → SSH setup with "Test connection" (key auth + hostname/OS detection) and optional one-time password key install → app selection → Finish saves the host, apps, bootstraps the key if a password was given, and probes it. New endpoints: `GET /api/pve/vms`, `POST /api/hosts/testssh`; probe now reports hostname.

## [v0.2.7] - 2026-12-30

### Added
- Host editor in the dashboard: **Add host** button + **Edit** button per row (modal with id, name, vmid, node, type qemu/lxc, ssh, os, exclude packages, depends_on, postboot, verify services, self, allow reboot; Delete with dependency check). `POST /api/hosts/save`, `POST /api/hosts/delete`; config saved to disk.

### Changed
- `config.example.json` ships with an empty `hosts` list (no example rows appear on fresh deploy).

## [v0.2.6] - 2026-12-30

### Added
- Change password form in the Settings panel: current password + new password (min 8 chars, repeated for confirmation); `POST /api/settings/password` verifies the current one, rate-limited like login, saves to `config.json`.

## [v0.2.5] - 2026-12-30

### Fixed
- `deploy-remote.sh` asks for the root password once: all ssh/scp calls share a ControlMaster socket, host key accepted automatically, and apt runs with `DEBIAN_FRONTEND=noninteractive` (no debconf dialog warnings).

## [v0.2.4] - 2026-12-30

### Fixed
- `probe()`: SSH timeout now returns an `unreachable` result instead of raising (and crashing the API request / marking the run failed).
- Post-update probe failure no longer fails an otherwise successful run.
- `/api/log`: non-numeric `offset` falls back to 0 instead of 500.
- Dashboard: removed leftover `p.la` fallback in the "last run" column.

## [v0.2.3] - 2026-12-30

### Added
- Fluxer (rexctl installs) to the app catalog: `rexctl upgrade --yes`, skipped when `rexctl` isn't installed.

## [v0.2.2] - 2026-12-30

### Added
- Well-known apps: per-host **Apps** button opens a checklist (Pi-hole `pihole -up`, Tailscale, Node-RED, Homebridge, OctoPrint); selected apps run their update command inside the host update script before the reboot check, skipped when not installed. `GET /api/apps`, `POST /api/hosts/<id>/apps`; selection stored in host config `apps: []`.

## [v0.2.1] - 2026-12-30

### Added
- Self-update: host entry with `"self": true` updates the update-center LXC itself (local `apt` + no SSH). Script written to `/var/lib/update-center/self-update.sh` and run via a narrow sudoers rule (`sudo -n bash <that file>`), added by the deploy scripts. Probe and reboot handling work locally; a run interrupted by the container rebooting is marked `interrupted` at next start. Dashboard shows a `this host` badge for it.

## [v0.2.0] - 2026-12-30

### Security
- Login rate limiting: 10 failed attempts per IP per 5 min → 429 (applies to login form and HTTP Basic); counter resets on success.
- CSRF/origin check: cross-origin POSTs rejected (`Origin` must match `Host`).
- Request body capped at 1 MB (413); malformed JSON → 400; internal errors no longer leak exception details.
- Constant-time password comparison (login and Basic); expired sessions pruned on login.
- Dashboard `esc()` now escapes single quotes (XSS via host id/snapshot name in `onclick`).
- Security headers on every response: `X-Content-Type-Options`, `X-Frame-Options: DENY`, `Referrer-Policy`, `Content-Security-Policy` with `frame-ancestors 'none'`.
- IPv4-mapped IPv6 client addresses normalized for the network allowlist.
- Optional HTTPS: set `tls_cert`/`tls_key` in config; session cookie gets `Secure` when TLS is on.
- Service runs as dedicated `update-center` system user (not root); deploy scripts create it and chown app/config/state dirs; config and SSH key permissions enforced at startup (`0600`).

## [v0.1.11] - 2026-12-30

### Added
- **Setup SSH** button per host: one-time root password prompt installs the app's public key into `~/.ssh/authorized_keys` via password login (`SSH_ASKPASS`, password never stored or logged); keypair auto-generated on first use. Settings panel now shows the app's SSH public key.

## [v0.1.10] - 2026-12-30

### Changed
- Code review cleanup: shared `ssh_argv()` helper, 60 s cache for Proxmox snapshot lists (no API call per dashboard poll), `with` blocks for file I/O, removed dead code in `pve_api`/`_auth`.

### Fixed
- Rollback endpoint only accepts snapshot names that exist on the VM (previously the client-supplied name was interpolated into the API path).
- `/api/log` rejects run ids with path characters.
- Dashboard re-render no longer clears selected host checkboxes; expired session reloads to the login page instead of looping errors.
- `config.json` is written 0600 (it holds the SMTP password); mail subject sanitised.

## [v0.1.9] - 2026-12-30

### Added
- Network access lock: `allow_cidrs` (list of CIDR ranges) restricts the whole dashboard (pages, login, API) to those networks; empty = allow all. Editable in the Settings panel; the server refuses to save a list that would exclude the saving client's own IP.

## [v0.1.8] - 2026-12-30

### Added
- Login page with session cookie (7 days, HttpOnly, SameSite=Lax): `POST /api/login` (password only), `POST /api/logout`; dashboard Logout button. Browser Basic auth prompt removed; HTTP Basic still accepted for scripts/curl.
- Auth config uses only `auth.password`; `auth.user` is ignored.

## [v0.1.7] - 2026-12-30

### Added
- Email notifications via SMTP (stdlib `smtplib`): per-run mail on `ok` / `failed` / `skipped` with the run log, and optional batch summary; `notify` list in `smtp` config selects which.
- Settings panel in the dashboard (SMTP host/port/TLS/user/password/from/to/notify) backed by `GET`/`POST /api/settings` and `POST /api/settings/test`; saves to `config.json` without exposing the stored password.

## [v0.1.6] - 2026-12-30

### Added
- Host prerequisites: `"depends_on": ["hostid", ...]` in host config. `POST /api/batch` runs selected hosts sequentially in topological order (prerequisites pulled in automatically); if a prerequisite fails, its dependents are skipped with reason.
- One run per host at a time (duplicate update requests rejected).
- UI: row checkboxes, **Update selected** / **Update all** buttons, batch progress pill, `after:` dependency hint per host.

## [v0.1.5] - 2026-12-30

### Changed
- Dashboard layout: snapshot buttons truncated to one line, table scrolls horizontally with a sticky Actions column, so the controls stay visible on narrow windows.

## [v0.1.4] - 2026-12-30

### Added
- `VERSION` file, shown in the dashboard header and served in `/api/state`; re-running the deploy script now restarts the service (that's the update path).
- Fix: `deploy.sh` app path after the repo move.

## [v0.1.3] - 2026-12-30

### Changed
- `deploy.sh` resolves the Debian 13 (`debian-13-standard`) template automatically (override with `DEBIAN_MAJOR=12`) instead of a hardcoded Debian 12 filename.

## [v0.1.2] - 2026-12-30

### Added
- `deploy-remote.sh`, deploy into an LXC created in the Proxmox GUI from the workstation over SSH; no `pct` / PVE host shell needed.

## [v0.1.1] - 2026-12-30

### Added
- `CHANGELOG.md` (this file).

## [v0.1.0] - 2026-12-30

### Added
- `update_center.py`, stdlib-only Python web service: `/api/state`, per-host `probe`, `update`, `install`, `rollback`, live run log; HTTP Basic auth.
- `index.html`, dashboard: host status (online, pending updates, reboot needed, compose stacks), manual Check / Update / Update without snapshot / Push script buttons, live log view, snapshot list with rollback.
- Proxmox API integration: pre-update snapshots (`pre-update-<ts>`, keep last 2), auto-detection of VMs that cannot be snapshotted (PCI/USB passthrough, RDM disks), snapshot skipped gracefully with reason logged.
- `auto-update.sh` (pushed to hosts by the dashboard): apt / dnf / zypper OS updates, compose discovery via container labels, `autoupdate: false` label opt-out, pull → down → up (or pull → up), conditional reboot, post-boot service start.
- Update run flow: snapshot → push script → run over SSH → wait for host after reboot → start postboot services → verify services → refresh probe.
- `deploy.sh`, creates the Debian 12 LXC on the Proxmox host, installs the app, systemd unit, generates SSH key.
- `update-center.service`, `config.example.json`.
