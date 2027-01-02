#!/usr/bin/env python3
"""update-center: small self-hosted dashboard for OS + docker updates on Proxmox VMs.

Stdlib only. Runs in an LXC, ssh's into VMs, snapshots via Proxmox API.
"""
import base64
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import shlex
import smtplib
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import urllib.request
import urllib.parse
from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

APP_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.environ.get("UC_CONFIG", os.path.join(APP_DIR, "config.json"))
with open(CONFIG_PATH) as _f:
    CONFIG = json.load(_f)

# ---- secrets at rest (SMTP password, Proxmox API token) -------------------
# Stdlib-only authenticated encryption: HMAC-SHA256 keystream (counter mode) + HMAC-SHA256 tag.
# The 32-byte key lives next to config.json in secrets.key (mode 0600), never in config.json.
SECRETS_KEY_FILE = os.path.join(os.path.dirname(os.path.abspath(CONFIG_PATH)), "secrets.key")
SECRET_PREFIX = "enc:v1:"


def _load_or_create_key():
    try:
        with open(SECRETS_KEY_FILE) as f:
            key = bytes.fromhex(f.read().strip())
        if len(key) != 32:
            raise ValueError("secrets.key must contain 32 bytes (64 hex chars)")
        return key
    except FileNotFoundError:
        key = os.urandom(32)
        fd = os.open(SECRETS_KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(key.hex() + "\n")
        return key


def _secret_subkeys(key):
    stream_key = hmac.new(key, b"uc-stream", hashlib.sha256).digest()
    mac_key = hmac.new(key, b"uc-mac", hashlib.sha256).digest()
    return stream_key, mac_key


def seal_secret(plain, key=None):
    plain = str(plain)
    if not plain:
        return ""
    if plain.startswith(SECRET_PREFIX):
        return plain
    key = key or _load_or_create_key()
    stream_key, mac_key = _secret_subkeys(key)
    nonce = os.urandom(16)
    data = plain.encode()
    ks = b""
    ctr = 0
    while len(ks) < len(data):
        ks += hmac.new(stream_key, nonce + ctr.to_bytes(8, "big"), hashlib.sha256).digest()
        ctr += 1
    ct = bytes(a ^ b for a, b in zip(data, ks))
    tag = hmac.new(mac_key, nonce + ct, hashlib.sha256).digest()
    return SECRET_PREFIX + base64.b64encode(nonce + ct + tag).decode()


def open_secret(value, key=None):
    value = str(value or "")
    if not value:
        return ""
    if not value.startswith(SECRET_PREFIX):
        return value  # legacy plaintext (migrated on startup)
    key = key or _load_or_create_key()
    raw = base64.b64decode(value[len(SECRET_PREFIX):])
    if len(raw) < 48:
        raise ValueError("corrupt encrypted secret")
    nonce, ct, tag = raw[:16], raw[16:-32], raw[-32:]
    stream_key, mac_key = _secret_subkeys(key)
    want = hmac.new(mac_key, nonce + ct, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, want):
        raise ValueError("cannot decrypt secret: secrets.key does not match config.json")
    ks = b""
    ctr = 0
    while len(ks) < len(ct):
        ks += hmac.new(stream_key, nonce + ctr.to_bytes(8, "big"), hashlib.sha256).digest()
        ctr += 1
    return bytes(a ^ b for a, b in zip(ct, ks)).decode()


PBKDF2_ITERS = 200_000


def hash_password(pw):
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", str(pw).encode(), salt, PBKDF2_ITERS)
    return f"pbkdf2_sha256${PBKDF2_ITERS}${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def verify_password(pw, stored):
    """Check a password against a pbkdf2 hash (or legacy plaintext, migrated at startup)."""
    stored = str(stored or "")
    if not stored:
        return False
    if stored.startswith("pbkdf2_sha256$"):
        try:
            _, iters, salt_b64, dk_b64 = stored.split("$")
            salt = base64.b64decode(salt_b64)
            want = base64.b64decode(dk_b64)
            got = hashlib.pbkdf2_hmac("sha256", str(pw).encode(), salt, int(iters))
            return hmac.compare_digest(got, want)
        except Exception:
            return False
    return hmac.compare_digest(str(pw).encode(), stored.encode())


def _config_for_disk(cfg):
    """Copy of CONFIG with plaintext secrets stripped and replaced by encrypted *_enc fields."""
    c = json.loads(json.dumps(cfg))
    s = c.get("smtp")
    if isinstance(s, dict):
        pw = s.pop("password", None)
        s.pop("password_enc", None)
        if pw:
            s["password_enc"] = seal_secret(pw)
    p = c.get("pve")
    if isinstance(p, dict):
        tok = p.pop("token", None)
        p.pop("token_enc", None)
        if tok:
            p["token_enc"] = seal_secret(tok)
    return c


LOG_DIR = CONFIG.get("log_dir", "/var/lib/update-center/logs")
os.makedirs(LOG_DIR, exist_ok=True)

try:
    with open(os.path.join(APP_DIR, "VERSION")) as _f:
        VERSION = _f.read().strip()
except OSError:
    VERSION = "dev"

SSH_KEY = CONFIG.get("ssh_key", "")
SSH_USER = CONFIG.get("ssh_user", "root")
HOSTS = {h["id"]: h for h in CONFIG.get("hosts", [])}
PVE = CONFIG.get("pve") or {}
RUNS = {}  # id -> dict(status, log, host, started, finished, snapshot)
RUNS_LOCK = threading.Lock()
STATE_FILE = os.path.join(LOG_DIR, "state.json")
STATE = json.load(open(STATE_FILE)) if os.path.exists(STATE_FILE) else {}
STATE_LOCK = threading.Lock()
SNAP_CACHE = {}  # host -> (expiry, snaps)
SNAP_LOCK = threading.Lock()


def save_state():
    with STATE_LOCK:
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(STATE, f, indent=1, sort_keys=True)
        os.replace(tmp, STATE_FILE)


def parse_cidrs(items):
    out = []
    if isinstance(items, str):
        items = [x.strip() for x in items.replace("\n", ",").split(",")]
    for x in items or []:
        x = str(x).strip()
        if not x:
            continue
        net = ipaddress.ip_network(x, strict=False)
        out.append(str(net))
    return out


def ip_allowed(ip):
    cidrs = CONFIG.get("allow_cidrs") or []
    if not cidrs:
        return True
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    for c in cidrs:
        try:
            if addr in ipaddress.ip_network(c, strict=False):
                return True
        except ValueError:
            continue
    return False


def clean_host(data, existing=None):
    hid = re.sub(r"[^A-Za-z0-9_-]", "", str(data.get("id") or "")).strip()
    if not hid:
        raise ValueError("id is required")
    if existing is None and hid in HOSTS:
        raise ValueError(f"host '{hid}' already exists")
    h = {"id": hid, "name": str(data.get("name") or hid)[:100],
         "os": str(data.get("os") or "")[:20], "allow_reboot": bool(data.get("allow_reboot", True))}
    if data.get("self"):
        h["self"] = True
    else:
        ssh = str(data.get("ssh") or "").strip()
        if not ssh:
            raise ValueError("ssh address is required (or mark the host as 'self')")
        if not re.fullmatch(r"[A-Za-z0-9._:\[\]-]{1,100}", ssh):
            raise ValueError("ssh address may contain only letters, digits, . : _ - and [ ]")
        h["ssh"] = ssh[:100]
    if data.get("vmid") not in (None, ""):
        try:
            h["vmid"] = int(data["vmid"])
        except (TypeError, ValueError):
            raise ValueError("vmid must be a number")
    if data.get("node"):
        node = str(data["node"]).strip()
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,50}", node):
            raise ValueError("node may contain only letters, digits, . _ and -")
        h["node"] = node
    if data.get("type") == "lxc":
        h["type"] = "lxc"
    if data.get("exclude_pkgs"):
        ex = str(data["exclude_pkgs"]).strip()
        if not re.fullmatch(r"[A-Za-z0-9@*_.:+,-]{0,200}", ex):
            raise ValueError("exclude_pkgs may contain only letters, digits and @ * _ . : + , -")
        h["exclude_pkgs"] = ex
    if data.get("docker_user"):
        du = str(data["docker_user"]).strip()
        if not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", du):
            raise ValueError("docker user must be a valid unix username")
        h["docker_user"] = du
    for key in ("postboot", "verify_services", "depends_on"):
        if isinstance(data.get(key), list) and data[key]:
            vals = [str(x).strip() for x in data[key]]
            if key != "depends_on":
                for v in vals:
                    if not re.fullmatch(r"[A-Za-z0-9@_.-]{1,80}", v):
                        raise ValueError(f"{key}: invalid service name '{v}'")
            h[key] = vals
    if "recreate" in data:
        h["recreate"] = 1 if data["recreate"] else 0
    if existing and existing.get("apps"):
        h["apps"] = existing["apps"]
    return h


AUDIT_FILE = os.path.join(LOG_DIR, "audit.jsonl")
AUDIT_LOCK = threading.Lock()


def audit(event, detail=""):
    """Append one audit record to the local JSONL log."""
    try:
        rec = {"ts": time.time(), "event": event, "detail": str(detail)[:500]}
        with AUDIT_LOCK:
            if os.path.exists(AUDIT_FILE) and os.path.getsize(AUDIT_FILE) > 1_000_000:
                os.replace(AUDIT_FILE, AUDIT_FILE + ".1")
            with open(AUDIT_FILE, "a") as f:
                f.write(json.dumps(rec) + "\n")
    except OSError:
        pass


def read_audit(limit=200):
    try:
        with open(AUDIT_FILE) as f:
            lines = f.readlines()[-max(1, min(limit, 1000)):]
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return list(reversed(out))


def save_config():
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(_config_for_disk(CONFIG), f, indent=2)
    os.replace(tmp, CONFIG_PATH)
    try:
        os.chmod(CONFIG_PATH, 0o600)
    except OSError:
        pass


def migrate_plain_secrets():
    """Move plaintext secrets out of config.json: SMTP password / PVE token are encrypted,
    the dashboard password is replaced by a PBKDF2 hash."""
    changed = False
    auth = CONFIG.get("auth")
    if isinstance(auth, dict):
        if auth.get("password"):
            auth["password_hash"] = hash_password(auth.pop("password"))
            changed = True
        elif "password" in auth:
            auth.pop("password", None)
            changed = True

    s = CONFIG.get("smtp")
    if isinstance(s, dict):
        if s.get("password_enc") and not s.get("password"):
            s["password"] = open_secret(s.pop("password_enc"))
            changed = True
        elif s.get("password") or "password_enc" in s:
            changed = True
    p = CONFIG.get("pve")
    if isinstance(p, dict):
        if p.get("token_enc") and not p.get("token"):
            p["token"] = open_secret(p.pop("token_enc"))
            changed = True
        elif p.get("token") or "token_enc" in p:
            changed = True
    if changed:
        save_config()


