"""Comms hub server — LAN-facing HTTP API over CommsDB.

GTK-free; runs in a daemon thread inside BTerminal (mode=server) or standalone
(`python -m bterminal.comms.server --db /path --port 7781`).

Two API families:
  /api/*        agent-facing, responses are text/plain (LLM reads them raw)
                auth: `X-Agent-Login: <login>` + `Authorization: Bearer <agent token>`
                (the operator authenticates with login `operator` + the admin token)
  /api/admin/*  operator-facing, JSON in/out, auth: `Authorization: Bearer <admin token>`
  /api/register special: `Authorization: Bearer <join token>`, body carries identity

Bodies are JSON (Content-Type: application/json) or form-urlencoded.
"""

from __future__ import annotations

import argparse
import base64
import http.server
import json
import os
import re
import secrets
import socketserver
import threading
import time
import urllib.parse
from datetime import datetime

from bterminal.comms import DEFAULT_BIND, DEFAULT_PORT, OPERATOR_LOGIN, avatars, fleet, presence
from bterminal.comms import plan as plan_mod
from bterminal.comms.db import SCHEMA_VERSION, CommsDB, CommsError, Unauthorized, new_token, Forbidden
from bterminal.config import APP_VERSION, CONFIG_DIR

ADMIN_TOKEN_FILE = os.path.join(CONFIG_DIR, "comms_admin_token")
#: Kanały nazwane zakładane przy pierwszym starcie hubu; użytkownik może
#: podmienić listę plikiem w katalogu konfiguracji.
CHANNELS_FILE = os.path.join(CONFIG_DIR, "comms_channels.json")
CHANNELS_DEFAULTS = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))), "defaults", "comms_channels.json")


def default_channels() -> list[dict]:
    """Lista kanałów do dosiewu: plik użytkownika, a bez niego domyślny z repo.

    Dosiew robi instalator (R64 p. 8), nie start hubu — operator, który
    świadomie skasował kanał, nie ma go dostawać z powrotem przy każdym
    restarcie.
    """
    for path in (CHANNELS_FILE, CHANNELS_DEFAULTS):
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            continue
        channels = data.get("channels") if isinstance(data, dict) else data
        if isinstance(channels, list):
            return channels
    return []
MAX_BODY_BYTES = 64 * 1024
#: Avatar w base64 nie mieści się w zwykłym limicie ciała (R66 / ZAD-038).
MAX_AVATAR_BODY_BYTES = 1024 * 1024


# ── tokens ───────────────────────────────────────────────────────────────────

def load_or_create_admin_token(path: str = ADMIN_TOKEN_FILE) -> str:
    """Persistent admin token (NOT rotated on restart — clients keep it configured)."""
    try:
        with open(path) as f:
            tok = f.read().strip()
        if tok:
            return tok
    except OSError:
        pass
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tok = secrets.token_urlsafe(32)
    with open(path, "w") as f:
        f.write(tok)
    os.chmod(path, 0o600)
    return tok


def ensure_join_token(db: CommsDB) -> str:
    tok = db.get_config("join_token")
    if not tok:
        tok = new_token()
        db.set_config("join_token", tok)
    return tok


# ── text formatting (agent-facing) ───────────────────────────────────────────

def _short(mid: str) -> str:
    return (mid or "")[:8]


def _fmt_ts(ts: str) -> str:
    try:
        return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S.%fZ").strftime("%Y-%m-%d %H:%M")
    except (ValueError, TypeError):
        return ts or ""


def format_message(m: dict, me: str | None = None) -> str:
    who = m["from_login"] if m["from_login"] != me else "you"
    to = "" if m["to_login"] in (me, None) else f" → {m['to_login']}"
    flags = ""
    if m.get("reply_to"):
        flags += f" (re:{_short(m['reply_to'])})"
    if m.get("supersedes"):
        flags += f" (supersedes:{_short(m['supersedes'])})"
    if m.get("superseded"):
        flags += " [SUPERSEDED]"
    unread = "*" if m.get("read_at") is None and m["to_login"] == me else ""
    head = f"[{_short(m['id'])}]{unread} {who}{to} {_fmt_ts(m['created_at'])}{flags}"
    body = "\n".join("  " + line for line in m["content"].splitlines()) or "  "
    return f"{head}\n{body}"


def format_channel_message(m: dict, me: str | None = None) -> str:
    who = m["from_login"] if m["from_login"] != me else "you"
    body = "\n".join("  " + line for line in m["content"].splitlines()) or "  "
    return f"[{_short(m['id'])}] {who} {_fmt_ts(m['created_at'])}\n{body}"


def format_peer(p: dict) -> str:
    """Wiersz `btmsg who`.

    Format `login (rola, grupa) [status "notatka"]` zostaje bez zmian —
    czytają go worker Skryby i silnik (PRB-006). R64 dokłada wyłącznie
    „brak sygnału od …” przy agentach, którzy zamilkli.
    """
    status = p.get("status") or "offline"
    note = f' "{p["status_note"]}"' if p.get("status_note") else ""
    unread = f"  [{p['unread_from']} unread]" if p.get("unread_from") else ""
    desc = f" — {p['description']}" if p.get("description") else ""
    silence = ""
    if status in (presence.STATUS_OFFLINE, presence.STATUS_STOPPED):
        age = p.get("last_seen_age")
        if age is not None:
            silence = f" · brak sygnału od {presence.humanize_age(age)}"
    return f"{p['login']} ({p['role']}, {p['group_name']}) [{status}{note}]{silence}{desc}{unread}"


# ── HTTP handler ─────────────────────────────────────────────────────────────

