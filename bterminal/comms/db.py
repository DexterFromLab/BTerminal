"""Comms data layer — `comms_*` tables inside the BTerminal context DB.

GTK-free. Used by the hub server (bterminal/comms/server.py) and by unit tests.
All timestamps are UTC ISO-8601 strings with microseconds so ordering is stable
even under concurrent writers (SQLite `datetime('now')` has 1 s resolution).

Visibility rules implemented here (see docs/comms-architecture.md):
  * an agent sees only messages it sent or received;
  * `history(login, other)` defaults to "since my current session started";
  * `visible_peers(login)` lists only agents the ACL lets `login` write to;
  * the operator login bypasses the ACL in both directions.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import sqlite3
import time
import uuid
from contextlib import contextmanager
import datetime as _dt
from datetime import datetime, timedelta, timezone

from bterminal.comms import DEFAULT_GROUP, OPERATOR_LOGIN
from bterminal.comms import plan as plan_mod
from bterminal.comms import presence, rules
from bterminal.comms.estimate import parse_ts
from bterminal.config import CTX_DB

SCHEMA_VERSION = 1

# Policy for pairs without an explicit ACL row.
#   intra_allow_inter_deny  — same group: allow, different groups: deny   (default, D5)
#   allow                   — everything allowed unless a row says deny
#   deny                    — everything denied unless a row says allow
DEFAULT_POLICY = "intra_allow_inter_deny"

DEFAULT_CONFIG = {
    "schema_version": str(SCHEMA_VERSION),
    "default_policy": DEFAULT_POLICY,
    "retention_per_pair": "500",
    "retention_per_channel": "1000",
    "open_registration": "1",     # 1 = TOFU register with join token; 0 = operator creates accounts
    "channel_require_thread": "1",  # named channels reject posts without a [ZAD-nnn] tag
    # Wieża Floty F1 (ZAD-060): wagi tokenów ważonych. Jedno miejsce, żeby panel,
    # `btmsg me` i API liczyły tę samą liczbę; zmiana cennika = zmiana konfiguracji, nie kodu.
    "fleet_weight_out": "5",
    "fleet_weight_in": "1",
    "fleet_weight_cache_w": "1.25",
    "fleet_weight_cache_r": "0.1",
    # Wieża Floty F2 (ZAD-062): model roli architekt jest zablokowany — Architekt zawsze na Fable
    # (decyzja użytkownika 2026-09-08). Alarm, gdy próbki zużycia pokazują inny model.
    "fleet_architekt_model": "fable",
    # F4 (ZAD-064): reguła operatora — Fable najwyżej +10 pkt nad All; progi tempa do celu budżetu
    "fleet_fable_gap_pp": "10",
    # F6 (ZAD-065): harmonogram zmian (JSON, zob. comms/shift.py); domyślnie wyłączony
    "fleet_schedule": "{}",
    "fleet_budget_ratio_hi": "1.25",
    "fleet_budget_ratio_lo": "0.75",
    # Reguły postów z docs/agenci/README.md §6a (ZAD-061). "0" wyłącza egzekwowanie,
    # np. gdy trzeba wkleić na hub coś dłuższego jednorazowo — wtedy świadomie i na chwilę.
    "post_rules": "1",
    "post_max_chars": "1200",
    "post_max_mentions": "2",
    "post_single_channel_exempt": "decyzje",  # dziennik decyzji, nie drugie miejsce na wątek
    "fleet_goal": "",                        # treść CEL.md, wgrywana razem z planem (ZAD-063)
}

MAX_CONTENT_BYTES = 16_000


def _age_seconds(iso_ts: str | None, now: "_dt.datetime | None" = None) -> float | None:
    """Wiek znacznika czasu w sekundach; None, gdy znacznika nie ma albo jest zepsuty."""
    if not iso_ts:
        return None
    try:
        ts = _dt.datetime.fromisoformat(str(iso_ts))
    except ValueError:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=_dt.timezone.utc)
    now = now or _dt.datetime.now(_dt.timezone.utc)
    return max(0.0, (now - ts).total_seconds())


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_token() -> str:
    return secrets.token_urlsafe(24)


class CommsError(Exception):
    """Base class; `status` maps onto the HTTP status the server should return."""
    status = 400


class NotFound(CommsError):
    status = 404


class Forbidden(CommsError):
    status = 403


class Unauthorized(CommsError):
    status = 401


class Conflict(CommsError):
    status = 409


class _AuditedDenial(Exception):
    """Raised inside a `_conn()` block to abort the transaction AND leave an
    audit row. `_conn()` rolls back, writes the audit with a fresh connection
    (so it survives the rollback) and re-raises `error`."""

    def __init__(self, login: str, action: str, detail: str, error: CommsError):
        super().__init__(str(error))
        self.login, self.action, self.detail, self.error = login, action, detail, error


_SCHEMA = """
CREATE TABLE IF NOT EXISTS comms_config (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS comms_groups (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS comms_agents (
    login       TEXT PRIMARY KEY,
    role        TEXT NOT NULL DEFAULT 'agent',
    description TEXT NOT NULL DEFAULT '',
    group_id    INTEGER NOT NULL REFERENCES comms_groups(id),
    token_hash  TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'offline',
    status_note TEXT NOT NULL DEFAULT '',
    host        TEXT NOT NULL DEFAULT '',
    last_seen   TEXT,
    created_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS comms_sessions (
    id         TEXT PRIMARY KEY,
    login      TEXT NOT NULL REFERENCES comms_agents(login) ON DELETE CASCADE,
    host       TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL,
    ended_at   TEXT
);
CREATE INDEX IF NOT EXISTS idx_comms_sessions_login ON comms_sessions(login, started_at);
CREATE TABLE IF NOT EXISTS comms_acl (
    from_group INTEGER NOT NULL REFERENCES comms_groups(id) ON DELETE CASCADE,
    to_group   INTEGER NOT NULL REFERENCES comms_groups(id) ON DELETE CASCADE,
    allow      INTEGER NOT NULL,
    PRIMARY KEY (from_group, to_group)
);
CREATE TABLE IF NOT EXISTS comms_messages (
    id         TEXT PRIMARY KEY,
    from_login TEXT NOT NULL,
    to_login   TEXT NOT NULL,
    session_id TEXT,
    content    TEXT NOT NULL,
    reply_to   TEXT,
    supersedes TEXT,
    read_at    TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_comms_msg_to ON comms_messages(to_login, read_at);
CREATE INDEX IF NOT EXISTS idx_comms_msg_pair ON comms_messages(from_login, to_login, created_at);
CREATE TABLE IF NOT EXISTS comms_channel_messages (
    id         TEXT PRIMARY KEY,
    group_id   INTEGER NOT NULL REFERENCES comms_groups(id) ON DELETE CASCADE,
    from_login TEXT NOT NULL,
    session_id TEXT,
    content    TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_comms_chan ON comms_channel_messages(group_id, created_at);
CREATE TABLE IF NOT EXISTS comms_channel_reads (
    group_id     INTEGER NOT NULL,
    login        TEXT NOT NULL,
    last_read_at TEXT NOT NULL,
    PRIMARY KEY (group_id, login)
);
CREATE TABLE IF NOT EXISTS comms_audit (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    ts     TEXT NOT NULL,
    login  TEXT NOT NULL,
    action TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS comms_channels (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    name         TEXT NOT NULL UNIQUE,
    description  TEXT NOT NULL DEFAULT '',
    read_groups  TEXT NOT NULL DEFAULT '*',   -- csv of group names or '*'
    write_groups TEXT NOT NULL DEFAULT '',    -- csv of group names or '*'
    wake_groups  TEXT NOT NULL DEFAULT '',    -- csv: groups whose agents get [COMMS] on new posts
    created_at   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS comms_channel_state (
    channel_id   INTEGER NOT NULL,
    login        TEXT NOT NULL,
    last_read_at TEXT NOT NULL,
    PRIMARY KEY (channel_id, login)
);
CREATE TABLE IF NOT EXISTS comms_events (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    ts     TEXT NOT NULL,
    kind   TEXT NOT NULL,
    login  TEXT NOT NULL DEFAULT '',
    data   TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS fleet_usage (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         TEXT NOT NULL,
    login      TEXT NOT NULL,
    session_id TEXT NOT NULL DEFAULT '',
    host       TEXT NOT NULL DEFAULT '',
    model      TEXT NOT NULL DEFAULT '',
    in_tok     INTEGER NOT NULL DEFAULT 0,
    out_tok    INTEGER NOT NULL DEFAULT 0,
    cache_r    INTEGER NOT NULL DEFAULT 0,
    cache_w    INTEGER NOT NULL DEFAULT 0,
    cost_usd   REAL NOT NULL DEFAULT 0,
    source     TEXT NOT NULL DEFAULT 'jsonl',
    zad        TEXT
);
CREATE INDEX IF NOT EXISTS idx_fleet_usage_ts ON fleet_usage(ts);
CREATE INDEX IF NOT EXISTS idx_fleet_usage_login_ts ON fleet_usage(login, ts);
CREATE TABLE IF NOT EXISTS fleet_plan_usage (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT NOT NULL,
    window      TEXT NOT NULL,
    model       TEXT NOT NULL DEFAULT '',
    utilization REAL NOT NULL DEFAULT 0,
    resets_at   TEXT
);
CREATE INDEX IF NOT EXISTS idx_fleet_plan_ts ON fleet_plan_usage(ts);
-- Wieża Floty (ZAD-061): przegląd wątków i alarmy procesu. Dopisywane na końcu,
-- żeby równoległe zadania F1–F7 nie zmieniały tych samych linii.
CREATE TABLE IF NOT EXISTS fleet_review (
    login       TEXT NOT NULL,
    thread      TEXT NOT NULL,
    reviewed_at TEXT NOT NULL,
    PRIMARY KEY (login, thread)
);
-- Plan floty (ZAD-063): lustro zadania/PLAN.md. Plik w repo jest źródłem prawdy,
-- import zastępuje lustro w całości — dlatego nie ma tu historii ani pól edytowanych w panelu.
CREATE TABLE IF NOT EXISTS fleet_plan_node (
    id          TEXT PRIMARY KEY,
    kind        TEXT NOT NULL,              -- goal | milestone | task | problem
    title       TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT '',
    thread      TEXT NOT NULL DEFAULT '',   -- glowny | poboczny
    milestone   TEXT NOT NULL DEFAULT '',
    source_path TEXT NOT NULL DEFAULT '',
    updated_by  TEXT NOT NULL DEFAULT '',
    updated_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS fleet_plan_history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT NOT NULL,
    login       TEXT NOT NULL,
    source_path TEXT NOT NULL DEFAULT '',
    text        TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS fleet_focus (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         TEXT NOT NULL,
    login      TEXT NOT NULL,
    session_id TEXT NOT NULL DEFAULT '',
    thread     TEXT NOT NULL DEFAULT 'nieznany',
    zad        TEXT
);
CREATE INDEX IF NOT EXISTS idx_fleet_focus_ts ON fleet_focus(ts);
CREATE TABLE IF NOT EXISTS fleet_desired (
    login            TEXT PRIMARY KEY,
    enabled          INTEGER NOT NULL DEFAULT 1,
    model            TEXT NOT NULL DEFAULT '',
    effort           TEXT NOT NULL DEFAULT '',
    max_turn_tokens  INTEGER NOT NULL DEFAULT 0,
    wake_interval    INTEGER NOT NULL DEFAULT 0,
    wake_budget_tools INTEGER NOT NULL DEFAULT 4,
    note             TEXT NOT NULL DEFAULT '',
    set_by           TEXT NOT NULL DEFAULT '',
    set_at           TEXT NOT NULL DEFAULT '',
    version          INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS fleet_applied (
    login      TEXT PRIMARY KEY,
    version    INTEGER NOT NULL DEFAULT 0,
    applied_at TEXT NOT NULL DEFAULT '',
    host       TEXT NOT NULL DEFAULT '',
    pid        INTEGER NOT NULL DEFAULT 0,
    error      TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS fleet_change_log (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    ts     TEXT NOT NULL,
    login  TEXT NOT NULL,
    field  TEXT NOT NULL,
    old    TEXT NOT NULL DEFAULT '',
    new    TEXT NOT NULL DEFAULT '',
    set_by TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS fleet_budget (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    window     TEXT NOT NULL DEFAULT '7d',
    target_pct REAL NOT NULL,
    target_at  TEXT NOT NULL,
    set_by     TEXT NOT NULL,
    set_at     TEXT NOT NULL,
    active     INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS fleet_proposal (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      TEXT NOT NULL,
    login   TEXT NOT NULL,
    field   TEXT NOT NULL,
    value   TEXT NOT NULL DEFAULT '',
    why     TEXT NOT NULL DEFAULT '',
    status  TEXT NOT NULL DEFAULT 'proposed',
    decided_by TEXT NOT NULL DEFAULT '',
    decided_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS fleet_checkpoint (
    login             TEXT PRIMARY KEY,
    host              TEXT NOT NULL DEFAULT '',
    cwd               TEXT NOT NULL DEFAULT '',
    claude_session_id TEXT NOT NULL DEFAULT '',
    jsonl_path        TEXT NOT NULL DEFAULT '',
    card              TEXT NOT NULL DEFAULT '',
    saved_at          TEXT NOT NULL DEFAULT '',
    status            TEXT NOT NULL DEFAULT 'saved'
);
CREATE TABLE IF NOT EXISTS fleet_plan_edge (
    src  TEXT NOT NULL,
    dst  TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'zalezy_od',
    PRIMARY KEY (src, dst, kind)
);
CREATE TABLE IF NOT EXISTS fleet_alert (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    kind     TEXT NOT NULL,
    thread   TEXT NOT NULL DEFAULT '',
    detail   TEXT NOT NULL DEFAULT '',
    raised_at TEXT NOT NULL,
    UNIQUE (kind, thread, detail)
);
"""

# Columns added after schema v1 (idempotent ALTERs in ensure_schema).
_MIGRATIONS = [
    ("comms_messages", "notified_at", "TEXT"),
    ("comms_agents", "muted_until", "TEXT"),
    ("comms_agents", "nudge", "INTEGER NOT NULL DEFAULT 0"),
    # named channels + threads (2026-09-04)
    ("comms_channel_messages", "channel_id", "INTEGER"),
    ("comms_channel_messages", "thread_id", "TEXT"),
    ("comms_messages", "thread_id", "TEXT"),
    ("comms_channels", "require_thread", "INTEGER"),
    # odpowiedź na post z kanału (R64 / ZAD-037, PRB-003)
    ("comms_channel_messages", "reply_to", "TEXT"),
    # wybudzenie z potwierdzeniem (R64 / ZAD-037, PRB-002)
    ("comms_agents", "wake_request", "TEXT"),
    ("comms_agents", "wake_force", "INTEGER NOT NULL DEFAULT 0"),
    ("comms_agents", "wake_result", "TEXT"),
    # alarmy floty wygasają, gdy warunek ustaje (AUDYT BTerminal 2026-09-08, R19)
    ("fleet_alert", "resolved_at", "TEXT"),
]

THREAD_RE = re.compile(r"\[([A-Z]{2,6}-\d{3,5})\]")

#: Role, które dają dostęp do danych o pracy innych agentów (przegląd, alarmy, flota,
#: import planu). Nadaje je wyłącznie operator (token admina) — nigdy sama rejestracja:
#: rejestracja z rolą ze zwykłym join tokenem tworzy konto jako `agent`, a ponowna
#: rejestracja istniejącego konta NIE zmienia jego roli (AUDYT BTerminal 2026-09-08, R1).
PRIVILEGED_ROLES = frozenset({"architekt", "dyspozytor"})
#: Rola dyspozytora (F7, ZAD-066): czyta całą flotę, pisze tylko alarmy, propozycje i wiadomości.
DISPATCHER_ROLE = "dyspozytor"
#: Pseudo-agent powiadomień systemowych (pusty token, nie da się nim zalogować).
HUB_LOGIN = "hub"

#: Znacznik „klient odebrał zlecenie wybudzenia i jeszcze nie potwierdził”.
_WAKE_TAKEN = "taken"


def mentions(content: str, login: str) -> bool:
    """True when `content` mentions @login as a whole word (not '@loginx', not 'a@login')."""
    return re.search(r"(?<![\w@])@" + re.escape(login) + r"(?![\w-])", content or "") is not None


def extract_thread(content: str) -> str | None:
    """First `[ZAD-nnn]`-style tag in a message → thread id (e.g. 'ZAD-001')."""
    m = THREAD_RE.search(content or "")
    return m.group(1) if m else None


def _csv(value) -> set[str]:
    return {v.strip() for v in (value or "").split(",") if v.strip()}


class CommsDB:
    """Thread-safe wrapper: one connection per call via `_conn()`.

    Cheap enough for the hub's request rate and avoids cross-thread sqlite
    handle sharing (the server is a ThreadingHTTPServer).
    """

    def __init__(self, path: str | None = None):
        self.path = path or CTX_DB
        self.ensure_schema()

    # ── connection / schema ──────────────────────────────────────────────

    @contextmanager
    def _conn(self, immediate: bool = True):
        # Każde wywołanie to jedna transakcja `BEGIN IMMEDIATE`: prawie każda metoda
        # najpierw czyta, potem pisze, a odroczona transakcja SQLite eskalująca z odczytu
        # do zapisu przy równoległym pisarzu dostaje SQLITE_BUSY_SNAPSHOT bez czekania
        # (ThreadingHTTPServer + kilku agentów naraz). Rezerwacja od razu ustawia pisarzy
        # w kolejkę z `timeout`, a odczyty są na tyle krótkie, że kolejka nie boli.
        conn = sqlite3.connect(self.path, timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        if immediate:
            conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
            if conn.in_transaction:
                conn.execute("COMMIT")
        except _AuditedDenial as denial:
            conn.rollback()
            conn.close()
            self.audit(denial.login, denial.action, denial.detail)
            self.emit(denial.action, denial.login, detail=denial.detail)
            raise denial.error from None
        except Exception:
            conn.rollback()
            raise
        finally:
            try:
                conn.close()
            except sqlite3.ProgrammingError:
                pass  # already closed on the denial path

    def ensure_schema(self) -> None:
        import os
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        # Schemat bez BEGIN IMMEDIATE: `journal_mode=WAL` nie da się ustawić w transakcji,
        # a `executescript` i tak zaczyna od COMMIT.
        with self._conn(immediate=False) as c:
            c.execute("PRAGMA journal_mode = WAL")
            c.executescript(_SCHEMA)
            for table, col, decl in _MIGRATIONS:
                cols = [r[1] for r in c.execute(f"PRAGMA table_info({table})").fetchall()]
                if col not in cols:
                    c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
            for k, v in DEFAULT_CONFIG.items():
                c.execute("INSERT OR IGNORE INTO comms_config(key, value) VALUES (?, ?)", (k, v))
            now = utcnow()
            c.execute(
                "INSERT OR IGNORE INTO comms_groups(name, description, created_at) VALUES (?, ?, ?)",
                (DEFAULT_GROUP, "Default group for newly registered agents", now),
            )
            c.execute(
                "INSERT OR IGNORE INTO comms_groups(name, description, created_at) VALUES (?, ?, ?)",
                ("operators", "Human operators — bypass ACL", now),
            )
            gid = c.execute("SELECT id FROM comms_groups WHERE name='operators'").fetchone()[0]
            c.execute(
                "INSERT OR IGNORE INTO comms_agents(login, role, description, group_id, token_hash, "
                "status, created_at) VALUES (?, 'operator', 'Human operator', ?, '', 'online', ?)",
                (OPERATOR_LOGIN, gid, now),
            )

    # ── config ───────────────────────────────────────────────────────────

    def get_config(self, key: str, default: str | None = None) -> str | None:
        with self._conn() as c:
            row = c.execute("SELECT value FROM comms_config WHERE key=?", (key,)).fetchone()
        return row[0] if row else default

    def set_config(self, key: str, value: str) -> None:
        with self._conn() as c:
            c.execute(
                "INSERT INTO comms_config(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(value)),
            )

    def all_config(self) -> dict:
        with self._conn() as c:
            return {r["key"]: r["value"] for r in c.execute("SELECT key, value FROM comms_config")}

    # ── audit ────────────────────────────────────────────────────────────

    def audit(self, login: str, action: str, detail: str = "") -> None:
        with self._conn() as c:
            c.execute(
                "INSERT INTO comms_audit(ts, login, action, detail) VALUES (?, ?, ?, ?)",
                (utcnow(), login, action, detail[:1000]),
            )

    def audit_log(self, limit: int = 200) -> list[dict]:
        with self._conn() as c:
            rows = c.execute(
                "SELECT * FROM comms_audit ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    # ── events (operator live view) ──────────────────────────────────────

    @staticmethod
    def _emit_conn(c, kind: str, login: str = "", **data) -> None:
        c.execute(
            "INSERT INTO comms_events(ts, kind, login, data) VALUES (?, ?, ?, ?)",
            (utcnow(), kind, login, json.dumps(data, ensure_ascii=False)),
        )

    def emit(self, kind: str, login: str = "", **data) -> None:
        with self._conn() as c:
            self._emit_conn(c, kind, login, **data)

    def last_event_id(self) -> int:
        with self._conn() as c:
            row = c.execute("SELECT MAX(id) FROM comms_events").fetchone()
        return int(row[0] or 0)

    def events_since(self, since_id: int = 0, limit: int = 500) -> list[dict]:
        with self._conn() as c:
            rows = c.execute(
                "SELECT * FROM comms_events WHERE id > ? ORDER BY id ASC LIMIT ?", (since_id, limit)
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["data"] = json.loads(d["data"])
            except ValueError:
                d["data"] = {}
            out.append(d)
        return out

    def wait_events(self, since_id: int, timeout: float = 20.0, poll: float = 0.5) -> list[dict]:
        """Long-poll: block until at least one event newer than since_id or timeout."""
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            ev = self.events_since(since_id)
            if ev or time.monotonic() >= deadline:
                return ev
            time.sleep(poll)

    # ── delivery state / mute / nudge ────────────────────────────────────

    def mark_notified(self, login: str, ids: list[str]) -> int:
        """Notifier reports that these message ids were injected into the agent's terminal."""
        if not ids:
            return 0
        now = utcnow()
        with self._conn() as c:
            cur = c.execute(
                f"UPDATE comms_messages SET notified_at=? WHERE to_login=? AND notified_at IS NULL "
                f"AND id IN ({','.join('?' * len(ids))})",
                (now, login, *ids),
            )
            if cur.rowcount:
                self._emit_conn(c, "notified", login, ids=list(ids))
            return cur.rowcount

    def set_mute(self, login: str, minutes: float) -> str | None:
        until = None
        if minutes and minutes > 0:
            until = datetime.fromtimestamp(time.time() + minutes * 60, tz=timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%S.%fZ")
        with self._conn() as c:
            cur = c.execute("UPDATE comms_agents SET muted_until=? WHERE login=?", (until, login))
            if cur.rowcount == 0:
                raise NotFound(f"agent '{login}' not found")
            self._emit_conn(c, "mute", login, until=until)
        return until

    def is_muted(self, login: str) -> bool:
        with self._conn() as c:
            row = c.execute("SELECT muted_until FROM comms_agents WHERE login=?", (login,)).fetchone()
        return bool(row and row[0] and row[0] > utcnow())

    def set_nudge(self, login: str) -> None:
        with self._conn() as c:
            cur = c.execute("UPDATE comms_agents SET nudge=1 WHERE login=?", (login,))
            if cur.rowcount == 0:
                raise NotFound(f"agent '{login}' not found")
            self._emit_conn(c, "nudge", login)

    def pop_nudge(self, login: str) -> bool:
        with self._conn() as c:
            row = c.execute("SELECT nudge FROM comms_agents WHERE login=?", (login,)).fetchone()
            if row and row[0]:
                c.execute("UPDATE comms_agents SET nudge=0 WHERE login=?", (login,))
                return True
        return False

    # ── wybudzanie z potwierdzeniem (R64 / ZAD-037) ──────────────────────

    def request_wake(self, login: str, force: bool = True) -> str:
        """Zleca wybudzenie agenta i zwraca identyfikator żądania.

        Sam `nudge` nie wystarczał: panel nie wiedział, czy wiadomość
        dotarła, a strażnik pisania potrafił ją zatrzymać (PRB-002).
        Klient hostujący zakładkę potwierdza dostarczenie przez `ack_wake`.
        """
        req = uuid.uuid4().hex[:12]
        with self._conn() as c:
            cur = c.execute(
                "UPDATE comms_agents SET nudge=1, wake_request=?, wake_force=?, wake_result=NULL "
                "WHERE login=?",
                (req, 1 if force else 0, login),
            )
            if cur.rowcount == 0:
                raise NotFound(f"agent '{login}' not found")
            self._emit_conn(c, "wake", login, request=req, force=1 if force else 0)
        return req

    def pop_wake(self, login: str) -> dict | None:
        """Klient odbiera zlecone wybudzenie (raz). None, gdy nic nie czeka."""
        with self._conn() as c:
            row = c.execute(
                "SELECT wake_request, wake_force FROM comms_agents WHERE login=?", (login,)
            ).fetchone()
            if not row or not row["wake_request"]:
                return None
            taken = c.execute(
                "SELECT wake_result FROM comms_agents WHERE login=?", (login,)
            ).fetchone()["wake_result"]
            if taken == _WAKE_TAKEN:
                return None      # już odebrane przez tego klienta, czeka na potwierdzenie
            c.execute(
                "UPDATE comms_agents SET nudge=0, wake_result=? WHERE login=?",
                (_WAKE_TAKEN, login),
            )
            return {"request": row["wake_request"], "force": bool(row["wake_force"])}

    def ack_wake(self, login: str, request: str, result: str = "delivered") -> None:
        """Potwierdzenie od klienta: wiadomość wstrzyknięta (albo dlaczego nie)."""
        with self._conn() as c:
            c.execute(
                "UPDATE comms_agents SET wake_result=?, wake_request=NULL, wake_force=0 "
                "WHERE login=? AND wake_request=?",
                (result[:60], login, request),
            )
            self._emit_conn(c, "wake_ack", login, request=request, result=result[:60])

    def wake_result(self, login: str) -> str | None:
        with self._conn() as c:
            row = c.execute("SELECT wake_result FROM comms_agents WHERE login=?", (login,)).fetchone()
        return row["wake_result"] if row else None

    def wait_wake_ack(self, login: str, request: str, timeout: float = 5.0,
                      poll: float = 0.25) -> str:
        """Czeka na potwierdzenie klienta. Zwraca wynik albo `timeout`."""
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            result = self.wake_result(login)
            if result and result != _WAKE_TAKEN:
                return result
            if time.monotonic() >= deadline:
                return "timeout"
            time.sleep(poll)

    # ── groups ───────────────────────────────────────────────────────────

    def create_group(self, name: str, description: str = "") -> int:
        name = (name or "").strip()
        if not name:
            raise CommsError("group name required")
        with self._conn() as c:
            try:
                cur = c.execute(
                    "INSERT INTO comms_groups(name, description, created_at) VALUES (?, ?, ?)",
                    (name, description, utcnow()),
                )
            except sqlite3.IntegrityError as exc:
                raise Conflict(f"group '{name}' already exists") from exc
            return cur.lastrowid

    def list_groups(self) -> list[dict]:
        with self._conn() as c:
            rows = c.execute(
                "SELECT g.*, (SELECT COUNT(*) FROM comms_agents a WHERE a.group_id=g.id) AS members "
                "FROM comms_groups g ORDER BY g.name"
            ).fetchall()
        return [dict(r) for r in rows]

    def group_id(self, name: str, conn=None) -> int:
        q = "SELECT id FROM comms_groups WHERE name=?"
        if conn is not None:
            row = conn.execute(q, (name,)).fetchone()
        else:
            with self._conn() as c:
                row = c.execute(q, (name,)).fetchone()
        if not row:
            raise NotFound(f"group '{name}' not found")
        return row[0]

    def delete_group(self, name: str) -> None:
        if name in (DEFAULT_GROUP, "operators"):
            raise Forbidden(f"group '{name}' is built-in")
        with self._conn() as c:
            gid = self.group_id(name, c)
            default_gid = self.group_id(DEFAULT_GROUP, c)
            c.execute("UPDATE comms_agents SET group_id=? WHERE group_id=?", (default_gid, gid))
            c.execute("DELETE FROM comms_groups WHERE id=?", (gid,))

    # ── ACL ──────────────────────────────────────────────────────────────

    def set_acl(self, from_group: str, to_group: str, allow: bool) -> None:
        with self._conn() as c:
            fg, tg = self.group_id(from_group, c), self.group_id(to_group, c)
            c.execute(
                "INSERT INTO comms_acl(from_group, to_group, allow) VALUES (?, ?, ?) "
                "ON CONFLICT(from_group, to_group) DO UPDATE SET allow=excluded.allow",
                (fg, tg, 1 if allow else 0),
            )
            self._emit_conn(c, "acl", OPERATOR_LOGIN, from_group=from_group, to_group=to_group, allow=bool(allow))

    def clear_acl(self, from_group: str, to_group: str) -> None:
        with self._conn() as c:
            fg, tg = self.group_id(from_group, c), self.group_id(to_group, c)
            c.execute("DELETE FROM comms_acl WHERE from_group=? AND to_group=?", (fg, tg))

    def acl_matrix(self) -> list[dict]:
        """Every explicit ACL row as {from, to, allow}. Pairs absent here follow default_policy."""
        with self._conn() as c:
            rows = c.execute(
                "SELECT f.name AS from_group, t.name AS to_group, a.allow FROM comms_acl a "
                "JOIN comms_groups f ON f.id=a.from_group JOIN comms_groups t ON t.id=a.to_group "
                "ORDER BY f.name, t.name"
            ).fetchall()
        return [dict(r) for r in rows]

    def _can_send_conn(self, c, from_login: str, to_login: str) -> tuple[bool, str]:
        if from_login == to_login:
            return False, "cannot message yourself"
        if OPERATOR_LOGIN in (from_login, to_login):
            return True, "operator"
        if from_login == HUB_LOGIN:
            return True, "system"          # powiadomienia hubu (budzik dyspozytora, alarmy) ponad ACL grup
        a = c.execute("SELECT group_id FROM comms_agents WHERE login=?", (from_login,)).fetchone()
        b = c.execute("SELECT group_id FROM comms_agents WHERE login=?", (to_login,)).fetchone()
        if not a:
            return False, f"unknown sender '{from_login}'"
        if not b:
            return False, f"unknown recipient '{to_login}'"
        row = c.execute(
            "SELECT allow FROM comms_acl WHERE from_group=? AND to_group=?",
            (a[0], b[0]),
        ).fetchone()
        if row is not None:
            return bool(row[0]), "explicit acl"
        policy = c.execute("SELECT value FROM comms_config WHERE key='default_policy'").fetchone()
        policy = policy[0] if policy else DEFAULT_POLICY
        if policy == "allow":
            return True, "default allow"
        if policy == "deny":
            return False, "default deny"
        if a[0] == b[0]:
            return True, "same group"
        return False, "different groups (default policy)"

    def can_send(self, from_login: str, to_login: str) -> tuple[bool, str]:
        with self._conn() as c:
            return self._can_send_conn(c, from_login, to_login)

    # ── agents ───────────────────────────────────────────────────────────

    def register(
        self,
        login: str,
        role: str = "agent",
        description: str = "",
        token: str | None = None,
        host: str = "",
        group: str | None = None,
        privileged_ok: bool = False,
    ) -> tuple[str, bool]:
        """TOFU registration. Returns (token, created).

        * unknown login  → create (needs open_registration=1), issue a token
        * known login    → `token` must match; description/host refreshed, **role kept**
        * role from PRIVILEGED_ROLES → only with `privileged_ok` (operator's admin token);
          otherwise the account is created as `agent` and the downgrade is audited
        """
        role = (role or "agent").strip() or "agent"
        downgraded = False
        if role in PRIVILEGED_ROLES and not privileged_ok:
            downgraded, role = True, "agent"
        login = (login or "").strip()
        if not login or len(login) > 64 or not all(ch.isalnum() or ch in "-_." for ch in login):
            raise CommsError("login must be 1-64 chars of [A-Za-z0-9-_.]")
        if login in (OPERATOR_LOGIN, HUB_LOGIN):
            raise Forbidden(f"login '{login}' is reserved")
        now = utcnow()
        with self._conn() as c:
            row = c.execute("SELECT token_hash, role FROM comms_agents WHERE login=?",
                            (login,)).fetchone()
            if row is not None and row[1] == "system":
                # Konta systemowe mają pusty token — bez tej blokady pierwszy
                # z join tokenem „przejmował” je przez ścieżkę claim poniżej.
                raise Forbidden(f"login '{login}' is a system account")
            if row is None:
                open_reg = c.execute(
                    "SELECT value FROM comms_config WHERE key='open_registration'"
                ).fetchone()
                if not open_reg or open_reg[0] != "1":
                    raise Forbidden("registration closed — ask the operator to create the account")
                gid = self.group_id(group or DEFAULT_GROUP, c)
                fresh = new_token()
                c.execute(
                    "INSERT INTO comms_agents(login, role, description, group_id, token_hash, status, "
                    "host, last_seen, created_at) VALUES (?, ?, ?, ?, ?, 'online', ?, ?, ?)",
                    (login, role or "agent", description or "", gid, hash_token(fresh), host, now, now),
                )
                c.execute(
                    "INSERT INTO comms_audit(ts, login, action, detail) VALUES (?, ?, 'register', ?)",
                    (now, login, f"created role={role} host={host}"),
                )
                if downgraded:
                    c.execute(
                        "INSERT INTO comms_audit(ts, login, action, detail) VALUES (?, ?, 'role_downgraded', ?)",
                        (now, login, "rola uprzywilejowana bez tokena operatora — konto utworzone jako agent"),
                    )
                self._emit_conn(c, "register", login, created=True, role=role or "agent", host=host)
                return fresh, True
            stored = row[0]
            if stored == "" and token is None:
                # Account pre-created by operator without a token yet: first caller claims it.
                fresh = new_token()
                c.execute("UPDATE comms_agents SET token_hash=? WHERE login=?", (hash_token(fresh), login))
                token = fresh
                claimed = True
            else:
                claimed = False
                if not token or not secrets.compare_digest(stored, hash_token(token)):
                    # Audit must survive the rollback of this transaction — _conn()
                    # writes it with a fresh connection, then raises `.error`.
                    raise _AuditedDenial(login, "register_denied", f"bad token host={host}",
                                         Unauthorized(f"login '{login}' exists — token mismatch"))
            # Rola zostaje taka, jaką nadał operator — konto nie może jej sobie zmienić
            # ponowną rejestracją (eskalacja do architekta = wgląd w pracę wszystkich).
            c.execute(
                "UPDATE comms_agents SET description=?, host=?, status='online', last_seen=? "
                "WHERE login=?",
                (description or "", host, now, login),
            )
            kept = c.execute("SELECT role FROM comms_agents WHERE login=?", (login,)).fetchone()[0]
            self._emit_conn(c, "register", login, created=False, role=kept, host=host)
            return token, claimed

    def create_agent(self, login: str, role: str, description: str, group: str) -> str:
        """Operator-created account; returns the token to hand to the agent."""
        with self._conn() as c:
            gid = self.group_id(group or DEFAULT_GROUP, c)
            fresh = new_token()
            try:
                c.execute(
                    "INSERT INTO comms_agents(login, role, description, group_id, token_hash, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (login, role or "agent", description or "", gid, hash_token(fresh), utcnow()),
                )
            except sqlite3.IntegrityError as exc:
                raise Conflict(f"agent '{login}' already exists") from exc
        return fresh

    def authenticate(self, login: str, token: str) -> dict:
        with self._conn() as c:
            row = c.execute("SELECT * FROM comms_agents WHERE login=?", (login,)).fetchone()
            if not row:
                raise Unauthorized("unknown login")
            if not row["token_hash"] or not token or not secrets.compare_digest(
                row["token_hash"], hash_token(token)
            ):
                raise Unauthorized("bad token")
            c.execute("UPDATE comms_agents SET last_seen=? WHERE login=?", (utcnow(), login))
            return dict(row)

    def reset_token(self, login: str) -> str:
        fresh = new_token()
        with self._conn() as c:
            cur = c.execute("UPDATE comms_agents SET token_hash=? WHERE login=?", (hash_token(fresh), login))
            if cur.rowcount == 0:
                raise NotFound(f"agent '{login}' not found")
            self._emit_conn(c, "reset_token", login)
        self.audit(OPERATOR_LOGIN, "reset_token", login)
        return fresh

    def get_agent(self, login: str) -> dict:
        with self._conn() as c:
            row = c.execute(
                "SELECT a.login, a.role, a.description, a.status, a.status_note, a.host, a.last_seen, "
                "a.created_at, g.name AS group_name FROM comms_agents a "
                "JOIN comms_groups g ON g.id=a.group_id WHERE a.login=?",
                (login,),
            ).fetchone()
        if not row:
            raise NotFound(f"agent '{login}' not found")
        return dict(row)

    def list_agents(self) -> list[dict]:
        with self._conn() as c:
            rows = c.execute(
                "SELECT a.login, a.role, a.description, a.status, a.status_note, a.host, a.last_seen, "
                "a.created_at, g.name AS group_name, "
                "(SELECT COUNT(*) FROM comms_messages m WHERE m.to_login=a.login AND m.read_at IS NULL) "
                "AS unread "
                "FROM comms_agents a JOIN comms_groups g ON g.id=a.group_id ORDER BY a.login"
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["last_seen_age"] = _age_seconds(d.get("last_seen"))
            out.append(d)
        return out

    def update_agent(self, login: str, role=None, description=None, group=None) -> None:
        with self._conn() as c:
            if c.execute("SELECT 1 FROM comms_agents WHERE login=?", (login,)).fetchone() is None:
                raise NotFound(f"agent '{login}' not found")
            if role is not None:
                c.execute("UPDATE comms_agents SET role=? WHERE login=?", (role, login))
            if description is not None:
                c.execute("UPDATE comms_agents SET description=? WHERE login=?", (description, login))
            if group is not None:
                gid = self.group_id(group, c)
                c.execute("UPDATE comms_agents SET group_id=? WHERE login=?", (gid, login))

    def delete_agent(self, login: str) -> None:
        if login == OPERATOR_LOGIN:
            raise Forbidden("cannot delete operator")
        with self._conn() as c:
            cur = c.execute("DELETE FROM comms_agents WHERE login=?", (login,))
            if cur.rowcount == 0:
                raise NotFound(f"agent '{login}' not found")
            c.execute("DELETE FROM comms_messages WHERE from_login=? OR to_login=?", (login, login))
            c.execute("DELETE FROM comms_channel_messages WHERE from_login=?", (login,))
            c.execute("DELETE FROM comms_channel_reads WHERE login=?", (login,))
            self._emit_conn(c, "delete_agent", login)

    def set_status(self, login: str, status: str, note: str = "", source: str = "agent") -> None:
        """Zapis statusu agenta.

        R64 (ZAD-037): kolor kółka bierze się z heartbeatu zakładki
        (`source="heartbeat"`), a nie z deklaracji agenta. Ręczne
        `btmsg status busy "notatka"` (`source="agent"`) zapisuje wyłącznie
        notatkę i odświeża `last_seen` — inaczej agent, który raz ogłosił
        `busy`, świeciłby tak do końca świata. Operator (`source="admin"`)
        może ustawić status wprost, w tym `stopped`.
        """
        status = (status or "").strip().lower()
        if status not in ("online", "busy", "free", "offline", "stopped"):
            raise CommsError("status must be one of online|busy|free|offline|stopped")
        now = utcnow()
        with self._conn() as c:
            if source == "agent":
                row = c.execute("SELECT status FROM comms_agents WHERE login=?", (login,)).fetchone()
                current = (row["status"] if row else status)
                c.execute(
                    "UPDATE comms_agents SET status_note=?, last_seen=? WHERE login=?",
                    (note[:200], now, login),
                )
                self._emit_conn(c, "status", login, status=current, note=note[:200])
                return
            if source == "heartbeat":
                row = c.execute("SELECT status FROM comms_agents WHERE login=?", (login,)).fetchone()
                if row and row["status"] in presence.STICKY_STATUSES:
                    # Agent wyłączony przez operatora nie wraca sam z heartbeatu.
                    c.execute("UPDATE comms_agents SET last_seen=? WHERE login=?", (now, login))
                    return
            fields = "status=?, last_seen=?" if not note else "status=?, last_seen=?, status_note=?"
            params = [status, now] + ([note[:200]] if note else []) + [login]
            c.execute(f"UPDATE comms_agents SET {fields} WHERE login=?", params)
            self._emit_conn(c, "status", login, status=status, note=note[:200])

    def heartbeat(self, login: str, status: str, note: str = "") -> None:
        """Sygnał życia zakładki: status z `presence_from_signals` plus `last_seen`."""
        self.set_status(login, status, note=note, source="heartbeat")

    def sweep_stale(self, stale_after: float = presence.STALE_AFTER_SEC) -> list[str]:
        """Gasi agentów bez heartbeatu dłużej niż `stale_after` sekund.

        Zwraca loginy, które zmieniły stan — serwer woła to okresowo, więc
        wyłączona maszyna przestaje świecić na zielono bez niczyjej pomocy.
        """
        changed: list[str] = []
        now = _dt.datetime.now(_dt.timezone.utc)
        with self._conn() as c:
            rows = c.execute(
                "SELECT login, status, last_seen FROM comms_agents "
                "WHERE status NOT IN ('offline', 'stopped')"
            ).fetchall()
            for r in rows:
                age = _age_seconds(r["last_seen"], now)
                if not presence.is_stale(age, stale_after):
                    continue
                c.execute("UPDATE comms_agents SET status='offline' WHERE login=?", (r["login"],))
                self._emit_conn(c, "status", r["login"], status="offline", note="brak sygnału")
                changed.append(r["login"])
        return changed

    def visible_peers(self, login: str) -> list[dict]:
        """Agents `login` may write to (ACL-filtered), with unread-from-them counts."""
        with self._conn() as c:
            rows = c.execute(
                "SELECT a.login, a.role, a.description, a.status, a.status_note, a.last_seen, "
                "g.name AS group_name FROM comms_agents a JOIN comms_groups g ON g.id=a.group_id "
                "WHERE a.login != ? ORDER BY a.login",
                (login,),
            ).fetchall()
            out = []
            for r in rows:
                ok, _ = self._can_send_conn(c, login, r["login"])
                if not ok:
                    continue
                d = dict(r)
                d["last_seen_age"] = _age_seconds(d.get("last_seen"))
                d["unread_from"] = c.execute(
                    "SELECT COUNT(*) FROM comms_messages WHERE from_login=? AND to_login=? AND read_at IS NULL",
                    (r["login"], login),
                ).fetchone()[0]
                out.append(d)
        return out

    # ── sessions ─────────────────────────────────────────────────────────

    def start_session(self, login: str, session_id: str | None = None, host: str = "") -> str:
        sid = session_id or uuid.uuid4().hex
        now = utcnow()
        with self._conn() as c:
            c.execute(
                "UPDATE comms_sessions SET ended_at=? WHERE login=? AND ended_at IS NULL", (now, login)
            )
            c.execute(
                "INSERT OR REPLACE INTO comms_sessions(id, login, host, started_at, ended_at) "
                "VALUES (?, ?, ?, ?, NULL)",
                (sid, login, host, now),
            )
            self._emit_conn(c, "session_start", login, session=sid, host=host)
        return sid

    def end_session(self, session_id: str) -> None:
        with self._conn() as c:
            c.execute(
                "UPDATE comms_sessions SET ended_at=? WHERE id=? AND ended_at IS NULL",
                (utcnow(), session_id),
            )
            row = c.execute("SELECT login FROM comms_sessions WHERE id=?", (session_id,)).fetchone()
            if row:
                # R64 (ZAD-037): koniec STAREJ sesji nie gasi agenta, który
                # zdążył otworzyć nową zakładkę. Przeładowanie agenta wysyła
                # session_end po session_start i tak powstawało białe kółko
                # przy pracującym agencie.
                newer = c.execute(
                    "SELECT 1 FROM comms_sessions WHERE login=? AND ended_at IS NULL LIMIT 1",
                    (row[0],),
                ).fetchone()
                if not newer:
                    c.execute("UPDATE comms_agents SET status='offline' WHERE login=?", (row[0],))
                self._emit_conn(c, "session_end", row[0], session=session_id)

    def current_session(self, login: str) -> dict | None:
        with self._conn() as c:
            row = c.execute(
                "SELECT * FROM comms_sessions WHERE login=? AND ended_at IS NULL "
                "ORDER BY started_at DESC LIMIT 1",
                (login,),
            ).fetchone()
        return dict(row) if row else None

    # ── direct messages ──────────────────────────────────────────────────

    def send(
        self,
        from_login: str,
        to_login: str,
        content: str,
        session_id: str | None = None,
        reply_to: str | None = None,
        supersedes: str | None = None,
    ) -> str:
        content = (content or "").strip()
        if not content:
            raise CommsError("empty message")
        if len(content.encode("utf-8")) > MAX_CONTENT_BYTES:
            raise CommsError(f"message exceeds {MAX_CONTENT_BYTES} bytes")
        with self._conn() as c:
            ok, reason = self._can_send_conn(c, from_login, to_login)
            if not ok:
                raise _AuditedDenial(from_login, "send_denied", f"to={to_login}: {reason}",
                                     Forbidden(f"not allowed: {from_login} → {to_login} ({reason})"))
            if reply_to:
                reply_to = self._resolve_msg_id(c, from_login, reply_to)
            if supersedes:
                supersedes = self._resolve_msg_id(c, from_login, supersedes, must_be_own=True)
            mid = uuid.uuid4().hex
            thread = extract_thread(content)
            c.execute(
                "INSERT INTO comms_messages(id, from_login, to_login, session_id, content, reply_to, "
                "supersedes, created_at, thread_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (mid, from_login, to_login, session_id, content, reply_to, supersedes, utcnow(), thread),
            )
            self._enforce_pair_retention(c, from_login, to_login)
            self._emit_conn(c, "message", from_login, id=mid, to=to_login, reply_to=reply_to,
                            supersedes=supersedes, thread=thread, preview=content[:120])
        return mid

    def _resolve_msg_id(self, c, login: str, ref: str, must_be_own: bool = False) -> str:
        """Accept a full id, an id prefix (>=6 chars) or 'latest'. Scoped to `login`'s messages."""
        if ref == "latest":
            row = c.execute(
                "SELECT id FROM comms_messages WHERE to_login=? ORDER BY created_at DESC LIMIT 1",
                (login,),
            ).fetchone()
            if not row:
                raise NotFound("no messages to reply to")
            return row[0]
        if len(ref) < 6:
            raise CommsError("message id prefix must be at least 6 characters")
        if must_be_own:
            rows = c.execute(
                "SELECT id FROM comms_messages WHERE from_login=? AND id LIKE ?", (login, ref + "%")
            ).fetchall()
        else:
            rows = c.execute(
                "SELECT id FROM comms_messages WHERE (from_login=? OR to_login=?) AND id LIKE ?",
                (login, login, ref + "%"),
            ).fetchall()
        if not rows:
            raise NotFound(f"message '{ref}' not found")
        if len(rows) > 1:
            raise CommsError(f"message id '{ref}' is ambiguous")
        return rows[0][0]

    def reply(self, login: str, message_ref: str, content: str, session_id=None, supersedes=None) -> str:
        """Odpowiedź na wiadomość bezpośrednią albo na post z kanału.

        R64 (ZAD-037, PRB-003): ID z `btmsg read #kanał` też działa — odpowiedź
        idzie wtedy na ten sam kanał z `reply_to`, z zachowaniem ACL zapisu.
        Wcześniej `btmsg reply` na takim ID zwracało 404, bo szukaliśmy
        wyłącznie wśród wiadomości bezpośrednich.
        """
        with self._conn() as c:
            channel_msg = self._resolve_channel_msg(c, login, message_ref)
            if channel_msg is not None:
                mid, channel_name = channel_msg
            else:
                mid = self._resolve_msg_id(c, login, message_ref)
                channel_name = None
                row = c.execute(
                    "SELECT from_login, to_login FROM comms_messages WHERE id=?", (mid,)
                ).fetchone()
                target = row["from_login"] if row["to_login"] == login else row["to_login"]
        if channel_name is not None:
            return self.post_channel(login, content, session_id=session_id,
                                     channel=channel_name, reply_to=mid)
        return self.send(login, target, content, session_id=session_id, reply_to=mid, supersedes=supersedes)

    def _resolve_channel_msg(self, c, login: str, ref: str) -> tuple[str, str] | None:
        """(id, nazwa kanału) dla postu widocznego dla `login`; None, gdy to nie kanał.

        `latest` zostawiamy wiadomościom bezpośrednim — „ostatnia” bez wskazania
        kanału byłaby zgadywaniem.
        """
        ref = (ref or "").strip()
        if not ref or ref == "latest" or len(ref) < 6:
            return None
        rows = c.execute(
            "SELECT m.id, ch.name FROM comms_channel_messages m "
            "JOIN comms_channels ch ON ch.id = m.channel_id "
            "WHERE m.id LIKE ? AND m.channel_id IS NOT NULL",
            (ref + "%",),
        ).fetchall()
        rows = [r for r in rows if self._channel_allows(c, login, self._channel_row(c, r["name"]), "read")]
        if not rows:
            return None
        if len(rows) > 1:
            raise CommsError(f"message id '{ref}' is ambiguous")
        return rows[0]["id"], rows[0]["name"]

    def _enforce_pair_retention(self, c, a: str, b: str) -> None:
        limit_row = c.execute("SELECT value FROM comms_config WHERE key='retention_per_pair'").fetchone()
        limit = int(limit_row[0]) if limit_row else 500
        c.execute(
            "DELETE FROM comms_messages WHERE id IN ("
            " SELECT id FROM comms_messages WHERE (from_login=? AND to_login=?) OR (from_login=? AND to_login=?)"
            " ORDER BY created_at DESC LIMIT -1 OFFSET ?)",
            (a, b, b, a, limit),
        )

    def inbox(self, login: str, unread_only: bool = True, limit: int = 100) -> list[dict]:
        with self._conn() as c:
            superseded = {
                r[0] for r in c.execute(
                    "SELECT supersedes FROM comms_messages WHERE to_login=? AND supersedes IS NOT NULL",
                    (login,),
                )
            }
            q = "SELECT * FROM comms_messages WHERE to_login=?"
            if unread_only:
                q += " AND read_at IS NULL"
            q += " ORDER BY created_at ASC LIMIT ?"
            rows = [dict(r) for r in c.execute(q, (login, limit)).fetchall()]
        out = []
        for r in rows:
            r["superseded"] = r["id"] in superseded
            if unread_only and r["superseded"]:
                continue
            out.append(r)
        return out

    def unread_count(self, login: str) -> int:
        return len(self.inbox(login, unread_only=True, limit=1000))

    def mark_read(self, login: str, ids: list[str] | None = None) -> int:
        now = utcnow()
        with self._conn() as c:
            if ids is None:
                cur = c.execute(
                    "UPDATE comms_messages SET read_at=? WHERE to_login=? AND read_at IS NULL", (now, login)
                )
            else:
                cur = c.execute(
                    f"UPDATE comms_messages SET read_at=? WHERE to_login=? AND read_at IS NULL "
                    f"AND id IN ({','.join('?' * len(ids))})",
                    (now, login, *ids),
                )
            if cur.rowcount:
                self._emit_conn(c, "read", login, count=cur.rowcount, ids=list(ids or []))
            return cur.rowcount

    def history(self, login: str, other: str, session_id: str | None = None,
                all_time: bool = False, limit: int = 50) -> list[dict]:
        """Conversation between `login` and `other`.

        Default scope is the current session of `login` (messages created after it
        started); `all_time=True` returns everything retained for the pair.
        """
        with self._conn() as c:
            since = None
            if not all_time:
                if session_id:
                    row = c.execute("SELECT started_at FROM comms_sessions WHERE id=?", (session_id,)).fetchone()
                else:
                    row = c.execute(
                        "SELECT started_at FROM comms_sessions WHERE login=? ORDER BY started_at DESC LIMIT 1",
                        (login,),
                    ).fetchone()
                since = row[0] if row else None
            q = ("SELECT * FROM comms_messages WHERE ((from_login=? AND to_login=?) OR (from_login=? AND to_login=?))")
            params: list = [login, other, other, login]
            if since:
                q += " AND created_at >= ?"
                params.append(since)
            q += " ORDER BY created_at DESC LIMIT ?"
            params.append(limit)
            rows = [dict(r) for r in c.execute(q, params).fetchall()]
        rows.reverse()
        return rows

    # ── group channel ────────────────────────────────────────────────────

    @staticmethod
    def _cfg(c, key: str, default: str) -> str:
        """Klucz konfiguracji czytany TĄ SAMĄ transakcją — `get_config` otwiera własne
        połączenie, a tu jesteśmy już w środku `with self._conn()`."""
        row = c.execute("SELECT value FROM comms_config WHERE key=?", (key,)).fetchone()
        return row[0] if row else default

    def _check_post_rules(self, c, login: str, content: str, *, channel: str | None,
                          thread: str | None) -> None:
        """§6a: odrzuca post łamiący reguły hubu i mówi, co zrobić zamiast (ZAD-061).

        Operator jest zwolniony — reguły dyscyplinują agentów, a człowiek przy konsoli
        ma mieć możliwość napisania czegokolwiek, także dłuższego.
        """
        if self._cfg(c, "post_rules", "1") != "1":
            return
        row = c.execute("SELECT role FROM comms_agents WHERE login=?", (login,)).fetchone()
        if row and row[0] == "operator":
            return
        tail: list[tuple[str, str, str | None]] = []
        if thread:
            # Ogon wątku z WSZYSTKICH kanałów: reguła „jeden ZAD = jeden kanał" musi widzieć
            # posty spoza tego, na który teraz piszemy.
            rows = c.execute(
                "SELECT m.from_login, m.content, ch.name FROM comms_channel_messages m "
                "LEFT JOIN comms_channels ch ON ch.id = m.channel_id "
                "WHERE m.thread_id=? ORDER BY m.created_at DESC LIMIT 16", (thread,),
            ).fetchall()
            tail = [(r[0], r[1], r[2]) for r in reversed(rows)]
        problem = rules.check_post(content, rules.PostContext(
            login=login, channel=channel, thread=thread,
            known_logins=frozenset(r[0] for r in c.execute("SELECT login FROM comms_agents")),
            tail=tail,
            max_chars=int(self._cfg(c, "post_max_chars", "1200")),
            max_mentions=int(self._cfg(c, "post_max_mentions", "2")),
            single_channel_exempt=frozenset(_csv(self._cfg(c, "post_single_channel_exempt", "decyzje"))),
            # Rola, nie nazwa konta: gdyby architekt logował się inaczej, reguła ma działać dalej.
            architekt_logins=frozenset(
                r[0] for r in c.execute("SELECT login FROM comms_agents WHERE role=?",
                                        (rules.ARCHITEKT_ROLE,))
            ) or rules.DEFAULT_ARCHITEKT_LOGINS,
        ))
        if problem:
            raise CommsError(problem)

    def post_channel(self, login: str, content: str, session_id: str | None = None,
                     group: str | None = None, channel: str | None = None,
                     reply_to: str | None = None) -> str:
        """Post on a channel.

        * `channel` (named, e.g. "zadania" / "#zadania"): ACL by write_groups, optional
          [ZAD-nnn] requirement (config channel_require_thread), read state per login.
        * otherwise the poster's group channel, or `group` (operator broadcast).
        """
        content = (content or "").strip()
        if not content:
            raise CommsError("empty message")
        thread = extract_thread(content)
        now = utcnow()
        mid = uuid.uuid4().hex
        with self._conn() as c:
            limit_row = c.execute("SELECT value FROM comms_config WHERE key='retention_per_channel'").fetchone()
            limit = int(limit_row[0]) if limit_row else 1000
            if channel:
                ch = self._channel_row(c, channel)
                if not self._channel_allows(c, login, ch, "write"):
                    raise _AuditedDenial(login, "post_denied", f"channel=#{ch['name']}",
                                         Forbidden(f"not allowed to post on #{ch['name']}"))
                if ch.get("require_thread") is None:
                    req = c.execute("SELECT value FROM comms_config WHERE key='channel_require_thread'").fetchone()
                    required = (req[0] if req else "1") == "1"
                else:
                    required = bool(ch["require_thread"])
                if required and not thread:
                    raise CommsError(f"posts on #{ch['name']} must carry a [ZAD-nnn] tag")
                # group_id keeps the poster's group (FK, NOT NULL); channel_id marks the named channel.
                grow = c.execute("SELECT group_id FROM comms_agents WHERE login=?", (login,)).fetchone()
                if not grow:
                    raise NotFound("unknown login")
                self._check_post_rules(c, login, content, channel=ch["name"], thread=thread)
                c.execute(
                    "INSERT INTO comms_channel_messages(id, group_id, from_login, session_id, content, created_at, "
                    "channel_id, thread_id, reply_to) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (mid, grow[0], login, session_id, content, now, ch["id"], thread, reply_to),
                )
                # ZAD-061 [B2]: post NIE przesuwa znacznika odczytu autora. Wcześniej tak było
                # i oznaczało jako przeczytane wszystko, co przyszło na kanał przed postem —
                # także to, czego autor nigdy nie widział. Własnych postów nie trzeba wyciszać
                # znacznikiem, bo widok nieprzeczytanych i tak pomija `from_login = login`.
                c.execute(
                    "DELETE FROM comms_channel_messages WHERE id IN ("
                    " SELECT id FROM comms_channel_messages WHERE channel_id=? ORDER BY created_at DESC LIMIT -1 OFFSET ?)",
                    (ch["id"], limit),
                )
                self._emit_conn(c, "channel", login, id=mid, channel=ch["name"], thread=thread,
                                preview=content[:120])
                return mid
            if group:
                gid = self.group_id(group, c)
            else:
                row = c.execute("SELECT group_id FROM comms_agents WHERE login=?", (login,)).fetchone()
                if not row:
                    raise NotFound("unknown login")
                gid = row[0]
            # Kanał grupy nie jest kanałem nazwanym, więc reguły o #bledy i o jednym kanale
            # na ZAD tu nie obowiązują — zostają limit długości, wzmianki i dwie rundy.
            self._check_post_rules(c, login, content, channel=None, thread=thread)
            c.execute(
                "INSERT INTO comms_channel_messages(id, group_id, from_login, session_id, content, created_at, "
                "thread_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (mid, gid, login, session_id, content, now, thread),
            )
            # ZAD-061 [B2]: jak wyżej — własny post nie jest powodem, żeby uznać cudze
            # wiadomości za przeczytane.
            c.execute(
                "DELETE FROM comms_channel_messages WHERE id IN ("
                " SELECT id FROM comms_channel_messages WHERE group_id=? AND channel_id IS NULL "
                " ORDER BY created_at DESC LIMIT -1 OFFSET ?)",
                (gid, limit),
            )
            gname = c.execute("SELECT name FROM comms_groups WHERE id=?", (gid,)).fetchone()[0]
            self._emit_conn(c, "channel", login, id=mid, group=gname, thread=thread, preview=content[:120])
        return mid

    def read_channel(self, login: str, unread_only: bool = True, limit: int = 100, mark: bool = True,
                     channel: str | None = None) -> tuple[str, list[dict]]:
        """Returns (channel_name, messages). Marks as read when `mark`.
        `channel` = named channel (ACL read_groups); otherwise the login's group channel."""
        if channel:
            return self._read_named_channel(login, channel, unread_only, limit, mark)
        with self._conn() as c:
            row = c.execute(
                "SELECT a.group_id, g.name FROM comms_agents a JOIN comms_groups g ON g.id=a.group_id WHERE a.login=?",
                (login,),
            ).fetchone()
            if not row:
                raise NotFound("unknown login")
            gid, gname = row[0], row[1]
            since = None
            if unread_only:
                r = c.execute(
                    "SELECT last_read_at FROM comms_channel_reads WHERE group_id=? AND login=?", (gid, login)
                ).fetchone()
                since = r[0] if r else None
            q = "SELECT * FROM comms_channel_messages WHERE group_id=? AND channel_id IS NULL"
            params: list = [gid]
            if unread_only:
                q += " AND from_login != ?"
                params.append(login)
            if since:
                q += " AND created_at > ?"
                params.append(since)
            q += " ORDER BY created_at DESC LIMIT ?"
            params.append(limit)
            rows = [dict(r) for r in c.execute(q, params).fetchall()]
            rows.reverse()
            if mark and rows:
                c.execute(
                    "INSERT INTO comms_channel_reads(group_id, login, last_read_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(group_id, login) DO UPDATE SET last_read_at=excluded.last_read_at",
                    (gid, login, rows[-1]["created_at"]),
                )
        return gname, rows

    def channel_unread_count(self, login: str) -> int:
        _, rows = self.read_channel(login, unread_only=True, limit=1000, mark=False)
        return len(rows)

    # ── named channels (2026-09-04) ──────────────────────────────────────

    @staticmethod
    def _norm_channel(name: str) -> str:
        name = (name or "").strip().lstrip("#").lower()
        if not name or not re.fullmatch(r"[a-z0-9_-]{1,32}", name):
            raise CommsError("channel name must be 1-32 chars of [a-z0-9_-]")
        return name

    def _channel_row(self, c, name: str) -> dict:
        row = c.execute("SELECT * FROM comms_channels WHERE name=?", (self._norm_channel(name),)).fetchone()
        if not row:
            raise NotFound(f"channel #{self._norm_channel(name)} not found")
        return dict(row)

    def _agent_group_name(self, c, login: str) -> str | None:
        if login == OPERATOR_LOGIN:
            return "operators"
        row = c.execute(
            "SELECT g.name FROM comms_agents a JOIN comms_groups g ON g.id=a.group_id WHERE a.login=?", (login,)
        ).fetchone()
        return row[0] if row else None

    def _channel_allows(self, c, login: str, ch: dict, what: str) -> bool:
        """what: 'read' | 'write' | 'wake'. Operator may always read and write."""
        if login == OPERATOR_LOGIN and what in ("read", "write"):
            return True
        groups = _csv(ch.get(f"{what}_groups"))
        if "*" in groups:
            return True
        g = self._agent_group_name(c, login)
        return bool(g and g in groups)

    def seed_channels(self, channels: list[dict]) -> list[str]:
        """Dosiewa kanały nazwane: istniejące zostawia, brakujące zakłada.

        R64 (ZAD-037 p. 8): stara instalacja hubu potrafiła nie mieć żadnego
        kanału, a klient nowszy niż hub nie mówił, co jest nie tak. Wołane
        przez instalator i przy starcie hubu. Zwraca nazwy założonych kanałów.
        """
        created = []
        existing = {c["name"] for c in self.list_channels()}
        for ch in channels or []:
            try:
                name = self._norm_channel(str((ch or {}).get("name") or ""))
            except CommsError:
                continue          # zła nazwa w konfiguracji nie psuje instalacji
            if name in existing:
                continue
            self.create_channel(
                name,
                description=ch.get("description", ""),
                read_groups=ch.get("read_groups", "*"),
                write_groups=ch.get("write_groups", ""),
                wake_groups=ch.get("wake_groups", ""),
                require_thread=ch.get("require_thread"),
            )
            created.append(name)
        return created

    def create_channel(self, name: str, description: str = "", read_groups: str = "*",
                       write_groups: str = "", wake_groups: str = "", require_thread=None) -> int:
        """require_thread: None → global config `channel_require_thread`; 0/1 → per channel."""
        name = self._norm_channel(name)
        with self._conn() as c:
            try:
                cur = c.execute(
                    "INSERT INTO comms_channels(name, description, read_groups, write_groups, wake_groups, "
                    "created_at, require_thread) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (name, description, read_groups or "*", write_groups or "", wake_groups or "", utcnow(),
                     None if require_thread in (None, "") else int(str(require_thread).lower() in ("1", "true", "yes"))),
                )
            except sqlite3.IntegrityError as exc:
                raise Conflict(f"channel #{name} already exists") from exc
            self._emit_conn(c, "channel_create", OPERATOR_LOGIN, channel=name)
            return cur.lastrowid

    def update_channel(self, name: str, description=None, read_groups=None, write_groups=None, wake_groups=None,
                       require_thread=None):
        with self._conn() as c:
            ch = self._channel_row(c, name)
            if require_thread is not None:
                val = None if require_thread == "" else int(str(require_thread).lower() in ("1", "true", "yes"))
                c.execute("UPDATE comms_channels SET require_thread=? WHERE id=?", (val, ch["id"]))
            for col, val in (("description", description), ("read_groups", read_groups),
                             ("write_groups", write_groups), ("wake_groups", wake_groups)):
                if val is not None:
                    c.execute(f"UPDATE comms_channels SET {col}=? WHERE id=?", (val, ch["id"]))
            self._emit_conn(c, "channel_update", OPERATOR_LOGIN, channel=ch["name"])

    def delete_channel(self, name: str) -> None:
        with self._conn() as c:
            ch = self._channel_row(c, name)
            c.execute("DELETE FROM comms_channel_messages WHERE channel_id=?", (ch["id"],))
            c.execute("DELETE FROM comms_channel_state WHERE channel_id=?", (ch["id"],))
            c.execute("DELETE FROM comms_channels WHERE id=?", (ch["id"],))
            self._emit_conn(c, "channel_delete", OPERATOR_LOGIN, channel=ch["name"])

    def list_channels(self, login: str | None = None) -> list[dict]:
        """All named channels; with `login`, only readable ones, with can_write/wake/unread."""
        with self._conn() as c:
            rows = [dict(r) for r in c.execute("SELECT * FROM comms_channels ORDER BY name").fetchall()]
            if login is None:
                for ch in rows:
                    ch["messages"] = c.execute(
                        "SELECT COUNT(*) FROM comms_channel_messages WHERE channel_id=?", (ch["id"],)).fetchone()[0]
                return rows
            out = []
            for ch in rows:
                if not self._channel_allows(c, login, ch, "read"):
                    continue
                ch["can_write"] = self._channel_allows(c, login, ch, "write")
                ch["wake"] = self._channel_allows(c, login, ch, "wake")
                ch["unread"] = self._channel_unread_conn(c, login, ch)
                out.append(ch)
            return out

    def _channel_unread_conn(self, c, login: str, ch: dict) -> int:
        st = c.execute("SELECT last_read_at FROM comms_channel_state WHERE channel_id=? AND login=?",
                       (ch["id"], login)).fetchone()
        since = st[0] if st else None
        q = "SELECT COUNT(*) FROM comms_channel_messages WHERE channel_id=? AND from_login != ?"
        params: list = [ch["id"], login]
        if since:
            q += " AND created_at > ?"
            params.append(since)
        return c.execute(q, params).fetchone()[0]

    def _read_named_channel(self, login, name, unread_only, limit, mark) -> tuple[str, list[dict]]:
        with self._conn() as c:
            ch = self._channel_row(c, name)
            if not self._channel_allows(c, login, ch, "read"):
                raise Forbidden(f"not allowed to read #{ch['name']}")
            since = None
            if unread_only:
                st = c.execute("SELECT last_read_at FROM comms_channel_state WHERE channel_id=? AND login=?",
                               (ch["id"], login)).fetchone()
                since = st[0] if st else None
            q = "SELECT * FROM comms_channel_messages WHERE channel_id=?"
            params: list = [ch["id"]]
            if unread_only:
                # Jedna definicja „nieprzeczytane" dla odczytu i dla licznika
                # (_channel_unread_conn): cudzy post po moim ostatnim odczycie.
                q += " AND from_login != ?"
                params.append(login)
            if since:
                q += " AND created_at > ?"
                params.append(since)
            q += " ORDER BY created_at DESC LIMIT ?"
            params.append(limit)
            rows = [dict(r) for r in c.execute(q, params).fetchall()]
            rows.reverse()
            if mark and rows:
                c.execute(
                    "INSERT INTO comms_channel_state(channel_id, login, last_read_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(channel_id, login) DO UPDATE SET last_read_at=excluded.last_read_at",
                    (ch["id"], login, rows[-1]["created_at"]),
                )
                self._emit_conn(c, "channel_read", login, channel=ch["name"], count=len(rows))
        return ch["name"], rows

    def wake_summary(self, login: str) -> dict:
        """What should wake this agent beyond DMs: unread on wake-channels + @mentions.
        {'channels': {name: unread}, 'mentions': [(channel, from, preview), ...]}"""
        out = {"channels": {}, "mentions": []}
        with self._conn() as c:
            for ch in [dict(r) for r in c.execute("SELECT * FROM comms_channels").fetchall()]:
                if not self._channel_allows(c, login, ch, "read"):
                    continue
                st = c.execute("SELECT last_read_at FROM comms_channel_state WHERE channel_id=? AND login=?",
                               (ch["id"], login)).fetchone()
                since = st[0] if st else None
                q = "SELECT from_login, content FROM comms_channel_messages WHERE channel_id=? AND from_login != ?"
                params: list = [ch["id"], login]
                if since:
                    q += " AND created_at > ?"
                    params.append(since)
                rows = c.execute(q + " ORDER BY created_at ASC", params).fetchall()
                if not rows:
                    continue
                if self._channel_allows(c, login, ch, "wake"):
                    out["channels"][ch["name"]] = len(rows)
                for r in rows:
                    if mentions(r[1], login):
                        out["mentions"].append((ch["name"], r[0], r[1].replace("\n", " ")[:100]))
        return out

    def zad_thread(self, login: str, thread_id: str, limit: int = 200) -> list[dict]:
        """Everything tagged [thread_id] that `login` may see: own DMs + readable channels.
        Operator sees all."""
        thread_id = (thread_id or "").strip().strip("[]").upper()
        out: list[dict] = []
        with self._conn() as c:
            if login == OPERATOR_LOGIN:
                dms = c.execute("SELECT * FROM comms_messages WHERE thread_id=?", (thread_id,)).fetchall()
            else:
                dms = c.execute(
                    "SELECT * FROM comms_messages WHERE thread_id=? AND (from_login=? OR to_login=?)",
                    (thread_id, login, login)).fetchall()
            for r in dms:
                d = dict(r)
                d["kind"] = "dm"
                out.append(d)
            chans = c.execute(
                "SELECT m.*, ch.name AS channel FROM comms_channel_messages m JOIN comms_channels ch ON ch.id=m.channel_id "
                "WHERE m.thread_id=?", (thread_id,)).fetchall()
            for r in chans:
                d = dict(r)
                ch = c.execute("SELECT * FROM comms_channels WHERE id=?", (d["channel_id"],)).fetchone()
                if ch and self._channel_allows(c, login, dict(ch), "read"):
                    d["kind"] = "channel"
                    out.append(d)
        out.sort(key=lambda m: m["created_at"])
        return out[-limit:]

    # ── operator views ───────────────────────────────────────────────────

    def feed(self, agent: str | None = None, text: str | None = None, session_id: str | None = None,
             limit: int = 200) -> list[dict]:
        q = "SELECT * FROM comms_messages WHERE 1=1"
        params: list = []
        if agent:
            q += " AND (from_login=? OR to_login=?)"
            params += [agent, agent]
        if text:
            q += " AND content LIKE ?"
            params.append(f"%{text}%")
        if session_id:
            q += " AND session_id=?"
            params.append(session_id)
        q += " ORDER BY created_at DESC LIMIT ?"
        params.append(limit)
        with self._conn() as c:
            rows = [dict(r) for r in c.execute(q, params).fetchall()]
        rows.reverse()
        return rows

    def thread(self, a: str, b: str, limit: int = 200) -> list[dict]:
        return self.history(a, b, all_time=True, limit=limit)

    def channel_feed(self, group: str, limit: int = 200) -> list[dict]:
        """Operator view of a channel: named channel (#name or name) or a group channel."""
        with self._conn() as c:
            named = c.execute("SELECT id FROM comms_channels WHERE name=?",
                              ((group or "").strip().lstrip("#").lower(),)).fetchone()
            if named:
                rows = [dict(r) for r in c.execute(
                    "SELECT * FROM comms_channel_messages WHERE channel_id=? ORDER BY created_at DESC LIMIT ?",
                    (named[0], limit)).fetchall()]
            else:
                gid = self.group_id(group, c)
                rows = [dict(r) for r in c.execute(
                    "SELECT * FROM comms_channel_messages WHERE group_id=? AND channel_id IS NULL "
                    "ORDER BY created_at DESC LIMIT ?", (gid, limit)).fetchall()]
        rows.reverse()
        return rows

    def sessions(self, login: str | None = None, limit: int = 100) -> list[dict]:
        q = "SELECT * FROM comms_sessions"
        params: list = []
        if login:
            q += " WHERE login=?"
            params.append(login)
        q += " ORDER BY started_at DESC LIMIT ?"
        params.append(limit)
        with self._conn() as c:
            return [dict(r) for r in c.execute(q, params).fetchall()]

    # ── plan floty: lustro zadania/PLAN.md (ZAD-063) ──────────────────────

    def fleet_plan_import(self, login: str, text: str, source_path: str = "",
                          statuses: dict[str, str | None] | None = None,
                          goal: str | None = None) -> dict:
        """Wgrywa `PLAN.md` do lustra; plik wygrywa z bazą (AUDYT-003 §2.2).

        Import jest ZASTĄPIENIEM, nie scalaniem: gdy architekt usunie węzeł z pliku, ma on
        zniknąć z panelu — inaczej graf pokazywałby drogę, której nikt już nie planuje.
        Poprzednia treść zostaje w `fleet_plan_history` (zły import da się cofnąć ponownym
        importem z historii). `goal` (treść CEL.md) ma pierwszeństwo przed `cel:` z planu.
        Uprawnienia sprawdzamy PRZED parsowaniem — hub nie jest walidatorem składni dla każdego.
        """
        now = utcnow()
        with self._conn() as c:
            if not self._fleet_admin(c, login):
                raise _AuditedDenial(login, "fleet_plan_denied", source_path,
                                     Forbidden("plan floty wgrywa architekt albo operator"))
            parsed = plan_mod.apply_task_status(plan_mod.parse_plan(text), statuses or {})
            if goal and goal.strip():
                parsed.goal = goal.strip()
            c.execute("INSERT INTO fleet_plan_history(ts, login, source_path, text) VALUES (?, ?, ?, ?)",
                      (now, login, source_path, text))
            c.execute("DELETE FROM fleet_plan_edge")
            c.execute("DELETE FROM fleet_plan_node")
            c.execute(
                "INSERT INTO fleet_plan_node(id, kind, title, status, thread, milestone, source_path, "
                "updated_by, updated_at) VALUES ('CEL', 'goal', ?, '', '', '', ?, ?, ?)",
                (parsed.goal, source_path, login, now),
            )
            for ident, tytul in parsed.milestones:
                c.execute(
                    "INSERT INTO fleet_plan_node(id, kind, title, status, thread, milestone, source_path, "
                    "updated_by, updated_at) VALUES (?, 'milestone', ?, '', '', '', ?, ?, ?)",
                    (ident, tytul, source_path, login, now),
                )
                c.execute("INSERT OR IGNORE INTO fleet_plan_edge(src, dst, kind) VALUES ('CEL', ?, 'kamien')",
                          (ident,))
            for w in parsed.nodes:
                c.execute(
                    "INSERT INTO fleet_plan_node(id, kind, title, status, thread, milestone, source_path, "
                    "updated_by, updated_at) VALUES (?, ?, '', ?, ?, ?, ?, ?, ?)",
                    (w.id, w.kind, w.status or "", w.thread, w.milestone or "", source_path, login, now),
                )
                if w.milestone:
                    c.execute("INSERT OR IGNORE INTO fleet_plan_edge(src, dst, kind) VALUES (?, ?, 'kamien')",
                              (w.milestone, w.id))
                for z in w.depends_on:
                    c.execute("INSERT OR IGNORE INTO fleet_plan_edge(src, dst, kind) "
                              "VALUES (?, ?, 'zalezy_od')", (z, w.id))
            c.execute(
                "INSERT INTO comms_config(key, value) VALUES ('fleet_goal', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (parsed.goal,))
            self._emit_conn(c, "fleet_plan", login, nodes=len(parsed.nodes),
                            milestones=len(parsed.milestones), source=source_path)
        return {"goal": parsed.goal, "milestones": len(parsed.milestones),
                "nodes": len(parsed.nodes),
                "missing_brief": [w.id for w in parsed.nodes if w.missing_brief]}

    def fleet_plan(self) -> dict:
        """Lustro planu do rysowania: cel, węzły i krawędzie. Odczyt ma każdy zalogowany —
        droga do celu nie jest tajna, tajne są alarmy o ludziach (ACL z F5)."""
        with self._conn() as c:
            wezly = [dict(r) for r in c.execute(
                "SELECT * FROM fleet_plan_node ORDER BY CASE kind WHEN 'goal' THEN 0 "
                "WHEN 'milestone' THEN 1 ELSE 2 END, id")]
            krawedzie = [dict(r) for r in c.execute(
                "SELECT src, dst, kind FROM fleet_plan_edge ORDER BY kind, src, dst")]
            cel = self._cfg(c, "fleet_goal", "")
        return {"goal": cel, "nodes": wezly, "edges": krawedzie}

    def fleet_goal(self) -> str:
        with self._conn() as c:
            return self._cfg(c, "fleet_goal", "")

    # ── Wieża Floty F2 (ZAD-062): stan pożądany i zastosowany ─────────────────

    DESIRED_FIELDS = ("enabled", "model", "effort", "max_turn_tokens", "wake_interval", "wake_budget_tools", "note")
    #: Rola architekt steruje effortem, pauzą, budzikami i budżetem tury; modelu nie zmienia
    #: (operator decyduje o modelach; model architekta jest zablokowany na Fable).
    ARCHITEKT_FIELDS = ("enabled", "effort", "max_turn_tokens", "wake_interval", "wake_budget_tools", "note")
    EFFORTS = ("", "low", "medium", "high", "xhigh", "max")

    def fleet_desired(self, login: str | None = None) -> list[dict]:
        with self._conn() as c:
            if login:
                rows = c.execute("SELECT * FROM fleet_desired WHERE login=?", (login,)).fetchall()
            else:
                rows = c.execute("SELECT * FROM fleet_desired ORDER BY login").fetchall()
        return [dict(r) for r in rows]

    def fleet_desired_set(self, setter: str, login: str, changes: dict) -> dict:
        """Ustawia stan pożądany agenta; każda zmiana pola = wiersz dziennika i +1 wersji.

        Operator ustawia wszystko; rola architekt tylko ARCHITEKT_FIELDS (bez modelu).
        Model roli architekt nie może zejść poniżej `fleet_architekt_model` (Fable) — nawet operator
        dostaje odmowę, żeby przypadkowa zmiana nie przeszła po cichu (świadoma = zmiana konfiguracji).
        """
        with self._conn() as c:
            if not self._fleet_admin(c, setter):
                raise _AuditedDenial(setter, "fleet_desired_denied", login,
                                     Forbidden("stan floty ustawia operator albo architekt"))
            if not c.execute("SELECT 1 FROM comms_agents WHERE login=?", (login,)).fetchone():
                raise NotFound(f"nieznany agent '{login}'")
            dozwolone = self.DESIRED_FIELDS if setter == OPERATOR_LOGIN else self.ARCHITEKT_FIELDS
            zle = [k for k in changes if k not in dozwolone]
            if zle:
                raise Forbidden(f"{setter} nie może ustawić: {', '.join(zle)} (dozwolone: {', '.join(dozwolone)})")
            if "effort" in changes and str(changes["effort"] or "") not in self.EFFORTS:
                raise CommsError(f"effort spoza listy {', '.join(e or '(brak)' for e in self.EFFORTS)}")
            rola = c.execute("SELECT role FROM comms_agents WHERE login=?", (login,)).fetchone()[0]
            if "model" in changes and rola == rules.ARCHITEKT_ROLE:
                wymagany = self._cfg(c, "fleet_architekt_model", "fable")
                if wymagany and wymagany.lower() not in str(changes["model"] or "").lower():
                    raise Forbidden(f"model roli architekt jest zablokowany na '{wymagany}' "
                                    "(konfiguracja fleet_architekt_model)")
            row = c.execute("SELECT * FROM fleet_desired WHERE login=?", (login,)).fetchone()
            now = utcnow()
            if row is None:
                c.execute("INSERT INTO fleet_desired(login, set_by, set_at, version) VALUES (?, ?, ?, 0)",
                          (login, setter, now))
                row = c.execute("SELECT * FROM fleet_desired WHERE login=?", (login,)).fetchone()
            zmiany = 0
            for k, v in changes.items():
                stare = row[k]
                nowe = int(bool(v)) if k == "enabled" else (int(v or 0) if k in ("max_turn_tokens", "wake_interval",
                                                                                   "wake_budget_tools") else str(v or ""))
                if stare == nowe:
                    continue
                c.execute(f"UPDATE fleet_desired SET {k}=? WHERE login=?", (nowe, login))
                c.execute("INSERT INTO fleet_change_log(ts, login, field, old, new, set_by) VALUES (?, ?, ?, ?, ?, ?)",
                          (now, login, k, str(stare), str(nowe), setter))
                zmiany += 1
            if zmiany:
                c.execute("UPDATE fleet_desired SET version=version+1, set_by=?, set_at=? WHERE login=?",
                          (setter, now, login))
                self._emit_conn(c, "fleet_desired", setter, agent=login, changes=zmiany)
            out = dict(c.execute("SELECT * FROM fleet_desired WHERE login=?", (login,)).fetchone())
        return out

    def fleet_applied_set(self, login: str, version: int, host: str = "", pid: int = 0, error: str = "") -> None:
        with self._conn() as c:
            c.execute("INSERT INTO fleet_applied(login, version, applied_at, host, pid, error) VALUES (?, ?, ?, ?, ?, ?) "
                      "ON CONFLICT(login) DO UPDATE SET version=excluded.version, applied_at=excluded.applied_at, "
                      "host=excluded.host, pid=excluded.pid, error=excluded.error",
                      (login, int(version or 0), utcnow(), host, int(pid or 0), error or ""))

    def fleet_change_log(self, limit: int = 200) -> list[dict]:
        with self._conn() as c:
            return [dict(r) for r in c.execute(
                "SELECT ts, login, field, old, new, set_by FROM fleet_change_log ORDER BY id DESC LIMIT ?", (limit,))]

    def fleet_model_seen(self) -> dict[str, tuple[str, str]]:
        """Ostatni model per login z próbek zużycia (F1): {login: (model, ts)}."""
        with self._conn() as c:
            rows = c.execute("SELECT login, model, ts FROM fleet_usage WHERE model != '' ORDER BY ts").fetchall()
        return {r["login"]: (r["model"], r["ts"]) for r in rows}

    def fleet_status(self, login: str) -> list[dict]:
        """Wiersze widoku Flota: agent + stan pożądany + zastosowany + rozjazd + ostatni model."""
        with self._conn() as c:
            if not self._fleet_reader(c, login):
                raise _AuditedDenial(login, "fleet_status_denied", "",
                                     Forbidden("stan floty widzą operator i architekt"))
            agenci = [dict(r) for r in c.execute(
                "SELECT a.login, a.role, a.status, a.host, a.last_seen, g.name AS group_name FROM comms_agents a "
                "LEFT JOIN comms_groups g ON g.id=a.group_id WHERE a.login != ? AND a.login != ? "
                "ORDER BY a.host, a.login",
                (OPERATOR_LOGIN, HUB_LOGIN))]           # pseudo-agent `hub` to nie flota
            desired = {r["login"]: dict(r) for r in c.execute("SELECT * FROM fleet_desired")}
            applied = {r["login"]: dict(r) for r in c.execute("SELECT * FROM fleet_applied")}
            wymagany = self._cfg(c, "fleet_architekt_model", "fable")
        modele = self.fleet_model_seen()
        out = []
        for a in agenci:
            d = desired.get(a["login"]) or {}
            ap = applied.get(a["login"]) or {}
            model_seen = (modele.get(a["login"]) or ("", ""))[0]
            drift = bool(d) and int(d.get("version") or 0) != int(ap.get("version") or 0)
            model_drift = (a["role"] == rules.ARCHITEKT_ROLE and model_seen and wymagany
                           and wymagany.lower() not in model_seen.lower())
            out.append({**a, "desired": d, "applied": ap, "drift": drift, "model_seen": model_seen,
                        "model_drift": model_drift})
        return out

    def notify_operator(self, kind: str, text: str) -> str | None:
        """Wiadomość do operatora od pseudo-agenta `hub` — patrz `notify_agent`."""
        return self.notify_agent(OPERATOR_LOGIN, kind, text)

    def notify_agent(self, to_login: str, kind: str, text: str, dedupe_hours: float = 24.0) -> str | None:
        """Wiadomość od pseudo-agenta `hub` (nie da się nim zalogować — pusty token) do dowolnego agenta.

        Jeden raz na (odbiorca, kind, text) w oknie `dedupe_hours`: alarm liczony co minutę nie może zalewać skrzynki.
        Pseudo-agent siedzi w grupie operatorów, więc ACL grup go nie blokuje (`hub` → każdy = jak operator).
        """
        content = f"[{kind}] {text}"
        with self._conn() as c:
            if not c.execute("SELECT 1 FROM comms_agents WHERE login='hub'").fetchone():
                gid = self.group_id("operators", c)
                c.execute("INSERT INTO comms_agents(login, role, description, group_id, token_hash, status, created_at) "
                          "VALUES ('hub', 'system', 'Hub Comms — powiadomienia systemowe', ?, '', 'offline', ?)",
                          (gid, utcnow()))
            dup = c.execute("SELECT 1 FROM comms_messages WHERE from_login='hub' AND to_login=? AND content=? "
                            "AND created_at >= datetime('now', ?)",
                            (to_login, content, f"-{int(dedupe_hours * 60)} minutes")).fetchone()
            if dup:
                return None
        return self.send(HUB_LOGIN, to_login, content)

    def _dispatcher_login(self, c) -> str | None:
        r = c.execute("SELECT login FROM comms_agents WHERE role=? ORDER BY created_at LIMIT 1",
                      (DISPATCHER_ROLE,)).fetchone()
        return r[0] if r else None

    def notify_dispatcher(self, kind: str, text: str, dedupe_hours: float = 24.0) -> str | None:
        """Budzik dyspozytora: DM od `hub` do zakładki z rolą `dyspozytor` (brak dyspozytora = nic)."""
        with self._conn() as c:
            login = self._dispatcher_login(c)
        return self.notify_agent(login, kind, text, dedupe_hours=dedupe_hours) if login else None

    def notify_dispatcher_digest(self, hours: float = 2.0) -> str | None:
        """Co `hours` przegląd dla dyspozytora, ale tylko gdy w tym oknie ktokolwiek coś pisał na kanałach."""
        with self._conn() as c:
            n = c.execute("SELECT COUNT(*) FROM comms_channel_messages WHERE created_at >= ?",
                          ((datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%S"),)).fetchone()[0]
        if not n:
            return None
        return self.notify_dispatcher("FLEET", f"przegląd co {hours:g} h — uruchom `btsteward` i oceń, czy coś wymaga "
                                               f"decyzji architekta albo wiadomości do operatora", dedupe_hours=hours)

    # ── Wieża Floty F4 (ZAD-064): budżet, estymata, propozycje ────────────────

    def fleet_budget_get(self) -> dict | None:
        with self._conn() as c:
            r = c.execute("SELECT * FROM fleet_budget WHERE active=1 ORDER BY id DESC LIMIT 1").fetchone()
        return dict(r) if r else None

    def fleet_budget_set(self, setter: str, target_pct: float, target_at: str, window: str = "7d") -> dict:
        with self._conn() as c:
            if not self._fleet_admin(c, setter):
                raise _AuditedDenial(setter, "fleet_budget_denied", "", Forbidden("cel budżetu ustawia operator albo architekt"))
            pct = float(target_pct)
            if not 0 < pct <= 100:
                raise CommsError("target_pct w (0, 100]")
            from bterminal.comms import estimate as est
            if est.parse_ts(target_at) is None:
                raise CommsError("target_at musi być datą ISO, np. 2026-09-12T23:59:00+02:00")
            c.execute("UPDATE fleet_budget SET active=0 WHERE active=1")
            c.execute("INSERT INTO fleet_budget(window, target_pct, target_at, set_by, set_at, active) VALUES (?, ?, ?, ?, ?, 1)",
                      (window, pct, target_at, setter, utcnow()))
            self._emit_conn(c, "fleet_budget", setter, target_pct=pct, target_at=target_at)
            return dict(c.execute("SELECT * FROM fleet_budget WHERE active=1 ORDER BY id DESC LIMIT 1").fetchone())

    def fleet_estimate(self, login: str, now: str | None = None) -> dict:
        """Estymata na oknach 5h / 7d / 7d_model: tempo (3 h), wyczerpanie, dozwolone tempo do celu, ocena."""
        from datetime import datetime, timezone
        from bterminal.comms import estimate as est
        teraz = est.parse_ts(now) or datetime.now(timezone.utc)
        with self._conn() as c:
            if not self._fleet_reader(c, login):
                raise _AuditedDenial(login, "fleet_estimate_denied", "", Forbidden("estymatę budżetu widzą operator i architekt"))
            gap = float(self._cfg(c, "fleet_fable_gap_pp", "10"))
            hi = float(self._cfg(c, "fleet_budget_ratio_hi", "1.25"))
            lo = float(self._cfg(c, "fleet_budget_ratio_lo", "0.75"))
            od = (teraz - __import__("datetime").timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
            probki = [dict(r) for r in c.execute('SELECT ts, "window", utilization, resets_at FROM fleet_plan_usage '
                                                 "WHERE ts >= ? ORDER BY ts", (od,))]
            ostatnie = {r["window"]: dict(r) for r in c.execute(
                'SELECT ts, "window", utilization, resets_at FROM fleet_plan_usage ORDER BY ts')}
            aktywne = c.execute("SELECT COUNT(DISTINCT substr(ts,1,13)) FROM fleet_usage WHERE ts >= datetime('now','-7 days')").fetchone()[0]
            najstarsza = c.execute("SELECT MIN(ts) FROM fleet_usage").fetchone()[0]
            budzet = c.execute("SELECT * FROM fleet_budget WHERE active=1 ORDER BY id DESC LIMIT 1").fetchone()
        span_h = 0
        if najstarsza and est.parse_ts(najstarsza):
            span_h = int(min(7 * 24, (teraz - est.parse_ts(najstarsza)).total_seconds() / 3600))
        share = est.working_share(int(aktywne or 0), span_h)
        cel = dict(budzet) if budzet else None
        cel_at = est.parse_ts(cel["target_at"]) if cel else None
        okna: dict = {}
        for w, r in ostatnie.items():
            serie = [(est.parse_ts(p["ts"]), float(p["utilization"])) for p in probki if p["window"] == w]
            rate = est.linear_rate(serie)
            resets = est.parse_ts(r.get("resets_at"))
            u = float(r["utilization"])
            wyczerp = est.exhaustion(u, rate, teraz, resets)
            dozw = None
            if cel and cel_at and cel_at > teraz and w in ("7d", "7d_model"):
                dozw = est.allowed_rate(u, float(cel["target_pct"]), est.working_hours(teraz, cel_at, share))
                if dozw is not None:
                    dozw = dozw * share      # z pkt/h roboczą na pkt/h zegarową (porównywalne z rate)
            okna[w] = {"util": u, "ts": r["ts"], "rate": rate, "resets_at": r.get("resets_at"),
                       "exhaust_at": wyczerp.isoformat() if wyczerp else None, "allowed": dozw,
                       "samples": len(serie)}
        ocena = est.assess({w: {**o, "exhaust_at": est.parse_ts(o["exhaust_at"])} for w, o in okna.items()}, gap, hi, lo)
        return {"now": teraz.isoformat(), "working_share": round(share, 2), "budget": cel, "windows": okna,
                "assessment": ocena}

    def fleet_propose(self, login: str) -> list[dict]:
        """Rekomendacje → wiersze `fleet_proposal` (status proposed); nic nie stosuje."""
        from bterminal.comms import estimate as est
        ocena = self.fleet_estimate(login)["assessment"]
        status = self.fleet_status(login)
        dzis = utcnow()[:10] + "T00:00:00Z"
        tempo = {r["login"]: r for r in self.fleet_usage(since=dzis, group_by="login")}
        for r in status:
            r["per_hour"] = float((tempo.get(r["login"]) or {}).get("weighted") or 0)
        fokus = self.fleet_focus(login).get("rows", [])
        with self._conn() as c:
            klucz = self._cfg(c, "fleet_architekt_model", "fable")
        prop = est.proposals(ocena["level"], status, fokus, klucz)
        out = []
        with self._conn() as c:
            for p in prop:
                istnieje = c.execute("SELECT id FROM fleet_proposal WHERE login=? AND field=? AND value=? AND status='proposed'",
                                     (p["login"], p["field"], str(p["value"]))).fetchone()
                if istnieje:
                    out.append({**p, "id": istnieje[0], "status": "proposed"})
                    continue
                cur = c.execute("INSERT INTO fleet_proposal(ts, login, field, value, why) VALUES (?, ?, ?, ?, ?)",
                                (utcnow(), p["login"], p["field"], str(p["value"]), p["why"]))
                out.append({**p, "id": cur.lastrowid, "status": "proposed"})
        return out

    def fleet_proposals(self, login: str, only_open: bool = True) -> list[dict]:
        with self._conn() as c:
            if not self._fleet_reader(c, login):
                raise Forbidden("propozycje widzą operator i architekt")
            q = "SELECT * FROM fleet_proposal" + (" WHERE status='proposed'" if only_open else "") + " ORDER BY id DESC LIMIT 200"
            return [dict(r) for r in c.execute(q)]

    def fleet_proposal_decide(self, login: str, pid: int, accept: bool) -> dict:
        with self._conn() as c:
            r = c.execute("SELECT * FROM fleet_proposal WHERE id=?", (pid,)).fetchone()
            if not r:
                raise NotFound(f"nie ma propozycji {pid}")
            if r["status"] != "proposed":
                raise Conflict(f"propozycja {pid} już rozstrzygnięta ({r['status']})")
            p = dict(r)
        if accept:
            v = p["value"]
            wart = (v.lower() in ("1", "true", "yes")) if p["field"] == "enabled" else v
            self.fleet_desired_set(login, p["login"], {p["field"]: wart})   # ACL decydującego
        with self._conn() as c:
            c.execute("UPDATE fleet_proposal SET status=?, decided_by=?, decided_at=? WHERE id=?",
                      ("accepted" if accept else "rejected", login, utcnow(), pid))
            return dict(c.execute("SELECT * FROM fleet_proposal WHERE id=?", (pid,)).fetchone())

    # ── Wieża Floty F6 (ZAD-065): harmonogram zmian i karty stanu ─────────────

    def fleet_schedule_get(self) -> dict:
        from bterminal.comms import shift
        with self._conn() as c:
            raw = self._cfg(c, "fleet_schedule", "{}")
        try:
            return shift.parse_schedule(raw)
        except ValueError:
            return dict(shift.DEFAULT)

    def fleet_schedule_set(self, setter: str, schedule: dict) -> dict:
        from bterminal.comms import shift
        if setter != OPERATOR_LOGIN:
            raise Forbidden("harmonogram zmian ustawia operator")
        try:
            s = shift.parse_schedule(schedule)
        except ValueError as exc:
            raise CommsError(str(exc)) from None
        with self._conn() as c:
            c.execute("INSERT INTO comms_config(key, value) VALUES ('fleet_schedule', ?) "
                      "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps(s),))
            self._emit_conn(c, "fleet_schedule", setter, enabled=s["enabled"], start=s["start"], end=s["end"])
        return s

    def fleet_phase(self, now=None) -> dict:
        from datetime import datetime, timezone
        from bterminal.comms import shift
        return shift.phase(self.fleet_schedule_get(), now or datetime.now(timezone.utc))

    def fleet_checkpoint_set(self, login: str, *, host: str = "", cwd: str = "", claude_session_id: str = "",
                             jsonl_path: str = "", card: str | None = None, status: str = "saved") -> dict:
        """Karta stanu / identyfikator sesji agenta na koniec zmiany. Puste pola nie nadpisują starych."""
        with self._conn() as c:
            row = c.execute("SELECT * FROM fleet_checkpoint WHERE login=?", (login,)).fetchone()
            old = dict(row) if row else {}
            new = {"host": host or old.get("host", ""), "cwd": cwd or old.get("cwd", ""),
                   "claude_session_id": claude_session_id or old.get("claude_session_id", ""),
                   "jsonl_path": jsonl_path or old.get("jsonl_path", ""),
                   "card": card if card is not None else old.get("card", ""), "status": status or "saved"}
            c.execute("INSERT INTO fleet_checkpoint(login, host, cwd, claude_session_id, jsonl_path, card, saved_at, status) "
                      "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(login) DO UPDATE SET host=excluded.host, cwd=excluded.cwd, "
                      "claude_session_id=excluded.claude_session_id, jsonl_path=excluded.jsonl_path, card=excluded.card, "
                      "saved_at=excluded.saved_at, status=excluded.status",
                      (login, new["host"], new["cwd"], new["claude_session_id"], new["jsonl_path"], new["card"], utcnow(), new["status"]))
            self._emit_conn(c, "fleet_checkpoint", login, status=new["status"])
            return dict(c.execute("SELECT * FROM fleet_checkpoint WHERE login=?", (login,)).fetchone())

    def fleet_checkpoint_get(self, login: str) -> dict | None:
        with self._conn() as c:
            r = c.execute("SELECT * FROM fleet_checkpoint WHERE login=?", (login,)).fetchone()
        return dict(r) if r else None

    def fleet_checkpoints(self, login: str) -> list[dict]:
        with self._conn() as c:
            if not self._fleet_reader(c, login):
                raise Forbidden("karty stanu floty widzą operator i architekt")
            return [dict(r) for r in c.execute("SELECT * FROM fleet_checkpoint ORDER BY login")]

    def fleet_goal_set(self, setter: str, text: str) -> dict:
        """Zmiana celu przez operatora z panelu (F7 §10a p. 5): cel w hubie od razu maszynowy (hook fokusu
        czyta go w następnej turze każdego agenta) + wiadomość [OPERATOR] do roli architekt z prośbą
        o commit `zadania/CEL.md`."""
        if setter != OPERATOR_LOGIN:
            raise Forbidden("cel zmienia operator")
        text = (text or "").strip()
        if not text:
            raise CommsError("pusty cel")
        with self._conn() as c:
            c.execute("INSERT INTO comms_config(key, value) VALUES ('fleet_goal', ?) "
                      "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (text,))
            c.execute("UPDATE fleet_plan_node SET title=?, updated_by=?, updated_at=? WHERE kind='goal'",
                      (text, setter, utcnow()))
            arch = sorted(self._architekt_logins(c))
            self._emit_conn(c, "fleet_goal", setter)
        for a in arch:
            try:
                self.send(setter, a, f"[OPERATOR] zmiana celu: {text} — zapisz w zadania/CEL.md i zaktualizuj PLAN.md (btfleet plan import).")
            except CommsError:
                pass
        return {"goal": text, "notified": arch}

    def fleet_nudge(self, login: str, target: str) -> None:
        """Dyspozytor/architekt/operator budzą agenta (eskalacja braku ACK) — bez treści, tylko sygnał."""
        with self._conn() as c:
            if not self._fleet_reader(c, login):
                raise Forbidden("eskalację wysyła operator, architekt albo dyspozytor")
            if not c.execute("SELECT 1 FROM comms_agents WHERE login=?", (target,)).fetchone():
                raise NotFound(f"nieznany agent '{target}'")
        self.set_nudge(target)
        self.audit(login, "fleet_nudge", target)

    def fleet_shift_start(self, setter: str) -> dict:
        """„Start zmiany” jednym przyciskiem: wznowienie wszystkich (enabled=1) + ogłoszenie z wybudzeniem."""
        if setter != OPERATOR_LOGIN:
            raise Forbidden("start zmiany uruchamia operator")
        loginy = [r["login"] for r in self.list_agents() if r["login"] != OPERATOR_LOGIN and r.get("role") != "system"]
        n = 0
        for lg in loginy:
            d = (self.fleet_desired(lg) or [{}])[0]
            if d and not int(d.get("enabled", 1)):
                self.fleet_desired_set(setter, lg, {"enabled": True})
                n += 1
        try:
            self.post_channel(setter, "[FLEET] start zmiany — wznowienie: btmsg inbox && btmsg read; potem STATUS: wznowienie",
                              channel="ogloszenia")
        except CommsError:
            pass
        return {"resumed": n, "agents": len(loginy)}

    def is_fleet_admin(self, login: str) -> bool:
        with self._conn() as c:
            return self._fleet_admin(c, login)

    def record_focus(self, login: str, session_id: str, thread: str, zad: str | None) -> None:
        """Jedna tura agenta z tagiem fokusu (hook Stop → `btfocus stop`)."""
        thread = thread if thread in ("glowny", "poboczny") else "nieznany"
        with self._conn() as c:
            c.execute("INSERT INTO fleet_focus(ts, login, session_id, thread, zad) VALUES (?, ?, ?, ?, ?)",
                      (utcnow(), login, session_id or "", thread, (zad or None)))

    def fleet_focus(self, login: str, hours: float = 6.0) -> dict:
        """Fokus zespołu z ostatnich `hours`: tury per login i wątek + udział głównego.

        Operator i architekt widzą wszystkich; pozostali własny login (jak zużycie z F1).
        """
        with self._conn() as c:
            only = None if self._fleet_reader(c, login) else login
            sql = ("SELECT login, thread, COUNT(*) AS n, MAX(ts) AS last_ts FROM fleet_focus "
                   "WHERE ts >= datetime('now', ?)")
            params: list = [f"-{float(hours)} hours"]
            if only:
                sql += " AND login = ?"
                params.append(only)
            sql += " GROUP BY login, thread ORDER BY login, thread"
            rows = [dict(r) for r in c.execute(sql, params).fetchall()]
        from bterminal.comms import focus as focus_mod
        return {"hours": hours, "scope": only or "fleet", "rows": rows,
                "share_main_pct": focus_mod.share_main(rows)}

    def fleet_overview(self, login: str) -> dict:
        """Kafle widoku Przegląd: plan, PRB, decyzje, alarmy, fokus, zużycie dziś (ZAD-063)."""
        plan = self.fleet_plan()
        zamkniete = ("wdrozone", "zamkniete", "odrzucone")
        zadania = [n for n in plan["nodes"] if n["kind"] == "task"]
        problemy = [n for n in plan["nodes"] if n["kind"] == "problem"]
        w_toku = [n["id"] for n in zadania if n["status"] and n["status"] not in zamkniete + ("brak_briefu",)]
        bez_briefu = [n["id"] for n in plan["nodes"] if n["status"] == "brak_briefu"]
        try:
            alarmy = self.fleet_alerts(login, refresh=False)
        except Forbidden:
            alarmy = []
        przeglad = self.fleet_digest(login, mark=False)
        decyzje = [{"thread": p["thread"], "od": d.get("from"), "tekst": d.get("text", "")[:200]}
                   for p in przeglad for d in p.get("open_decisions", [])]
        dzis = utcnow()[:10] + "T00:00:00Z"
        zuzycie = self.fleet_usage(since=dzis, group_by="login")
        return {"goal": plan["goal"], "tasks_total": len(zadania), "tasks_in_progress": w_toku,
                "problems_open": [n["id"] for n in problemy if n["status"] not in zamkniete],
                "missing_brief": bez_briefu, "open_decisions": decyzje, "alerts": alarmy,
                "focus": self.fleet_focus(login), "usage_today": zuzycie,
                "usage_today_weighted": round(sum(float(r.get("weighted") or 0) for r in zuzycie), 1)}

    def fleet_thread_of(self, login: str) -> tuple[str | None, list[str]]:
        """(wątek agenta, jego ZAD w toku) — dla `btmsg me` (kryterium 4).

        Wątek bierzemy z grafu: jeśli agent ma w toku choć jedno zadanie z wątku głównego,
        pracuje w głównym. „W toku" = status nie jest zamknięty ani pusty.
        """
        zamkniete = ("wdrozone", "zamkniete", "odrzucone", "")
        with self._conn() as c:
            wiersze = [dict(r) for r in c.execute(
                "SELECT n.id, n.thread, n.status FROM fleet_plan_node n WHERE n.kind IN ('task','problem') "
                "AND n.id IN (SELECT DISTINCT thread_id FROM comms_channel_messages "
                "             WHERE from_login=? AND thread_id IS NOT NULL) ORDER BY n.id", (login,))]
        moje = [w["id"] for w in wiersze if w["status"] not in zamkniete]
        watki = {w["thread"] for w in wiersze if w["id"] in moje}
        return ("glowny" if "glowny" in watki else ("poboczny" if watki else None)), moje

    # ── Wieża Floty F1 (ZAD-060): zużycie tokenów ────────────────────────────

    def fleet_weights(self) -> dict:
        """Wagi tokenów ważonych z `comms_config`.

        Jedno źródło dla API, panelu i `btmsg me` — inaczej każdy liczyłby
        własną liczbę i nikt nie wiedziałby, która jest tą z raportu.
        """
        cfg = self.all_config()
        def _f(key: str, default: float) -> float:
            try:
                return float(cfg.get(key, default))
            except (TypeError, ValueError):
                return default
        return {"out": _f("fleet_weight_out", 5.0), "in": _f("fleet_weight_in", 1.0),
                "cache_w": _f("fleet_weight_cache_w", 1.25), "cache_r": _f("fleet_weight_cache_r", 0.1)}

    @staticmethod
    def weighted_tokens(row: dict, weights: dict) -> float:
        """out×5 + in×1 + cache_w×1,25 + cache_r×0,1 (współczynniki z konfiguracji)."""
        return (float(row.get("out_tok") or 0) * weights["out"]
                + float(row.get("in_tok") or 0) * weights["in"]
                + float(row.get("cache_w") or 0) * weights["cache_w"]
                + float(row.get("cache_r") or 0) * weights["cache_r"])

    def record_fleet_usage(self, login: str, entries: list[dict]) -> int:
        """Dopisuje delty zużycia jednego agenta; zwraca liczbę zapisanych wierszy.

        Hub tylko zapisuje — deltę liczy klient, bo tylko on wie, ile wysłał
        poprzednio dla danej sesji. Wiersz z samymi zerami pomijamy: cisza ma
        znaczyć „nic nie przybyło”, a nie „agent zniknął”.
        """
        rows = []
        now = utcnow()
        for e in entries or []:
            in_tok = int(e.get("in_tok") or 0)
            out_tok = int(e.get("out_tok") or 0)
            cache_r = int(e.get("cache_r") or 0)
            cache_w = int(e.get("cache_w") or 0)
            if in_tok <= 0 and out_tok <= 0 and cache_r <= 0 and cache_w <= 0:
                continue
            rows.append((str(e.get("ts") or now), login, str(e.get("session_id") or ""),
                         str(e.get("host") or ""), str(e.get("model") or ""),
                         in_tok, out_tok, cache_r, cache_w, float(e.get("cost_usd") or 0.0),
                         str(e.get("source") or "jsonl"), (e.get("zad") or None)))
        if not rows:
            return 0
        with self._conn() as c:
            c.executemany(
                "INSERT INTO fleet_usage(ts, login, session_id, host, model, in_tok, out_tok,"
                " cache_r, cache_w, cost_usd, source, zad) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", rows)
        return len(rows)

    def fleet_usage(self, since: str | None = None, group_by: str = "login",
                    login: str | None = None) -> list[dict]:
        """Zużycie zagregowane wg `login`, `hour` albo `login_hour`.

        `hour` tnie znacznik do `YYYY-MM-DDTHH`; znaczniki są ISO w UTC, więc
        krojenie napisu daje to samo co konwersja daty, a nie wymaga zegara.
        """
        keys = {"login": ["login"], "hour": ["hour"], "login_hour": ["login", "hour"]}
        if group_by not in keys:
            raise CommsError(f"unknown group_by: {group_by}")
        select = {"login": "login", "hour": "substr(ts, 1, 13) AS hour"}
        cols = ", ".join(select[k] for k in keys[group_by])
        where, params = [], []
        if since:
            where.append("ts >= ?")
            params.append(since)
        if login:
            where.append("login = ?")
            params.append(login)
        sql = (f"SELECT {cols}, SUM(in_tok) AS in_tok, SUM(out_tok) AS out_tok,"
               " SUM(cache_r) AS cache_r, SUM(cache_w) AS cache_w, SUM(cost_usd) AS cost_usd,"
               " COUNT(*) AS samples, MAX(ts) AS last_ts FROM fleet_usage")
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " GROUP BY " + ", ".join(keys[group_by]) + " ORDER BY " + ", ".join(keys[group_by])
        weights = self.fleet_weights()
        with self._conn() as c:
            rows = [dict(r) for r in c.execute(sql, params).fetchall()]
        for r in rows:
            r["weighted"] = round(self.weighted_tokens(r, weights), 1)
            r["cost_usd"] = round(float(r.get("cost_usd") or 0.0), 6)
        return rows

    def record_plan_usage(self, samples: list[dict]) -> int:
        """Zapisuje okna limitu planu. Brak próbki = brak wiersza, nie wiersz z zerem."""
        rows = []
        now = utcnow()
        for s in samples or []:
            window = str(s.get("window") or "").strip()
            if not window:
                continue
            rows.append((str(s.get("ts") or now), window, str(s.get("model") or ""),
                         float(s.get("utilization") or 0.0), (s.get("resets_at") or None)))
        if not rows:
            return 0
        with self._conn() as c:
            c.executemany(
                'INSERT INTO fleet_plan_usage(ts, "window", model, utilization, resets_at)'
                " VALUES (?,?,?,?,?)", rows)
        return len(rows)

    def plan_usage(self, since: str | None = None, latest_only: bool = False) -> list[dict]:
        """Historia okien planu; `latest_only` zwraca ostatnią próbkę na okno i model."""
        sql = 'SELECT ts, "window", model, utilization, resets_at FROM fleet_plan_usage'
        params: list = []
        if since:
            sql += " WHERE ts >= ?"
            params.append(since)
        sql += " ORDER BY ts"
        with self._conn() as c:
            rows = [dict(r) for r in c.execute(sql, params).fetchall()]
        if not latest_only:
            return rows
        newest: dict = {}
        for r in rows:
            newest[(r["window"], r["model"])] = r
        return sorted(newest.values(), key=lambda r: (r["window"], r["model"]))
    # ── Wieża Floty: przegląd i alarmy (ZAD-061) ──────────────────────────

    #: Domyślne progi alarmów z §5 raportu AUDYT-003; każdy da się nadpisać w comms_config.
    FLEET_DEFAULTS = {"fleet_thread_posts": "20", "fleet_ping_pong": "4", "fleet_prb_hours": "2",
                      "fleet_brief_posts": "3", "fleet_brief_minutes": "30"}

    @staticmethod
    def _table_exists(c, name: str) -> bool:
        return c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None

    def _thread_rows(self, c, thread: str) -> list[dict]:
        """Posty wątku ze wszystkich kanałów, od najstarszego."""
        return [dict(r) for r in c.execute(
            "SELECT m.from_login, m.content, m.created_at, ch.name AS channel "
            "FROM comms_channel_messages m LEFT JOIN comms_channels ch ON ch.id = m.channel_id "
            "WHERE m.thread_id=? ORDER BY m.created_at", (thread,),
        ).fetchall()]

    def _architekt_logins(self, c) -> frozenset[str]:
        found = frozenset(r[0] for r in c.execute(
            "SELECT login FROM comms_agents WHERE role=?", (rules.ARCHITEKT_ROLE,)))
        return found or rules.DEFAULT_ARCHITEKT_LOGINS

    def _fleet_reader(self, c, login: str) -> bool:
        """Kto CZYTA całą flotę: operator, architekt i dyspozytor (F7). Zapis stanu — `_fleet_admin`."""
        if login == OPERATOR_LOGIN:
            return True
        row = c.execute("SELECT role FROM comms_agents WHERE login=?", (login,)).fetchone()
        return bool(row) and row[0] in ("operator", rules.ARCHITEKT_ROLE, DISPATCHER_ROLE)

    def is_fleet_reader(self, login: str) -> bool:
        with self._conn() as c:
            return self._fleet_reader(c, login)

    def _fleet_admin(self, c, login: str) -> bool:
        """Kto ZMIENIA flotę (stan pożądany, plan, budżet): operator i rola architekt (ACL z §1 AUDYT-003,
        decyzja B z 2026-09-08). Dyspozytor tylko czyta i proponuje. Pozostali widzą własny wycinek."""
        if login == OPERATOR_LOGIN:
            return True
        row = c.execute("SELECT role FROM comms_agents WHERE login=?", (login,)).fetchone()
        return bool(row) and row[0] in ("operator", rules.ARCHITEKT_ROLE)

    def fleet_digest(self, login: str, mark: bool = True) -> list[dict]:
        """Przegląd wątków dla architekta: co doszło od ostatniego przeglądu.

        Per ZAD: ile postów od ostatniego przeglądu, otwarte `DECYZJA:` (pytanie, po którym
        nie odezwała się rola architekta) i ostatni artefakt. To jest odpowiedź na pomiar
        z AUDYT-002: 82 % postów wołało architekta, 47 % zostało bez odpowiedzi — przegląd
        ma pokazać te 47 %, a nie całą rozmowę.
        """
        out: list[dict] = []
        now = utcnow()
        with self._conn() as c:
            arch = self._architekt_logins(c)
            if self._fleet_reader(c, login):
                watki = [r[0] for r in c.execute(
                    "SELECT DISTINCT thread_id FROM comms_channel_messages WHERE thread_id IS NOT NULL "
                    "ORDER BY thread_id")]
            else:
                # Własny wycinek (decyzja B): wątki, w których ten agent się odezwał.
                watki = [r[0] for r in c.execute(
                    "SELECT DISTINCT thread_id FROM comms_channel_messages "
                    "WHERE thread_id IS NOT NULL AND from_login=? ORDER BY thread_id", (login,))]
            przegladane = {r[0]: r[1] for r in c.execute(
                "SELECT thread, reviewed_at FROM fleet_review WHERE login=?", (login,))}
            for thread in watki:
                rows = self._thread_rows(c, thread)
                if not rows:
                    continue
                od = przegladane.get(thread)
                # Własne posty czytającego nie są dla niego nowością — inaczej odpowiedź
                # architekta sama wracałaby w jego przeglądzie jako „1 nowych".
                nowe = [r for r in rows
                        if (not od or r["created_at"] > od) and r["from_login"] != login]
                ostatni_arch = max((r["created_at"] for r in rows if r["from_login"] in arch),
                                   default=None)
                otwarte = [r for r in rows
                           if "DECYZJA:" in r["content"] and r["from_login"] not in arch
                           and (not ostatni_arch or r["created_at"] > ostatni_arch)]
                artefakty = [r for r in rows if rules.has_artifact(r["content"])]
                if not nowe and not otwarte:
                    continue                      # cisza i nic do rozstrzygnięcia — nie zawracamy głowy
                out.append({
                    "thread": thread,
                    "new_posts": len(nowe),
                    "open_decisions": [{"from": r["from_login"], "at": r["created_at"],
                                        "preview": r["content"].replace("\n", " ")[:120]}
                                       for r in otwarte],
                    "last_artifact": (rules.artifact_token(artefakty[-1]["content"])
                                      if artefakty else None),
                    "last_artifact_at": artefakty[-1]["created_at"] if artefakty else None,
                    "last_post_at": rows[-1]["created_at"],
                    "channels": sorted({r["channel"] for r in rows if r["channel"]}),
                })
            if mark:
                for wiersz in out:
                    c.execute(
                        "INSERT INTO fleet_review(login, thread, reviewed_at) VALUES (?, ?, ?) "
                        "ON CONFLICT(login, thread) DO UPDATE SET reviewed_at=excluded.reviewed_at",
                        (login, wiersz["thread"], now),
                    )
        return out

    def fleet_alerts(self, login: str, refresh: bool = True) -> list[dict]:
        """Pięć alarmów procesu z §5 raportu; liczone z samego hubu.

        Widzą je operator i rola architekt (ACL z §1 AUDYT-003, decyzja B z 2026-09-08):
        alarm mówi, kto z kim się zapętlił i kto pracuje bez briefu, więc jest oceną pracy,
        a nie danymi technicznymi. Pozostali mają własny przegląd (`fleet_digest`).

        `work_without_brief` stoi na decyzji architekta z 2026-09-08 (wariant B): brief
        istnieje, gdy rola architekta napisała w wątku „STATUS: plan”. Rejestr z CLI/PLAN.md
        przyjdzie w ZAD-063 i podmieni to źródło — wtedy zmienia się jedna funkcja, nie alarm.
        """
        alarmy: list[dict] = []
        now = utcnow()
        with self._conn() as c:
            if not self._fleet_reader(c, login):
                raise _AuditedDenial(login, "fleet_alerts_denied", "",
                                     Forbidden("alarmy floty widzą operator i architekt"))
            prog_postow = int(self._cfg(c, "fleet_thread_posts", self.FLEET_DEFAULTS["fleet_thread_posts"]))
            prog_ping = int(self._cfg(c, "fleet_ping_pong", self.FLEET_DEFAULTS["fleet_ping_pong"]))
            prog_prb = float(self._cfg(c, "fleet_prb_hours", self.FLEET_DEFAULTS["fleet_prb_hours"]))
            prog_brief_postow = int(self._cfg(c, "fleet_brief_posts", self.FLEET_DEFAULTS["fleet_brief_posts"]))
            prog_brief_min = float(self._cfg(c, "fleet_brief_minutes", self.FLEET_DEFAULTS["fleet_brief_minutes"]))
            arch = self._architekt_logins(c)
            exempt = frozenset(_csv(self._cfg(c, "post_single_channel_exempt", "decyzje")))
            # Węzły planu (ZAD-063): węzeł z planu i ze statusem z karty ZAD = brief istnieje.
            plan_nodes = {r[0]: (r[1] or "") for r in c.execute(
                "SELECT id, status FROM fleet_plan_node WHERE kind IN ('task', 'problem')")} \
                if self._table_exists(c, "fleet_plan_node") else {}
            for thread in [r[0] for r in c.execute(
                    "SELECT DISTINCT thread_id FROM comms_channel_messages "
                    "WHERE thread_id IS NOT NULL ORDER BY thread_id")]:
                rows = self._thread_rows(c, thread)
                if not rows:
                    continue
                autorzy = [r["from_login"] for r in rows]
                ma_arch = any(a in arch for a in autorzy)

                # `detail` jest STABILNE (bez liczb), bo (kind, thread, detail) to klucz wiersza
                # w fleet_alert; zmienne liczby idą w `info` i nie tworzą nowych alarmów co post.
                if len(rows) > prog_postow and not ma_arch:
                    alarmy.append({"kind": "thread_no_arbiter", "thread": thread,
                                   "detail": "wątek bez wejścia architekta",
                                   "info": f"{len(rows)} postów"})

                bez_arch = [r for r in rows if r["from_login"] not in arch]
                ogon = bez_arch[-prog_ping:]
                if len(ogon) == prog_ping and len({r["from_login"] for r in ogon}) == 2 \
                        and all(ogon[i]["from_login"] != ogon[i + 1]["from_login"] for i in range(prog_ping - 1)) \
                        and not any(rules.has_artifact(r["content"]) for r in ogon):
                    para = " ↔ ".join(sorted({r["from_login"] for r in ogon}))
                    alarmy.append({"kind": "ping_pong", "thread": thread,
                                   "detail": f"posty na przemian bez artefaktu ({para})",
                                   "info": f"{prog_ping} postów"})

                wiek_h = (_age_seconds(rows[0]["created_at"]) or 0) / 3600.0
                if thread.startswith("PRB-") and not ma_arch and wiek_h > prog_prb:
                    alarmy.append({"kind": "prb_without_zad", "thread": thread,
                                   "detail": "bez wejścia architekta, czyli bez numeru ZAD",
                                   "info": f"{wiek_h:.1f} h"})

                # Brief: (a) węzeł planu z kartą (ZAD-063), (b) post roli architekt „STATUS: plan”.
                # Świeży wątek nie alarmuje — dopiero gdy ma posty i minęło trochę czasu.
                if thread.startswith("ZAD-"):
                    ma_brief = (thread in plan_nodes and plan_nodes[thread] != "brak_briefu") or any(
                        r["from_login"] in arch and "STATUS: plan" in r["content"] for r in rows)
                    if not ma_brief and len(rows) >= prog_brief_postow and wiek_h * 60 >= prog_brief_min:
                        alarmy.append({"kind": "work_without_brief", "thread": thread,
                                       "detail": "brak briefu (węzła planu z kartą ani „STATUS: plan” architekta)",
                                       "info": f"{len(rows)} postów, {wiek_h:.1f} h"})

                kanaly = sorted({r["channel"] for r in rows
                                 if r["channel"] and r["channel"] not in exempt})
                if len(kanaly) > 1:
                    alarmy.append({"kind": "wrong_channel", "thread": thread,
                                   "detail": "wątek na kanałach: " + ", ".join("#" + k for k in kanaly)})

            # Architekt zawsze na Fable (decyzja użytkownika 2026-09-08): próbka zużycia z innym modelem
            # = alarm i wiadomość do operatora (raz na dobę na tę samą treść).
            wymagany = self._cfg(c, "fleet_architekt_model", "fable")
            if wymagany:
                widziane = {r["login"]: r["model"] for r in c.execute(
                    "SELECT login, model, MAX(ts) AS ts FROM fleet_usage WHERE model != '' GROUP BY login")}
                for a in arch:
                    m = widziane.get(a) or ""
                    if m and wymagany.lower() not in m.lower():
                        alarmy.append({"kind": "architekt_model_drift", "thread": a,
                                       "detail": f"architekt pracuje na modelu spoza '{wymagany}'", "info": m})
            # F4: różnica pasków Fable − All powyżej progu operatora (10 pkt) = alarm.
            gap_pp = float(self._cfg(c, "fleet_fable_gap_pp", "10"))
            okna = {r["window"]: float(r["utilization"]) for r in c.execute(
                'SELECT "window", utilization FROM fleet_plan_usage ORDER BY ts')}
            if "7d" in okna and "7d_model" in okna and okna["7d_model"] - okna["7d"] > gap_pp:
                alarmy.append({"kind": "fable_gap", "thread": "budżet",
                               "detail": f"Fable powyżej wszystkich modeli o więcej niż {gap_pp:.0f} pkt",
                               "info": f"Fable {okna['7d_model']:.0f}% / All {okna['7d']:.0f}%"})
            # F7: `[OPERATOR]` do architekta bez jego odpowiedzi po `fleet_ack_minutes` — liczone w hubie,
            # bo zakładka dyspozytora nie ma tokena admina do historii wątku operator↔architekt.
            ack_min = float(self._cfg(c, "fleet_ack_minutes", "10"))
            for a in sorted(arch):
                ostatnia = c.execute("SELECT created_at, content FROM comms_messages WHERE from_login=? AND to_login=? "
                                     "AND content LIKE '[OPERATOR]%' ORDER BY created_at DESC LIMIT 1",
                                     (OPERATOR_LOGIN, a)).fetchone()
                if not ostatnia:
                    continue
                odp = c.execute("SELECT 1 FROM comms_messages WHERE from_login=? AND to_login=? AND created_at > ?",
                                (a, OPERATOR_LOGIN, ostatnia["created_at"])).fetchone()
                t = parse_ts(ostatnia["created_at"])
                if odp or t is None or (datetime.now(timezone.utc) - t) < timedelta(minutes=ack_min):
                    continue
                alarmy.append({"kind": "operator_unacked", "thread": a,
                               "detail": "wiadomość operatora bez odpowiedzi architekta",
                               "info": str(ostatnia["content"])[:160]})
            # `raised_at` z bazy dla alarmów, które już były (peek też ma widzieć, od kiedy).
            znane = {(r["kind"], r["thread"], r["detail"]): r["raised_at"] for r in c.execute(
                "SELECT kind, thread, detail, raised_at FROM fleet_alert WHERE resolved_at IS NULL")}
            for a in alarmy:
                a["raised_at"] = znane.get((a["kind"], a["thread"], a["detail"]), now)
            if refresh:
                biezace = {(a["kind"], a["thread"], a["detail"]) for a in alarmy}
                for a in alarmy:
                    c.execute(
                        "INSERT OR IGNORE INTO fleet_alert(kind, thread, detail, raised_at) "
                        "VALUES (?, ?, ?, ?)", (a["kind"], a["thread"], a["detail"], now))
                    c.execute("UPDATE fleet_alert SET resolved_at=NULL WHERE kind=? AND thread=? AND detail=?",
                              (a["kind"], a["thread"], a["detail"]))
                # Alarm, którego warunek ustał, wygasa — zostaje w historii z datą zamknięcia.
                for r in c.execute("SELECT id, kind, thread, detail FROM fleet_alert "
                                   "WHERE resolved_at IS NULL").fetchall():
                    if (r["kind"], r["thread"], r["detail"]) not in biezace:
                        c.execute("UPDATE fleet_alert SET resolved_at=? WHERE id=?", (now, r["id"]))
        alarmy.sort(key=lambda a: (a["raised_at"], a["kind"], a["thread"]), reverse=True)
        if refresh:
            for a in alarmy:
                if a["kind"] == "architekt_model_drift":
                    try:
                        self.notify_operator("FLOTA", f"{a['thread']}: {a['detail']} (widziany: {a.get('info', '')})")
                    except CommsError:
                        pass
            # F7: nowy alarm budzi zakładkę dyspozytora (skrypt policzy resztę po `btsteward`).
            nowe = [a for a in alarmy if (a["kind"], a["thread"], a["detail"]) not in znane]
            if nowe:
                opis = "; ".join(f"{a['kind']} {a['thread']}" for a in nowe[:6])
                if len(nowe) > 6:
                    opis += f" (+{len(nowe) - 6})"
                try:
                    self.notify_dispatcher("FLEET", f"nowe alarmy: {opis} → uruchom `btsteward` i oceń")
                except CommsError:
                    pass
        return alarmy