try:
    migrate_plain_secrets()
except Exception as _e:
    raise SystemExit(f"secrets error: {_e} — restore {SECRETS_KEY_FILE} or re-enter the Proxmox token / SMTP password in Settings")


# ---------------------------------------------------------------- mail

def _mail_html(title, intro, rows=None, log_lines=None):
    """Small self-contained HTML email body."""
    def esc(t):
        return (str(t).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
    parts = [
        '<div style="font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;color:#1c2530;max-width:680px;margin:0 auto;padding:20px;background:#f5f7fa;border-radius:10px">',
        f'<h2 style="margin:0 0 6px;font-size:18px">{esc(title)}</h2>',
        f'<p style="margin:0 0 14px;color:#5a6877;font-size:13px">{esc(intro)}</p>',
    ]
    if rows:
        parts.append('<table style="width:100%;border-collapse:collapse;font-size:13px;background:#fff;border:1px solid #d7dee7;border-radius:8px;overflow:hidden">')
        for label, value, color in rows:
            c = f' style="color:{color};font-weight:600"' if color else ""
            parts.append(
                '<tr>'
                f'<td style="padding:8px 12px;border-bottom:1px solid #eef2f6;color:#5a6877;width:120px">{esc(label)}</td>'
                f'<td style="padding:8px 12px;border-bottom:1px solid #eef2f6"{c}>{esc(value)}</td>'
                '</tr>')
        parts.append('</table>')
    if log_lines:
        parts.append(
            '<pre style="margin:14px 0 0;padding:12px;background:#0f1720;color:#cfd8e3;'
            'border-radius:8px;font-size:11.5px;line-height:1.5;white-space:pre-wrap;'
            'font-family:ui-monospace,Menlo,Consolas,monospace;max-height:420px;overflow:auto">'
            + esc("\n".join(log_lines)) + '</pre>')
    parts.append('<p style="margin:14px 0 0;color:#8b98a8;font-size:11px">sent by update-center</p></div>')
    return "\n".join(parts)


def send_mail(subject, body, force=False, html_body=None):
    s = CONFIG.get("smtp") or {}
    if not s.get("enabled") and not force:
        return False, "smtp disabled"
    host = s.get("host")
    to = s.get("to") or []
    if isinstance(to, str):
        to = [x.strip() for x in to.split(",") if x.strip()]
    if not host or not to:
        return False, "smtp host/recipient missing"
    msg = EmailMessage()
    msg["Subject"] = subject.replace("\n", " ")[:200]
    msg["From"] = s.get("from") or s.get("user") or "update-center@localhost"
    msg["To"] = ", ".join(to)
    msg.set_content(body)
    if html_body:
        msg.add_alternative(html_body, subtype="html")
    port = int(s.get("port", 587))
    try:
        if s.get("tls") == "ssl":
            server = smtplib.SMTP_SSL(host, port, timeout=20)
        else:
            server = smtplib.SMTP(host, port, timeout=20)
        with server:
            if s.get("tls") == "starttls":
                server.starttls(context=ssl.create_default_context())
            if s.get("user"):
                server.login(s["user"], s.get("password", ""))
            server.send_message(msg)
        return True, "sent"
    except Exception as e:
        print(f"mail error: {e}", flush=True)
        return False, str(e)


def notify_run(host, status, log_lines):
    s = CONFIG.get("smtp") or {}
    if not s.get("enabled"):
        audit("mail.skip", f"{host} {status}: SMTP disabled")
        return False, "skipped (SMTP notifications disabled in Settings)"
    if status not in (s.get("notify") or ["ok", "failed"]):
        audit("mail.skip", f"{host} {status}: status not selected in Notify on")
        return False, f"skipped (status '{status}' not ticked in Notify on)"
    cfg = HOSTS[host]
    subject = f"[update-center] {host}: update {status}"
    body = (f"Host: {cfg.get('name', host)} ({cfg.get('ssh', '')})\n"
            f"Status: {status}\nTime: {time.strftime('%Y-%m-%d %H:%M:%S')}\n\n"
            + "\n".join(log_lines[-200:]))
    color = "#1f8a4c" if status == "ok" else ("#c0392b" if status == "failed" else "#8b98a8")
    html_body = _mail_html(
        f"{host}: update {status}",
        f"Host {cfg.get('name', host)} — {time.strftime('%Y-%m-%d %H:%M:%S')}",
        rows=[("Host", f"{cfg.get('name', host)} ({cfg.get('ssh', '')})", None),
              ("Status", status, color),
              ("Snapshot", str(((STATE.get(host) or {}).get("last_run") or {}).get("snapshot") or "–"), None)],
        log_lines=log_lines[-200:])
    ok, msg = send_mail(subject, body, html_body=html_body)
    audit("mail.sent" if ok else "mail.failed", f"{host} {status}: {msg}")
    return ok, msg


def notify_batch(batch):
    s = CONFIG.get("smtp") or {}
    if not s.get("enabled"):
        audit("mail.skip", "batch summary: SMTP disabled")
        return False, "skipped (SMTP notifications disabled in Settings)"
    if "batch" not in (s.get("notify") or []):
        audit("mail.skip", "batch summary: 'batch summary' not ticked in Notify on")
        return False, "skipped ('batch summary' not ticked in Notify on)"
    lines = [f"Batch {batch['id']} finished: {time.strftime('%Y-%m-%d %H:%M:%S')}", ""]
    for h in batch["hosts"]:
        lr = (STATE.get(h) or {}).get("last_run") or {}
        lines.append(f"  {h}: {lr.get('status', 'unknown')}")
    lines.append("")
    if batch.get("failed"):
        lines.append("Failed: " + ", ".join(batch["failed"]))
    bcolor = "#c0392b" if batch["failed"] else "#1f8a4c"
    th = "".join(f'<th style="text-align:left;padding:8px 12px;background:#eef2f6;border-bottom:1px solid #d7dee7;font-size:12px;color:#5a6877">{h}</th>'
                 for h in ("Host", "Status", "Finished"))
    trs = []
    for h in batch["hosts"]:
        lr = (STATE.get(h) or {}).get("last_run") or {}
        st = lr.get("status", "unknown")
        c = "#1f8a4c" if st == "ok" else ("#c0392b" if st == "failed" else "#6b7785")
        fin = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(lr.get("finished") or 0)) if lr.get("finished") else "–"
        trs.append('<tr>'
                   f'<td style="padding:8px 12px;border-bottom:1px solid #eef2f6;font-size:13px">{h}</td>'
                   f'<td style="padding:8px 12px;border-bottom:1px solid #eef2f6;font-size:13px;color:{c};font-weight:600">{st}</td>'
                   f'<td style="padding:8px 12px;border-bottom:1px solid #eef2f6;font-size:13px;color:#5a6877">{fin}</td>'
                   '</tr>')
    failed_note = f"Failed: {', '.join(batch['failed'])}" if batch.get("failed") else "All hosts finished successfully."
    html_body = (
        '<div style="font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;color:#1c2530;max-width:680px;margin:0 auto;padding:20px;background:#f5f7fa;border-radius:10px">'
        f'<h2 style="margin:0 0 6px;font-size:18px">{batch.get("name", "batch")} finished</h2>'
        f'<p style="margin:0 0 14px;color:#5a6877;font-size:13px">{time.strftime("%Y-%m-%d %H:%M:%S")} · '
        f'<span style="color:{bcolor};font-weight:600">Batch {batch["id"]}</span></p>'
        '<table style="width:100%;border-collapse:collapse;background:#fff;border:1px solid #d7dee7;border-radius:8px;overflow:hidden">'
        f'<tr>{th}</tr>{"".join(trs)}</table>'
        f'<p style="margin:12px 0 0;font-size:13px;color:{bcolor};font-weight:600">{failed_note}</p>'
        '<p style="margin:14px 0 0;color:#8b98a8;font-size:11px">sent by update-center</p></div>')
    ok, msg = send_mail(f"[update-center] batch finished ({len(batch['failed'])} failed)", "\n".join(lines), html_body=html_body)
    audit("mail.sent" if ok else "mail.failed", f"batch {batch.get('name', batch['id'])}: {msg}")


# ---------------------------------------------------------------- ssh

def ssh_argv(host):
    return ["ssh", "-i", SSH_KEY, "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
            "-o", "StrictHostKeyChecking=accept-new", f"{SSH_USER}@{HOSTS[host]['ssh']}"]


SELF_HELPER = "/usr/local/libexec/uc-self-update"


def is_self(host):
    return bool(HOSTS[host].get("self"))


WORKFLOW_ACTIONS = ("update", "update_nosnap", "delsnap", "offline_snapshot", "reboot", "shutdown", "stop", "start", "apt_cleanup")

APT_CLEANUP_CMD = (
    'if ! command -v apt-get >/dev/null 2>&1; then '
    'echo "apt-get not found — skipping apt cleanup (not a Debian/Ubuntu host)"; exit 0; fi; '
    'export DEBIAN_FRONTEND=noninteractive; echo "running apt-get clean"; apt-get -q clean; '
    'echo "running apt-get autoremove"; apt-get -qy autoremove; rc=$?; '
    'echo "apt cleanup done rc=$rc"; exit $rc'
)


def all_snapshots(host):
    """Every snapshot of the VM/CT (any name), newest first."""
    cfg = HOSTS[host]
    kind = "lxc" if cfg.get("type") == "lxc" else "qemu"
    snaps = pve_api("GET", f"/nodes/{cfg['node']}/{kind}/{cfg['vmid']}/snapshot") or []
    out = [s for s in snaps if s.get("name") and s.get("name") != "current"]
    return sorted(out, key=lambda x: x.get("snaptime") or 0, reverse=True)


def pve_action(host, action):
    cfg = HOSTS[host]
    kind = "lxc" if cfg.get("type") == "lxc" else "qemu"
    if not cfg.get("vmid"):
        raise RuntimeError("no vmid configured for power action")
    pve_api("POST", f"/nodes/{cfg['node']}/{kind}/{cfg['vmid']}/status/{action}")


def pve_wait_status(host, want, timeout=180):
    cfg = HOSTS[host]
    kind = "lxc" if cfg.get("type") == "lxc" else "qemu"
    end = time.time() + timeout
    while time.time() < end:
        try:
            cur = pve_api("GET", f"/nodes/{cfg['node']}/{kind}/{cfg['vmid']}/status/current") or {}
            if cur.get("status") == want:
                return True
        except Exception:
            pass
        time.sleep(3)
    return False


