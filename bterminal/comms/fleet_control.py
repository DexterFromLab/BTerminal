"""Sterowanie flotą po stronie zakładki (Wieża Floty F2, ZAD-062) — czysta logika.

Hub trzyma STAN POŻĄDANY (`fleet_desired`, wersjonowany). Zakładka co obrót heartbeatu pobiera
swój wiersz i gdy wersja się zmieniła, zamienia różnicę na działania w terminalu agenta:

* `effort`  → wpis `/effort <poziom>` (Claude Code zmienia poziom w trakcie sesji),
* `model`   → wpis `/model <nazwa>`,
* `enabled` 1→0 → Esc (przerwanie tury) + komunikat „[FLEET] wstrzymany…” i blokada wybudzeń [COMMS],
* `enabled` 0→1 → „[FLEET] wznowiony” + `btmsg inbox`.

Wpisy do PTY idą tą samą drogą co `[COMMS]` (`queue_comms_notification`), czyli przy spokojnym
prompcie; zakładka potwierdza hubowi wersję (`fleet_applied`). Funkcje tu nie dotykają GTK ani sieci,
żeby test mógł sprawdzić plan działań dla każdej pary stanów.
"""
from __future__ import annotations

PHASE_WARN = "warn"
PHASE_CHECKPOINT = "checkpoint"
PHASE_COMPACT = "compact"
PHASE_OFF = "off"
PHASE_WORK = "work"

PAUSE_TEXT = ("[FLEET] wstrzymany przez operatora — nie wykonuj tur do odwołania; "
              "zakończ bieżącą odpowiedź jednym zdaniem i czekaj.")
RESUME_TEXT = "[FLEET] wznowiony — sprawdź kolejkę: btmsg inbox && btmsg read"
EFFORTS = ("low", "medium", "high", "xhigh", "max")


def plan_actions(prev: dict | None, new: dict | None) -> list[dict]:
    """Lista działań przeprowadzających zakładkę ze stanu `prev` do `new`.

    Działania: {"type": "inject", "text": …, "force": bool}, {"type": "pause"}, {"type": "resume"}.
    Brak `new` albo ta sama wersja = nic. Pierwsze zastosowanie (prev None) NIE wpisuje `/effort`
    ani `/model` — te wchodzą przy starcie sesji przez argv; tylko pauza jest egzekwowana od razu.
    """
    if not new:
        return []
    prev = prev or {}
    if prev and int(prev.get("version") or 0) == int(new.get("version") or 0):
        return []
    acts: list[dict] = []
    first = not prev
    ef_prev, ef_new = str(prev.get("effort") or ""), str(new.get("effort") or "")
    if not first and ef_new and ef_new != ef_prev and ef_new in EFFORTS:
        acts.append({"type": "inject", "text": f"/effort {ef_new}", "force": False})
    m_prev, m_new = str(prev.get("model") or ""), str(new.get("model") or "")
    if not first and m_new and m_new != m_prev:
        acts.append({"type": "inject", "text": f"/model {m_new}", "force": False})
    en_prev = int(prev.get("enabled", 1) if prev else 1)
    en_new = int(new.get("enabled", 1))
    if en_new == 0 and (en_prev == 1 or first):
        acts.append({"type": "pause"})
        acts.append({"type": "inject", "text": PAUSE_TEXT, "force": True})
    elif en_new == 1 and en_prev == 0:
        acts.append({"type": "resume"})
        acts.append({"type": "inject", "text": RESUME_TEXT, "force": True})
    return acts


def plan_phase_actions(prev_phase: str | None, new_phase: str | None, end_at: str | None = None,
                       card: str | None = None) -> list[dict]:
    """Przejścia harmonogramu zmian (F6): warn → komunikat, checkpoint → karta stanu, compact → /compact,
    off → checkpoint sesji + pauza, work po off → wznowienie z kartą. Ta sama faza dwa razy = nic."""
    from bterminal.comms import shift
    if not new_phase or new_phase == prev_phase:
        return []
    acts: list[dict] = []
    if new_phase == PHASE_WARN:
        acts.append({"type": "inject", "text": shift.warn_text(end_at), "force": True})
    elif new_phase == PHASE_CHECKPOINT:
        acts.append({"type": "inject", "text": shift.checkpoint_text(), "force": True})
    elif new_phase == PHASE_COMPACT:
        acts.append({"type": "inject", "text": shift.COMPACT_INSTRUCTION, "force": True})
    elif new_phase == PHASE_OFF:
        acts.append({"type": "checkpoint"})
        acts.append({"type": "pause"})
        acts.append({"type": "inject", "text": "[FLEET] koniec zmiany — sesja wstrzymana do następnego startu.", "force": True})
    elif new_phase == PHASE_WORK and prev_phase == PHASE_OFF:
        acts.append({"type": "resume"})
        acts.append({"type": "inject", "text": shift.resume_text(card), "force": True})
    return acts


def effort_argv(desired: dict | None) -> list[str]:
    """`--effort <poziom>` do argv sesji, gdy hub ma ustawiony effort dla agenta."""
    ef = str((desired or {}).get("effort") or "")
    return ["--effort", ef] if ef in EFFORTS else []