class CommsHandler(http.server.BaseHTTPRequestHandler):
    server: "CommsServer"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # quiet; audit lives in the DB
        return

    # -- responses --
    def _send(self, status: int, body: str, ctype: str = "text/plain; charset=utf-8") -> None:
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _text(self, body: str, status: int = 200) -> None:
        if not body.endswith("\n"):
            body += "\n"
        self._send(status, body)

    def _json(self, payload, status: int = 200) -> None:
        self._send(status, json.dumps(payload, ensure_ascii=False), "application/json")

    # -- request parsing --
    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        limit = MAX_AVATAR_BODY_BYTES if ("/api/admin/avatar/" in self.path or self.path.startswith("/api/fleet/plan")) \
            else MAX_BODY_BYTES
        if length > limit:
            raise CommsError(f"body > {limit} bytes")
        raw = self.rfile.read(length)
        ctype = (self.headers.get("Content-Type") or "").lower()
        if "json" in ctype or raw[:1] in (b"{", b"["):
            try:
                data = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError) as exc:
                raise CommsError(f"invalid JSON: {exc}") from exc
            return data if isinstance(data, dict) else {}
        parsed = urllib.parse.parse_qs(raw.decode("utf-8", "replace"), keep_blank_values=True)
        return {k: v[0] for k, v in parsed.items()}

    def _bearer(self) -> str:
        h = self.headers.get("Authorization", "") or ""
        return h[7:].strip() if h.startswith("Bearer ") else ""

    def _flag(self, name: str) -> bool:
        v = self._query.get(name, [""])[0].lower()
        return v in ("1", "true", "yes")

    def _int(self, name: str, default: int) -> int:
        try:
            return int(self._query.get(name, [default])[0])
        except (TypeError, ValueError):
            return default

    # -- auth --
    def _auth_admin(self) -> None:
        if not secrets.compare_digest(self._bearer(), self.server.admin_token):
            raise Unauthorized("admin token required")

    def _auth_agent(self) -> str:
        login = (self.headers.get("X-Agent-Login") or "").strip()
        token = self._bearer()
        if not login:
            raise Unauthorized("X-Agent-Login header required")
        if login == OPERATOR_LOGIN:
            if not secrets.compare_digest(token, self.server.admin_token):
                raise Unauthorized("operator needs the admin token")
            return login
        self.server.db.authenticate(login, token)
        return login

    # -- dispatch --
    def _dispatch(self, routes) -> None:
        parsed = urllib.parse.urlparse(self.path)
        self._query = urllib.parse.parse_qs(parsed.query)
        path = urllib.parse.unquote(parsed.path)  # "%23zadania" → "#zadania"
        for pattern, handler in routes:
            m = re.fullmatch(pattern, path)
            if not m:
                continue
            try:
                handler(self, **m.groupdict())
            except CommsError as exc:
                if parsed.path.startswith("/api/admin/"):
                    self._json({"error": str(exc)}, exc.status)
                else:
                    self._text(f"ERROR {exc.status}: {exc}", exc.status)
            except Exception as exc:  # noqa: BLE001 — never kill the server thread
                self._text(f"ERROR 500: {type(exc).__name__}: {exc}", 500)
            return
        self._text("ERROR 404: not found", 404)

    def do_GET(self):
        self._dispatch(_ROUTES_GET)

    def do_POST(self):
        self._dispatch(_ROUTES_POST)

    def do_PUT(self):
        self._dispatch(_ROUTES_PUT)

    def do_DELETE(self):
        self._dispatch(_ROUTES_DELETE)


# ── agent routes ─────────────────────────────────────────────────────────────

def r_health(h: CommsHandler):
    h._text("ok")


MAX_AVATAR_BYTES = 512 * 1024
AVATAR_SIZE = 64


def _avatar_bytes(login: str) -> bytes:
    """Avatar z hubu albo identikon — klient zawsze dostaje obrazek."""
    data = avatars.load(login)
    if data:
        return data
    return avatars.render_identicon_png(login, AVATAR_SIZE)


def r_avatar(h: CommsHandler, login: str):
    """Avatar agenta. `ETag` + `304`, żeby lista rozmów nie ciągnęła PNG bez potrzeby."""
    h._auth_agent()
    data = _avatar_bytes(login)
    etag = avatars.etag_for(data)
    if (h.headers.get("If-None-Match") or "").strip('"') == etag:
        h.send_response(304)
        h.send_header("ETag", f'"{etag}"')
        h.send_header("Content-Length", "0")
        h.end_headers()
        return
    h.send_response(200)
    h.send_header("Content-Type", "image/png")
    h.send_header("ETag", f'"{etag}"')
    h.send_header("X-Avatar-Source", "hub" if avatars.load(login) else "identicon")
    h.send_header("Content-Length", str(len(data)))
    h.end_headers()
    h.wfile.write(data)


def a_avatar_set(h: CommsHandler, login: str):
    """Wgranie avatara przez operatora: PNG albo JPG, zapis zawsze PNG 64×64."""
    h._auth_admin()
    b = h._body()
    raw = b.get("png_base64") or b.get("image_base64") or ""
    try:
        data = base64.b64decode(raw, validate=True)
    except (ValueError, TypeError) as exc:
        raise CommsError(f"png_base64 nie jest poprawnym base64: {exc}")
    if not data:
        raise CommsError("brak obrazu")
    if len(data) > MAX_AVATAR_BYTES:
        raise CommsError(f"obraz większy niż {MAX_AVATAR_BYTES // 1024} kB")
    h.server.db.get_agent(login)              # 404, gdy nie ma takiego agenta
    png = _normalize_avatar(data)
    path = avatars.store(login, png)
    h.server.db.audit(OPERATOR_LOGIN, "avatar_set", f"{login} bytes={len(png)}")
    h.server.db.emit("avatar", login, source="hub")
    h._json({"login": login, "bytes": len(png), "path": path,
             "etag": avatars.etag_for(png)})


def a_avatar_delete(h: CommsHandler, login: str):
    """Usunięcie avatara — agent wraca do identikonu."""
    h._auth_admin()
    removed = avatars.remove(login)
    h.server.db.audit(OPERATOR_LOGIN, "avatar_delete", f"{login} removed={int(removed)}")
    h.server.db.emit("avatar", login, source="identicon")
    h._json({"login": login, "removed": removed})


def _normalize_avatar(data: bytes) -> bytes:
    """Skalowanie do kwadratu 64×64 i zapis PNG. Bez GdkPixbuf zwraca oryginał."""
    try:
        import gi

        gi.require_version("GdkPixbuf", "2.0")
        from gi.repository import GdkPixbuf

        loader = GdkPixbuf.PixbufLoader.new()
        loader.write(data)
        loader.close()
        pb = loader.get_pixbuf().scale_simple(AVATAR_SIZE, AVATAR_SIZE,
                                              GdkPixbuf.InterpType.BILINEAR)
        ok, buf = pb.save_to_bufferv("png", [], [])
        if ok:
            return bytes(buf)
    except Exception:
        pass
    return data


def r_version(h: CommsHandler):
    """Wersja hubu — klient porównuje ją ze swoją i ostrzega przy rozjeździe."""
    h._json({
        "app": APP_VERSION,
        "schema": SCHEMA_VERSION,
        "presence": True,          # hub umie heartbeat i wygaszanie (R64)
        "channel_reply": True,     # /api/reply przyjmuje ID postu z kanału
    })


def r_wake_ack(h: CommsHandler):
    """Klient potwierdza, że wstrzyknął wybudzenie do zakładki agenta."""
    login = h._auth_agent()
    b = h._body()
    request = (b.get("request") or "").strip()
    if not request:
        raise CommsError("request is required")
    h.server.db.ack_wake(login, request, (b.get("result") or "delivered").strip())
    h._text("Wake acknowledged.")


def a_wake(h: CommsHandler, login: str):
    """Wybudzenie agenta z panelu operatora, z potwierdzeniem w ≤5 s.

    Zwraca `delivered` (klient wstrzyknął kopertę), `no_tab` (nikt nie
    hostuje zakładki tego agenta) albo `timeout` (zakładka jest, ale nie
    potwierdziła w czasie).
    """
    h._auth_admin()
    b = h._body()
    db = h.server.db
    db.get_agent(login)                      # 404, gdy nie ma takiego agenta
    if not db.current_session(login):
        db.audit(OPERATOR_LOGIN, "wake", f"{login} result=no_tab")
        h._json({"login": login, "result": "no_tab",
                 "message": f"Nikt nie hostuje zakładki agenta {login}."})
        return
    force = str(b.get("force", "1")).lower() not in ("0", "false", "no")
    request = db.request_wake(login, force=force)
    try:
        wait = float(b.get("wait") or 5.0)
    except (TypeError, ValueError):
        wait = 5.0
    result = db.wait_wake_ack(login, request, timeout=max(0.0, min(wait, 30.0)))
    db.audit(OPERATOR_LOGIN, "wake", f"{login} result={result} force={1 if force else 0}")
    messages = {
        "delivered": f"Wiadomość wstrzyknięta w zakładce agenta {login}.",
        "timeout": f"Zakładka agenta {login} nie potwierdziła w ciągu {int(wait)} s.",
    }
    h._json({"login": login, "result": result,
             "message": messages.get(result, f"{login}: {result}")})


