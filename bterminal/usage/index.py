"""Indeks zużycia agentów na tym komputerze (okno „Zużycie agentów”).

Źródła (wszystkie sesje konta, nie tylko otwarte w BTerminalu):

  * Claude Code — `~/.claude/projects/<klucz>/<sesja>.jsonl` i subagenci
    `<sesja>/subagents/**/agent-*.jsonl` (typ z `agent-*.meta.json`);
  * Codex CLI   — `~/.codex/sessions/**/rollout-*.jsonl`;
  * historia limitów planu (5h / 7d) — Codex z logów (`rate_limits`),
    Claude z próbek API zapisywanych przez BTerminal (`record_limits`).

Copilot nie trafia do indeksu: jego sesje są małe i rozliczane dopiero na
końcu (`session.shutdown`), więc raport czyta je za każdym razem.

Baza: SQLite w `~/.local/share/bterminal/usage.db`. Logi czytamy
PRZYROSTOWO (offset w pliku), a zużycie trzymamy w sumach godzinowych
(plik × godzina × model × …). Logi usunięte przez Claude Code (domyślnie
po 30 dniach) zostają w indeksie — historia nie znika.

Claude Code zapisuje jedną odpowiedź API w kilku kolejnych liniach z tym
samym `message.id` (wygrywa ostatnia). Powtórki leżą zawsze obok siebie,
więc ostatnią odpowiedź pliku trzymamy jako „otwartą” (tabela `pending`)
i dopisujemy do sum dopiero, gdy pojawi się następna — dzięki temu
przyrostowe czytanie liczy każdą odpowiedź dokładnie raz.
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
from datetime import datetime
from typing import Callable, Iterable, Optional

from bterminal.usage import codex_log, pricing
from bterminal.usage.pricing import Usage

SCHEMA_VERSION = "1"
#: Ile bajtów logu czytamy naraz (jedna transakcja).
CHUNK_BYTES = 32 * 1024 * 1024
#: Punkt limitu zapisujemy po zmianie wartości albo co tyle sekund.
LIMIT_MIN_INTERVAL = 600

CLAUDE = "claude"
CODEX = "codex"
COPILOT = "copilot"

_USAGE_COLS = ("input", "output", "cache_read", "cache_write_5m",
               "cache_write_1h", "web_search", "responses")


# ─── Ścieżki ────────────────────────────────────────────────────────────────

def default_db_path(home: Optional[str] = None) -> str:
    home = home or os.path.expanduser("~")
    base = os.environ.get("XDG_DATA_HOME") if home == os.path.expanduser("~") \
        else None
    base = base or os.path.join(home, ".local", "share")
    return os.path.join(base, "bterminal", "usage.db")


def source_dirs(home: Optional[str] = None) -> dict[str, str]:
    home = home or os.path.expanduser("~")
    return {
        CLAUDE: os.path.join(home, ".claude", "projects"),
        CODEX: os.path.join(home, ".codex", "sessions"),
        COPILOT: os.path.join(home, ".copilot", "session-state"),
    }


# ─── Baza ───────────────────────────────────────────────────────────────────

_ROW_DDL = """
    file_id INTEGER NOT NULL, hour INTEGER NOT NULL, provider TEXT NOT NULL,
    project TEXT NOT NULL DEFAULT '', session TEXT NOT NULL DEFAULT '',
    agent_type TEXT NOT NULL DEFAULT '', is_sub INTEGER NOT NULL DEFAULT 0,
    model TEXT NOT NULL DEFAULT '', speed TEXT NOT NULL DEFAULT '',
    geo TEXT NOT NULL DEFAULT '', long INTEGER NOT NULL DEFAULT 0,
    input INTEGER NOT NULL DEFAULT 0, output INTEGER NOT NULL DEFAULT 0,
    cache_read INTEGER NOT NULL DEFAULT 0,
    cache_write_5m INTEGER NOT NULL DEFAULT 0,
    cache_write_1h INTEGER NOT NULL DEFAULT 0,
    web_search INTEGER NOT NULL DEFAULT 0,
    responses INTEGER NOT NULL DEFAULT 0