def workflows():
    """Saved workflows plus the implicit default one (update every host)."""
    out = [{"id": "_default", "name": "0 · Default: update all hosts",
            "steps": [{"host": hid, "action": "update"} for hid in HOSTS], "notify_email": True}]
    for w in CONFIG.get("workflows") or []:
        w = dict(w)
        w.setdefault("notify_email", True)
        out.append(w)
    return out


def normalize_pve_url(url):
    """Clean up pasted URLs: strip @url:`...` wrappers, backticks, spaces, trailing slash; add https:// if missing."""
    u = str(url or "").strip()
    u = u.removeprefix("@url:").strip()
    u = u.strip("`'\" ").strip()
    if not u:
        return ""
    if not re.match(r"^https?://", u):
        u = "https://" + u.lstrip("/")
    return u.rstrip("/")


def pve_error_text(e):
    s = str(e)
    if "not configured" in s:
        return "not configured"
    if "No route to host" in s:
        return "Proxmox host unreachable (no route to host)"
    if "Connection refused" in s:
        return "Proxmox API connection refused (check port 8006)"
    if "timed out" in s or "timeout" in s:
        return "Proxmox API timed out"
    if "401" in s:
        return "Proxmox rejected the API token"
    return s[:200]


def pve_vms():
    """List VMs and containers from Proxmox for the add-host wizard."""
    items = pve_api("GET", "/cluster/resources?type=vm") or []
    out = []
    for it in items:
        if it.get("type") not in ("qemu", "lxc"):
            continue
        out.append({"vmid": it.get("vmid"), "name": it.get("name") or "",
                    "node": it.get("node") or "", "type": it.get("type"),
                    "status": it.get("status") or ""})
    return sorted(out, key=lambda x: x["vmid"] or 0)


def _cron_field(spec, lo, hi):
    vals = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            raise ValueError("empty cron field")
        step = 1
        if "/" in part:
            part, st = part.split("/", 1)
            step = int(st)
            if step < 1:
                raise ValueError("bad step")
        if part == "*":
            a, b = lo, hi
        elif "-" in part:
            a, b = map(int, part.split("-", 1))
        else:
            a = b = int(part)
        if a < lo or b > hi or a > b:
            raise ValueError("out of range")
        vals.update(range(a, b + 1, step))
    if not vals:
        raise ValueError("empty field")
    return vals


def cron_match(spec, t):
    """5-field cron (minute hour day month dow). Raises ValueError on bad spec."""
    parts = str(spec).split()
    if len(parts) != 5:
        raise ValueError("cron must have 5 fields: minute hour day month weekday")
    mi = _cron_field(parts[0], 0, 59)
    hh = _cron_field(parts[1], 0, 23)
    dom = _cron_field(parts[2], 1, 31)
    mon = _cron_field(parts[3], 1, 12)
    dow = {d % 7 for d in _cron_field(parts[4], 0, 7)}
    if t.tm_min not in mi or t.tm_hour not in hh or t.tm_mon not in mon:
        return False
    d_ok = t.tm_mday in dom
    w_ok = ((t.tm_wday + 1) % 7) in dow
    if parts[2] == "*" and parts[4] == "*":
        return True
    if parts[2] == "*":
        return w_ok
    if parts[4] == "*":
        return d_ok
    return d_ok or w_ok


_SCHED_FIRED = {}


def scheduler_loop():
    """Run scheduled workflows once per matching minute."""
    while True:
        try:
            now = time.localtime()
            key = time.strftime("%Y%m%d%H%M", now)
            for w in CONFIG.get("workflows") or []:
                if not w.get("schedule_enabled") or not w.get("schedule"):
                    continue
                try:
                    if not cron_match(w["schedule"], now):
                        continue
                except ValueError:
                    continue
                if _SCHED_FIRED.get(w.get("id")) == key:
                    continue
                _SCHED_FIRED[w.get("id")] = key
                try:
                    start_workflow(w.get("steps") or [], name=w.get("name") or w.get("id"),
                                   notify=bool(w.get("notify_email", True)))
                    audit("workflow.schedule", f"{w.get('name')} ({w.get('id')}) cron={w['schedule']}")
                except Exception as e:
                    print(f"schedule run error {w.get('id')}: {e}", flush=True)
        except Exception as e:
            print(f"scheduler error: {e}", flush=True)
        time.sleep(20)


def resolve_nodes():
    """Fix stale host node names from /cluster/resources (e.g. wizard defaults like 'pve')."""
    if not PVE.get("url") or not PVE.get("token"):
        return
    try:
        items = pve_api("GET", "/cluster/resources?type=vm") or []
    except Exception:
        return
    by_vmid = {it.get("vmid"): it.get("node") for it in items if it.get("vmid") and it.get("node")}
    changed = False
    for h in HOSTS.values():
        if h.get("vmid"):
            node = by_vmid.get(int(h["vmid"]))
            if node and node != h.get("node"):
                h["node"] = node
                changed = True
    if changed:
        save_config()


def pve_wait_task(node, upid, timeout=900):
    """Wait for a Proxmox task (UPID) to finish; raise on failure."""
    if not upid:
        return
    end = time.time() + timeout
    while time.time() < end:
        st = pve_api("GET", f"/nodes/{node}/tasks/{urllib.parse.quote(str(upid))}/status") or {}
        if st.get("status") == "stopped":
            if st.get("exitstatus") != "OK":
                raise RuntimeError(f"task failed: {st.get('exitstatus')}")
            return
        time.sleep(2)
    raise RuntimeError("task timed out")


def pve_delete_snapshot(host, snapname):
    cfg = HOSTS[host]
    kind = "lxc" if cfg.get("type") == "lxc" else "qemu"
    upid = pve_api("DELETE", f"/nodes/{cfg['node']}/{kind}/{cfg['vmid']}/snapshot/{snapname}")
    pve_wait_task(cfg["node"], upid)


def pve_vm_ip(node, vmid, kind):
    """Ask the guest for its IP: qemu via guest agent, lxc via interfaces endpoint."""
    if kind == "lxc":
        items = pve_api("GET", f"/nodes/{node}/lxc/{vmid}/interfaces") or []
        for it in items:
            inet = str(it.get("inet") or "")
            if inet and not inet.startswith("127."):
                return inet.split("/")[0]
        return ""
    data = pve_api("GET", f"/nodes/{node}/qemu/{vmid}/agent/network-get-interfaces") or {}
    cands = []
    for nic in (data.get("result") or []):
        for a in (nic.get("ip-addresses") or []):
            if a.get("ip-address-type") != "ipv4":
                continue
            ip = str(a.get("ip-address") or "")
            if not ip or ip.startswith("127.") or ip.startswith("169.254."):
                continue
            cands.append(ip)
    return cands[0] if cands else ""


def target_allowed(target):
    """Allow SSH test targets only if they resolve exclusively to private/loopback/link-local addresses."""
    if not re.fullmatch(r"[A-Za-z0-9._:\[\]-]{1,100}", target or ""):
        return False
    try:
        infos = socket.getaddrinfo(target.replace("[", "").replace("]", ""), 22, type=socket.SOCK_STREAM)
    except OSError:
        return False
    if not infos:
        return False
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            return False
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        if not (ip.is_private or ip.is_loopback or ip.is_link_local):
            return False
    return True


def test_ssh(ssh_target):
    """Try key-based ssh to an address that is not configured as a host yet."""
    if not target_allowed(ssh_target):
        return {"ok": False, "error": "target must resolve to a private/loopback/link-local address"}
    argv = ["ssh", "-i", SSH_KEY, "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
            "-o", "StrictHostKeyChecking=accept-new", f"{SSH_USER}@{ssh_target}",
            "hostname; (. /etc/os-release 2>/dev/null; echo OS=$ID)"]
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=25)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "timeout"}
    if p.returncode != 0:
        return {"ok": False, "error": (p.stdout + p.stderr).strip()[-200:]}
    lines = [l.strip() for l in p.stdout.splitlines() if l.strip()]
    os_id = ""
    for l in lines:
        if l.startswith("OS="):
            os_id = l[3:]
    return {"ok": True, "hostname": lines[0] if lines else "", "os": os_id}


def ssh_public_key():
    """Return the app's SSH public key, generating the keypair on first use."""
    if not os.path.exists(SSH_KEY):
        os.makedirs(os.path.dirname(SSH_KEY), exist_ok=True)
        subprocess.run(["ssh-keygen", "-t", "ed25519", "-N", "", "-f", SSH_KEY],
                       check=True, capture_output=True)
        os.chmod(SSH_KEY, 0o600)
    with open(SSH_KEY + ".pub") as f:
        return f.read().strip()


def bootstrap_host(host, password):
    """Install our public key on the host using a one-time password login."""
    pub = ssh_public_key()
    remote = ("umask 077; mkdir -p ~/.ssh; chmod 700 ~/.ssh; "
              f"grep -qxF {shlex.quote(pub)} ~/.ssh/authorized_keys 2>/dev/null || "
              f"printf '%s\\n' {shlex.quote(pub)} >> ~/.ssh/authorized_keys; "
              "chmod 600 ~/.ssh/authorized_keys")
    askpass = tempfile.NamedTemporaryFile("w", prefix="uc-askpass-", delete=False)
    askpass.write("#!/bin/sh\nprintf '%s\\n' " + shlex.quote(password) + "\n")
    askpass.close()
    os.chmod(askpass.name, 0o700)
    env = dict(os.environ, SSH_ASKPASS=askpass.name, SSH_ASKPASS_REQUIRE="force", DISPLAY=":0")
    argv = ["setsid", "ssh", "-o", "PreferredAuthentications=password", "-o", "PubkeyAuthentication=no",
            "-o", "NumberOfPasswordPrompts=1", "-o", "ConnectTimeout=10",
            "-o", "StrictHostKeyChecking=accept-new", f"{SSH_USER}@{HOSTS[host]['ssh']}", remote]
    try:
        p = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=60)
        return p.returncode == 0, (p.stdout + p.stderr).strip()[-300:]
    except subprocess.TimeoutExpired:
        return False, "ssh timeout"
    finally:
        try:
            os.unlink(askpass.name)
        except OSError:
            pass


def ssh_exec(host, command, timeout=3600):
    argv = ["bash", "-c", command] if is_self(host) else ssh_argv(host) + [command]
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout + p.stderr
    except subprocess.TimeoutExpired:
        return 124, "ssh timeout"


# ---------------------------------------------------------------- proxmox api

def pve_api(method, path, params=None):
    if not PVE.get("url") or not PVE.get("token"):
        raise RuntimeError("proxmox not configured")
    url = PVE["url"].rstrip("/") + "/api2/json" + path
    data = urllib.parse.urlencode(params or {}).encode() if method in ("POST", "DELETE") else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", "PVEAPIToken=" + PVE["token"])
    ctx = ssl._create_unverified_context() if not PVE.get("verify_tls", False) else None
    with urllib.request.urlopen(req, timeout=PVE.get("timeout", 8), context=ctx) as r:
        return json.loads(r.read().decode()).get("data")


