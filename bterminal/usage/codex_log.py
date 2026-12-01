"""Zużycie z logu sesji Codex CLI — wspólne dla paska zakładki i indeksu.

Log: `~/.codex/sessions/RRRR/MM/DD/rollout-<czas>-<uuid>.jsonl`, linia =
`{"timestamp", "type", "payload"}` (codex-cli 0.167.2):

  * `session_meta`               — `payload.cwd`, `payload.id`;
  * `turn_context`               — `payload.model` = model kolejnych żądań;
  * `event_msg` / `token_count`  — po każdym żądaniu do modelu:
      `info.total_token_usage`  — SKUMULOWANE tokeny sesji,
      `info.last_token_usage`   — tokeny tego jednego żądania,
      `rate_limits.{primary,secondary}` — limity planu (`used_percent`,
      `window_minutes`, `resets_at` w sekundach epoki).

Tokeny jednego żądania liczymy jako RÓŻNICĘ sum skumulowanych między
kolejnymi zdarzeniami — zdarzenie powtórzone z tymi samymi sumami (np.
sama aktualizacja limitów) nie dolicza nic drugi raz.

Semantyka pól jak w API OpenAI: `cached_input_tokens` (i zapis do cache)
zawierają się w `input_tokens`, `reasoning_output_tokens` w
`output_tokens` (`total_tokens == input_tokens + output_tokens`).
"""
from __future__ import annotations

from typing import Optional

from bterminal.usage.pricing import Usage

TOTAL_KEYS = ("input_tokens", "cached_input_tokens", "output_tokens",
              "cache_write_input_tokens")

#: Okna limitów dłuższe niż doba traktujemy jak tygodniowe („7d”).
SHORT_WINDOW_MAX_MIN = 24 * 60


def _int(value) -> int:
    try:
        return max(int(value or 0), 0)
    except (TypeError, ValueError):
        return 0


def read_totals(payload: dict) -> Optional[dict]:
    """Sumy skumulowane z `token_count` albo None."""
    info = payload.get("info") if isinstance(payload, dict) else None
    total = info.get("total_token_usage") if isinstance(info, dict) else None
    if not isinstance(total, dict):
        return None
    return {k: _int(total.get(k)) for k in TOTAL_KEYS}


def request_prompt_tokens(payload: dict) -> int:
    """Tokeny wejścia jednego żądania (`last_token_usage.input_tokens`)."""
    info = payload.get("info") if isinstance(payload, dict) else None
    last = info.get("last_token_usage") if isinstance(info, dict) else None
    return _int(last.get("input_tokens")) if isinstance(last, dict) else 0


def delta_usage(prev: Optional[dict], cur: dict) -> Usage:
    """Zużycie między dwoma stanami sum skumulowanych.

    Brak poprzedniego stanu albo spadek którejś sumy (nowa sesja w tym
    samym pliku, kompakcja) → liczymy od zera, czyli całe `cur`.
    """
    if prev is None or any(cur[k] < prev.get(k, 0) for k in TOTAL_KEYS):
        d = dict(cur)
    else:
        d = {k: cur[k] - prev.get(k, 0) for k in TOTAL_KEYS}
    cached = d["cached_input_tokens"]
    written = d["cache_write_input_tokens"]
    return Usage(
        input=max(d["input_tokens"] - cached - written, 0),
        output=d["output_tokens"],
        cache_read=cached,
        cache_write_5m=written,
    )


def is_empty(usage: Usage) -> bool:
    return not (usage.input or usage.output or usage.cache_read
                or usage.cache_write)


def rate_limit_windows(payload: dict) -> list[tuple[str, float, Optional[float]]]:
    """Limity planu z `token_count`: [(okno "5h"/"7d", % zużycia, reset)].

    Okno przypisujemy po długości (`window_minutes`), nie po nazwie: w
    niektórych planach `primary` jest tygodniowe, a `secondary` puste.
    """
    limits = payload.get("rate_limits") if isinstance(payload, dict) else None
    if not isinstance(limits, dict):
        return []
    out: list[tuple[str, float, Optional[float]]] = []
    seen: set[str] = set()
    for key in ("primary", "secondary"):
        win = limits.get(key)
        if not isinstance(win, dict) or win.get("used_percent") is None:
            continue
        try:
            used = float(win["used_percent"])
        except (TypeError, ValueError):
            continue
        minutes = win.get("window_minutes")
        name = "5h"
        if isinstance(minutes, (int, float)) and minutes > SHORT_WINDOW_MAX_MIN:
            name = "7d"
        if name in seen:
            continue
        seen.add(name)
        resets = win.get("resets_at")
        reset_at = float(resets) if isinstance(resets, (int, float)) \
            and resets > 0 else None
        out.append((name, used, reset_at))
    return out


__all__ = [
    "SHORT_WINDOW_MAX_MIN",
    "TOTAL_KEYS",
    "delta_usage",
    "is_empty",
    "rate_limit_windows",
    "read_totals",
    "request_prompt_tokens",
]
