"""Harmonogram zmian floty (Wieża Floty F6, ZAD-065) — czyste funkcje.

Wymaganie operatora (2026-09-08): praca np. 07:00–16:00 z włącznikiem; 30 min przed końcem sygnał do
wszystkich; przed końcem karta stanu i `/compact` na każdej sesji; po czasie wszyscy stają; następnego
dnia start jednym przyciskiem z `--resume <id>` — dokładnie ta rozmowa po kompaktowaniu.

Fazy w ciągu doby (czasy względem `end`):  work → warn (−warn_min) → checkpoint (−checkpoint_min)
→ compact (−compact_min) → off (po `end`, poza dniami, poza godzinami). Hub liczy fazę z zegara, klient
(zakładka albo btfleetd) reaguje na PRZEJŚCIA między fazami — nie na samą fazę, żeby nie powtarzać
komunikatów co 30 s.
"""
from __future__ import annotations

import json
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

DEFAULT = {"enabled": False, "days": [0, 1, 2, 3, 4], "start": "07:00", "end": "16:00",
           "warn_min": 30, "checkpoint_min": 10, "compact_min": 5, "tz": "Europe/Warsaw"}
PHASES = ("off", "work", "warn", "checkpoint", "compact")
COMPACT_INSTRUCTION = ("/compact zachowaj: bieżące ZAD i kryteria akceptacji, gałąź i hash HEAD, otwarte pytania "
                       "do architekta, następny krok; pomiń: treść przeczytanych plików i wyniki narzędzi")


def parse_schedule(raw) -> dict:
    """JSON/dict → pełny, sprawdzony harmonogram (z wartościami domyślnymi)."""
    d = dict(DEFAULT)
    if isinstance(raw, str) and raw.strip():
        try:
            raw = json.loads(raw)
        except ValueError as exc:
            raise ValueError(f"harmonogram nie jest JSON-em: {exc}") from None
    if isinstance(raw, dict):
        d.update({k: v for k, v in raw.items() if k in DEFAULT})
    d["enabled"] = bool(d["enabled"]) if not isinstance(d["enabled"], str) else d["enabled"].lower() in ("1", "true", "yes")
    try:
        d["days"] = sorted({int(x) for x in d["days"]})
    except (TypeError, ValueError):
        raise ValueError("days: lista dni tygodnia 0=pon … 6=niedz") from None
    if any(x < 0 or x > 6 for x in d["days"]):
        raise ValueError("days: dni w zakresie 0–6")
    for k in ("start", "end"):
        _parse_hhmm(d[k], k)
    for k in ("warn_min", "checkpoint_min", "compact_min"):
        d[k] = int(d[k])
        if d[k] < 0:
            raise ValueError(f"{k} ≥ 0")
    if not (d["warn_min"] >= d["checkpoint_min"] >= d["compact_min"]):
        raise ValueError("warn_min ≥ checkpoint_min ≥ compact_min")
    try:
        ZoneInfo(d["tz"])
    except Exception:                                  # noqa: BLE001
        raise ValueError(f"nieznana strefa czasowa {d['tz']!r}") from None
    if _parse_hhmm(d["start"], "start") >= _parse_hhmm(d["end"], "end"):
        raise ValueError("start musi być przed end (zmiana w obrębie jednej doby)")
    return d


def _parse_hhmm(s: str, name: str) -> time:
    try:
        h, m = str(s).split(":")
        return time(int(h), int(m))
    except (ValueError, AttributeError):
        raise ValueError(f"{name}: format HH:MM") from None


def phase(schedule: dict, now: datetime) -> dict:
    """Faza w chwili `now` (świadomej strefy): phase, end_at, next_start, minutes_left."""
    s = parse_schedule(schedule)
    tz = ZoneInfo(s["tz"])
    local = now.astimezone(tz)
    if not s["enabled"]:
        return {"phase": "work", "enabled": False, "end_at": None, "next_start": None, "minutes_left": None}
    start_t, end_t = _parse_hhmm(s["start"], "start"), _parse_hhmm(s["end"], "end")
    today_start = local.replace(hour=start_t.hour, minute=start_t.minute, second=0, microsecond=0)
    today_end = local.replace(hour=end_t.hour, minute=end_t.minute, second=0, microsecond=0)
    in_day = local.weekday() in s["days"]
    nxt = _next_start(local, s, start_t)
    if not in_day or local < today_start or local >= today_end:
        return {"phase": "off", "enabled": True, "end_at": today_end.isoformat() if in_day else None,
                "next_start": nxt.isoformat() if nxt else None, "minutes_left": None}
    left = (today_end - local).total_seconds() / 60.0
    if left <= s["compact_min"]:
        ph = "compact"
    elif left <= s["checkpoint_min"]:
        ph = "checkpoint"
    elif left <= s["warn_min"]:
        ph = "warn"
    else:
        ph = "work"
    return {"phase": ph, "enabled": True, "end_at": today_end.isoformat(),
            "next_start": nxt.isoformat() if nxt else None, "minutes_left": int(left)}


def _next_start(local: datetime, s: dict, start_t: time) -> datetime | None:
    for i in range(0, 8):
        d = (local + timedelta(days=i)).replace(hour=start_t.hour, minute=start_t.minute, second=0, microsecond=0)
        if d.weekday() in s["days"] and d > local:
            return d
    return None


def warn_text(end_at: str | None) -> str:
    kiedy = (end_at or "")[11:16]
    return (f"[FLEET] koniec zmiany o {kiedy} — domknij bieżący krok: commit+push WIP na swojej gałęzi, meldunek "
            "STATUS w #zadania, nie bierz nowych zadań.")


def checkpoint_text() -> str:
    return ("[FLEET] karta stanu: uruchom teraz `btfleet checkpoint --zad <ZAD-nnn> --galaz <gałąź> --hash <HEAD> "
            "--nastepny \"<następny krok>\" --pytania \"<otwarte pytania albo brak>\"` — potem nic nie zaczynaj.")


def resume_text(card: str | None) -> str:
    base = "[FLEET] start zmiany — wznowienie. Najpierw: btmsg inbox && btmsg read. "
    if card:
        return base + "Twoja karta stanu z końca poprzedniej zmiany:\n" + card.strip()
    return base + "Brak karty stanu — zamelduj STATUS: wznowienie z tym, co masz w kontekście."


def card_text(login: str, zad: str, galaz: str, head: str, nastepny: str, pytania: str, ts: str) -> str:
    return (f"# Karta stanu — {login} ({ts})\n\n- ZAD: {zad or '-'}\n- gałąź: {galaz or '-'}\n- HEAD: {head or '-'}\n"
            f"- następny krok: {nastepny or '-'}\n- otwarte pytania: {pytania or 'brak'}\n")