def r_register(h: CommsHandler):
    db = h.server.db
    if not secrets.compare_digest(h._bearer(), h.server.join_token) and \
       not secrets.compare_digest(h._bearer(), h.server.admin_token):
        raise Unauthorized("join token required")
    b = h._body()
    login = (b.get("login") or "").strip()
    # Rolę uprzywilejowaną (architekt) nadaje wyłącznie operator: rejestracja tokenem
    # admina. Z join tokenem konto powstaje jako `agent`, a istniejące zachowuje rolę.
    is_admin = secrets.compare_digest(h._bearer(), h.server.admin_token)
    token, created = db.register(
        login, role=b.get("role") or "agent", description=b.get("description") or "",
        token=b.get("token") or None, host=b.get("host") or h.client_address[0],
        group=b.get("group") or None, privileged_ok=is_admin,
    )
    sid = db.start_session(login, b.get("session_id") or None, host=b.get("host") or h.client_address[0])
    lines = [
        f"login: {login}",
        f"token: {token}",
        f"created: {1 if created else 0}",
        f"session: {sid}",
        f"unread: {db.unread_count(login)}",
        f"channel_unread: {db.channel_unread_count(login)}",
    ]
    h._text("\n".join(lines))


def r_me(h: CommsHandler):
    login = h._auth_agent()
    db = h.server.db
    a = db.get_agent(login)
    sess = db.current_session(login)
    lines = [
        f"login: {a['login']}",
        f"role: {a['role']}",
        f"group: {a['group_name']}",
        f"description: {a['description']}",
        f"status: {a['status']}",
        f"session: {sess['id'] if sess else ''}",
        f"unread: {db.unread_count(login)}",
        f"channel_unread: {db.channel_unread_count(login)}",
    ]
    # Wieża Floty F3: cel tygodnia i wątek agenta wg planu (kryterium 4; czyta też hook btfocus).
    try:
        watek, zad = db.fleet_thread_of(login)
        lines += [f"goal: {db.fleet_goal()}", f"thread: {watek or ''}", f"zad: {', '.join(zad)}"]
        d = (db.fleet_desired(login) or [{}])[0]
        lines += [f"max_turn_tokens: {d.get('max_turn_tokens', 0) or 0}",
                  f"wake_budget_tools: {d.get('wake_budget_tools', 4) if d else 4}",
                  f"enabled: {d.get('enabled', 1) if d else 1}"]
    except Exception:                                  # noqa: BLE001 — /api/me nie może paść przez plan
        pass
    h._text("\n".join(lines))


def r_who(h: CommsHandler):
    login = h._auth_agent()
    peers = h.server.db.visible_peers(login)
    if not peers:
        h._text("No agents you are allowed to message.")
        return
    h._text("\n".join(format_peer(p) for p in peers))


WORK_MARKER = "[PRACA]"
WORK_MARKER_ROLES = ("architekt", "operator")


def _work_marker_policy(db, login: str, content: str) -> str:
    """`[PRACA]` (pełna tura zamiast budzika, ZAD-111) wolno wysłać tylko Architektowi i operatorowi;
    u innych ról znacznik zostaje zneutralizowany, żeby nikt nie budził kolegów do pracy."""
    if WORK_MARKER not in (content or ""):
        return content
    try:
        rola = (db.get_agent(login) or {}).get("role") or ""
    except Exception:  # noqa: BLE001
        rola = ""
    if rola in WORK_MARKER_ROLES:
        return content
    return content.replace(WORK_MARKER, "[praca?]")


def r_send(h: CommsHandler):
    login = h._auth_agent()
    b = h._body()
    sess = h.server.db.current_session(login)
    mid = h.server.db.send(
        login, (b.get("to") or "").strip(), _work_marker_policy(h.server.db, login, b.get("content") or ""),
        session_id=(sess or {}).get("id"), reply_to=b.get("reply_to") or None,
        supersedes=b.get("supersedes") or None,
    )
    h._text(f"Sent ({_short(mid)}) to {b.get('to')}")


def r_reply(h: CommsHandler):
    login = h._auth_agent()
    b = h._body()
    sess = h.server.db.current_session(login)
    mid = h.server.db.reply(
        login, (b.get("message_id") or "latest").strip(), b.get("content") or "",
        session_id=(sess or {}).get("id"), supersedes=b.get("supersedes") or None,
    )
    h._text(f"Replied ({_short(mid)})")


def r_inbox(h: CommsHandler):
    login = h._auth_agent()
    db = h.server.db
    all_ = h._flag("all")
    rows = db.inbox(login, unread_only=not all_, limit=h._int("limit", 100))
    if not rows:
        h._text("No messages." if all_ else "No unread messages.")
        return
    out = "\n\n".join(format_message(m, me=login) for m in rows)
    if not h._flag("peek"):
        db.mark_read(login, [m["id"] for m in rows if m["read_at"] is None])
    h._text(out)


def r_unread(h: CommsHandler):
    login = h._auth_agent()
    db = h.server.db
    rows = db.inbox(login, unread_only=True, limit=1000)
    senders = {}
    for m in rows:
        senders.setdefault(m["from_login"], []).append(m)
    lines = [f"dm: {len(rows)}", f"channel: {db.channel_unread_count(login)}"]
    for who, msgs in senders.items():
        preview = msgs[-1]["content"].replace("\n", " ")[:100]
        lines.append(f"from {who} ({len(msgs)}): {preview}")
    # Delivery-state extras for the notifier (ignored by humans reading the text).
    lines.append("ids: " + ",".join(m["id"] for m in rows))
    # Named channels: unread on wake-channels + @mentions anywhere readable.
    ws = db.wake_summary(login)
    lines.append("wake: " + ",".join(f"{k}={v}" for k, v in ws["channels"].items()))
    for ch, who, prev in ws["mentions"][:5]:
        lines.append(f"mention: #{ch} {who}: {prev}")
    lines.append(f"muted: {1 if db.is_muted(login) else 0}")
    wake = db.pop_wake(login)
    lines.append(f"nudge: {1 if (wake or db.pop_nudge(login)) else 0}")
    if wake:
        # Wybudzenie z panelu: klient ma wstrzyknąć kopertę z pominięciem
        # strażnika pisania i potwierdzić przez /api/wake/ack.
        lines.append(f"wake_request: {wake['request']}")
        lines.append(f"wake_force: {1 if wake['force'] else 0}")
    h._text("\n".join(lines))


def r_notified(h: CommsHandler):
    """Notifier confirms that the listed message ids were injected into the terminal."""
    login = h._auth_agent()
    b = h._body()
    ids = b.get("ids") or []
    if isinstance(ids, str):
        ids = [i for i in ids.split(",") if i]
    n = h.server.db.mark_notified(login, list(ids))
    h._text(f"Notified {n}")