def vm_config(host):
    cfg = HOSTS[host]
    kind = "lxc" if cfg.get("type") == "lxc" else "qemu"
    return pve_api("GET", f"/nodes/{cfg['node']}/{kind}/{cfg['vmid']}/config") or {}


def snapshot_blockers(host):
    """Return reasons why this VM cannot be snapshotted (pci passthrough / rdm)."""
    cfg = HOSTS[host]
    if not cfg.get("vmid"):
        return ["no vmid configured"]
    try:
        conf = vm_config(host)
    except Exception as e:
        return [f"pve config read failed: {e}"]
    blockers = []
    for k, v in conf.items():
        if re.match(r"^(hostpci|usb)\d+$", k):
            blockers.append(f"{k}={v}")
        if re.match(r"^(scsi|sata|ide|virtio|rootfs|mp)\d+$", k) and ("/dev/" in str(v)):
            blockers.append(f"{k}={v} (rdm)")
    return blockers


def snapshots(host, fresh=False):
    """Cached snapshot list. HTTP requests only read the cache; a background thread refreshes it."""
    if not fresh:
        with SNAP_LOCK:
            hit = SNAP_CACHE.get(host)
        return hit[1] if hit else []
    now = time.time()
    cfg = HOSTS[host]
    kind = "lxc" if cfg.get("type") == "lxc" else "qemu"
    try:
        snaps = pve_api("GET", f"/nodes/{cfg['node']}/{kind}/{cfg['vmid']}/snapshot") or []
        prefix = PVE.get("snapshot_prefix", "pre-update")
        snaps = [s for s in snaps if s.get("name", "").startswith(prefix)]
    except Exception:
        return []
    with SNAP_LOCK:
        SNAP_CACHE[host] = (now, snaps)
    return snaps


def snapshot_refresher():
    """Keep snapshot lists warm so /api/state never waits on the Proxmox API."""
    while True:
        if PVE.get("url"):
            for hid, h in list(HOSTS.items()):
                if h.get("vmid"):
                    snapshots(hid, fresh=True)
        time.sleep(30)


def take_snapshot(host, run_id):
    cfg = HOSTS[host]
    kind = "lxc" if cfg.get("type") == "lxc" else "qemu"
    name = f"{PVE.get('snapshot_prefix','pre-update')}-{time.strftime('%Y%m%d-%H%M%S')}"
    upid = pve_api("POST", f"/nodes/{cfg['node']}/{kind}/{cfg['vmid']}/snapshot",
                   {"snapname": name, "description": f"update-center run {run_id}"})
    pve_wait_task(cfg["node"], upid)
    # prune old snapshots beyond keep (newest first so children go before parents)
    keep = int(PVE.get("keep_snapshots", 2))
    fresh = sorted(snapshots(host, fresh=True), key=lambda x: x.get("snaptime", 0), reverse=True)
    for s in fresh[keep:]:
        pve_delete_snapshot(host, s["name"])
    snapshots(host, fresh=True)
    return name


# ---------------------------------------------------------------- host script

AUTO_UPDATE_SH = r"""#!/bin/bash
# managed by update-center - daily OS + docker compose updates
set -uo pipefail
STATE=/var/lib/auto-update; mkdir -p "$STATE"
ALLOW_REBOOT=${ALLOW_REBOOT:-1}
RECREATE=${RECREATE:-1}
EXCLUDE_PKGS=${EXCLUDE_PKGS:-}
DOCKER_USER=${DOCKER_USER:-}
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

if command -v docker >/dev/null; then
  if ! run_docker info >/dev/null 2>&1; then
    log "WARNING: docker not reachable as ${DOCKER_USER:-root} — skipping stacks (is the user in the docker group?)"
    DOCKER_AVAILABLE=0
  else
    log "docker reachable as ${DOCKER_USER:-root}"
    DOCKER_AVAILABLE=1
  fi
fi
if [ "${DOCKER_AVAILABLE:-0}" = 1 ]; then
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

# APPS_HOOK

date +%s > "$STATE/lastrun"
if [ "$ALLOW_REBOOT" = 1 ]; then
  log "reboot (always after update; detected need=$REBOOT_NEEDED), rebooting"; touch "$STATE/reboot-pending"; sync; systemctl reboot
else
  log "done (reboot skipped: allow_reboot is off; detected need=$REBOOT_NEEDED)"
fi
"""

PROBE_SH = r"""
if command -v apt-get >/dev/null; then OS=debian
  apt-get -qq update >/dev/null 2>&1
  P=$(apt list --upgradable 2>/dev/null | grep -c upgradable)
  [ -e /var/run/reboot-required ] && R=1 || R=0
elif command -v dnf >/dev/null; then OS=alma
  P=$(dnf -q check-update 2>/dev/null | grep -cE '^[a-z0-9]')
  needs-restarting -r >/dev/null 2>&1 && R=0 || R=1
elif command -v zypper >/dev/null; then OS=suse
  zypper -q --non-interactive refresh >/dev/null 2>&1
  P=$(zypper -q list-updates 2>/dev/null | grep -c '|')
  zypper -q needs-rebooting >/dev/null 2>&1 && R=1 || R=0
else OS=unknown P=0 R=0; fi
D=$(command -v docker >/dev/null && docker ps -aq --filter label=com.docker.compose.project 2>/dev/null | xargs -r docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}' 2>/dev/null | sort -u | wc -l || echo 0)
U=$(cat /var/lib/auto-update/lastrun 2>/dev/null || echo 0)
HOSTN=$(hostname 2>/dev/null || echo "")
echo "OS=$OS;PENDING=$P;REBOOT=$R;STACKS=$D;LASTRUN=$U;HOSTNAME=$HOSTN"
"""


APP_CATALOG = {
    "pihole": {"name": "Pi-hole", "detect": "command -v pihole >/dev/null 2>&1",
               "update": "pihole -up"},
    "fluxer": {"name": "Fluxer (rexctl)",
               "detect": "su - fluxer -c 'command -v rexctl' >/dev/null 2>&1 || command -v rexctl >/dev/null 2>&1",
               "update": "if su - fluxer -c 'test -d /home/fluxer/fluxer-container' 2>/dev/null; then su - fluxer -c 'rexctl upgrade --yes --dir /home/fluxer/fluxer-container'; else su - fluxer -c 'rexctl upgrade --yes' || rexctl upgrade --yes; fi"},
    "tailscale": {"name": "Tailscale", "detect": "command -v tailscale >/dev/null 2>&1",
                  "update": "tailscale update --yes"},
    "node-red": {"name": "Node-RED (npm global)", "detect": "command -v node-red >/dev/null 2>&1",
                 "update": "npm update -g node-red"},
    "homebridge": {"name": "Homebridge (npm global)", "detect": "command -v homebridge >/dev/null 2>&1",
                   "update": "npm update -g homebridge"},
    "octoprint": {"name": "OctoPrint (pip)", "detect": "command -v octoprint >/dev/null 2>&1",
                  "update": "pip install --upgrade octoprint"},
}


def build_script(cfg):
    """Host update script, plus the app-update block for the apps selected on this host."""
    block = ""
    for name in cfg.get("apps") or []:
        spec = APP_CATALOG.get(name)
        if not spec:
            continue
        block += (f'if {spec["detect"]}; then log "app {name}: updating"; '
                  f'{spec["update"]} || log "FAILED app {name}"; '
                  f'else log "app {name}: not installed, skipped"; fi\n')
    if block:
        block = 'log "updating selected apps"\n' + block
    return AUTO_UPDATE_SH.replace("# APPS_HOOK", block)


def install_script(host, env_lines=None):
    cfg = HOSTS[host]
    script = build_script(cfg)
    if is_self(host):
        # executed through the root-owned helper installed by the deploy scripts
        return 0, "managed by root helper"
    payload = base64.b64encode(script.encode()).decode()
    cmd = (f"echo {payload} | base64 -d > /usr/local/sbin/auto-update.sh && "
           "chmod 755 /usr/local/sbin/auto-update.sh && echo installed")
    return ssh_exec(host, cmd, timeout=60)


# ---------------------------------------------------------------- probe

def probe(host):
    # send probe over stdin so quoting is not an issue
    argv = ["bash", "-s"] if is_self(host) else ssh_argv(host) + ["bash -s"]
    try:
        proc = subprocess.run(argv, input=PROBE_SH, capture_output=True, text=True, timeout=120)
        rc, out = proc.returncode, proc.stdout + proc.stderr
    except subprocess.TimeoutExpired:
        rc, out = 124, "probe timeout"
    info = {"reachable": rc == 0, "ts": time.time(), "error": ""}
    if rc != 0:
        info["error"] = out.strip()[-300:]
    else:
        line = [l for l in out.splitlines() if l.startswith("OS=")]
        if line:
            for kv in line[-1].split(";"):
                k, _, v = kv.partition("=")
                info[k.lower()] = v.strip()
            info["pending"] = int(info.get("pending", 0) or 0)
            info["stacks"] = int(info.get("stacks", 0) or 0)
    with STATE_LOCK:
        STATE.setdefault(host, {})["probe"] = info
    save_state()
    return info


# ---------------------------------------------------------------- update run

def log_append(run_id, line):
    with RUNS_LOCK:
        RUNS[run_id]["log"].append(line)
    with open(os.path.join(LOG_DIR, f"run-{run_id}.log"), "a") as f:
        f.write(line + "\n")


def wait_ssh(host, timeout=900):
    end = time.time() + timeout
    while time.time() < end:
        rc, _ = ssh_exec(host, "true", timeout=15)
        if rc == 0:
            return True
        time.sleep(10)
    return False


def wait_reboot(host, down_timeout=180, up_timeout=900):
    """Wait for the host to actually go down, then come back over SSH."""
    end = time.time() + down_timeout
    went_down = False
    while time.time() < end:
        rc, _ = ssh_exec(host, "true", timeout=10)
        if rc != 0:
            went_down = True
            break
        time.sleep(3)
    if not went_down:
        return False
    return wait_ssh(host, timeout=up_timeout)


