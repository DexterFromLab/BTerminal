"""Codex stats reader.

Czyta log sesji Codex CLI:
`~/.codex/sessions/RRRR/MM/DD/rollout-<czas>-<uuid>.jsonl`.

Format (codex-cli 0.167.2), linia = obiekt JSON z polami `timestamp`,
`type`, `payload`:
  * `session_meta`                — pierwsza linia; `payload.cwd` = katalog sesji.
  * `turn_context`                — `payload.model` = bieżący model.
  * `event_msg` / `token_count`   — `payload.info.total_token_usage` to
    SKUMULOWANE tokeny sesji (wystarczy ostatnie zdarzenie),
    `payload.rate_limits.{primary,secondary}` = limity planu
    (`used_percent`, `window_minutes`, `resets_at` w sekundach epoki).
  * `event_msg` / `task_complete` — koniec jednej odpowiedzi agenta.

Okna limitów przypisujemy po długości, nie po nazwie: w planie „prolite”
`primary` jest tygodniowe (10080 min), a `secondary` bywa puste.

Czytamy przyrostowo (offset w pliku), więc odświeżanie paska co 5 s nie
parsuje od nowa wielomegabajtowego logu. Koszt w USD nie jest zapisywany
w logu Codexa (provider deklaruje `cost_in_log=false`) — liczymy go sami
z cennika OpenAI (`bterminal.usage.pricing`) dla każdego żądania według
jego modelu i pokazujemy jako szacunek (`cost_label`).

Plik sesji wybieramy po `cwd` z `session_meta` (a nie „najnowszy na
dysku”, jak robi czytnik Copilota), wśród plików zmienionych po
utworzeniu czytnika — żeby nie przypiąć się do starej sesji tego samego
katalogu, zanim nowa zdąży zapisać pierwszą linię.
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime
from typing import Optional

from bterminal.i18n import _
from bterminal.ui.stats.base import (
    AbstractStatsReader, PlanUsage, TokenStats, format_usd,
)
from bterminal.usage import codex_log, pricing

_CODEX_SESSIONS_DIR = os.path.expanduser("~/.codex/sessions")

#: Ile najnowszych plików sesji sprawdzamy przy szukaniu sesji projektu.
_MAX_CANDIDATES = 200
#: Zapas na różnicę czasu między startem zakładki a pierwszym zapisem logu.
_START_SLACK_SEC = 5.0
#: Okna krótsze lub równe temu progowi (w minutach) traktujemy jak „5h”.
_SHORT_WINDOW_MAX_MIN = codex_log.SHORT_WINDOW_MAX_MIN


def _parse_ts(value) -> Optional[datetime]:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _session_cwd(path: str) -> Optional[str]:
    """`cwd` z pierwszej linii (`session_meta`) albo None."""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            first = fh.readline()
    except OSError:
        return None
    try:
        event = json.loads(first)
    except (json.JSONDecodeError, ValueError):
        return None
    if not isinstance(event, dict) or event.get("type") != "session_meta":
        return None
    payload = event.get("payload") or {}
    cwd = payload.get("cwd") if isinstance(payload, dict) else None
    return cwd.rstrip("/") if isinstance(cwd, str) and cwd else None


def _window_to_plan_slot(window: dict) -> tuple[Optional[str], Optional[dict]]:
    """Limit Codexa → (pole PlanUsage, dict dla paska) albo (None, None)."""
    if not isinstance(window, dict):
        return None, None
    pct = window.get("used_percent")
    if pct is None:
        return None, None
    minutes = window.get("window_minutes")
    slot = "five_hour"
    if isinstance(minutes, (int, float)) and minutes > _SHORT_WINDOW_MAX_MIN:
        slot = "seven_day"
    info = {"utilization": float(pct)}
    resets_at = window.get("resets_at")
    if isinstance(resets_at, (int, float)) and resets_at > 0:
        info["resets_at"] = float(resets_at)
    return slot, info


class _CodexLogState:
    """Stan parsowania jednego pliku — aktualizowany przyrostowo."""

    def __init__(self) -> None:
        self.offset = 0
        self.tokens = TokenStats()
        self.plan: Optional[PlanUsage] = None
        self.cost = 0.0
        self.approx: set[str] = set()
        self._totals: Optional[dict] = None

    def feed(self, line: str) -> None:
        line = line.strip()
        if not line:
            return
        try:
            event = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            return
        if not isinstance(event, dict):
            return

        ts = _parse_ts(event.get("timestamp"))
        if ts is not None:
            if self.tokens.first_ts is None or ts < self.tokens.first_ts:
                self.tokens.first_ts = ts
            if self.tokens.last_ts is None or ts > self.tokens.last_ts:
                self.tokens.last_ts = ts

        payload = event.get("payload")
        if not isinstance(payload, dict):
            return
        etype = event.get("type")

        if etype == "turn_context":
            model = payload.get("model")
            if isinstance(model, str) and model:
                self.tokens.model = model
            return

        if etype != "event_msg":
            return
        ptype = payload.get("type")
        if ptype == "task_complete":
            self.tokens.responses += 1
        elif ptype == "token_count":
            self._apply_token_count(payload)

    def _apply_token_count(self, payload: dict) -> None:
        totals = codex_log.read_totals(payload)
        if totals is not None:
            cached = totals["cached_input_tokens"]
            written = totals["cache_write_input_tokens"]
            # API OpenAI liczy odczyt (i zapis) cache wewnątrz input_tokens.
            self.tokens.input = max(totals["input_tokens"] - cached - written, 0)
            self.tokens.cache_read = cached
            self.tokens.cache_write = written
            self.tokens.output = totals["output_tokens"]
            self._add_cost(codex_log.delta_usage(self._totals, totals),
                           codex_log.request_prompt_tokens(payload))
            self._totals = totals
        limits = payload.get("rate_limits")
        if isinstance(limits, dict):
            plan = PlanUsage()
            for key in ("primary", "secondary"):
                slot, data = _window_to_plan_slot(limits.get(key))
                if slot and getattr(plan, slot) is None:
                    setattr(plan, slot, data)
            if plan.five_hour or plan.seven_day:
                self.plan = plan

    def _add_cost(self, usage: pricing.Usage, prompt_tokens: int) -> None:
        """Koszt jednego żądania według bieżącego modelu sesji."""
        if codex_log.is_empty(usage):
            return
        model = self.tokens.model or pricing.OPENAI_DEFAULT_MODEL
        res = pricing.resolve(model)
        if not res.exact or not self.tokens.model:
            self.approx.add(self.tokens.model or "?")
        threshold = pricing.long_context_threshold(res.rates)
        long_ctx = threshold is not None and prompt_tokens > threshold
        self.cost += pricing.usage_cost(res.rates, usage, long_context=long_ctx)


def parse_codex_log(path: str) -> dict:
    """Jednorazowe parsowanie całego pliku → {"tokens": TokenStats, "plan": PlanUsage|None}."""
    state = _CodexLogState()
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                state.feed(line)
    except OSError:
        pass
    return {"tokens": state.tokens, "plan": state.plan}


class CodexStatsReader(AbstractStatsReader):
    """Statystyki bieżącej sesji Codexa w katalogu projektu."""

    def __init__(self, project_dir: str, sessions_dir: Optional[str] = None,
                 started_at: Optional[float] = None):
        self.project_dir = project_dir.rstrip("/") if project_dir else ""
        self._sessions_dir = sessions_dir or _CODEX_SESSIONS_DIR
        self._started_at = time.time() if started_at is None else started_at
        self._path: Optional[str] = None
        self._state = _CodexLogState()

    # ─── Wybór pliku sesji ─────────────────────────────────────────────────

    def _find_log_file(self) -> Optional[str]:
        if self._path and os.path.isfile(self._path):
            return self._path
        self._path = None
        self._state = _CodexLogState()
        candidates: list[tuple[float, str]] = []
        for root, _dirs, files in os.walk(self._sessions_dir):
            for name in files:
                if not (name.startswith("rollout-") and name.endswith(".jsonl")):
                    continue
                full = os.path.join(root, name)
                try:
                    mtime = os.path.getmtime(full)
                except OSError:
                    continue
                if mtime + _START_SLACK_SEC < self._started_at:
                    continue
                candidates.append((mtime, full))
        candidates.sort(reverse=True)
        for _mtime, full in candidates[:_MAX_CANDIDATES]:
            if _session_cwd(full) == self.project_dir:
                self._path = full
                return full
        return None

    def _refresh(self) -> None:
        path = self._find_log_file()
        if not path:
            return
        try:
            size = os.path.getsize(path)
        except OSError:
            return
        if size < self._state.offset:
            # Plik skrócony albo podmieniony — liczymy od zera.
            self._state = _CodexLogState()
        if size == self._state.offset:
            return
        try:
            with open(path, "rb") as fh:
                fh.seek(self._state.offset)
                chunk = fh.read(size - self._state.offset)
        except OSError:
            return
        # Ostatnia linia może być jeszcze niedopisana — zostawiamy ją na
        # następny odczyt, przesuwając offset tylko do ostatniego '\n'.
        cut = chunk.rfind(b"\n")
        if cut < 0:
            return
        complete = chunk[:cut + 1]
        self._state.offset += len(complete)
        for raw in complete.split(b"\n"):
            if raw:
                self._state.feed(raw.decode("utf-8", errors="replace"))

    # ─── API czytnika ──────────────────────────────────────────────────────

    def read_session_tokens(self) -> TokenStats:
        self._refresh()
        src = self._state.tokens
        return TokenStats(
            input=src.input, output=src.output,
            cache_read=src.cache_read, cache_write=src.cache_write,
            responses=src.responses, model=src.model,
            first_ts=src.first_ts, last_ts=src.last_ts,
            cost_usd=self._state.cost,
            approx_models=sorted(self._state.approx),
        )

    def read_plan_usage(self) -> Optional[PlanUsage]:
        self._refresh()
        return self._state.plan

    def read_session_cost(self, stats: TokenStats) -> float:
        return stats.cost_usd or 0.0

    def cost_note(self) -> str:
        return _("Estimate at OpenAI API prices (price list of {date}). "
                 "When Codex is signed in with ChatGPT, usage is covered by "
                 "the plan — this is the API-equivalent value, not your "
                 "bill.").format(date=pricing.PRICING_UPDATED)

    def cost_label(self, stats: TokenStats):
        """Szacunek w $ z cennika OpenAI (log Codexa nie ma kwot)."""
        if not (stats.input or stats.output or stats.cache_read):
            return None
        tip = [_("Estimated cost"), self.cost_note()]
        if stats.approx_models:
            tip.append(_("Approximate price (model missing from the price "
                         "list): {models}").format(
                             models=", ".join(stats.approx_models)))
        return ("💰 " + format_usd(stats.cost_usd or 0.0), "\n".join(tip))


__all__ = [
    "CodexStatsReader",
    "parse_codex_log",
    "_CODEX_SESSIONS_DIR",
]