def r_history(h: CommsHandler, other: str):
    login = h._auth_agent()
    db = h.server.db
    db.get_agent(other)  # 404 if unknown
    rows = db.history(login, other, all_time=h._flag("all"), limit=h._int("limit", 50))
    if not rows:
        h._text(f"No messages with {other}" + ("" if h._flag("all") else " in this session (try ?all=1)."))
        return
    h._text("\n\n".join(format_message(m, me=login) for m in rows))


def r_post(h: CommsHandler):
    login = h._auth_agent()
    b = h._body()
    sess = h.server.db.current_session(login)
    channel = (b.get("channel") or "").strip().lstrip("#") or None
    mid = h.server.db.post_channel(login, _work_marker_policy(h.server.db, login, b.get("content") or ""),
                                   session_id=(sess or {}).get("id"), channel=channel)
    h._text(f"Posted ({_short(mid)})" + (f" on #{channel}" if channel else ""))


def r_channel(h: CommsHandler):
    login = h._auth_agent()
    name = (h._query.get("name", [""])[0] or "").strip().lstrip("#") or None
    gname, rows = h.server.db.read_channel(
        login, unread_only=not h._flag("all"), limit=h._int("limit", 100), mark=not h._flag("peek"),
        channel=name,
    )
    if not rows:
        h._text(f"#{gname}: no {'' if h._flag('all') else 'new '}messages.")
        return
    h._text(f"#{gname}\n\n" + "\n\n".join(format_channel_message(m, me=login) for m in rows))


def format_channel_line(ch: dict) -> str:
    perms = ("rw" if ch.get("can_write") else "r") + (" wake" if ch.get("wake") else "")
    unread = f"  [{ch['unread']} unread]" if ch.get("unread") else ""
    desc = f" — {ch['description']}" if ch.get("description") else ""
    return f"#{ch['name']} [{perms}]{desc}{unread}"


def r_channels(h: CommsHandler):
    """Named channels readable by the caller, with write/wake flags and unread counts."""
    login = h._auth_agent()
    chans = h.server.db.list_channels(login)
    if not chans:
        h._text("No named channels (only your group channel: btmsg read).")
        return
    h._text("\n".join(format_channel_line(ch) for ch in chans))


def r_thread(h: CommsHandler, zad: str):
    """Everything tagged [ZAD-nnn] that the caller may see (own DMs + readable channels)."""
    login = h._auth_agent()
    zad = zad.upper()
    rows = h.server.db.zad_thread(login, zad, limit=h._int("limit", 200))
    if not rows:
        h._text(f"No messages in thread [{zad}].")
        return
    out = []
    for m in rows:
        if m.get("kind") == "channel":
            out.append(f"#{m['channel']} " + format_channel_message(m, me=login))
        else:
            out.append("DM " + format_message(m, me=login))
    h._text(f"[{zad}] {len(rows)} message(s)\n\n" + "\n\n".join(out))


def r_status(h: CommsHandler):
    """Status agenta.

    R64 (ZAD-037): `source=heartbeat` (klient hostujący zakładkę, co 30 s)
    ustawia kolor kółka; wywołanie agenta (`btmsg status`) zapisuje samą
    notatkę — obecność ma mówić, co się dzieje w zakładce, a nie co agent
    kiedyś o sobie ogłosił.
    """
    login = h._auth_agent()
    b = h._body()
    source = "heartbeat" if str(b.get("source") or "").strip() == "heartbeat" else "agent"
    h.server.db.set_status(login, b.get("status") or "", b.get("note") or "", source=source)
    agent = h.server.db.get_agent(login)
    h._text(f"Status: {agent['status']}" + (f" \"{agent['status_note']}\"" if agent["status_note"] else ""))


def r_session_end(h: CommsHandler):
    login = h._auth_agent()
    sess = h.server.db.current_session(login)
    if sess:
        h.server.db.end_session(sess["id"])
    h._text("Session ended.")


# ── Wieża Floty F1 (ZAD-060): zużycie tokenów ────────────────────────────────

#: Role widzące całą flotę. Reszta agentów widzi wyłącznie własny login —
#: zużycie kolegi to nie jest informacja potrzebna do pracy.
FLEET_FULL_ROLES = ("architekt", "dyspozytor")


def _fleet_scope(h: CommsHandler) -> tuple[str, str | None]:
    """(login pytającego, filtr loginu). Filtr None = widzi całą flotę."""
    login = h._auth_agent()
    if login == OPERATOR_LOGIN:
        return login, None
    role = (h.server.db.get_agent(login).get("role") or "").strip().lower()
    return login, (None if role in FLEET_FULL_ROLES else login)


def r_fleet_usage_post(h: CommsHandler):
    """Klient zgłasza DELTĘ zużycia od ostatniego zgłoszenia (kryt. 1).

    Deltę liczy klient, bo tylko on pamięta, ile już wysłał dla danej sesji;
    hub nie zna historii pliku JSONL i nie może jej odtworzyć po restarcie.
    """
    login = h._auth_agent()
    b = h._body()
    entries = b.get("entries") if isinstance(b.get("entries"), list) else [b]
    written = h.server.db.record_fleet_usage(login, entries)
    h._json({"written": written})


def r_fleet_usage(h: CommsHandler):
    login, only = _fleet_scope(h)
    group_by = (h._query.get("group_by", ["login"])[0] or "login").strip()
    since = (h._query.get("since", [""])[0] or "").strip() or None
    rows = h.server.db.fleet_usage(since=since, group_by=group_by, login=only)
    h._json({"group_by": group_by, "since": since, "scope": only or "fleet",
             "weights": h.server.db.fleet_weights(), "rows": rows})


def r_fleet_plan_usage(h: CommsHandler):
    """Okna limitu planu. Limit dotyczy całego konta, więc widzą go wszyscy."""
    h._auth_agent()
    since = (h._query.get("since", [""])[0] or "").strip() or None
    latest = h._flag("latest")
    h._json({"since": since, "rows": h.server.db.plan_usage(since=since, latest_only=latest)})


# ── admin routes (JSON) ──────────────────────────────────────────────────────

def a_agents(h: CommsHandler):
    h._auth_admin()
    h._json(h.server.db.list_agents())


def a_agent_create(h: CommsHandler):
    h._auth_admin()
    b = h._body()
    tok = h.server.db.create_agent(b.get("login", ""), b.get("role", "agent"), b.get("description", ""),
                                   b.get("group") or None)
    h._json({"login": b.get("login"), "token": tok}, 201)


def a_agent_update(h: CommsHandler, login: str):
    h._auth_admin()
    b = h._body()
    h.server.db.update_agent(login, role=b.get("role"), description=b.get("description"), group=b.get("group"))
    h._json(h.server.db.get_agent(login))


def a_agent_delete(h: CommsHandler, login: str):
    h._auth_admin()
    h.server.db.delete_agent(login)
    h.server.db.audit(OPERATOR_LOGIN, "delete_agent", login)
    h._json({"deleted": login})


def a_agent_reset(h: CommsHandler, login: str):
    h._auth_admin()
    h._json({"login": login, "token": h.server.db.reset_token(login)})


