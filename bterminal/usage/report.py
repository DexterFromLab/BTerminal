"""Raport zużycia agentów z indeksu (`bterminal.usage.index`).

Koszt liczymy przy budowaniu raportu, z bieżącego cennika (wbudowany +
`~/.config/bterminal/pricing.json`) — zmiana ceny w Opcjach od razu
zmienia raport, bez przebudowy indeksu. Copilot nie ma ceny za token:
jego tokeny wchodzą do sum, a koszt podajemy w żądaniach premium.
"""
from __future__ import annotations

import glob
import os
import sqlite3
import time
from dataclasses import dataclass, field
from typing import Optional

from bterminal.usage import index as usage_index
from bterminal.usage import pricing
from bterminal.usage.pricing import Usage

HOUR = 3600
DAY = 24 * HOUR
#: Do tej długości okresu wykres tokenów ma słupki godzinowe.
HOURLY_SERIES_MAX = 2 * DAY

PROVIDERS = (usage_index.CLAUDE, usage_index.CODEX, usage_index.COPILOT)


@dataclass
class Totals:
    """Suma zużycia grupy wierszy."""

    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0
    cost: float = 0.0
    responses: int = 0
    premium: float = 0.0
    sessions: set = field(default_factory=set)
    hours: set = field(default_factory=set)
    runs: set = field(default_factory=set)
    providers: set = field(default_factory=set)
    last_ts: float = 0.0

    def add(self, usage: Usage, cost: float, responses: int, hour: int,
            session_key: tuple, provider: str, run_key=None) -> None:
        self.input += usage.input
        self.output += usage.output
        self.cache_read += usage.cache_read
        self.cache_write += usage.cache_write
        self.cost += cost
        self.responses += responses
        self.hours.add(hour)
        self.sessions.add(session_key)
        self.providers.add(provider)
        if run_key is not None:
            self.runs.add(run_key)
        self.last_ts = max(self.last_ts, hour + HOUR)

    @property
    def fresh_tokens(self) -> int:
        """Tokeny przetworzone od nowa (bez tanich odczytów z cache)."""
        return self.input + self.cache_write + self.output

    @property
    def tokens_per_hour(self) -> float:
        """Świeże tokeny na godzinę aktywności (godziny z jakimkolwiek
        zużyciem w tej grupie)."""
        return self.fresh_tokens / len(self.hours) if self.hours else 0.0


@dataclass
class Report:
    since: float
    until: float
    provider: Optional[str]
    total: Totals = field(default_factory=Totals)
    by_provider: dict = field(default_factory=dict)
    by_project: dict = field(default_factory=dict)
    by_model: dict = field(default_factory=dict)
    by_agent: dict = field(default_factory=dict)
    #: [(początek przedziału, {provider: świeże tokeny}, {provider: koszt})]
    series: list = field(default_factory=list)
    bucket: int = DAY
    #: {(provider, okno): [(ts, % zużycia)]}
    limits: dict = field(default_factory=dict)
    #: {(provider, okno): (ts, % zużycia, reset)} — najnowszy punkt w ogóle
    latest_limits: dict = field(default_factory=dict)
    #: Pierwsza próbka limitów Claude zapisana przez BTerminal (albo None).
    claude_history_since: Optional[float] = None
    approx_models: set = field(default_factory=set)
    model_provider: dict = field(default_factory=dict)


def _bucket_start(hour: int, bucket: int) -> int:
    if bucket == HOUR:
        return hour
    lt = time.localtime(hour)
    return int(time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0,
                            0, 0, -1)))