"""


def connect(db_path: str) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
    except sqlite3.DatabaseError:
        pass
    _ensure_schema(conn)
    return conn


def _ensure_schema(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT)")
    row = conn.execute("SELECT value FROM meta WHERE key='schema'").fetchone()
    if row is not None and row[0] != SCHEMA_VERSION:
        # Nowy format sum — indeks logów budujemy od nowa. Historii
        # limitów (tabela `limits`) nie da się odtworzyć, więc zostaje.
        conn.executescript("DROP TABLE IF EXISTS files; DROP TABLE IF EXISTS usage;"
                           " DROP TABLE IF EXISTS pending;")
    conn.executescript(f"""
        CREATE TABLE IF NOT EXISTS files(
            id INTEGER PRIMARY KEY, path TEXT UNIQUE NOT NULL,
            provider TEXT NOT NULL, size INTEGER NOT NULL DEFAULT 0,
            mtime REAL NOT NULL DEFAULT 0, offset INTEGER NOT NULL DEFAULT 0,
            state TEXT NOT NULL DEFAULT '{{}}');
        CREATE TABLE IF NOT EXISTS usage({_ROW_DDL},
            PRIMARY KEY(file_id, hour, model, is_sub, speed, geo, long));
        CREATE INDEX IF NOT EXISTS usage_hour ON usage(hour);
        CREATE TABLE IF NOT EXISTS pending({_ROW_DDL},
            PRIMARY KEY(file_id));
        CREATE TABLE IF NOT EXISTS limits(
            provider TEXT NOT NULL, window TEXT NOT NULL, ts INTEGER NOT NULL,
            used REAL NOT NULL, resets_at INTEGER,
            PRIMARY KEY(provider, window, ts));
    """)
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('schema', ?)",
                 (SCHEMA_VERSION,))
    conn.commit()


# ─── Wiersz zużycia ─────────────────────────────────────────────────────────

def _hour(ts: float) -> int:
    return int(ts // 3600) * 3600


def _parse_ts(value) -> Optional[float]:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _row(file_id: int, ts: float, provider: str, ctx: dict, model: str,
         usage: Usage, long_ctx: bool, is_sub: bool, agent_type: str) -> dict:
    return {
        "file_id": file_id, "hour": _hour(ts), "provider": provider,
        # Bez `cwd` w logu zostaje klucz katalogu Claude (np. -home-x-proj).
        "project": ctx.get("project") or ctx.get("project_key") or "",
        "session": ctx.get("session") or "",
        "agent_type": agent_type or "", "is_sub": 1 if is_sub else 0,
        "model": model or "", "speed": usage.speed or "", "geo": usage.geo or "",
        "long": 1 if long_ctx else 0,
        "input": usage.input, "output": usage.output,
        "cache_read": usage.cache_read,
        "cache_write_5m": usage.cache_write_5m,
        "cache_write_1h": usage.cache_write_1h,
        "web_search": usage.web_search, "responses": 1,
    }


_ROW_KEYS = ("file_id", "hour", "provider", "project", "session", "agent_type",
             "is_sub", "model", "speed", "geo", "long") + _USAGE_COLS

_ADD_SQL = (
    f"INSERT INTO usage({', '.join(_ROW_KEYS)}) "
    f"VALUES({', '.join('?' for _ in _ROW_KEYS)}) "
    "ON CONFLICT(file_id, hour, model, is_sub, speed, geo, long) DO UPDATE SET "
    + ", ".join(f"{c} = {c} + excluded.{c}" for c in _USAGE_COLS)
)
_PENDING_SQL = (
    f"INSERT OR REPLACE INTO pending({', '.join(_ROW_KEYS)}) "
    f"VALUES({', '.join('?' for _ in _ROW_KEYS)})"
)


def _add(conn: sqlite3.Connection, row: dict) -> None:
    conn.execute(_ADD_SQL, tuple(row[k] for k in _ROW_KEYS))


_RATES_MEMO: dict = {"table": None, "rates": {}}


def _rates(model: str, table: dict) -> dict:
    """`pricing.resolve(...).rates` z pamięcią (setki tysięcy odpowiedzi)."""
    if _RATES_MEMO["table"] is not table:
        _RATES_MEMO["table"] = table
        _RATES_MEMO["rates"] = {}
    memo = _RATES_MEMO["rates"]
    if model not in memo:
        memo[model] = pricing.resolve(model, table).rates
    return memo[model]


def _long_context(model: str, usage: Usage, table: dict) -> bool:
    return pricing.is_long_context(_rates(model, table), usage)


# ─── Historia limitów ───────────────────────────────────────────────────────

def record_limits(conn: sqlite3.Connection, provider: str,
                  points: Iterable[tuple[str, float, float, Optional[float]]],
                  last: Optional[dict] = None) -> dict:
    """Dopisz punkty limitów [(okno, ts, % zużycia, reset)].

    Punkt zapisujemy, gdy zmienił się % albo czas resetu, albo minęło
    `LIMIT_MIN_INTERVAL` s od poprzedniego punktu tego okna. `last` — stan
    ostatnich punktów TEGO źródła {okno: [ts, used, reset]}; zwracamy go
    uaktualnionego. `None` = porównuj z najnowszym punktem w bazie (próbki
    Claude, zapisywane na bieżąco). Logi Codexa podają własny stan per
    plik: pliki czytamy w dowolnej kolejności, a sesje mogą się nakładać
    w czasie, więc porównanie z bazą gubiłoby punkty starszych plików.
    """
    use_db = last is None
    last = dict(last or {})
    for window, ts, used, resets in points:
        prev = last.get(window)
        if prev is None and use_db:
            row = conn.execute(
                "SELECT ts, used, resets_at FROM limits WHERE provider=? AND "
                "window=? ORDER BY ts DESC LIMIT 1", (provider, window)).fetchone()
            prev = list(row) if row else None
        reset_i = int(resets) if resets else None
        if prev is not None:
            p_ts, p_used, p_reset = prev
            if ts < p_ts:
                continue
            same = abs(float(p_used) - used) < 1e-9 and p_reset == reset_i
            if same and ts - p_ts < LIMIT_MIN_INTERVAL:
                continue
        conn.execute(
            "INSERT OR REPLACE INTO limits(provider, window, ts, used, resets_at) "
            "VALUES(?, ?, ?, ?, ?)", (provider, window, int(ts), float(used), reset_i))
        last[window] = [int(ts), float(used), reset_i]
    return last


def record_claude_plan(db_path: str, data: dict, ts: Optional[float] = None) -> int:
    """Zapisz próbkę limitów Claude (odpowiedź API `oauth/usage`).

    Zwraca liczbę okien w próbce. Wywoływane z timera aplikacji — tylko
    dla tego mamy historię limitów Claude (API podaje stan bieżący).
    """
    if not isinstance(data, dict):
        return 0
    ts = time.time() if ts is None else ts
    points = []
    for key, window in (("five_hour", "5h"), ("seven_day", "7d")):
        info = data.get(key)
        if not isinstance(info, dict) or info.get("utilization") is None:
            continue
        try:
            used = float(info["utilization"])
        except (TypeError, ValueError):
            continue
        resets = info.get("resets_at")
        if isinstance(resets, str):
            resets = _parse_ts(resets)
        resets = float(resets) if isinstance(resets, (int, float)) else None
        points.append((window, ts, used, resets))
    if not points:
        return 0
    conn = connect(db_path)
    try:
        record_limits(conn, CLAUDE, points)
        conn.commit()
    finally:
        conn.close()
    return len(points)


# ─── Parsery plików ─────────────────────────────────────────────────────────

class _FileJob:
    """Stan parsowania jednego pliku (przyrostowo, w porcjach)."""

    def __init__(self, conn, file_id: int, path: str, state: dict, table: dict):
        self.conn = conn
        self.file_id = file_id
        self.path = path
        self.state = state
        self.table = table

    def feed(self, raw: bytes) -> None:          # pragma: no cover - abstract
        raise NotImplementedError

    def finish_chunk(self) -> None:
        pass


class _ClaudeJob(_FileJob):
    """Główna sesja albo subagent Claude Code."""

    def __init__(self, conn, file_id, path, state, table, ctx: dict):
        super().__init__(conn, file_id, path, state, table)
        self.ctx = ctx

    def feed(self, raw: bytes) -> None:
        if not self.ctx.get("project") and b'"cwd"' in raw:
            try:
                cwd = json.loads(raw).get("cwd")
            except (ValueError, AttributeError):
                cwd = None
            if isinstance(cwd, str) and cwd:
                self.ctx["project"] = cwd.rstrip("/") or "/"
                self.state["project"] = self.ctx["project"]
        if b'"usage"' not in raw:
            return
        try:
            entry = json.loads(raw)
        except ValueError:
            return
        if not isinstance(entry, dict):
            return
        msg = entry.get("message")
        if not isinstance(msg, dict) or not isinstance(msg.get("usage"), dict):
            return
        model = msg.get("model") if isinstance(msg.get("model"), str) else ""
        if model == "<synthetic>":
            return
        ts = _parse_ts(entry.get("timestamp"))
        if ts is None:
            ts = self.state.get("last_ts") or os.path.getmtime(self.path)
        self.state["last_ts"] = ts
        key = str(msg.get("id") or entry.get("requestId") or entry.get("uuid")
                  or f"#{ts}")
        rec = {"key": key, "ts": ts, "model": model, "usage": msg["usage"],
               "sidechain": bool(entry.get("isSidechain"))}
        pending = self.state.get("pending")
        if pending and pending.get("key") != key:
            self._flush(pending)
        self.state["pending"] = rec

    def _row_of(self, rec: dict) -> dict:
        usage = pricing.usage_from_api(rec.get("usage"))
        is_sub = bool(self.ctx.get("is_sub")) or bool(rec.get("sidechain"))
        return _row(self.file_id, float(rec["ts"]), CLAUDE, self.ctx,
                    rec.get("model") or "", usage,
                    _long_context(rec.get("model") or "", usage, self.table),
                    is_sub, self.ctx.get("agent_type") or "")

    def _flush(self, rec: dict) -> None:
        _add(self.conn, self._row_of(rec))

    def finish_chunk(self) -> None:
        self.conn.execute("DELETE FROM pending WHERE file_id=?", (self.file_id,))
        pending = self.state.get("pending")
        if pending:
            row = self._row_of(pending)
            self.conn.execute(_PENDING_SQL, tuple(row[k] for k in _ROW_KEYS))


class _CodexJob(_FileJob):
    """Jedna sesja Codexa (rollout)."""

    def __init__(self, conn, file_id, path, state, table, ctx: dict):
        super().__init__(conn, file_id, path, state, table)
        self.ctx = ctx

    def feed(self, raw: bytes) -> None:
        if not (b'"token_count"' in raw or b'"turn_context"' in raw
                or b'"session_meta"' in raw):
            return
        try:
            event = json.loads(raw)
        except ValueError:
            return
        if not isinstance(event, dict):
            return
        payload = event.get("payload")
        if not isinstance(payload, dict):
            return
        etype = event.get("type")
        if etype == "session_meta":
            cwd = payload.get("cwd")
            if isinstance(cwd, str) and cwd:
                self.ctx["project"] = self.state["project"] = cwd.rstrip("/") or "/"
            sid = payload.get("id")
            if isinstance(sid, str) and sid:
                self.ctx["session"] = self.state["session"] = sid
            return
        if etype == "turn_context":
            model = payload.get("model")
            if isinstance(model, str) and model:
                self.state["model"] = model
            return
        if etype != "event_msg" or payload.get("type") != "token_count":
            return
        ts = _parse_ts(event.get("timestamp")) or os.path.getmtime(self.path)
        totals = codex_log.read_totals(payload)
        if totals is not None:
            usage = codex_log.delta_usage(self.state.get("totals"), totals)
            self.state["totals"] = totals
            if not codex_log.is_empty(usage):
                model = self.state.get("model") or ""
                rates = _rates(model or pricing.OPENAI_DEFAULT_MODEL, self.table)
                threshold = pricing.long_context_threshold(rates)
                long_ctx = (threshold is not None and
                            codex_log.request_prompt_tokens(payload) > threshold)
                _add(self.conn, _row(self.file_id, ts, CODEX, self.ctx, model,
                                     usage, long_ctx, False, ""))
        windows = codex_log.rate_limit_windows(payload)
        if windows:
            self.state["limits"] = record_limits(
                self.conn, CODEX,
                [(name, ts, used, reset) for name, used, reset in windows],
                self.state.get("limits") or {})


# ─── Indeks ─────────────────────────────────────────────────────────────────

def _claude_files(root: str) -> Iterable[tuple[str, dict]]:
    """(ścieżka, kontekst) dla sesji i subagentów Claude Code."""
    if not os.path.isdir(root):
        return
    for key in sorted(os.listdir(root)):
        proj = os.path.join(root, key)
        if not os.path.isdir(proj):
            continue
        for dirpath, _dirs, files in os.walk(proj):
            rel = os.path.relpath(dirpath, proj)
            parts = [] if rel == "." else rel.split(os.sep)
            for name in files:
                if not name.endswith(".jsonl"):
                    continue
                path = os.path.join(dirpath, name)
                if not parts:
                    yield path, {"session": name[:-len(".jsonl")],
                                 "project_key": key, "is_sub": False}
                elif "subagents" in parts:
                    idx = parts.index("subagents")
                    session = parts[idx - 1] if idx > 0 else ""
                    yield path, {"session": session, "project_key": key,
                                 "is_sub": True,
                                 "agent_type": _agent_type(path)}


def _agent_type(path: str) -> str:
    meta = path[:-len(".jsonl")] + ".meta.json"
    try:
        with open(meta, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return ""
    value = data.get("agentType") if isinstance(data, dict) else None
    return value if isinstance(value, str) else ""


def _codex_files(root: str) -> Iterable[tuple[str, dict]]:
    if not os.path.isdir(root):
        return
    for dirpath, _dirs, files in os.walk(root):
        for name in sorted(files):
            if name.startswith("rollout-") and name.endswith(".jsonl"):
                yield os.path.join(dirpath, name), {}


class UsageIndex:
    """Przyrostowy indeks logów Claude Code i Codexa."""

    def __init__(self, db_path: Optional[str] = None,
                 home: Optional[str] = None):
        self.home = home or os.path.expanduser("~")
        self.db_path = db_path or default_db_path(self.home)
        self.dirs = source_dirs(self.home)
        self.conn = connect(self.db_path)

    def close(self) -> None:
        self.conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def update(self, progress: Optional[Callable[[int, int], None]] = None,
               should_stop: Optional[Callable[[], bool]] = None) -> dict:
        """Doczytaj nowe fragmenty logów. Zwraca {"files": n, "bytes": b}."""
        table = pricing.effective_table()
        known = {row[0]: row[1:] for row in self.conn.execute(
            "SELECT path, id, size, mtime, offset, state FROM files")}
        todo: list[tuple[str, str, dict, Optional[tuple], int]] = []
        for provider, lister in ((CLAUDE, _claude_files), (CODEX, _codex_files)):
            for path, ctx in lister(self.dirs[provider]):
                try:
                    size = os.path.getsize(path)
                except OSError:
                    continue
                prev = known.get(path)
                if prev is not None and prev[1] == size and prev[3] == size:
                    continue
                todo.append((provider, path, ctx, prev, size))
        done_bytes = 0
        for i, (provider, path, ctx, prev, size) in enumerate(todo):
            if should_stop and should_stop():
                break
            if progress:
                progress(i, len(todo))
            done_bytes += self._index_file(provider, path, ctx, prev, size, table,
                                           should_stop)
        if progress:
            progress(len(todo), len(todo))
        return {"files": len(todo), "bytes": done_bytes}

    def _index_file(self, provider, path, ctx, prev, size, table,
                    should_stop) -> int:
        conn = self.conn
        if prev is None:
            cur = conn.execute(
                "INSERT INTO files(path, provider, size, mtime, offset, state) "
                "VALUES(?, ?, 0, 0, 0, '{}')", (path, provider))
            file_id, offset, state = cur.lastrowid, 0, {}
            conn.commit()
        else:
            file_id, _size, _mtime, offset, state_raw = prev
            try:
                state = json.loads(state_raw or "{}")
            except ValueError:
                state = {}
            if size < offset:
                # Plik skrócony albo podmieniony — liczymy go od nowa.
                conn.execute("DELETE FROM usage WHERE file_id=?", (file_id,))
                conn.execute("DELETE FROM pending WHERE file_id=?", (file_id,))
                offset, state = 0, {}
        ctx = dict(ctx)
        for key in ("project", "session"):
            if state.get(key):
                ctx[key] = state[key]
        if provider == CLAUDE:
            job: _FileJob = _ClaudeJob(conn, file_id, path, state, table, ctx)
        else:
            job = _CodexJob(conn, file_id, path, state, table, ctx)
        read = 0
        try:
            fh = open(path, "rb")
        except OSError:
            return 0
        with fh:
            fh.seek(offset)
            carry = b""
            while True:
                if should_stop and should_stop():
                    break
                data = fh.read(CHUNK_BYTES)
                if not data:
                    break
                data = carry + data
                cut = data.rfind(b"\n")
                if cut < 0:
                    carry = data          # linia dłuższa niż porcja
                    continue
                complete, carry = data[:cut + 1], data[cut + 1:]
                for raw in complete.split(b"\n"):
                    if raw.strip():
                        job.feed(raw)
                job.finish_chunk()
                offset += len(complete)
                read += len(complete)
                try:
                    mtime = os.path.getmtime(path)
                except OSError:
                    mtime = 0.0
                conn.execute(
                    "UPDATE files SET size=?, mtime=?, offset=?, state=? WHERE id=?",
                    (size, mtime, offset, json.dumps(job.state), file_id))
                conn.commit()
        # Niedopisana ostatnia linia zostaje na następny raz; plik zapamiętany
        # z bieżącym rozmiarem tylko wtedy, gdy przeczytaliśmy go do końca.
        if offset != size:
            conn.execute("UPDATE files SET size=? WHERE id=?", (offset, file_id))
            conn.commit()
        return read


__all__ = [
    "CLAUDE",
    "CODEX",
    "COPILOT",
    "LIMIT_MIN_INTERVAL",
    "SCHEMA_VERSION",
    "UsageIndex",
    "connect",
    "default_db_path",
    "record_claude_plan",
    "record_limits",
    "source_dirs",
]
