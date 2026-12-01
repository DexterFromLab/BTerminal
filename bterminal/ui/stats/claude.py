"""Claude Code stats reader (T3.1 — extracted from monolithic stats.py).

Port of legacy _SessionStatsReader + _STATS_PRICING + plan-usage
fetcher into a class implementing AbstractStatsReader. Behavior is
1:1 with pre-T3 code; the abstraction lets T3.2 add a Copilot reader
without touching the widget.

Reads:
  - Session log: ~/.claude/projects/<sanitized_cwd>/*.jsonl (newest)
    + subagents: ~/.claude/projects/<sanitized_cwd>/<session>/subagents/**.jsonl
  - OAuth token: ~/.claude/.credentials.json (claudeAiOauth.accessToken)
  - Usage API:  https://api.anthropic.com/api/oauth/usage (Bearer auth)

Caches the plan-usage response for 60s so the GTK 5s refresh tick
doesn't hammer the API. Cache is module-level (shared across all
ClaudeStatsReader instances — same OAuth account would return the
same data anyway).
"""
from __future__ import annotations

import glob
import json
import os
import re
import threading
import time as _time_mod
import urllib.request
from datetime import datetime, timezone
from typing import Optional

from bterminal.ui.stats.base import AbstractStatsReader, PlanUsage, TokenStats
from bterminal.usage import pricing
from bterminal.usage import claude_registry
from bterminal.usage.claude_log import ClaudeSessionLog, combine_summaries


# ─── Plan-usage cache (module-level so all readers share) ───────────────────

_CLAUDE_CREDENTIALS_FILE = os.path.expanduser("~/.claude/.credentials.json")
_CLAUDE_USAGE_API = "https://api.anthropic.com/api/oauth/usage"
_CLAUDE_OAUTH_BETA = "oauth-2025-04-20"

_usage_cache = {"data": None, "fetched_at": 0.0, "fetching": False}
_USAGE_TTL = 60.0


def _get_claude_oauth_token() -> Optional[str]:
    """Read OAuth access token from Claude credentials file.

    Returns None if the file is missing, malformed, or the token has
    expired.
    """
    try:
        with open(_CLAUDE_CREDENTIALS_FILE, encoding="utf-8") as fh:
            creds = json.load(fh)
        oauth = creds.get("claudeAiOauth", {})
        token = oauth.get("accessToken")
        expires = oauth.get("expiresAt", 0)
        if token and expires > _time_mod.time() * 1000:
            return token
    except (OSError, json.JSONDecodeError, KeyError):
        pass
    return None


def _fetch_claude_usage() -> Optional[dict]:
    """Hit Claude's plan-usage endpoint. Returns API JSON or None."""
    token = _get_claude_oauth_token()
    if not token:
        return None
    req = urllib.request.Request(
        _CLAUDE_USAGE_API,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "claude-code/2.1.90",
            "Authorization": f"Bearer {token}",
            "anthropic-beta": _CLAUDE_OAUTH_BETA,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode())
            if "error" not in data:
                return data
    except Exception:
        pass
    return None


def _refresh_usage_cache() -> None:
    """Background-thread fetch; updates module cache in place."""
    if _usage_cache["fetching"]:
        return
    _usage_cache["fetching"] = True

    def _bg():
        try:
            data = _fetch_claude_usage()
            _usage_cache["data"] = data
            _usage_cache["fetched_at"] = _time_mod.time()
        finally:
            _usage_cache["fetching"] = False

    threading.Thread(target=_bg, daemon=True).start()


def _get_usage_cache() -> Optional[dict]:
    """Return cached usage dict, kicking off a background refresh if stale."""
    age = _time_mod.time() - _usage_cache["fetched_at"]
    if age > _USAGE_TTL:
        _refresh_usage_cache()
    return _usage_cache["data"]


# ─── Pricing (USD per 1M tokens) ────────────────────────────────────────────
#
# Jedno źródło cen: bterminal/usage/pricing.py (wbudowany cennik + nadpisania
# użytkownika). Poniższe nazwy zostają dla starszych wywołań i testów —
# to widok cennika w dawnym formacie (cache_write = zapis 5 min).

_STATS_PRICING = pricing.legacy_flat_table()
_STATS_DEFAULT_PRICE = {
    "input": pricing.DEFAULT_RATES["input"],
    "output": pricing.DEFAULT_RATES["output"],
    "cache_read": pricing.DEFAULT_RATES["cache_read"],
    "cache_write": pricing.DEFAULT_RATES["cache_write_5m"],
}

_CLAUDE_PROJECTS_DIR = os.path.expanduser("~/.claude/projects")
_CLAUDE_SESSIONS_DIR = os.path.expanduser("~/.claude/sessions")


# ─── Reader ─────────────────────────────────────────────────────────────────

