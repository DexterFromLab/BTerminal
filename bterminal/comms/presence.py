"""Obecność agenta — stan liczony z zakładki, nie deklarowany przez agenta (R64 / ZAD-037).

Do tej pory kółko przy agencie brało się z tego, co agent sam ogłosił
(`btmsg status`) albo z rejestracji zakładki. Skutek: agent, który właśnie
pracuje, świecił na biało, a wyłączona maszyna zostawała „online” na zawsze.

Prawdę o obecności zna klient hostujący zakładkę: widzi, czy proces agenta
żyje i czy coś pisze na terminalu. Ten moduł zawiera regułę przeliczania
tych sygnałów na status oraz interwały, wspólne dla klienta i hubu.
Wszystko tutaj jest czyste — bez GTK, bez sieci i bez zegara systemowego
poza podanym `now`.

Słownik statusów:
    free     proces żyje, prompt czeka na polecenie
    busy     proces żyje i pracuje (świeże wyjście na terminalu)
    offline  zakładka zamknięta, proces zakończony albo brak sygnału
    stopped  agent wyłączony ręcznie przez operatora (hub, nie klient)
    online   wyłącznie stan przejściowy: rejestracja przed pierwszym heartbeatem
"""
from __future__ import annotations

#: Co ile sekund klient wysyła heartbeat ze stanem zakładki.
HEARTBEAT_SEC = 30.0
#: Po ilu sekundach bez heartbeatu hub uznaje agenta za nieobecnego.
STALE_AFTER_SEC = 90.0
#: Jak świeże musi być wyjście na terminalu, żeby uznać agenta za pracującego.
BUSY_WINDOW_SEC = 20.0

STATUS_FREE = "free"
STATUS_BUSY = "busy"
STATUS_OFFLINE = "offline"
STATUS_STOPPED = "stopped"
STATUS_ONLINE = "online"

#: Statusy, których heartbeat nie nadpisuje — wyłączenie agenta jest decyzją operatora.
STICKY_STATUSES = (STATUS_STOPPED,)

#: Kolory kółek obecności. Rysujemy je markupem Pango, a nie emoji, bo emoji
#: renderują się różnie zależnie od czcionki — stąd „białe kółka” w zgłoszeniu.
STATUS_COLORS = {
    STATUS_FREE: "#3fb950",      # zielone: gotowy
    STATUS_BUSY: "#d29922",      # pomarańczowe: pracuje
    STATUS_ONLINE: "#3fb950",    # zielone puste: zarejestrowany, brak heartbeatu
    STATUS_OFFLINE: "#6e7681",   # szare: brak sygnału
    STATUS_STOPPED: "#6e7681",
}
#: Kółko puste (obrys) zamiast wypełnionego — dla stanu przejściowego.
HOLLOW_STATUSES = (STATUS_ONLINE,)

STATUS_LABELS = {
    STATUS_FREE: "wolny",
    STATUS_BUSY: "pracuje",
    STATUS_ONLINE: "zarejestrowany",
    STATUS_OFFLINE: "offline",
    STATUS_STOPPED: "wyłączony",
}


def intervals(options: dict | None = None) -> dict:
    """Interwały obecności; `options.json` → `comms.heartbeat_sec` skaluje resztę.

    Wygaszenie to trzy heartbeaty, żeby jedno zgubione żądanie nie gasiło
    pracującego agenta.
    """
    comms = ((options or {}).get("comms") or {}) if isinstance(options, dict) else {}
    try:
        hb = float(comms.get("heartbeat_sec") or HEARTBEAT_SEC)
    except (TypeError, ValueError):
        hb = HEARTBEAT_SEC
    hb = max(5.0, min(hb, 600.0))
    return {"heartbeat": hb, "stale_after": hb * 3.0, "busy_window": min(BUSY_WINDOW_SEC, hb)}


def presence_from_signals(alive: bool, last_output_ts: float | None, prompt_idle: bool,
                          now: float, busy_window: float = BUSY_WINDOW_SEC) -> str:
    """Status zakładki z sygnałów VTE.

    alive:          czy proces agenta w zakładce żyje
    last_output_ts: monotoniczny czas ostatniego wyjścia na terminalu (None = nic nie było)
    prompt_idle:    czy widać prompt czekający na polecenie (rozpoznanie bywa niepewne)
    now:            bieżący czas monotoniczny

    Świeże wyjście znaczy „pracuje” nawet przy widocznym prompcie — lepiej
    chwilę za długo `busy` niż fałszywe `free` (decyzja z briefu).
    """
    if not alive:
        return STATUS_OFFLINE
    if last_output_ts is not None and (now - last_output_ts) <= busy_window:
        return STATUS_BUSY
    if prompt_idle:
        return STATUS_FREE
    return STATUS_FREE if last_output_ts is not None else STATUS_ONLINE


def is_stale(last_seen_age: float | None, stale_after: float = STALE_AFTER_SEC) -> bool:
    """Czy brak sygnału trwa dość długo, by uznać agenta za nieobecnego."""
    return last_seen_age is None or last_seen_age >= stale_after


def humanize_age(seconds: float | None) -> str:
    """Wiek ostatniego sygnału po polsku: „12 s”, „4 min”, „2 h”, „3 dni”."""
    if seconds is None or seconds < 0:
        return "nigdy"
    s = int(seconds)
    if s < 60:
        return f"{s} s"
    if s < 3600:
        return f"{s // 60} min"
    if s < 86400:
        return f"{s // 3600} h"
    return f"{s // 86400} dni"


def status_markup(status: str, size: str = "large") -> str:
    """Kółko obecności jako markup Pango — jednakowe niezależnie od czcionki emoji."""
    status = (status or STATUS_OFFLINE).strip().lower()
    color = STATUS_COLORS.get(status, STATUS_COLORS[STATUS_OFFLINE])
    glyph = "○" if status in HOLLOW_STATUSES else "●"
    return f"<span foreground='{color}' size='{size}'>{glyph}</span>"


def status_sentence(status: str, note: str = "", last_seen_age: float | None = None) -> str:
    """Jedno zdanie o obecności: etykieta, notatka agenta i wiek sygnału."""
    status = (status or STATUS_OFFLINE).strip().lower()
    label = STATUS_LABELS.get(status, status)
    if status in (STATUS_OFFLINE, STATUS_STOPPED) and last_seen_age is not None:
        label = f"{label} · brak sygnału od {humanize_age(last_seen_age)}"
    return f"{label} · {note}" if note else label