def _bucket_starts(since: float, until: float, bucket: int) -> list[int]:
    starts = []
    cur = _bucket_start(int(since // HOUR) * HOUR, bucket)
    while cur < until:
        starts.append(cur)
        if bucket == HOUR:
            cur += HOUR
        else:
            # Następna lokalna północ (zmiana czasu → doba 23/25 h).
            cur = _bucket_start(cur + DAY + 2 * HOUR, DAY)
    return starts


_SELECT = ("SELECT provider, hour, project, session, agent_type, is_sub, model, "
           "speed, geo, long, input, output, cache_read, cache_write_5m, "
           "cache_write_1h, web_search, responses, file_id FROM {table} "
           "WHERE hour >= ? AND hour < ?")


def _rows(conn: sqlite3.Connection, since: float, until: float,
          provider: Optional[str]):
    lo, hi = int(since // HOUR) * HOUR, int(until)
    for tbl in ("usage", "pending"):
        sql = _SELECT.format(table=tbl)
        args: list = [lo, hi]
        if provider:
            sql += " AND provider = ?"
            args.append(provider)
        yield from conn.execute(sql, args)


def _copilot_rows(home: str, since: float, until: float):
    """Sesje Copilota z okresu: (godzina, projekt, sesja, model, TokenStats)."""
    from bterminal.ui.stats.copilot import parse_copilot_session, session_cwd

    root = usage_index.source_dirs(home)[usage_index.COPILOT]
    for path in glob.glob(os.path.join(root, "*", "events.jsonl")):
        try:
            if os.path.getmtime(path) < since:
                continue
        except OSError:
            continue
        stats = parse_copilot_session(path)
        last = stats.last_ts.timestamp() if stats.last_ts else None
        if last is None or not (since <= last < until):
            continue
        if not (stats.input or stats.output or stats.cache_read
                or stats.premium_requests):
            continue
        project = (session_cwd(path) or "").rstrip("/")
        session = os.path.basename(os.path.dirname(path))
        yield int(last // HOUR) * HOUR, project, session, stats


def build_report(since: float, until: Optional[float] = None,
                 provider: Optional[str] = None,
                 db_path: Optional[str] = None,
                 home: Optional[str] = None,
                 table: Optional[dict] = None) -> Report:
    """Raport zużycia z okresu [since, until) — opcjonalnie jednego agenta."""
    home = home or os.path.expanduser("~")
    until = time.time() if until is None else until
    table = pricing.effective_table() if table is None else table
    db_path = db_path or usage_index.default_db_path(home)
    rep = Report(since=since, until=until, provider=provider)
    rep.bucket = HOUR if until - since <= HOURLY_SERIES_MAX else DAY
    series: dict[int, tuple[dict, dict]] = {
        start: ({}, {}) for start in _bucket_starts(since, until, rep.bucket)}

    resolved: dict[tuple, tuple[dict, bool]] = {}

    def rates_for(prov: str, model: str) -> tuple[dict, bool]:
        key = (prov, model)
        if key not in resolved:
            name = model or (pricing.OPENAI_DEFAULT_MODEL
                             if prov == usage_index.CODEX else "")
            res = pricing.resolve(name, table)
            resolved[key] = (res.rates, res.exact and bool(model))
        return resolved[key]

    def account(prov, hour, project, session, agent_key, model, usage, cost,
                responses, run_key, premium=0.0):
        skey = (prov, session)
        for bucket_map, key in ((rep.by_provider, prov),
                                (rep.by_project, project or "?"),
                                (rep.by_model, model or "?"),
                                (rep.by_agent, agent_key)):
            tot = bucket_map.get(key)
            if tot is None:
                tot = bucket_map[key] = Totals()
            tot.add(usage, cost, responses, hour, skey, prov, run_key)
            tot.premium += premium
        rep.total.add(usage, cost, responses, hour, skey, prov, run_key)
        rep.total.premium += premium
        rep.model_provider.setdefault(model or "?", prov)
        start = _bucket_start(hour, rep.bucket)
        slot = series.get(start)
        if slot is not None:
            tokens, costs = slot
            tokens[prov] = tokens.get(prov, 0) + usage.input + \
                usage.cache_write + usage.output
            costs[prov] = costs.get(prov, 0.0) + cost

    conn = usage_index.connect(db_path)
    try:
        for (prov, hour, project, session, agent_type, is_sub, model, speed, geo,
             long_ctx, inp, out, c_read, cw5, cw1, web, responses,
             file_id) in _rows(conn, since, until, provider):
            usage = Usage(input=inp, output=out, cache_read=c_read,
                          cache_write_5m=cw5, cache_write_1h=cw1,
                          web_search=web, speed=speed, geo=geo)
            rates, exact = rates_for(prov, model)
            if not exact:
                rep.approx_models.add(model or "?")
            cost = pricing.usage_cost(rates, usage, long_context=bool(long_ctx))
            agent_key = (agent_type or "", bool(is_sub))
            run_key = file_id if is_sub and agent_type else (prov, session)
            account(prov, hour, project, session, agent_key, model, usage,
                    cost, responses, run_key)
        if provider in (None, usage_index.COPILOT):
            for hour, project, session, stats in _copilot_rows(home, since, until):
                usage = Usage(input=stats.input, output=stats.output,
                              cache_read=stats.cache_read,
                              cache_write_5m=stats.cache_write)
                account(usage_index.COPILOT, hour, project, session, ("", False),
                        stats.model or "", usage, 0.0, stats.responses,
                        (usage_index.COPILOT, session),
                        premium=stats.premium_requests or 0.0)
        _read_limits(conn, rep, since, until, provider)
    finally:
        conn.close()
    rep.series = [(start, tokens, costs)
                  for start, (tokens, costs) in sorted(series.items())]
    return rep


def _read_limits(conn, rep: Report, since: float, until: float,
                 provider: Optional[str]) -> None:
    sql = ("SELECT provider, window, ts, used FROM limits "
           "WHERE ts >= ? AND ts < ?")
    args: list = [int(since), int(until) + 1]
    if provider:
        sql += " AND provider = ?"
        args.append(provider)
    for prov, window, ts, used in conn.execute(sql + " ORDER BY ts", args):
        rep.limits.setdefault((prov, window), []).append((ts, used))
    for prov, window, ts, used, resets in conn.execute(
            "SELECT provider, window, ts, used, resets_at FROM limits l "
            "WHERE ts = (SELECT MAX(ts) FROM limits m WHERE m.provider = "
            "l.provider AND m.window = l.window)"):
        if provider and prov != provider:
            continue
        rep.latest_limits[(prov, window)] = (ts, used, resets)
    row = conn.execute("SELECT MIN(ts) FROM limits WHERE provider = ?",
                       (usage_index.CLAUDE,)).fetchone()
    rep.claude_history_since = row[0] if row and row[0] is not None else None


__all__ = [
    "DAY",
    "HOUR",
    "PROVIDERS",
    "Report",
    "Totals",
    "build_report",
]