def do_update(run_id, host, snapshot=True, notify=True):
    cfg = HOSTS[host]
    run = RUNS[run_id]
    audit("update.start", host + (" (with snapshot)" if snapshot else " (no snapshot)"))
    try:
        if snapshot and PVE.get("url"):
            blockers = snapshot_blockers(host)
            if blockers:
                log_append(run_id, f"snapshot skipped: {'; '.join(blockers)}")
                run["snapshot"] = "skipped"
            else:
                log_append(run_id, "creating proxmox snapshot...")
                try:
                    run["snapshot"] = take_snapshot(host, run_id)
                    log_append(run_id, f"snapshot {run['snapshot']} created")
                except Exception as e:
                    run["snapshot"] = "failed"
                    log_append(run_id, f"snapshot failed: {e}")
        if is_self(host):
            # the app runs inside this container: rebooting it would kill the running workflow/process
            env_pairs = [("ALLOW_REBOOT", "0")]
        else:
            env_pairs = [("ALLOW_REBOOT", "1" if cfg.get("allow_reboot", True) else "0")]
        if cfg.get("exclude_pkgs"):
            env_pairs.append(("EXCLUDE_PKGS", cfg["exclude_pkgs"]))
        if cfg.get("docker_user"):
            env_pairs.append(("DOCKER_USER", cfg["docker_user"]))
        if "recreate" in cfg:
            env_pairs.append(("RECREATE", str(cfg["recreate"])))
        if is_self(host):
            args = [f"{k}={v}" for k, v in env_pairs]
            if cfg.get("apps"):
                args.append("APPS=" + " ".join(cfg["apps"]))
        else:
            env_cmd = " ".join(f"{k}={shlex.quote(str(v))}" for k, v in env_pairs)
        rc, out = install_script(host, None)
        log_append(run_id, f"script install rc={rc} {out.strip()[:200]}")
        if rc != 0 and not is_self(host):
            log_append(run_id, "host not reachable yet, waiting for SSH...")
            if not wait_ssh(host, timeout=300):
                raise RuntimeError("host unreachable, cannot install update script")
            log_append(run_id, "host reachable, retrying script install")
            rc, out = install_script(host, None)
            log_append(run_id, f"script install rc={rc} {out.strip()[:200]}")
        if rc != 0:
            raise RuntimeError(f"could not install the update script (rc={rc})")

        log_append(run_id, "running update script")
        if is_self(host):
            log_append(run_id, "self-update: container reboot disabled (update-center runs inside this host)")
            run_argv = ["sudo", "-n", SELF_HELPER] + args
        else:
            run_argv = ssh_argv(host) + [env_cmd + " /usr/local/sbin/auto-update.sh"]
        proc = subprocess.Popen(run_argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
        saw_reboot = False
        got_output = False
        for line in proc.stdout:
            got_output = True
            log_append(run_id, line.rstrip())
            if "reboot required, rebooting" in line or ", rebooting" in line:
                saw_reboot = True
        proc.wait()
        log_append(run_id, f"script exited rc={proc.returncode}")
        if proc.returncode != 0 and not saw_reboot and (is_self(host) or not got_output):
            raise RuntimeError(f"update script failed rc={proc.returncode}")

        # reboot drops the ssh connection: wait for the VM to go down, then to come back
        if not is_self(host):
            if saw_reboot:
                log_append(run_id, "waiting for host to go down...")
                if not wait_reboot(host):
                    raise RuntimeError("host did not go down / come back after reboot (15 min)")
                log_append(run_id, "host rebooted and reachable")
            else:
                log_append(run_id, "waiting for host to be reachable...")
                if not wait_ssh(host):
                    raise RuntimeError("host unreachable after update (15 min)")
                log_append(run_id, "host reachable")
        for svc in cfg.get("postboot", []):
            rc, out = ssh_exec(host, f"systemctl start {svc}; systemctl is-active {svc}", timeout=120)
            log_append(run_id, f"service {svc}: {out.strip()}")
        for svc in cfg.get("verify_services", []):
            rc, out = ssh_exec(host, f"systemctl is-active {svc}", timeout=60)
            log_append(run_id, f"verify {svc}: {out.strip()}")
            if out.strip() != "active":
                raise RuntimeError(f"service {svc} not active")
        try:
            probe(host)
        except Exception as e:
            log_append(run_id, f"probe after update failed: {e}")
        run["status"] = "ok"
    except Exception as e:
        log_append(run_id, f"ERROR: {e}")
        run["status"] = "failed"
    finally:
        run["finished"] = time.time()
        with RUNS_LOCK:
            RUN_STORE[run_id]["status"] = run["status"]
            RUN_STORE[run_id]["finished"] = run["finished"]
        STATE.setdefault(host, {})["last_run"] = {
            "status": run["status"], "finished": run["finished"], "snapshot": run["snapshot"],
            "run_id": run_id}
        save_state()
        audit("update." + run["status"], host)
        if notify:
            try:
                ok, msg = notify_run(host, run["status"], run["log"])
                log_append(run_id, f"email notification: {'sent' if ok else msg}")
            except Exception as e:
                print(f"notify error: {e}", flush=True)
                log_append(run_id, f"email notification error: {e}")


RUN_STORE = {}
ACTIVE = {}          # host -> run_id, one run per host at a time
ACTIVE_LOCK = threading.Lock()
BATCHES = {}         # batch_id -> {id, hosts, current, status, started, finished, failed}


def new_run(host, status="running"):
    with ACTIVE_LOCK:
        if host in ACTIVE:
            raise RuntimeError(f"{host} is already being updated")
        run_id = f"{int(time.time() * 1000)}-{host}"
        ACTIVE[host] = run_id
    with RUNS_LOCK:
        RUNS[run_id] = {"host": host, "status": status, "log": [], "started": time.time(),
                        "finished": None, "snapshot": None}
        RUN_STORE[run_id] = {"id": run_id, "host": host, "status": status, "started": RUNS[run_id]["started"],
                             "finished": None, "snapshot": None}
    return run_id


def release(host):
    with ACTIVE_LOCK:
        ACTIVE.pop(host, None)


def _run_and_release(run_id, host, snapshot, notify=True):
    try:
        do_update(run_id, host, snapshot, notify=notify)
    finally:
        release(host)


def start_update(host, snapshot=True):
    run_id = new_run(host)
    threading.Thread(target=_run_and_release, args=(run_id, host, snapshot), daemon=True).start()
    return run_id


def topo_order(host_ids):
    """Dependencies first. Pulls in prerequisites not explicitly selected."""
    order, seen, temp = [], set(), set()

    def visit(h):
        if h in seen:
            return
        if h in temp:
            raise RuntimeError(f"dependency cycle at {h}")
        temp.add(h)
        for d in HOSTS.get(h, {}).get("depends_on", []):
            if d in HOSTS:
                visit(d)
        temp.discard(h)
        seen.add(h)
        order.append(h)

    for h in host_ids:
        visit(h)
    return order


def _record_skipped(host, reason):
    rid = f"{int(time.time() * 1000)}-{host}-skipped"
    with RUNS_LOCK:
        RUNS[rid] = {"host": host, "status": "skipped", "log": [], "started": time.time(),
                     "finished": time.time(), "snapshot": None}
        RUN_STORE[rid] = {"id": rid, "host": host, "status": "skipped", "started": time.time(),
                          "finished": time.time(), "snapshot": None}
    log_append(rid, f"skipped: {reason}")
    STATE.setdefault(host, {})["last_run"] = {"status": "skipped", "finished": time.time(), "snapshot": None,
                                              "reason": reason}
    save_state()
    try:
        notify_run(host, "skipped", [f"skipped: {reason}"])
    except Exception:
        pass


def run_batch(batch_id, hosts, snapshot):
    b = BATCHES[batch_id]
    failed = set()
    for h in hosts:
        b["current"] = h
        bad = [d for d in HOSTS[h].get("depends_on", []) if d in failed]
        if bad:
            _record_skipped(h, f"prerequisite failed: {', '.join(bad)}")
            failed.add(h)
            continue
        try:
            rid = new_run(h)
        except RuntimeError as e:
            _record_skipped(h, str(e))
            failed.add(h)
            continue
        _run_and_release(rid, h, snapshot)
        if RUNS[rid]["status"] != "ok":
            failed.add(h)
    b["status"] = "done"
    b["current"] = None
    b["failed"] = sorted(failed)
    b["finished"] = time.time()
    save_state()
    try:
        notify_batch(b)
    except Exception as e:
        print(f"notify error: {e}", flush=True)


def run_workflow_batch(batch_id):
    b = BATCHES[batch_id]
    aborted = False
    for st in b["steps"]:
        h, act = st["host"], st["action"]
        if aborted:
            st["status"] = "skipped"
            continue
        if h not in HOSTS:
            st["status"] = "failed"
            aborted = True
            continue
        b["current"] = h
        if act in ("update", "update_nosnap"):
            try:
                rid = new_run(h)
            except RuntimeError as e:
                st["status"] = "skipped"
                aborted = True
                continue
            _run_and_release(rid, h, act == "update", notify=bool(b.get("notify", True)))
            st["status"] = RUNS[rid]["status"]
        elif act == "delsnap":
            rid = f"{int(time.time() * 1000)}-{h}-delsnap"
            with RUNS_LOCK:
                RUNS[rid] = {"host": h, "status": "running", "log": [], "started": time.time(),
                             "finished": None, "snapshot": None}
                RUN_STORE[rid] = {"id": rid, "host": h, "status": "running", "started": time.time(),
                                  "finished": None, "snapshot": None}
            ok = False
            try:
                snaps = all_snapshots(h)
                if not snaps:
                    log_append(rid, "no snapshots to delete")
                    ok = True
                else:
                    for s in snaps:
                        pve_delete_snapshot(h, s["name"])
                        log_append(rid, f"deleted snapshot {s['name']}")
                    ok = True
            except Exception as e:
                log_append(rid, f"ERROR: {e}")
            with RUNS_LOCK:
                RUNS[rid]["status"] = "ok" if ok else "failed"
                RUNS[rid]["finished"] = time.time()
                RUN_STORE[rid]["status"] = RUNS[rid]["status"]
                RUN_STORE[rid]["finished"] = RUNS[rid]["finished"]
            st["status"] = "ok" if ok else "failed"
        elif act == "offline_snapshot":
            rid = f"{int(time.time() * 1000)}-{h}-offline_snapshot"
            with RUNS_LOCK:
                RUNS[rid] = {"host": h, "status": "running", "log": [], "started": time.time(),
                             "finished": None, "snapshot": None}
                RUN_STORE[rid] = {"id": rid, "host": h, "status": "running", "started": time.time(),
                                  "finished": None, "snapshot": None}
            ok = False
            try:
                log_append(rid, "gracefully shutting the VM down for an offline snapshot...")
                pve_action(h, "shutdown")
                if not pve_wait_status(h, "stopped", timeout=300):
                    raise RuntimeError("timeout waiting for the VM to shut down")
                name = take_snapshot(h, rid)
                RUNS[rid]["snapshot"] = name
                log_append(rid, f"offline snapshot {name} created; leaving the VM powered off")
                ok = True
            except Exception as e:
                log_append(rid, f"ERROR: {e}")
            with RUNS_LOCK:
                RUNS[rid]["status"] = "ok" if ok else "failed"
                RUNS[rid]["finished"] = time.time()
                RUN_STORE[rid]["status"] = RUNS[rid]["status"]
                RUN_STORE[rid]["finished"] = RUNS[rid]["finished"]
            st["status"] = "ok" if ok else "failed"
        elif act == "reboot":
            rid = f"{int(time.time() * 1000)}-{h}-reboot"
            with RUNS_LOCK:
                RUNS[rid] = {"host": h, "status": "running", "log": [], "started": time.time(),
                             "finished": None, "snapshot": None}
                RUN_STORE[rid] = {"id": rid, "host": h, "status": "running", "started": time.time(),
                                  "finished": None, "snapshot": None}
            ok = False
            try:
                if is_self(h):
                    raise RuntimeError("cannot reboot the update-center host from a workflow")
                log_append(rid, "issuing graceful reboot...")
                rc, out = ssh_exec(h, "sync; systemctl reboot", timeout=60)
                log_append(rid, f"reboot issued (ssh rc={rc})")
                log_append(rid, "waiting for host to go down...")
                if wait_reboot(h):
                    log_append(rid, "host rebooted and reachable")
                    ok = True
                else:
                    raise RuntimeError("host did not go down / come back after reboot (15 min)")
            except Exception as e:
                log_append(rid, f"ERROR: {e}")
            with RUNS_LOCK:
                RUNS[rid]["status"] = "ok" if ok else "failed"
                RUNS[rid]["finished"] = time.time()
                RUN_STORE[rid]["status"] = RUNS[rid]["status"]
                RUN_STORE[rid]["finished"] = RUNS[rid]["finished"]
            st["status"] = "ok" if ok else "failed"
        elif act == "apt_cleanup":
            rid = f"{int(time.time() * 1000)}-{h}-apt_cleanup"
            with RUNS_LOCK:
                RUNS[rid] = {"host": h, "status": "running", "log": [], "started": time.time(),
                             "finished": None, "snapshot": None}
                RUN_STORE[rid] = {"id": rid, "host": h, "status": "running", "started": time.time(),
                                  "finished": None, "snapshot": None}
            ok = False
            try:
                log_append(rid, f"apt cleanup on {h}")
                if is_self(h):
                    proc = subprocess.run(["sudo", "-n", SELF_HELPER, "apt-cleanup"],
                                          capture_output=True, text=True, timeout=900)
                    rc, out = proc.returncode, (proc.stdout or "") + (proc.stderr or "")
                else:
                    rc, out = ssh_exec(h, APT_CLEANUP_CMD, timeout=900)
                for line in out.splitlines():
                    if line.strip():
                        log_append(rid, line.strip())
                log_append(rid, f"apt cleanup finished rc={rc}")
                ok = rc == 0
            except Exception as e:
                log_append(rid, f"ERROR: {e}")
            with RUNS_LOCK:
                RUNS[rid]["status"] = "ok" if ok else "failed"
                RUNS[rid]["finished"] = time.time()
                RUN_STORE[rid]["status"] = RUNS[rid]["status"]
                RUN_STORE[rid]["finished"] = RUNS[rid]["finished"]
            st["status"] = "ok" if ok else "failed"
        elif act in ("shutdown", "stop", "start"):
            rid = f"{int(time.time() * 1000)}-{h}-{act}"
            with RUNS_LOCK:
                RUNS[rid] = {"host": h, "status": "running", "log": [], "started": time.time(),
                             "finished": None, "snapshot": None}
                RUN_STORE[rid] = {"id": rid, "host": h, "status": "running", "started": time.time(),
                                  "finished": None, "snapshot": None}
            ok = False
            try:
                log_append(rid, f"proxmox: {act} {h}")
                pve_action(h, act)
                want = "running" if act == "start" else "stopped"
                ok = pve_wait_status(h, want, timeout=300 if act in ("shutdown", "start") else 180)
                log_append(rid, f"host is {want}" if ok else f"timeout waiting for {want}")
                if ok and act == "start" and not is_self(h):
                    log_append(rid, "waiting for host to be reachable...")
                    ok = wait_ssh(h, timeout=600)
                    log_append(rid, "host reachable" if ok else "host did not become reachable over SSH (10 min)")
            except Exception as e:
                log_append(rid, f"ERROR: {e}")
            with RUNS_LOCK:
                RUNS[rid]["status"] = "ok" if ok else "failed"
                RUNS[rid]["finished"] = time.time()
                RUN_STORE[rid]["status"] = RUNS[rid]["status"]
                RUN_STORE[rid]["finished"] = RUNS[rid]["finished"]
            st["status"] = "ok" if ok else "failed"
        else:
            st["status"] = "failed"
        if st["status"] != "ok":
            aborted = True
    b["status"] = "done"
    b["current"] = None
    b["failed"] = sorted({s["host"] for s in b["steps"] if s["status"] == "failed"})
    b["finished"] = time.time()
    save_state()
    try:
        if b.get("notify", True):
            notify_batch(b)
    except Exception as e:
        print(f"notify error: {e}", flush=True)


def start_workflow(steps, name="workflow", notify=True):
    if not steps:
        raise RuntimeError("workflow has no steps")
    batch_id = str(int(time.time() * 1000))
    BATCHES[batch_id] = {"id": batch_id, "name": name, "steps": [dict(s) for s in steps],
                         "hosts": [s["host"] for s in steps], "current": None, "status": "running",
                         "started": time.time(), "finished": None, "failed": [], "notify": notify}
    threading.Thread(target=run_workflow_batch, args=(batch_id,), daemon=True).start()
    return batch_id


def start_batch(host_ids, snapshot=True):
    order = topo_order(host_ids)
    batch_id = str(int(time.time() * 1000))
    BATCHES[batch_id] = {"id": batch_id, "hosts": order, "current": None, "status": "running",
                         "started": time.time(), "finished": None, "failed": []}
    threading.Thread(target=run_batch, args=(batch_id, order, snapshot), daemon=True).start()
    return batch_id


def host_last_log(host):
    """Return (run_id, text) for the most recent run log of a host."""
    lr = (STATE.get(host) or {}).get("last_run") or {}
    rid = lr.get("run_id") or ""
    path = os.path.join(LOG_DIR, f"run-{rid}.log") if rid else ""
    if not rid or not os.path.exists(path):
        cands = []
        try:
            for fn in os.listdir(LOG_DIR):
                if fn.startswith("run-") and fn.endswith(f"-{host}.log"):
                    p = os.path.join(LOG_DIR, fn)
                    cands.append((os.path.getmtime(p), fn[4:-4], p))
        except OSError:
            pass
        if not cands:
            return "", ""
        cands.sort(reverse=True)
        _, rid, path = cands[0]
    try:
        with open(path) as f:
            return rid, f.read()
    except OSError:
        return rid, ""


def run_log(run_id, offset=0):
    if not re.fullmatch(r"[A-Za-z0-9._-]+", run_id or ""):
        return "", 0
    path = os.path.join(LOG_DIR, f"run-{run_id}.log")
    if not os.path.exists(path):
        lines = RUNS.get(run_id, {}).get("log", [])
        return "".join(l + "\n" for l in lines[offset:]), len(lines)
    with open(path) as f:
        lines = f.read().splitlines()
    return "\n".join(lines[offset:]) + ("\n" if len(lines) > offset else ""), len(lines)


# ---------------------------------------------------------------- http

SESSIONS = {}          # token -> expiry epoch
SESSION_TTL = 7 * 86400
COOKIE = "uc_session"
LOGIN_FAILS = {}       # ip -> [failure timestamps]
FAIL_WINDOW = 300
FAIL_LIMIT = 10
MAX_BODY = 1_000_000
TLS_ON = bool(CONFIG.get("tls_cert") and CONFIG.get("tls_key"))
COOKIE_SECURE = TLS_ON or bool(CONFIG.get("cookie_secure"))


def prune_sessions():
    now = time.time()
    for t in [t for t, exp in SESSIONS.items() if exp <= now]:
        SESSIONS.pop(t, None)


def login_blocked(ip):
    now = time.time()
    arr = [t for t in LOGIN_FAILS.get(ip, []) if now - t < FAIL_WINDOW]
    LOGIN_FAILS[ip] = arr
    return len(arr) >= FAIL_LIMIT


def login_failed(ip):
    LOGIN_FAILS.setdefault(ip, []).append(time.time())

LOGIN_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>update-center login</title>
<style>
html{color-scheme:dark}
body{margin:0;background:#0f1720;color:#e6edf5;font:14px/1.5 ui-sans-serif,system-ui,sans-serif;
     display:flex;align-items:center;justify-content:center;min-height:100vh;background:linear-gradient(180deg,#0b1520 0,#0f1720 240px)}
form{background:#152130;border:1px solid #2e4a66;border-radius:8px;padding:26px 28px;width:300px;box-shadow:0 24px 60px rgba(0,0,0,.5)}
.brand{display:flex;align-items:center;gap:9px;font-size:15px;font-weight:650;margin:0 0 16px}
.brand-mark{width:24px;height:24px;border-radius:5px;background:linear-gradient(135deg,#1d6fb8,#0f4f8a);display:inline-flex;
            align-items:center;justify-content:center;font-size:11px;font-weight:700;color:#fff}
input{width:100%;box-sizing:border-box;background:#0e1926;color:#e6edf5;border:1px solid #2e4a66;
      border-radius:4px;padding:9px 10px;font:inherit;margin-bottom:10px}
input:focus-visible{outline:2px solid #3da9ff;outline-offset:1px}
button{width:100%;background:#1a72b8;border:1px solid #2a8ade;color:#fff;border-radius:4px;padding:9px;font:inherit;cursor:pointer}
button:hover{background:#145d99}
#err{color:#ff9a9a;font-size:13px;min-height:18px;margin-bottom:6px}
</style></head><body>
<form onsubmit="return login(event)">
<h1 class="brand"><span class="brand-mark">UC</span> update-center</h1>
 <div id="err"></div>
 <input id="pw" type="password" aria-label="Password" placeholder="password" autofocus autocomplete="current-password">
 <button type="submit">Log in</button>
</form>
<script>
async function login(e){
  e.preventDefault();
  const r=await fetch("/api/login",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({password:document.getElementById("pw").value})});
  if(r.ok){location.reload();}else{document.getElementById("err").textContent="wrong password";}
  return false;
}
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *a):
        pass

    def _cookie(self, name):
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == name:
                return v
        return ""

    def _authed(self):
        a = CONFIG.get("auth") or {}
        if not a.get("password_hash"):
            return False
        tok = self._cookie(COOKIE)
        if tok:
            prune_sessions()
            if SESSIONS.get(tok, 0) > time.time():
                return True
        hdr = self.headers.get("Authorization", "")
        if hdr.startswith("Basic "):
            ip = self.client_address[0]
            if login_blocked(ip):
                return False
            try:
                _, _, p = base64.b64decode(hdr[6:]).decode().partition(":")
            except Exception:
                login_failed(ip)
                return False
            if verify_password(p, a["password_hash"]):
                return True
            login_failed(ip)
            return False
        return False

    def _origin_ok(self):
        host = self.headers.get("Host")
        origin = self.headers.get("Origin")
        cookie_authed = bool(self._cookie(COOKIE))
        if origin is None or origin == "null" or origin == "":
            # Non-browser clients (Basic auth / curl) have no Origin; browsers always send
            # one for cross-site POSTs, so a cookie session without a real Origin is rejected.
            if not cookie_authed:
                return True
            ref = self.headers.get("Referer")
            if ref:
                return urllib.parse.urlparse(ref).netloc == host
            return False
        return urllib.parse.urlparse(origin).netloc == host

    def _ip_ok(self):
        if ip_allowed(self.client_address[0]):
            return True
        self._send(403, "<h1>403 Forbidden</h1><p>update-center is restricted to allowed networks.</p>",
                   "text/html; charset=utf-8")
        return False

    def _send(self, code, body, ctype="application/json", headers=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                         "style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _state(self):
        out = {"hosts": [], "runs": sorted(RUN_STORE.values(), key=lambda r: -r["started"])[:30],
               "pve": bool(PVE.get("url")), "version": VERSION,
               "batches": sorted(BATCHES.values(), key=lambda b: -b["started"])[:5],
               "workflows": workflows(),
               "active": dict(ACTIVE)}
        for hid, h in HOSTS.items():
            st = STATE.get(hid, {})
            out["hosts"].append({
                "id": hid, "name": h.get("name", hid), "vmid": h.get("vmid"), "node": h.get("node"),
                "ssh": h.get("ssh"), "probe": st.get("probe"),
                "os": (st.get("probe") or {}).get("os") or h.get("os", ""),
                "last_run": st.get("last_run"),
                "depends_on": h.get("depends_on", []),
                "apps": h.get("apps", []),
                "exclude_pkgs": h.get("exclude_pkgs", ""),
                "docker_user": h.get("docker_user", ""),
                "postboot": h.get("postboot", []),
                "verify_services": h.get("verify_services", []),
                "type": h.get("type", ""),
                "allow_reboot": bool(h.get("allow_reboot", True)),
                "self": bool(h.get("self")),
                "snapshots": [s["name"] for s in snapshots(hid)] if PVE.get("url") and h.get("vmid") else [],
            })
        return out

    def do_GET(self):
        if not self._ip_ok():
            return
        p = urllib.parse.urlparse(self.path)
        if not self._authed():
            if p.path in ("/", "/index.html"):
                self._send(200, LOGIN_HTML, "text/html; charset=utf-8")
            else:
                self._send(401, {"error": "auth"})
            return
        q = urllib.parse.parse_qs(p.query)
        if p.path == "/" or p.path == "/index.html":
            with open(os.path.join(APP_DIR, "index.html"), "rb") as f:
                self._send(200, f.read(), "text/html; charset=utf-8")
        elif p.path == "/api/state":
            self._send(200, self._state())
        elif p.path == "/api/log":
            run_id = q.get("run", [""])[0]
            try:
                offset = max(0, int(q.get("offset", ["0"])[0]))
            except ValueError:
                offset = 0
            text, n = run_log(run_id, offset)
            run = RUN_STORE.get(run_id, {})
            self._send(200, {"text": text, "offset": n, "status": run.get("status", "unknown")})
        elif re.match(r"^/api/hosts/([^/]+)/lastlog$", p.path):
            hid = urllib.parse.unquote(p.path.split("/")[3])
            if hid not in HOSTS:
                self._send(404, {"error": "unknown host"})
                return
            rid, text = host_last_log(hid)
            self._send(200, {"host": hid, "run_id": rid, "log": text,
                             "last_run": (STATE.get(hid) or {}).get("last_run")})
        elif p.path == "/api/apps":
            self._send(200, {k: v["name"] for k, v in APP_CATALOG.items()})
        elif p.path == "/api/audit":
            try:
                limit = int(q.get("limit", ["200"])[0])
            except ValueError:
                limit = 200
            self._send(200, {"entries": read_audit(limit)})
        elif p.path == "/api/pve/vms":
            try:
                self._send(200, {"vms": pve_vms()})
            except Exception as e:
                self._send(200, {"vms": [], "error": pve_error_text(e)})
        elif p.path == "/api/blockers":
            hid = q.get("host", [""])[0]
            self._send(200, {"blockers": snapshot_blockers(hid) if hid in HOSTS else []})
        elif p.path == "/api/settings":
            s = dict(CONFIG.get("smtp") or {})
            has_pw = bool(s.pop("password", ""))
            pve_pub = {k: PVE.get(k, v) for k, v in
                       (("url", ""), ("verify_tls", False), ("timeout", 8),
                        ("snapshot_prefix", "pre-update"), ("keep_snapshots", 2))}
            self._send(200, {"smtp": s, "has_password": has_pw,
                             "allow_cidrs": CONFIG.get("allow_cidrs", []),
                             "client_ip": self.client_address[0],
                             "pve": pve_pub, "has_token": bool(PVE.get("token")),
                             "pubkey": ssh_public_key()})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        if not self._ip_ok():
            return
        if not self._origin_ok():
            self._send(403, {"error": "cross-origin request rejected"})
            return
        p = urllib.parse.urlparse(self.path)
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
        except ValueError:
            self._send(400, {"error": "bad Content-Length"})
            return
        if length < 0 or length > MAX_BODY:
            self._send(413 if length > MAX_BODY else 400, {"error": "bad Content-Length"})
            return
        try:
            body = json.loads(self.rfile.read(length) or b"{}") if length else {}
        except json.JSONDecodeError:
            self._send(400, {"error": "invalid JSON"})
            return
        if p.path == "/api/login":
            ip = self.client_address[0]
            if login_blocked(ip):
                self._send(429, {"error": "too many attempts, try again later"})
                return
            a = CONFIG.get("auth") or {}
            if not a.get("password_hash"):
                self._send(403, {"error": "dashboard password is not configured (set auth.password in config.json)"})
                return
            given = str(body.get("password") or "")
            if verify_password(given, a["password_hash"]):
                LOGIN_FAILS.pop(ip, None)
                prune_sessions()
                audit("login", ip)
                tok = secrets.token_urlsafe(24)
                SESSIONS[tok] = time.time() + SESSION_TTL
                cookie = (f"{COOKIE}={tok}; Path=/; HttpOnly; SameSite=Lax; Max-Age={SESSION_TTL}"
                          + ("; Secure" if COOKIE_SECURE else ""))
                self._send(200, {"ok": True}, headers={"Set-Cookie": cookie})
            else:
                login_failed(ip)
                audit("login.fail", ip)
                self._send(401, {"error": "wrong password"})
            return
        if p.path == "/api/logout":
            SESSIONS.pop(self._cookie(COOKIE), None)
            audit("logout", self.client_address[0])
            self._send(200, {"ok": True},
                       headers={"Set-Cookie": f"{COOKIE}=; Path=/; HttpOnly; Max-Age=0"})
            return
        if not self._authed():
            self._send(401, {"error": "auth"})
            return
        if p.path == "/api/settings":
            s = body.get("smtp") or {}
            cur = CONFIG.get("smtp") or {}
            if not s.get("password"):
                s["password"] = cur.get("password", "")
            if isinstance(s.get("to"), str):
                s["to"] = [x.strip() for x in s["to"].split(",") if x.strip()]
            s.setdefault("notify", ["ok", "failed"])
            CONFIG["smtp"] = s
            if "allow_cidrs" in body:
                try:
                    cidrs = parse_cidrs(body.get("allow_cidrs") or [])
                except ValueError as e:
                    self._send(400, {"error": f"invalid CIDR: {e}"})
                    return
                client = ipaddress.ip_address(self.client_address[0])
                if cidrs and not any(client in ipaddress.ip_network(c, strict=False) for c in cidrs):
                    self._send(400, {"error": f"your current IP {client} would be locked out; add it or its subnet first"})
                    return
                CONFIG["allow_cidrs"] = cidrs
            save_config()
            audit("settings.save", f"smtp enabled={bool(s.get('enabled'))}, allow_cidrs={CONFIG.get('allow_cidrs')}")
            self._send(200, {"ok": True})
            return
        if p.path == "/api/workflows/save":
            wf = body.get("workflow") or {}
            name = str(wf.get("name") or "").strip()[:80]
            steps = []
            for s in wf.get("steps") or []:
                host, act = str(s.get("host") or ""), str(s.get("action") or "")
                if host not in HOSTS:
                    self._send(400, {"error": f"unknown host in step: {host}"})
                    return
                if act not in WORKFLOW_ACTIONS:
                    self._send(400, {"error": f"unknown action: {act}"})
                    return
                steps.append({"host": host, "action": act})
            if not name or not steps:
                self._send(400, {"error": "name and at least one step are required"})
                return
            wid = str(wf.get("id") or "").strip()[:40] or secrets.token_hex(3)
            if wid == "_default":
                self._send(400, {"error": "reserved workflow id"})
                return
            sched = str(wf.get("schedule") or "").strip()[:60]
            if sched:
                try:
                    cron_match(sched, time.localtime())
                except ValueError as e:
                    self._send(400, {"error": f"invalid schedule: {e}"})
                    return
            wfs = [w for w in (CONFIG.get("workflows") or []) if w.get("id") != wid]
            wfs.append({"id": wid, "name": name, "steps": steps, "schedule": sched,
                        "schedule_enabled": bool(wf.get("schedule_enabled")) and bool(sched),
                        "notify_email": bool(wf.get("notify_email", True))})
            CONFIG["workflows"] = wfs
            save_config()
            audit("workflow.save", f"{name} ({wid})")
            self._send(200, {"ok": True, "id": wid})
            return
        if p.path == "/api/workflows/delete":
            wid = str(body.get("id") or "")
            CONFIG["workflows"] = [w for w in (CONFIG.get("workflows") or []) if w.get("id") != wid]
            save_config()
            audit("workflow.delete", wid)
            self._send(200, {"ok": True})
            return
        if p.path == "/api/workflow/run":
            wid = str(body.get("id") or "")
            wf = None
            if wid == "_default":
                wf = workflows()[0]
            else:
                wf = next((w for w in (CONFIG.get("workflows") or []) if w.get("id") == wid), None)
            if not wf or not wf.get("steps"):
                self._send(400, {"error": "workflow not found or empty"})
                return
            try:
                notify = bool(wf.get("notify_email", True))
                if "notify" in body:
                    notify = bool(body.get("notify"))
                bid = start_workflow(wf["steps"], name=wf["name"], notify=notify)
            except Exception as e:
                self._send(409, {"error": str(e)})
                return
            audit("workflow.run", f"{wf.get('name')} (id={wid})")
            self._send(200, {"batch": bid, "steps": len(wf["steps"])})
            return
        if p.path == "/api/hosts/testssh":
            target = str(body.get("ssh") or "").strip()
            if not target_allowed(target):
                self._send(200, {"ok": False, "error": "target must resolve to a private/loopback/link-local address"})
                return
            self._send(200, test_ssh(target))
            return
        if p.path == "/api/hosts/save":
            hid = re.sub(r"[^A-Za-z0-9_-]", "", str((body.get("host") or {}).get("id") or "")).strip()
            try:
                if hid in HOSTS:
                    h = clean_host(body.get("host") or {}, existing=HOSTS[hid])
                    HOSTS[hid].clear()
                    HOSTS[hid].update(h)
                else:
                    h = clean_host(body.get("host") or {})
                    CONFIG.setdefault("hosts", []).append(h)
                    HOSTS[h["id"]] = h
            except ValueError as e:
                self._send(400, {"error": str(e)})
                return
            save_config()
            resolve_nodes()
            audit("host.save", f"{h['id']} ({h.get('ssh') or 'self'})")
            self._send(200, {"ok": True, "id": h["id"]})
            return
        if p.path == "/api/hosts/delete":
            hid = str(body.get("id") or "")
            if hid not in HOSTS:
                self._send(404, {"error": "unknown host"})
                return
            deps = [x["id"] for x in HOSTS.values() if hid in (x.get("depends_on") or [])]
            if deps:
                self._send(409, {"error": f"used as dependency by: {', '.join(deps)}"})
                return
            CONFIG["hosts"] = [x for x in CONFIG.get("hosts", []) if x.get("id") != hid]
            HOSTS.pop(hid, None)
            STATE.pop(hid, None)
            with SNAP_LOCK:
                SNAP_CACHE.pop(hid, None)
            save_state()
            save_config()
            audit("host.delete", hid)
            self._send(200, {"ok": True})
            return
        if p.path == "/api/pve/vmip":
            b = body or {}
            node, vmid = str(b.get("node") or ""), str(b.get("vmid") or "")
            kind = "lxc" if b.get("type") == "lxc" else "qemu"
            if not node or not vmid.isdigit():
                self._send(400, {"error": "node and numeric vmid required"})
                return
            try:
                self._send(200, {"ip": pve_vm_ip(node, vmid, kind)})
            except Exception as e:
                s = str(e)
                if "403" in s or "Permission check failed" in s:
                    self._send(200, {"ip": "", "error": "token lacks VM.GuestAgent.Audit (add it to the role)"})
                elif "not running" in s:
                    self._send(200, {"ip": "", "error": "VM is not running"})
                else:
                    self._send(200, {"ip": "", "error": s[:160]})
            return
        if p.path == "/api/pve/test":
            if not PVE.get("url") or not PVE.get("token"):
                self._send(200, {"ok": False, "error": "Proxmox URL or token is empty"})
                return
            try:
                n = len(pve_vms())
                self._send(200, {"ok": True, "count": n})
            except Exception as e:
                self._send(200, {"ok": False, "error": pve_error_text(e)})
            return
        if p.path == "/api/settings/pve":
            b = body.get("pve") or {}
            url = normalize_pve_url(b.get("url"))
            tok = str(b.get("token") or "").strip()
            if tok and not re.match(r"^[^@\s]+@[^!\s]+![^=\s]+=", tok):
                self._send(400, {"error": "token should look like user@pam!tokenid=secret"})
                return
            PVE["url"] = url
            if tok:
                PVE["token"] = tok
            PVE["verify_tls"] = bool(b.get("verify_tls", PVE.get("verify_tls", False)))
            try:
                PVE["timeout"] = max(1, min(60, int(b.get("timeout") or 8)))
            except (TypeError, ValueError):
                PVE["timeout"] = 8
            PVE["snapshot_prefix"] = (str(b.get("snapshot_prefix") or "pre-update").strip()[:40] or "pre-update")
            try:
                PVE["keep_snapshots"] = max(1, min(20, int(b.get("keep_snapshots") or 2)))
            except (TypeError, ValueError):
                PVE["keep_snapshots"] = 2
            CONFIG["pve"] = PVE
            save_config()
            with SNAP_LOCK:
                SNAP_CACHE.clear()
            audit("settings.pve", f"url={url} verify_tls={PVE['verify_tls']} token={'set' if PVE.get('token') else 'empty'}")
            self._send(200, {"ok": True})
            return
        if p.path == "/api/settings/password":
            ip = self.client_address[0]
            if login_blocked(ip):
                self._send(429, {"error": "too many attempts, try again later"})
                return
            a = CONFIG.get("auth") or {}
            cur = str(body.get("current") or "")
            new = str(body.get("new") or "")
            if len(new) < 8:
                self._send(400, {"error": "new password must be at least 8 characters"})
                return
            if not verify_password(cur, a.get("password_hash")):
                login_failed(ip)
                self._send(401, {"error": "current password is wrong"})
                return
            CONFIG["auth"] = {**a, "password_hash": hash_password(new)}
            CONFIG["auth"].pop("password", None)
            save_config()
            SESSIONS.clear()
            tok = secrets.token_urlsafe(24)
            SESSIONS[tok] = time.time() + SESSION_TTL
            audit("password.change", ip)
            cookie = (f"{COOKIE}={tok}; Path=/; HttpOnly; SameSite=Lax; Max-Age={SESSION_TTL}"
                      + ("; Secure" if COOKIE_SECURE else ""))
            self._send(200, {"ok": True}, headers={"Set-Cookie": cookie})
            return
        if p.path == "/api/settings/test":
            ok, msg = send_mail("update-center test", "SMTP test from update-center", force=True,
                                html_body=_mail_html("update-center test", "SMTP test from update-center",
                                                     rows=[("Result", "Mail delivery works", "#1f8a4c")]))
            audit("mail.test", "ok" if ok else msg)
            self._send(200, {"ok": ok, "msg": msg})
            return
        if p.path == "/api/batch":
            ids = body.get("hosts") or list(HOSTS)
            unknown = [h for h in ids if h not in HOSTS]
            if unknown:
                self._send(400, {"error": f"unknown hosts: {unknown}"})
                return
            try:
                bid = start_batch(ids, snapshot=body.get("snapshot", True))
                audit("batch.run", ", ".join(BATCHES[bid]["hosts"]))
                self._send(200, {"batch": bid, "order": BATCHES[bid]["hosts"]})
            except Exception as e:
                self._send(409, {"error": str(e)})
            return
        m = re.match(r"^/api/hosts/([^/]+)/(probe|update|install|rollback|bootstrap|apps)$", p.path)
        if not m:
            self._send(404, {"error": "not found"})
            return
        hid, action = m.groups()
        if hid not in HOSTS:
            self._send(404, {"error": "unknown host"})
            return
        try:
            if action == "probe":
                self._send(200, probe(hid))
            elif action == "install":
                rc, out = install_script(hid)
                self._send(200, {"rc": rc, "out": out})
            elif action == "update":
                try:
                    rid = start_update(hid, snapshot=body.get("snapshot", True))
                except RuntimeError as e:
                    self._send(409, {"error": str(e)})
                    return
                self._send(200, {"run": rid})
            elif action == "apps":
                unknown = [a for a in (body.get("apps") or []) if a not in APP_CATALOG]
                if unknown:
                    self._send(400, {"error": f"unknown apps: {unknown}"})
                    return
                apps = list(dict.fromkeys(body.get("apps") or []))
                HOSTS[hid]["apps"] = apps
                save_config()
                audit("host.apps", f"{hid}: {', '.join(apps) or '(none)'}")
                self._send(200, {"ok": True, "apps": apps})
            elif action == "bootstrap":
                ok, out = bootstrap_host(hid, body.get("password") or "")
                audit("host.bootstrap", f"{hid}: {'ok' if ok else 'failed'}")
                self._send(200 if ok else 400, {"ok": ok, "out": out})
            elif action == "rollback":
                snap = body.get("snapshot") or ""
                names = [s["name"] for s in snapshots(hid, fresh=True)]
                if snap not in names:
                    self._send(400, {"error": "unknown snapshot"})
                    return
                cfg = HOSTS[hid]
                kind = "lxc" if cfg.get("type") == "lxc" else "qemu"
                pve_api("POST", f"/nodes/{cfg['node']}/{kind}/{cfg['vmid']}/snapshot/{snap}/rollback")
                audit("host.rollback", f"{hid} to {snap}")
                self._send(200, {"ok": True})
        except Exception as e:
            print(f"request error: {e}", flush=True)
            self._send(500, {"error": "internal error"})


if __name__ == "__main__":
    port = int(os.environ.get("UC_PORT", CONFIG.get("listen_port", 8088)))
    changed = False
    for _st in STATE.values():
        _lr = _st.get("last_run") or {}
        if _lr.get("status") == "running":
            _lr["status"] = "interrupted"
            _lr["finished"] = _lr.get("finished") or time.time()
            changed = True
    if changed:
        save_state()
    for p in (CONFIG_PATH, SSH_KEY):
        try:
            os.chmod(p, 0o600)
        except OSError:
            pass
    threading.Thread(target=snapshot_refresher, daemon=True).start()
    threading.Thread(target=scheduler_loop, daemon=True).start()
    fixed = normalize_pve_url(PVE.get("url", ""))
    if PVE.get("url") and fixed != PVE.get("url"):
        PVE["url"] = fixed
        CONFIG["pve"] = PVE
        save_config()
        print(f"normalized proxmox url -> {fixed}", flush=True)
    try:
        resolve_nodes()
    except Exception as e:
        print(f"resolve_nodes: {e}", flush=True)
    _ph = (CONFIG.get("auth") or {}).get("password_hash") or ""
    if not _ph:
        print("WARNING: auth.password is empty — logins are refused until it is set in config.json", flush=True)
    elif verify_password("CHANGE-ME", _ph):
        print("WARNING: dashboard password is still the default CHANGE-ME — change it in Settings", flush=True)
    srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    if TLS_ON:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(CONFIG["tls_cert"], CONFIG["tls_key"])
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    scheme = "https" if TLS_ON else "http"
    print(f"update-center listening on {scheme}://0.0.0.0:{port}, hosts={list(HOSTS)}", flush=True)
    srv.serve_forever()
