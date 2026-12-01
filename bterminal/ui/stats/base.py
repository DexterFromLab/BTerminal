"""Stats reader abstraction (T3.1).

Splits the monolithic _SessionStatsReader (legacy stats.py) into a
provider-agnostic AbstractStatsReader ABC + per-provider concrete
implementations (ClaudeStatsReader in claude.py; CopilotStatsReader
lands in T3.2).

Dataclasses:
    TokenStats  — accumulated token counts + timing for one session.
    PlanUsage   — 5h/7d window data from a plan-usage API (Claude only).

ABC:
    AbstractStatsReader — read_session_tokens / read_plan_usage /
                          read_session_cost interface used by
                          SessionStatsBar widget.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional


def format_usd(usd: float) -> str:
    """`~$0.0123` poniżej dolara, `~$12.34` powyżej (to zawsze szacunek)."""
    return f"~${usd:.4f}" if usd < 1 else f"~${usd:,.2f}"


@dataclass
class TokenStats:
    """Accumulated session tokens — provider-agnostic shape.

    The widget reads these fields directly. Tokens are integer counts;
    timestamps are timezone-aware datetimes (UTC) or None when the
    session log has no events yet.
    """

    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0
    responses: int = 0
    model: str = ""
    first_ts: Optional[datetime] = None
    last_ts: Optional[datetime] = None
    #: Koszt policzony przez czytnik dla każdej odpowiedzi osobno (według
    #: jej modelu). None → `read_session_cost` liczy go z sum i `model`.
    cost_usd: Optional[float] = None
    #: Subagenci sesji (Claude Code: Task/Agent, workflowy). Ich tokeny SĄ
    #: już wliczone w pola wyżej; tu tylko rozbicie do podpowiedzi paska.
    subagents: int = 0
    subagent_tokens: int = 0
    subagent_responses: int = 0
    subagent_cost: float = 0.0
    #: Modele bez pozycji w cenniku — wycenione w przybliżeniu.
    approx_models: list = field(default_factory=list)
    #: Żądania premium (GitHub Copilot) — None, gdy nieznane.
    premium_requests: Optional[float] = None


@dataclass
class PlanUsage:
    """Plan-usage windows from a provider's billing API.

    `five_hour` / `seven_day` are dicts with at least `utilization`
    (0.0-100.0) and `resets_at` (epoch float or ISO-8601 string), or
    None if the API didn't return that window.
    """

    five_hour: Optional[dict] = None
    seven_day: Optional[dict] = None


class AbstractStatsReader(ABC):
    """Reader interface used by SessionStatsBar.

    Concrete implementations live next to the provider whose log
    format / billing API they understand.
    """

    project_dir: str

    @abstractmethod
    def read_session_tokens(self) -> TokenStats:
        """Parse the session log file (Claude JSONL, Copilot
        events.jsonl, ...) and return accumulated token counts."""

    def read_plan_usage(self) -> Optional[PlanUsage]:
        """Return plan-usage windows or None.

        Default: None — providers without a plan-usage API leave the
        gauge blank. Override in providers like Claude that expose it.
        """
        return None

    def read_session_cost(self, stats: TokenStats) -> float:
        """Compute USD cost from token counts.

        Default: 0.0 — providers without per-token pricing leave the
        cost label at $0. Override in providers that ship a pricing
        table (Claude does so via defaults.json[providers.claude.pricing]).
        """
        return 0.0

    def set_process_getter(self, getter) -> None:
        """Zakładka podaje funkcję zwracającą PID swojego procesu (albo None).

        Czytniki, które to umieją (Claude: `~/.claude/sessions/<pid>.json`),
        wiążą się z sesją TEGO procesu zamiast zgadywać po plikach.
        """
        self._process_getter = getter

    def _process_pid(self):
        getter = getattr(self, "_process_getter", None)
        if getter is None:
            return None
        try:
            pid = getter()
        except Exception:
            return None
        return pid if isinstance(pid, int) and pid > 1 else None

    def cost_note(self) -> str:
        """Dopisek do podpowiedzi kosztu (skąd ceny, czym jest kwota).

        Default: "" — brak dopisku.
        """
        return ""

    def cost_label(self, stats: TokenStats):
        """Własny tekst pola kosztu: `(etykieta, podpowiedź)` albo None.

        Default: None — pasek pokazuje kwotę w $. Copilot zastępuje ją
        liczbą żądań premium (tak się rozlicza).
        """
        return None


__all__ = [
    "AbstractStatsReader",
    "PlanUsage",
    "TokenStats",
    "format_usd",
]