def a_groups(h: CommsHandler):
    h._auth_admin()
    h._json(h.server.db.list_groups())


def a_group_create(h: CommsHandler):
    h._auth_admin()
    b = h._body()
    gid = h.server.db.create_group(b.get("name", ""), b.get("description", ""))
    h._json({"id": gid, "name": b.get("name")}, 201)


def a_group_delete(h: CommsHandler, name: str):
    h._auth_admin()
    h.server.db.delete_group(name)
    h._json({"deleted": name})


def a_acl(h: CommsHandler):
    h._auth_admin()
    h._json({"default_policy": h.server.db.get_config("default_policy"), "rules": h.server.db.acl_matrix()})


def a_acl_set(h: CommsHandler):
    h._auth_admin()
    b = h._body()
    allow = b.get("allow")
    if allow is None or allow == "":
        h.server.db.clear_acl(b.get("from", ""), b.get("to", ""))
    else:
        h.server.db.set_acl(b.get("from", ""), b.get("to", ""), str(allow).lower() in ("1", "true", "yes"))
    h.server.db.audit(OPERATOR_LOGIN, "acl", f"{b.get('from')}->{b.get('to')}={allow}")
    h._json({"ok": True})


def a_feed(h: CommsHandler):
    h._auth_admin()
    q = h._query
    h._json(h.server.db.feed(agent=q.get("agent", [None])[0], text=q.get("text", [None])[0],
                             session_id=q.get("session", [None])[0], limit=h._int("limit", 200)))


def a_thread(h: CommsHandler, a: str, b: str):
    h._auth_admin()
    h._json(h.server.db.thread(a, b, limit=h._int("limit", 200)))


def a_channel(h: CommsHandler, group: str):
    h._auth_admin()
    h._json(h.server.db.channel_feed(group, limit=h._int("limit", 200)))


def a_audit(h: CommsHandler):
    h._auth_admin()
    h._json(h.server.db.audit_log(limit=h._int("limit", 200)))


def a_sessions(h: CommsHandler):
    h._auth_admin()
    h._json(h.server.db.sessions(login=h._query.get("login", [None])[0], limit=h._int("limit", 100)))


def a_config(h: CommsHandler):
    h._auth_admin()
    cfg = h.server.db.all_config()
    cfg["join_token"] = h.server.join_token
    h._json(cfg)


#: Klucze konfiguracji, które operator może ustawić przez API i panel. Wszystko, co kod
#: czyta z `comms_config`, musi tu być — inaczej „wyłącza się przez post_rules=0” jest
#: prawdą tylko dla kogoś z sqlite3 w ręku (AUDYT BTerminal 2026-09-08, R18).
CONFIG_KEYS = frozenset({
    "default_policy", "retention_per_pair", "retention_per_channel", "open_registration",
    "join_token", "channel_require_thread",
    # reguły postów §6a (ZAD-061)
    "post_rules", "post_max_chars", "post_max_mentions", "post_single_channel_exempt",
    # alarmy floty (ZAD-061)
    "fleet_thread_posts", "fleet_ping_pong", "fleet_prb_hours", "fleet_brief_posts", "fleet_brief_minutes",
    # wagi tokenów ważonych (ZAD-060)
    "fleet_weight_out", "fleet_weight_in", "fleet_weight_cache_w", "fleet_weight_cache_r",
    # F2/F4/F6
    "fleet_architekt_model", "fleet_fable_gap_pp", "fleet_budget_ratio_hi", "fleet_budget_ratio_lo", "fleet_schedule",
})


def a_config_set(h: CommsHandler):
    h._auth_admin()
    b = h._body()
    key = (b.get("key") or "").strip()
    if key not in CONFIG_KEYS:
        raise CommsError(f"unknown config key: {key} (allowed: {', '.join(sorted(CONFIG_KEYS))})")
    value = str(b.get("value", "")).strip()
    h.server.db.set_config(key, value)
    if key == "join_token":
        h.server.join_token = value
    h.server.db.audit(OPERATOR_LOGIN, "config", f"{key}={'***' if key == 'join_token' else value}")
    h._json({"ok": True, "key": key})


def a_send(h: CommsHandler):
    """Operator sends as `operator` from the panel (JSON variant of /api/send)."""
    h._auth_admin()
    b = h._body()
    mid = h.server.db.send(OPERATOR_LOGIN, b.get("to", ""), b.get("content", ""),
                           reply_to=b.get("reply_to") or None, supersedes=b.get("supersedes") or None)
    h._json({"id": mid})


def a_channel_post(h: CommsHandler, group: str):
    """Operator post on a named channel (#name) or broadcast on a group channel."""
    h._auth_admin()
    b = h._body()
    db = h.server.db
    key = group.strip().lstrip("#").lower()
    if any(c["name"] == key for c in db.list_channels()):
        mid = db.post_channel(OPERATOR_LOGIN, b.get("content", ""), channel=key)
        h._json({"id": mid, "channel": key})
        return
    mid = db.post_channel(OPERATOR_LOGIN, b.get("content", ""), group=group)
    h._json({"id": mid, "group": group})


def a_channels(h: CommsHandler):
    h._auth_admin()
    h._json(h.server.db.list_channels())


def a_channel_create(h: CommsHandler):
    h._auth_admin()
    b = h._body()
    cid = h.server.db.create_channel(b.get("name", ""), b.get("description", ""),
                                     read_groups=b.get("read_groups", "*"),
                                     write_groups=b.get("write_groups", ""),
                                     wake_groups=b.get("wake_groups", ""),
                                     require_thread=b.get("require_thread"))
    h.server.db.audit(OPERATOR_LOGIN, "channel_create", b.get("name", ""))
    h._json({"id": cid, "name": (b.get("name") or "").strip().lstrip("#").lower()}, 201)


def a_channel_update(h: CommsHandler, name: str):
    h._auth_admin()
    b = h._body()
    h.server.db.update_channel(name, description=b.get("description"), read_groups=b.get("read_groups"),
                               write_groups=b.get("write_groups"), wake_groups=b.get("wake_groups"),
                               require_thread=b.get("require_thread"))
    h.server.db.audit(OPERATOR_LOGIN, "channel_update", name)
    h._json({"ok": True, "name": name.strip().lstrip("#").lower()})


def a_channel_delete(h: CommsHandler, name: str):
    h._auth_admin()
    h.server.db.delete_channel(name)
    h.server.db.audit(OPERATOR_LOGIN, "channel_delete", name)
    h._json({"deleted": name.strip().lstrip("#").lower()})


def a_zad_thread(h: CommsHandler, zad: str):
    h._auth_admin()
    h._json(h.server.db.zad_thread(OPERATOR_LOGIN, zad.upper(), limit=h._int("limit", 200)))


def a_events(h: CommsHandler):
    """Live event stream for the operator view. ?since=<id>&wait=<sec> long-polls."""
    h._auth_admin()
    since = h._int("since", 0)
    wait = min(max(h._int("wait", 0), 0), 30)
    db = h.server.db
    events = db.wait_events(since, timeout=wait) if wait else db.events_since(since)
    last = events[-1]["id"] if events else max(since, db.last_event_id() if since == 0 else since)
    h._json({"events": events, "last_id": last})