class ClaudeStatsReader(AbstractStatsReader):
    """Reads Claude Code's per-session JSONL transcript (with subagents)
    and the OAuth plan-usage API.

    Tokeny i koszt liczy `bterminal.usage.claude_log`: deduplikacja
    odpowiedzi po `message.id`, doliczenie subagentów z
    `<sesja>/subagents/**.jsonl`, koszt per odpowiedź według jej modelu,
    czytanie przyrostowe.
    """

    def __init__(self, project_dir: str):
        self.project_dir = project_dir.rstrip("/")
        self._start = datetime.now(timezone.utc)
        self._cached_path: Optional[str] = None
        self._log: Optional[ClaudeSessionLog] = None
        # Sesje procesu zakładki wg rejestru ~/.claude/sessions/<pid>.json,
        # w kolejności pojawienia się (przed /clear, po /clear, …).
        self._session_logs: dict[str, ClaudeSessionLog] = {}

    def _registry_logs(self) -> Optional[list[ClaudeSessionLog]]:
        """Sesje procesu `claude` tej zakładki albo None, gdy rejestr nic
        o nim nie wie (stare Claude Code, sudo, kontener, brak PID)."""
        pid = self._process_pid()
        entry = (claude_registry.find_session_for_process(
                    pid, _CLAUDE_SESSIONS_DIR) if pid else None)
        if entry is None:
            # Proces się zakończył — zostaje ostatni znany stan zakładki.
            return list(self._session_logs.values()) or None
        path = claude_registry.find_transcript(
            entry.session_id, _CLAUDE_PROJECTS_DIR,
            (self.project_dir, entry.cwd))
        if path:
            if path not in self._session_logs:
                self._session_logs[path] = ClaudeSessionLog(path)
            # Bieżąca sesja procesu — czytają ją też ctx (claude_log collect
            # przy zamknięciu zakładki) i Comms przez _find_log_file().
            self._cached_path = path
        # Świeża sesja bez pliku (np. tuż po /clear) — pokazujemy to, co
        # zakładka już zużyła, a nie najnowszy obcy plik z katalogu.
        return list(self._session_logs.values())

    def _find_log_file(self) -> Optional[str]:
        """Plik bieżącej sesji zakładki (ctx, Comms).

        Z rejestrem procesu — sesja TEGO procesu `claude`; bez niego —
        najnowszy plik projektu.
        """
        if self._registry_logs() is not None:
            return self._cached_path
        return self._legacy_log_file()

    def _legacy_log_file(self) -> Optional[str]:
        """Locate the newest JSONL session file for this project_dir.

        Sanitizes project_dir to match Claude's directory naming under
        ~/.claude/projects/. Caches the resolved path; if the cached
        file is gone, re-resolves.
        """
        if self._cached_path and os.path.isfile(self._cached_path):
            return self._cached_path
        key = re.sub(r'[^a-zA-Z0-9-]', '-', self.project_dir)
        files = glob.glob(os.path.join(_CLAUDE_PROJECTS_DIR, key, "*.jsonl"))
        if not files:
            return None
        start_epoch = self._start.timestamp()
        recent = [f for f in files if os.path.getmtime(f) >= start_epoch]
        if recent:
            self._cached_path = max(recent, key=os.path.getmtime)
            return self._cached_path
        # Current session's JSONL may not exist yet — return newest but
        # don't cache (so a later mtime check upgrades to the real one).
        return max(files, key=os.path.getmtime)

    def _active_logs(self) -> list[ClaudeSessionLog]:
        logs = self._registry_logs()
        if logs is not None:
            return logs
        # Bez rejestru: dawna heurystyka „najnowszy plik projektu”.
        path = self._legacy_log_file()
        if not path:
            return []
        if self._log is None or self._log.main_path != path:
            self._log = ClaudeSessionLog(path)
        return [self._log]

    def read_session_tokens(self) -> TokenStats:
        stats = TokenStats()
        logs = self._active_logs()
        if not logs:
            return stats
        for log in logs:
            log.refresh()
        summary = combine_summaries([log.summary() for log in logs])
        total = summary.total
        stats.input = total.input
        stats.output = total.output
        stats.cache_read = total.cache_read
        stats.cache_write = total.cache_write
        # „Odpowiedzi” = odpowiedzi API głównej sesji; subagenci osobno.
        stats.responses = summary.main.responses
        stats.model = summary.model
        stats.first_ts = summary.first_ts
        stats.last_ts = summary.last_ts
        stats.cost_usd = total.cost
        stats.subagents = summary.subagent_count
        stats.subagent_tokens = summary.subagents.fresh_tokens
        stats.subagent_responses = summary.subagents.responses
        stats.subagent_cost = summary.subagents.cost
        stats.approx_models = list(summary.approx_models)
        return stats

    def read_plan_usage(self) -> Optional[PlanUsage]:
        data = _get_usage_cache()
        if not data:
            return None
        return PlanUsage(
            five_hour=data.get("five_hour"),
            seven_day=data.get("seven_day"),
        )

    def read_session_cost(self, stats: TokenStats) -> float:
        # Koszt policzony per odpowiedź (każda według swojego modelu).
        if stats.cost_usd is not None:
            return stats.cost_usd
        # Same sumy (np. TokenStats zbudowane ręcznie) — jeden model,
        # zapis do cache liczony jak zapis 5 min.
        usage = pricing.Usage(input=stats.input, output=stats.output,
                              cache_read=stats.cache_read,
                              cache_write_5m=stats.cache_write)
        return pricing.message_cost(stats.model or "", usage)

    def cost_note(self) -> str:
        from bterminal.i18n import _
        return _("Estimate at Anthropic API prices (price list of {date}). "
                 "On a Pro/Max plan this is the API-equivalent value of the "
                 "usage, not your bill.").format(date=pricing.PRICING_UPDATED)


__all__ = [
    "ClaudeStatsReader",
    # Module-level helpers re-exported for legacy callers / tests
    "_get_claude_oauth_token",
    "_fetch_claude_usage",
    "_get_usage_cache",
    "_STATS_PRICING",
    "_STATS_DEFAULT_PRICE",
    "_CLAUDE_PROJECTS_DIR",
]
