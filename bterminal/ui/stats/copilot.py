"""Copilot stats reader (T3.2).

Reads GitHub Copilot CLI's per-session event log
(`~/.copilot/session-state/<uuid>/events.jsonl`).

Format prawdziwego Copilot CLI (1.0.4x, sprawdzone na sesjach z dysku):

  * `workspace.yaml` obok `events.jsonl` ma pole `cwd:`, a zdarzenie
    `session.start` — `data.context.cwd`. Po nim dopasowujemy sesję do
    katalogu projektu zakładki (wcześniej brany był najnowszy log z dysku,
    więc zakładka pokazywała sesję z zupełnie innego projektu);
  * każda odpowiedź modelu to `assistant.message` z `data.outputTokens`
    (wejścia nie podaje) — z nich liczba odpowiedzi i bieżące tokeny
    wyjściowe;
  * `session.shutdown` ma pełne rozliczenie: `modelMetrics.<model>.usage`
    (`inputTokens` liczy też tokeny z cache — jak w API OpenAI —
    `outputTokens`, `cacheReadTokens`, `cacheWriteTokens`) i
    `totalPremiumRequests`. Po zamknięciu sesji te liczby zastępują
    bieżące sumy;
  * `modelMetrics.<model>.requests.cost` to ŻĄDANIA PREMIUM (równe
    `totalPremiumRequests`), a nie dolary. Copilot rozlicza się
    żądaniami premium w ramach subskrypcji, nie tokenami, więc pasek nie
    pokazuje kwoty w $, tylko liczbę żądań premium.

Starszy, umowny format (fixture'y testów, atrapa CLI w testach): tokeny w
`tool.execution_complete.data.usage`, a odpowiedzi = liczba tych zdarzeń
— nadal obsługiwany, gdy w logu nie ma `assistant.message`.

Plan-usage capability stays False (Copilot has no public usage API
analogous to Claude's /api/oauth/usage), so read_plan_usage() inherits
the default `None` from the base class.
"""
from __future__ import annotations

import glob
import json
import os
from datetime import datetime, timezone
from typing import Optional

from bterminal.i18n import _
from bterminal.ui.stats.base import AbstractStatsReader, TokenStats


_COPILOT_SESSION_STATE_DIR = os.path.expanduser("~/.copilot/session-state")

# Ile pierwszych linii events.jsonl przeglądamy w poszukiwaniu session.start.
_START_SCAN_LINES = 20


def _norm_dir(path: str) -> str:
    return os.path.realpath(os.path.expanduser(path)).rstrip("/") or "/"