def a_mute(h: CommsHandler, login: str):
    h._auth_admin()
    b = h._body()
    try:
        minutes = float(b.get("minutes") or 0)
    except (TypeError, ValueError):
        raise CommsError("minutes must be a number")
    until = h.server.db.set_mute(login, minutes)
    h.server.db.audit(OPERATOR_LOGIN, "mute", f"{login} until={until}")
    h._json({"login": login, "muted_until": until})


def a_nudge(h: CommsHandler, login: str):
    """Ask the agent's notifier to inject [COMMS] on its next poll, idle or not."""
    h._auth_admin()
    h.server.db.set_nudge(login)
    h._json({"login": login, "nudge": True})


def r_fleet_plan(h: CommsHandler):
    """GET: lustro planu jako JSON (do rysowania grafu). POST: import PLAN.md (architekt)."""
    login = h._auth_agent()
    if h.command == "POST":
        b = h._body()
        try:
            wynik = h.server.db.fleet_plan_import(
                login, b.get("text") or "", source_path=b.get("source_path") or "",
                statuses=b.get("statuses") or {}, goal=b.get("goal") or None)
        except plan_mod.PlanError as exc:
            raise CommsError(f"plan nie do przyjęcia — {exc}") from None
        braki = (", brak briefu: " + ", ".join(wynik["missing_brief"])) if wynik["missing_brief"] else ""
        h._text(f"Plan wgrany: {wynik['milestones']} kamieni, {wynik['nodes']} węzłów{braki}")
        return
    h._json(h.server.db.fleet_plan())


def r_fleet_focus(h: CommsHandler):
    """POST: tura z tagiem fokusu (hook Stop). GET: udział wątku głównego per agent."""
    login = h._auth_agent()
    if h.command == "POST":
        b = h._body()
        h.server.db.record_focus(login, str(b.get("session_id") or ""), str(b.get("thread") or "nieznany"),
                                 (str(b.get("zad")).strip().upper() if b.get("zad") else None))
        h._json({"ok": True})
        return
    try:
        hours = float(h._query.get("hours", ["6"])[0])
    except ValueError:
        hours = 6.0
    h._json(h.server.db.fleet_focus(login, hours=max(0.1, min(hours, 24 * 14))))


def r_fleet_desired(h: CommsHandler, login: str | None = None):
    """GET: stan pożądany (agent widzi swój; operator/architekt wszystkie). PUT: zmiana (operator/architekt)."""
    me = h._auth_agent()
    db = h.server.db
    if h.command == "PUT":
        b = h._body()
        cel = login or (b.get("login") or "")
        changes = {k: b[k] for k in db.DESIRED_FIELDS if k in b}
        h._json(db.fleet_desired_set(me, cel, changes))
        return
    if login:
        if login != me and not db.is_fleet_reader(me):
            raise Forbidden("cudzy stan floty widzą operator, architekt i dyspozytor")
        rows = db.fleet_desired(login)
        out = rows[0] if rows else {"login": login, "version": 0}
        # F6: faza zmiany i karta stanu jadą razem ze stanem — klient reaguje na przejścia faz.
        ph = db.fleet_phase()
        out["phase"] = ph.get("phase")
        out["phase_end_at"] = ph.get("end_at")
        cp = db.fleet_checkpoint_get(login)
        out["card"] = (cp or {}).get("card", "")
        out["resume_id"] = (cp or {}).get("claude_session_id", "")
        h._json(out)
        return
    if not db.is_fleet_reader(me):
        raise Forbidden("stan floty widzą operator, architekt i dyspozytor")
    h._json(db.fleet_desired())


def r_fleet_applied(h: CommsHandler):
    """Klient zakładki potwierdza, którą wersję stanu pożądanego wdrożył (albo z jakim błędem)."""
    login = h._auth_agent()
    b = h._body()
    h.server.db.fleet_applied_set(login, int(b.get("version") or 0), host=str(b.get("host") or ""),
                                  pid=int(b.get("pid") or 0), error=str(b.get("error") or ""))
    h._json({"ok": True})


def r_fleet_status(h: CommsHandler):
    login = h._auth_agent()
    h._json(h.server.db.fleet_status(login))


def r_fleet_log(h: CommsHandler):
    login = h._auth_agent()
    if not h.server.db.is_fleet_reader(login):
        raise Forbidden("dziennik floty widzą operator, architekt i dyspozytor")
    h._json(h.server.db.fleet_change_log(h._int("limit", 200)))


def r_fleet_budget(h: CommsHandler):
    login = h._auth_agent()
    db = h.server.db
    if h.command == "PUT":
        b = h._body()
        h._json(db.fleet_budget_set(login, float(b.get("target_pct") or 0), str(b.get("target_at") or ""),
                                    window=str(b.get("window") or "7d")))
        return
    h._json(db.fleet_budget_get() or {})


def r_fleet_estimate(h: CommsHandler):
    login = h._auth_agent()
    h._json(h.server.db.fleet_estimate(login))


def r_fleet_propose(h: CommsHandler):
    login = h._auth_agent()
    h._json(h.server.db.fleet_propose(login))


def r_fleet_proposals(h: CommsHandler):
    login = h._auth_agent()
    h._json(h.server.db.fleet_proposals(login, only_open=not h._flag("all")))


def r_fleet_proposal_decide(h: CommsHandler, pid: str, decision: str):
    login = h._auth_agent()
    h._json(h.server.db.fleet_proposal_decide(login, int(pid), decision == "accept"))


def r_fleet_schedule(h: CommsHandler):
    login = h._auth_agent()
    db = h.server.db
    if h.command == "PUT":
        h._json(db.fleet_schedule_set(login, h._body()))
        return
    out = db.fleet_schedule_get()
    out.update({"now_phase": db.fleet_phase()})
    h._json(out)


def r_fleet_checkpoint(h: CommsHandler, login: str | None = None):
    me = h._auth_agent()
    db = h.server.db
    if h.command == "POST":
        b = h._body()
        h._json(db.fleet_checkpoint_set(me, host=str(b.get("host") or ""), cwd=str(b.get("cwd") or ""),
                                        claude_session_id=str(b.get("claude_session_id") or ""),
                                        jsonl_path=str(b.get("jsonl_path") or ""), card=b.get("card"),
                                        status=str(b.get("status") or "saved")))
        return
    if login:
        if login != me and not db.is_fleet_reader(me):
            raise Forbidden("cudzą kartę stanu widzą operator, architekt i dyspozytor")
        h._json(db.fleet_checkpoint_get(login) or {})
        return
    h._json(db.fleet_checkpoints(me))


def r_fleet_goal_set(h: CommsHandler):
    login = h._auth_agent()
    h._json(h.server.db.fleet_goal_set(login, str(h._body().get("text") or "")))


def r_fleet_nudge(h: CommsHandler, login: str):
    me = h._auth_agent()
    h.server.db.fleet_nudge(me, login)
    h._json({"ok": True, "nudged": login})


def r_fleet_shift_start(h: CommsHandler):
    login = h._auth_agent()
    h._json(h.server.db.fleet_shift_start(login))


