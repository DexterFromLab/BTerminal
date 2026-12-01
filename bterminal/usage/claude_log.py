"""Parser logów sesji Claude Code razem z subagentami.

Układ plików (Claude Code 2.x):

    ~/.claude/projects/<klucz>/<sesja>.jsonl                      główna sesja
    ~/.claude/projects/<klucz>/<sesja>/subagents/**/agent-*.jsonl subagenci
    ~/.claude/projects/<klucz>/<sesja>/subagents/**/agent-*.meta.json

gdzie <klucz> to katalog projektu ze wszystkimi znakami spoza
`[a-zA-Z0-9-]` zamienionymi na `-`.

Zasady liczenia:
  * jedna odpowiedź API = jeden `message.id`. Claude Code zapisuje każdy
    blok treści (thinking, text, tool_use) w osobnej linii z tym samym id
    i tym samym `usage` — liczymy go raz (wygrywa ostatnia linia). Gdy linia
    nie ma id, kluczem jest `requestId`, `uuid`, a w ostateczności numer linii;
  * subagenci (Task/Agent, workflowy) zapisują własne pliki w katalogu
    `subagents` — ich zużycie doliczamy osobno. Starsze wersje Claude Code
    pisały subagentów do głównego pliku z `isSidechain: true` — te linie
    też trafiają do puli subagentów;
  * koszt liczymy dla każdej odpowiedzi według JEJ modelu (`pricing`);
  * pliki czytamy przyrostowo (offset), więc odświeżanie co kilka sekund
    nie parsuje od nowa wielomegabajtowych logów.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import datetime
from typing import Iterable, Optional

from bterminal.usage import pricing
from bterminal.usage.pricing import Usage

SYNTHETIC_MODEL = "<synthetic>"


def _parse_ts(value) -> Optional[datetime]:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


@dataclass
class MessageRecord:
    """Jedna odpowiedź API (po deduplikacji)."""

    model: str
    usage: Usage
    ts: Optional[datetime]
    sidechain: bool = False


@dataclass
class Bucket:
    """Suma zużycia grupy odpowiedzi."""

    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0
    cost: float = 0.0
    responses: int = 0

    def add(self, usage: Usage, cost: float) -> None:
        self.input += usage.input
        self.output += usage.output
        self.cache_read += usage.cache_read
        self.cache_write += usage.cache_write
        self.cost += cost
        self.responses += 1

    def merged(self, other: "Bucket") -> "Bucket":
        return Bucket(
            input=self.input + other.input,
            output=self.output + other.output,
            cache_read=self.cache_read + other.cache_read,
            cache_write=self.cache_write + other.cache_write,
            cost=self.cost + other.cost,
            responses=self.responses + other.responses,
        )

    @property
    def fresh_tokens(self) -> int:
        """Tokeny przetworzone od nowa (bez tanich odczytów z cache)."""
        return self.input + self.cache_write + self.output


@dataclass
class SessionSummary:
    """Zużycie jednej sesji Claude Code."""

    main: Bucket = field(default_factory=Bucket)
    subagents: Bucket = field(default_factory=Bucket)
    subagent_count: int = 0
    model: str = ""
    first_ts: Optional[datetime] = None
    last_ts: Optional[datetime] = None
    #: Modele wycenione w przybliżeniu (brak w cenniku).
    approx_models: list[str] = field(default_factory=list)

    @property
    def total(self) -> Bucket:
        return self.main.merged(self.subagents)


class _FileTail:
    """Przyrostowe czytanie jednego pliku JSONL z deduplikacją odpowiedzi."""

    def __init__(self, path: str) -> None:
        self.path = path
        self._reset()

    def _reset(self) -> None:
        self.offset = 0
        self.line_no = 0
        self.messages: dict[str, MessageRecord] = {}
        self.first_ts: Optional[datetime] = None
        self.last_ts: Optional[datetime] = None
        self.last_model = ""

    def refresh(self) -> None:
        try:
            size = os.path.getsize(self.path)
        except OSError:
            return
        if size < self.offset:
            # Plik skrócony albo podmieniony — liczymy od zera.
            self._reset()
        if size == self.offset:
            return
        try:
            with open(self.path, "rb") as fh:
                fh.seek(self.offset)
                chunk = fh.read(size - self.offset)
        except OSError:
            return
        # Ostatnia linia może być jeszcze niedopisana — zostaje na później.
        cut = chunk.rfind(b"\n")
        if cut < 0:
            return
        complete = chunk[:cut + 1]
        self.offset += len(complete)
        for raw in complete.split(b"\n"):
            if raw.strip():
                self.feed(raw.decode("utf-8", errors="replace"))

    def feed(self, line: str) -> None:
        self.line_no += 1
        try:
            entry = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            return
        if not isinstance(entry, dict):
            return
        ts = _parse_ts(entry.get("timestamp"))
        if ts is not None:
            if self.first_ts is None or ts < self.first_ts:
                self.first_ts = ts
            if self.last_ts is None or ts > self.last_ts:
                self.last_ts = ts
        msg = entry.get("message")
        if not isinstance(msg, dict):
            return
        raw_usage = msg.get("usage")
        if msg.get("role") != "assistant" and not isinstance(raw_usage, dict):
            return
        model = msg.get("model") if isinstance(msg.get("model"), str) else ""
        if model == SYNTHETIC_MODEL:
            # Komunikaty wygenerowane przez samo Claude Code (bez API).
            return
        key = (msg.get("id") or entry.get("requestId") or entry.get("uuid")
               or f"#{self.line_no}")
        self.messages[str(key)] = MessageRecord(
            model=model,
            usage=pricing.usage_from_api(raw_usage),
            ts=ts,
            sidechain=bool(entry.get("isSidechain")),
        )
        if model:
            self.last_model = model


def subagent_dir(main_path: str) -> str:
    """Katalog subagentów sesji: `<sesja>/subagents` obok pliku `<sesja>.jsonl`."""
    return os.path.join(os.path.splitext(main_path)[0], "subagents")


def _discover_subagent_logs(main_path: str) -> list[str]:
    root = subagent_dir(main_path)
    found = []
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            if name.endswith(".jsonl"):
                found.append(os.path.join(dirpath, name))
    return sorted(found)


class ClaudeSessionLog:
    """Sesja Claude Code: główny plik + pliki subagentów, czytane przyrostowo."""

    def __init__(self, main_path: str) -> None:
        self.main_path = main_path
        self._main = _FileTail(main_path)
        self._subs: dict[str, _FileTail] = {}

    def refresh(self) -> None:
        self._main.refresh()
        for path in _discover_subagent_logs(self.main_path):
            tail = self._subs.get(path)
            if tail is None:
                tail = self._subs[path] = _FileTail(path)
            tail.refresh()

    def iter_messages(self) -> Iterable[tuple[str, MessageRecord, bool]]:
        """(plik, odpowiedź, czy_subagent) dla wszystkich odpowiedzi sesji."""
        for rec in self._main.messages.values():
            yield self.main_path, rec, rec.sidechain
        for path, tail in self._subs.items():
            for rec in tail.messages.values():
                yield path, rec, True

    def summary(self, table: Optional[dict] = None) -> SessionSummary:
        table = pricing.effective_table() if table is None else table
        out = SessionSummary(model=self._main.last_model)
        resolved: dict[str, pricing.ResolvedRates] = {}
        approx: set[str] = set()
        for _path, rec, is_sub in self.iter_messages():
            res = resolved.get(rec.model)
            if res is None:
                res = resolved[rec.model] = pricing.resolve(rec.model, table)
            if not res.exact and rec.model:
                approx.add(rec.model)
            cost = pricing.usage_cost(res.rates, rec.usage)
            (out.subagents if is_sub else out.main).add(rec.usage, cost)
        out.subagent_count = sum(1 for t in self._subs.values() if t.messages)
        tails = [self._main, *self._subs.values()]
        firsts = [t.first_ts for t in tails if t.first_ts is not None]
        lasts = [t.last_ts for t in tails if t.last_ts is not None]
        out.first_ts = min(firsts) if firsts else None
        out.last_ts = max(lasts) if lasts else None
        out.approx_models = sorted(approx)
        return out


def combine_summaries(summaries: list[SessionSummary]) -> SessionSummary:
    """Suma kilku sesji (np. sesje jednej zakładki przed i po `/clear`).

    Model i lista przybliżeń — z ostatniej sesji, która je ma.
    """
    out = SessionSummary()
    approx: set[str] = set()
    for s in summaries:
        out.main = out.main.merged(s.main)
        out.subagents = out.subagents.merged(s.subagents)
        out.subagent_count += s.subagent_count
        if s.model:
            out.model = s.model
        if s.first_ts is not None and (out.first_ts is None
                                       or s.first_ts < out.first_ts):
            out.first_ts = s.first_ts
        if s.last_ts is not None and (out.last_ts is None
                                      or s.last_ts > out.last_ts):
            out.last_ts = s.last_ts
        approx.update(s.approx_models)
    out.approx_models = sorted(approx)
    return out


def parse_claude_session(main_path: str,
                         table: Optional[dict] = None) -> SessionSummary:
    """Jednorazowe podsumowanie sesji (główny plik + subagenci)."""
    log = ClaudeSessionLog(main_path)
    log.refresh()
    return log.summary(table)


__all__ = [
    "Bucket",
    "ClaudeSessionLog",
    "MessageRecord",
    "SYNTHETIC_MODEL",
    "SessionSummary",
    "combine_summaries",
    "parse_claude_session",
    "subagent_dir",
]