def _yaml_cwd(session_dir: str) -> Optional[str]:
    try:
        with open(os.path.join(session_dir, "workspace.yaml"),
                  encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if line.startswith("cwd:"):
                    value = line[len("cwd:"):].strip()
                    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                        value = value[1:-1]
                    return value or None
    except OSError:
        pass
    return None


def _start_event_cwd(events_path: str) -> Optional[str]:
    try:
        with open(events_path, encoding="utf-8", errors="replace") as fh:
            for _i in range(_START_SCAN_LINES):
                line = fh.readline()
                if not line:
                    break
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(event, dict) or event.get("type") != "session.start":
                    continue
                data = event.get("data")
                context = data.get("context") if isinstance(data, dict) else None
                cwd = context.get("cwd") if isinstance(context, dict) else None
                return cwd if isinstance(cwd, str) and cwd else None
    except OSError:
        pass
    return None


def session_cwd(events_path: str) -> Optional[str]:
    """Katalog roboczy sesji Copilota albo None (nieznany / stary format)."""
    return _yaml_cwd(os.path.dirname(events_path)) or _start_event_cwd(events_path)


def _num(value) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _fmt_requests(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else f"{value:.2f}"


class CopilotStatsReader(AbstractStatsReader):
    """Reads ~/.copilot/session-state/<uuid>/events.jsonl.

    Sesję wybiera po katalogu roboczym (`project_dir`); log z innym
    katalogiem nigdy nie trafia na pasek zakładki. Logi bez zapisanego
    katalogu (stary format) są brane tylko wtedy, gdy nie ma żadnego
    dopasowanego.
    """

    def __init__(self, project_dir: str):
        self.project_dir = project_dir.rstrip("/") if project_dir else ""
        self._cached_path: Optional[str] = None
        self._start = datetime.now(timezone.utc).timestamp()
        # Override-able from outside for tests / multi-version support.
        self._session_state_dir = _COPILOT_SESSION_STATE_DIR
        self._cwd_cache: dict[str, str] = {}

    # ─── Log file resolution ────────────────────────────────────────────────

    def _cwd_of(self, events_path: str) -> Optional[str]:
        cwd = self._cwd_cache.get(events_path)
        if cwd is None:
            cwd = session_cwd(events_path)
            if cwd:
                self._cwd_cache[events_path] = cwd
        return cwd

    def _find_log_file(self) -> Optional[str]:
        """Najnowsza sesja z katalogu projektu zakładki.

        Rozwiązywane przy każdym odczycie (a nie raz na zawsze), żeby nowa
        sesja w tej samej zakładce zastąpiła poprzednią.
        """
        files = glob.glob(os.path.join(self._session_state_dir, "*", "events.jsonl"))
        if not files:
            return None
        want = _norm_dir(self.project_dir) if self.project_dir else None
        matching, unknown = [], []
        for path in files:
            cwd = self._cwd_of(path)
            if cwd is None:
                unknown.append(path)
            elif want is None or _norm_dir(cwd) == want:
                matching.append(path)
        pool = matching or unknown

        def mtime(path: str) -> float:
            try:
                return os.path.getmtime(path)
            except OSError:
                return 0.0

        if not pool:
            return None
        recent = [p for p in pool if mtime(p) >= self._start]
        self._cached_path = max(recent or pool, key=mtime)
        return self._cached_path

    # ─── Token accumulation ────────────────────────────────────────────────

    def read_session_tokens(self) -> TokenStats:
        path = self._find_log_file()
        if not path:
            return TokenStats()
        return self._read_path(path)

    def _read_path(self, path: str) -> TokenStats:
        """Zużycie jednej sesji (cały plik `events.jsonl`)."""
        stats = TokenStats()
        self._scan = {"assistant_messages": 0, "tool_completes": 0,
                      "shutdown": None}
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    self._process_event(event, stats)
        except OSError:
            return stats
        scan = self._scan
        # Prawdziwy Copilot: odpowiedź modelu = assistant.message. Stary
        # format nie ma tych zdarzeń — wtedy liczymy wykonania narzędzi.
        stats.responses = (scan["assistant_messages"]
                           or scan["tool_completes"])
        if scan["shutdown"] is not None:
            self._apply_shutdown(scan["shutdown"], stats)
        return stats

    def _process_event(self, event: dict, stats: TokenStats) -> None:
        """Update `stats` in place based on a single events.jsonl event."""
        if not isinstance(event, dict):
            return
        scan = getattr(self, "_scan", None)
        if scan is None:
            scan = self._scan = {"assistant_messages": 0, "tool_completes": 0,
                                 "shutdown": None}

        # Timestamps appear on every event — track session bounds.
        ts_str = event.get("timestamp", "")
        if ts_str:
            try:
                ts = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
                if stats.first_ts is None or ts < stats.first_ts:
                    stats.first_ts = ts
                if stats.last_ts is None or ts > stats.last_ts:
                    stats.last_ts = ts
            except ValueError:
                pass

        evt_type = event.get("type", "")
        data = event.get("data") or {}
        if not isinstance(data, dict):
            if evt_type == "tool.execution_complete":
                scan["tool_completes"] += 1
            return

        if evt_type == "session.start":
            model = data.get("model")
            if isinstance(model, str) and model:
                stats.model = model

        elif evt_type == "session.model_change":
            model = data.get("newModel")
            if isinstance(model, str) and model:
                stats.model = model

        elif evt_type == "assistant.message":
            scan["assistant_messages"] += 1
            stats.output += int(_num(data.get("outputTokens")))
            model = data.get("model")
            if isinstance(model, str) and model:
                stats.model = model

        elif evt_type == "session.shutdown":
            scan["shutdown"] = data

        elif evt_type == "tool.execution_complete":
            scan["tool_completes"] += 1
            usage = data.get("usage") or {}
            if isinstance(usage, dict):
                # Stary format: camelCase albo snake_case.
                stats.input += int(
                    usage.get("inputTokens",
                              usage.get("input_tokens", 0)) or 0
                )
                stats.output += int(
                    usage.get("outputTokens",
                              usage.get("output_tokens", 0)) or 0
                )
                stats.cache_read += int(
                    usage.get("cacheReadTokens",
                              usage.get("cache_read_input_tokens", 0)) or 0
                )
                stats.cache_write += int(
                    usage.get("cacheWriteTokens",
                              usage.get("cacheCreationTokens",
                                        usage.get("cache_creation_input_tokens",
                                                  0))) or 0
                )

    @staticmethod
    def _apply_shutdown(data: dict, stats: TokenStats) -> None:
        """Rozliczenie z `session.shutdown`: żądania premium i — gdy są —
        pełne tokeny z `modelMetrics.<model>.usage`."""
        metrics = data.get("modelMetrics")
        metrics = metrics if isinstance(metrics, dict) else {}
        premium = data.get("totalPremiumRequests")
        if premium is None:
            premium = sum(
                _num((m.get("requests") or {}).get("cost"))
                for m in metrics.values()
                if isinstance(m, dict) and isinstance(m.get("requests"), dict))
        stats.premium_requests = _num(premium)

        usages = [m.get("usage") for m in metrics.values()
                  if isinstance(m, dict) and isinstance(m.get("usage"), dict)]
        if usages:
            inp = sum(int(_num(u.get("inputTokens"))) for u in usages)
            cache_read = sum(int(_num(u.get("cacheReadTokens"))) for u in usages)
            stats.input = max(inp - cache_read, 0)
            stats.cache_read = cache_read
            stats.cache_write = sum(int(_num(u.get("cacheWriteTokens")))
                                    for u in usages)
            stats.output = sum(int(_num(u.get("outputTokens"))) for u in usages)
        current = data.get("currentModel")
        if isinstance(current, str) and current:
            stats.model = current

    # ─── Cost: żądania premium, nie dolary ─────────────────────────────────

    def read_session_cost(self, stats: TokenStats) -> float:
        """Copilot nie ma ceny za token — kwoty w $ nie liczymy."""
        return 0.0

    def cost_label(self, stats: TokenStats):
        note = _("GitHub Copilot bills premium requests, not tokens.")
        if stats.premium_requests is None:
            return ("💰 n/a",
                    note + "\n" + _("The number of premium requests appears "
                                    "when the session ends."))
        n = _fmt_requests(stats.premium_requests)
        return ("💰 " + _("{n} premium req.").format(n=n),
                note + "\n" + _("Premium requests in this session: {n}").format(n=n))


def parse_copilot_session(events_path: str) -> TokenStats:
    """Zużycie jednej sesji Copilota (okno „Zużycie agentów”)."""
    return CopilotStatsReader("")._read_path(events_path)


__all__ = [
    "CopilotStatsReader",
    "_COPILOT_SESSION_STATE_DIR",
    "parse_copilot_session",
    "session_cwd",
]