def r_fleet_overview(h: CommsHandler):
    """Kafle widoku Przegląd (operator i architekt — zawiera alarmy o ludziach)."""
    login = h._auth_agent()
    if not h.server.db.is_fleet_reader(login):
        raise Forbidden("przegląd floty widzą operator, architekt i dyspozytor")
    h._json(h.server.db.fleet_overview(login))


def r_fleet_goal(h: CommsHandler):
    """Cel tygodnia (treść CEL.md) — czyta go hook fokusu i panel."""
    h._auth_agent()
    h._text(h.server.db.fleet_goal() or "(cel nieustawiony — architekt nie wgrał jeszcze PLAN.md)")


def format_digest(rows: list[dict]) -> str:
    """Przegląd jako tekst dla konsoli — jedna linia nagłówka na ZAD, pod nią to, co wymaga ruchu."""
    out = []
    for r in rows:
        glowna = f"[{r['thread']}] {r['new_posts']} nowych"
        if r.get("channels"):
            glowna += " · " + ", ".join("#" + k for k in r["channels"])
        if r.get("last_artifact"):
            glowna += f" · ostatni artefakt: {r['last_artifact']}"
        else:
            glowna += " · bez artefaktu"
        out.append(glowna)
        for d in r["open_decisions"]:
            out.append(f"    DECYZJA od {d['from']}: {d['preview']}")
    return "\n".join(out)


def r_fleet_digest(h: CommsHandler):
    """Przegląd wątków: co doszło od ostatniego przeglądu, otwarte DECYZJA:, ostatni artefakt."""
    login = h._auth_agent()
    rows = h.server.db.fleet_digest(login, mark=not h._flag("peek"))
    if not rows:
        h._text("Przegląd pusty: nic nowego i nic do rozstrzygnięcia.")
        return
    h._text(format_digest(rows))


def r_fleet_alerts(h: CommsHandler):
    """Alarmy procesu (§5 AUDYT-003) policzone z hubu."""
    login = h._auth_agent()
    rows = h.server.db.fleet_alerts(login, refresh=not h._flag("peek"))
    if not rows:
        h._text("Brak alarmów.")
        return
    h._text("\n".join(f"{r['kind']} [{r['thread']}] {r['detail']}" for r in rows))


_ROUTES_GET = [
    (r"/api/health", r_health),
    (r"/api/version", r_version),
    (r"/api/avatar/(?P<login>[A-Za-z0-9._-]+)", r_avatar),
    (r"/api/me", r_me),
    (r"/api/who", r_who),
    (r"/api/inbox", r_inbox),
    (r"/api/unread", r_unread),
    (r"/api/history/(?P<other>[A-Za-z0-9._-]+)", r_history),
    (r"/api/channel", r_channel),
    (r"/api/channels", r_channels),
    (r"/api/thread/(?P<zad>[A-Za-z0-9-]+)", r_thread),
    (r"/api/admin/agents", a_agents),
    (r"/api/admin/channels", a_channels),
    (r"/api/admin/zad/(?P<zad>[A-Za-z0-9-]+)", a_zad_thread),
    (r"/api/admin/groups", a_groups),
    (r"/api/admin/acl", a_acl),
    (r"/api/admin/feed", a_feed),
    (r"/api/admin/thread/(?P<a>[A-Za-z0-9._-]+)/(?P<b>[A-Za-z0-9._-]+)", a_thread),
    (r"/api/admin/channel/(?P<group>[#A-Za-z0-9._ -]+)", a_channel),
    (r"/api/admin/audit", a_audit),
    (r"/api/admin/sessions", a_sessions),
    (r"/api/admin/config", a_config),
    (r"/api/admin/events", a_events),
    (r"/api/fleet/usage", r_fleet_usage),
    (r"/api/fleet/plan_usage", r_fleet_plan_usage),
    # Wieża Floty (ZAD-061) — dopisywane na końcu listy, patrz umowa z F1.
    (r"/api/fleet/digest", r_fleet_digest),
    (r"/api/fleet/alerts", r_fleet_alerts),
    (r"/api/fleet/plan", r_fleet_plan),
    (r"/api/fleet/goal", r_fleet_goal),
    (r"/api/fleet/focus", r_fleet_focus),
    (r"/api/fleet/overview", r_fleet_overview),
    (r"/api/fleet/desired", r_fleet_desired),
    (r"/api/fleet/desired/(?P<login>[A-Za-z0-9._-]+)", r_fleet_desired),
    (r"/api/fleet/status", r_fleet_status),
    (r"/api/fleet/log", r_fleet_log),
    (r"/api/fleet/budget", r_fleet_budget),
    (r"/api/fleet/estimate", r_fleet_estimate),
    (r"/api/fleet/schedule", r_fleet_schedule),
    (r"/api/fleet/checkpoint", r_fleet_checkpoint),
    (r"/api/fleet/checkpoint/(?P<login>[A-Za-z0-9._-]+)", r_fleet_checkpoint),
    (r"/api/fleet/proposals", r_fleet_proposals),
]

_ROUTES_POST = [
    (r"/api/register", r_register),
    (r"/api/send", r_send),
    (r"/api/reply", r_reply),
    (r"/api/post", r_post),
    (r"/api/status", r_status),
    (r"/api/session/end", r_session_end),
    (r"/api/notified", r_notified),
    (r"/api/wake/ack", r_wake_ack),
    (r"/api/admin/agents/(?P<login>[A-Za-z0-9._-]+)/wake", a_wake),
    (r"/api/admin/avatar/(?P<login>[A-Za-z0-9._-]+)", a_avatar_set),
    (r"/api/admin/agents/(?P<login>[A-Za-z0-9._-]+)/mute", a_mute),
    (r"/api/admin/agents/(?P<login>[A-Za-z0-9._-]+)/nudge", a_nudge),
    (r"/api/admin/channel/(?P<group>[#A-Za-z0-9._ -]+)/post", a_channel_post),
    (r"/api/admin/channels", a_channel_create),
    (r"/api/admin/channels/(?P<name>[#A-Za-z0-9._-]+)", a_channel_update),
    (r"/api/admin/agents", a_agent_create),
    (r"/api/admin/agents/(?P<login>[A-Za-z0-9._-]+)", a_agent_update),
    (r"/api/admin/agents/(?P<login>[A-Za-z0-9._-]+)/reset_token", a_agent_reset),
    (r"/api/admin/groups", a_group_create),
    (r"/api/admin/acl", a_acl_set),
    (r"/api/admin/config", a_config_set),
    (r"/api/admin/send", a_send),
    (r"/api/fleet/plan", r_fleet_plan),
    (r"/api/fleet/usage", r_fleet_usage_post),
    (r"/api/fleet/focus", r_fleet_focus),
    (r"/api/fleet/applied", r_fleet_applied),
    (r"/api/fleet/propose", r_fleet_propose),
    (r"/api/fleet/proposals/(?P<pid>\d+)/(?P<decision>accept|reject)", r_fleet_proposal_decide),
    (r"/api/fleet/checkpoint", r_fleet_checkpoint),
    (r"/api/fleet/shift/start", r_fleet_shift_start),
    (r"/api/fleet/nudge/(?P<login>[A-Za-z0-9._-]+)", r_fleet_nudge),
]
_ROUTES_PUT = [
    (r"/api/fleet/goal", r_fleet_goal_set),
    (r"/api/fleet/schedule", r_fleet_schedule),
    (r"/api/fleet/budget", r_fleet_budget),
    (r"/api/fleet/desired", r_fleet_desired),
    (r"/api/fleet/desired/(?P<login>[A-Za-z0-9._-]+)", r_fleet_desired),
]

_ROUTES_DELETE = [
    (r"/api/admin/avatar/(?P<login>[A-Za-z0-9._-]+)", a_avatar_delete),
    (r"/api/admin/agents/(?P<login>[A-Za-z0-9._-]+)", a_agent_delete),
    (r"/api/admin/groups/(?P<name>[A-Za-z0-9._ -]+)", a_group_delete),
    (r"/api/admin/channels/(?P<name>[#A-Za-z0-9._-]+)", a_channel_delete),
]


# ── server ───────────────────────────────────────────────────────────────────

class CommsServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, db: CommsDB, bind: str = DEFAULT_BIND, port: int = DEFAULT_PORT,
                 admin_token: str | None = None, stale_after: float | None = None,
                 plan_interval: float | None = None):
        super().__init__((bind, port), CommsHandler)
        self.db = db
        self.admin_token = admin_token or load_or_create_admin_token()
        self.join_token = ensure_join_token(db)
        self._thread: threading.Thread | None = None
        # R64 (ZAD-037): agent bez heartbeatu gaśnie sam — wyłączona maszyna
        # nie może zostać „online” na zawsze.
        self.stale_after = float(stale_after or presence.STALE_AFTER_SEC)
        self._sweeper: threading.Thread | None = None
        self._stop = threading.Event()
        # Wieża Floty F1 (ZAD-060): próbkowanie okien limitu planu. Robi to hub,
        # bo poświadczenia planu leżą na hoście operatora, a nie u agentów.
        self.plan_interval = float(plan_interval or 300.0)
        self._plan: threading.Thread | None = None
        self._plan_warned = False
        # Restart hubu: nikt nie ma świeżego sygnału, więc wszyscy są offline
        # do pierwszego heartbeatu.
        self.db.sweep_stale(0.0)

    @property
    def port(self) -> int:
        return self.server_address[1]

    def start(self) -> "CommsServer":
        self._thread = threading.Thread(target=self.serve_forever, name="comms-server", daemon=True)
        self._thread.start()
        self.start_background()
        return self

    def start_background(self) -> "CommsServer":
        """Wątki tła (sprzątanie obecności, próbkowanie planu, fazy zmiany).

        Osobno od `start()`, bo samodzielny hub (`bthub`) blokuje główny wątek
        w `serve_forever()` — bez tego wywołania okna planu nigdy nie miały próbek.
        """
        self._sweeper = threading.Thread(target=self._sweep_loop, name="comms-presence-sweep",
                                         daemon=True)
        self._sweeper.start()
        if self.plan_interval > 0:
            self._plan = threading.Thread(target=self._plan_loop, name="comms-plan-usage",
                                          daemon=True)
            self._plan.start()
        self._shift = threading.Thread(target=self._shift_loop, name="comms-shift", daemon=True)
        self._shift.start()
        self._alerts = threading.Thread(target=self._alert_loop, name="comms-fleet-alerts", daemon=True)
        self._alerts.start()
        return self

    def _sweep_loop(self) -> None:
        """Gasi agentów bez heartbeatu; interwał to jedna trzecia progu."""
        step = max(5.0, self.stale_after / 3.0)
        while not self._stop.wait(step):
            try:
                self.db.sweep_stale(self.stale_after)
            except Exception:
                continue      # sprzątanie nie może położyć hubu

    def sample_plan_usage(self) -> int:
        """Jedna próbka okien planu → wiersze w bazie; zwraca liczbę wierszy.

        Brak poświadczeń, brak sieci albo nieznany kształt odpowiedzi = zero
        wierszy i JEDNO ostrzeżenie w logu (kryt. 2), nie wyjątek i nie zalew
        powtórzeń co pięć minut.
        """
        try:
            from bterminal.providers import get_registry
            data = get_registry().get("claude").fetch_plan_usage()
        except Exception as exc:                       # noqa: BLE001 — hub ma przeżyć
            data, exc_text = None, f"{type(exc).__name__}: {exc}"
        else:
            exc_text = "brak danych z endpointu planu"
        rows = fleet.plan_rows(data)
        if not rows:
            if not self._plan_warned:
                self._plan_warned = True
                print(f"[comms] okna planu niedostępne ({exc_text}) — pomijam próbkowanie", flush=True)
            return 0
        self._plan_warned = False
        return self.db.record_plan_usage(rows)

    def _shift_loop(self) -> None:
        """F6: co minutę faza zmiany; przy przejściu do `warn` i do `work` ogłoszenie z wybudzeniem."""
        last = None
        while not self._stop.wait(60.0):
            try:
                ph = self.db.fleet_phase()
                cur = ph.get("phase") if ph.get("enabled") else None
                if cur != last and last is not None:
                    if cur == "warn":
                        from bterminal.comms import shift
                        self.db.post_channel(OPERATOR_LOGIN, shift.warn_text(ph.get("end_at")), channel="ogloszenia")
                    elif cur == "work" and last == "off":
                        self.db.post_channel(OPERATOR_LOGIN, "[FLEET] start zmiany — wznowienie: btmsg inbox && btmsg read",
                                             channel="ogloszenia")
                last = cur
            except Exception:
                continue

    def _alert_loop(self) -> None:
        """F7: co minutę alarmy floty z zapisem (nowy alarm = DM `hub` → dyspozytor); co 2 h digest dla dyspozytora."""
        ostatni_digest = time.monotonic()
        while not self._stop.wait(60.0):
            try:
                self.db.fleet_alerts(OPERATOR_LOGIN, refresh=True)
                if time.monotonic() - ostatni_digest >= 2 * 3600:
                    ostatni_digest = time.monotonic()
                    self.db.notify_dispatcher_digest(hours=2.0)
            except Exception:
                continue      # alarmy nie mogą położyć hubu

    def _plan_loop(self) -> None:
        while not self._stop.wait(self.plan_interval):
            try:
                self.sample_plan_usage()
            except Exception:
                continue      # próbkowanie nie może położyć hubu

    def stop(self) -> None:
        self._stop.set()
        self.shutdown()
        self.server_close()


def start_server(db: CommsDB | None = None, bind: str = DEFAULT_BIND, port: int = DEFAULT_PORT,
                 admin_token: str | None = None) -> CommsServer:
    return CommsServer(db or CommsDB(), bind, port, admin_token).start()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="BTerminal Comms hub (standalone)")
    ap.add_argument("--db", default=None, help="SQLite path (default: BTerminal context.db)")
    ap.add_argument("--bind", default=DEFAULT_BIND)
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = ap.parse_args(argv)
    srv = CommsServer(CommsDB(args.db), args.bind, args.port)
    print(f"[comms] listening on {args.bind}:{srv.port}", flush=True)
    print(f"[comms] admin token file: {ADMIN_TOKEN_FILE}", flush=True)
    print(f"[comms] join token: {srv.join_token}", flush=True)
    srv.start_background()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
