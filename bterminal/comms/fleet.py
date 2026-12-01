"""Wieża Floty F1 (ZAD-060) — czyste przeliczenia zużycia tokenów.

Bez sieci, bez GTK i bez zegara systemowego poza podanym `now`, żeby dało się
je sprawdzić testem bez stawiania hubu. Dwie rzeczy mieszkają tutaj, bo używa
ich i klient (wysyłka delty), i hub (próbnik okien planu):

* `usage_delta`  — ile przybyło od ostatniego zgłoszenia dla jednej sesji,
* `plan_rows`    — odpowiedź OAuth-owego endpointu planu → wiersze do bazy.

Kształt odpowiedzi planu jest nieoficjalny (ten sam, którego używa pasek
statystyk), dlatego mapujemy defensywnie: nieznane okna trafiają do bazy pod
własną nazwą zamiast wywracać próbnik.
"""
from __future__ import annotations

#: Nazwy okien w bazie. Klucze spoza tej mapy zostają zapisane pod swoją nazwą.
WINDOW_NAMES = {"five_hour": "5h", "seven_day": "7d", "seven_day_opus": "7d_model",
                "seven_day_model": "7d_model"}

#: Pola liczbowe delty — kolejność bez znaczenia, ale nazwy są kontraktem API.
COUNTERS = ("in_tok", "out_tok", "cache_r", "cache_w")


def usage_delta(prev: dict | None, curr: dict) -> dict:
    """Przyrost liczników jednej sesji od poprzedniego zgłoszenia.

    `curr` i `prev` to stany NARASTAJĄCE odczytane z pliku sesji. Gdy licznik
    zmalał (plik obcięty, nowa sesja pod tym samym identyfikatorem), traktujemy
    stan bieżący jako nową podstawę i zgłaszamy go w całości — inaczej agent
    zniknąłby z raportu do końca dnia.
    """
    prev = prev or {}
    out = {}
    for key in COUNTERS:
        now_v = int(curr.get(key) or 0)
        was_v = int(prev.get(key) or 0)
        out[key] = now_v if now_v < was_v else now_v - was_v
    cost_now = float(curr.get("cost_usd") or 0.0)
    cost_was = float(prev.get("cost_usd") or 0.0)
    out["cost_usd"] = round(cost_now if cost_now < cost_was else cost_now - cost_was, 6)
    return out


def is_empty(delta: dict) -> bool:
    """Brak przyrostu = brak żądania (kryt. 1: „brak zmian = brak żądania”)."""
    return all(int(delta.get(key) or 0) <= 0 for key in COUNTERS)


def plan_rows(data: dict | None, ts: str | None = None) -> list[dict]:
    """Odpowiedź endpointu planu → wiersze `fleet_plan_usage`.

    Brak danych albo brak rozpoznawalnych okien daje pustą listę; próbnik
    zapisze wtedy zero wierszy zamiast wiersza z zerowym wykorzystaniem,
    bo „nie wiem” i „zero procent” to dwie różne rzeczy.
    """
    if not isinstance(data, dict):
        return []
    rows = []
    for key, info in data.items():
        if not isinstance(info, dict) or "utilization" not in info:
            continue
        util = info.get("utilization")
        try:
            util = float(util)
        except (TypeError, ValueError):
            continue
        rows.append({"window": WINDOW_NAMES.get(key, key),
                     "model": str(info.get("model") or ""),
                     "utilization": util,
                     "resets_at": info.get("resets_at"),
                     "ts": ts})
    # Okno per model (Fable) endpoint podaje tylko w `limits` jako `weekly_scoped`
    # ze `scope.model.display_name`; bez tego reguła „Fable ≤ All + 10 pkt” nie ma danych.
    if not any(r["window"] == "7d_model" for r in rows):
        for lim in data.get("limits") or []:
            if not isinstance(lim, dict) or lim.get("kind") != "weekly_scoped":
                continue
            model = (((lim.get("scope") or {}).get("model") or {}).get("display_name") or "")
            try:
                util = float(lim.get("percent"))
            except (TypeError, ValueError):
                continue
            rows.append({"window": "7d_model", "model": str(model).lower(), "utilization": util,
                         "resets_at": lim.get("resets_at"), "ts": ts})
            break
    return rows


def session_key(log_path: str | None) -> str:
    """Identyfikator sesji = nazwa pliku JSONL bez rozszerzenia.

    Nie wysyłamy ścieżki, tylko tę nazwę: jest stała między restartami
    zakładki, więc delta liczona per klucz nie zaczyna od nowa po restarcie.
    """
    if not log_path:
        return ""
    name = str(log_path).replace("\\", "/").rsplit("/", 1)[-1]
    return name[:-6] if name.endswith(".jsonl") else name


def tab_sample(reader, provider) -> dict | None:
    """Stan NARASTAJĄCY bieżącej sesji zakładki albo None, gdy nie ma czego liczyć.

    Bierze `parse_session_stats` prosto od providera (tego samego, którego
    używa pasek statystyk), żeby raport floty i pasek nie mogły się rozjechać.
    """
    if reader is None or provider is None:
        return None
    finder = getattr(reader, "_find_log_file", None)
    path = finder() if callable(finder) else None
    if not path:
        return None
    stats = provider.parse_session_stats(path)
    return {"session_id": session_key(path),
            "model": getattr(stats, "model", None) or "",
            "in_tok": int(getattr(stats, "input_tokens", 0) or 0),
            "out_tok": int(getattr(stats, "output_tokens", 0) or 0),
            "cache_r": int(getattr(stats, "cache_read_tokens", 0) or 0),
            "cache_w": int(getattr(stats, "cache_creation_tokens", 0) or 0),
            "cost_usd": float(getattr(stats, "cost_usd", 0.0) or 0.0)}


# ── przeliczenia dla widoku (bez GTK, żeby dały się sprawdzić testem) ────────

BLOCKS = "▁▂▃▄▅▆▇█"


def hour_key(ts: str | None) -> str:
    """`YYYY-MM-DDTHH` z ISO-owego znacznika; pusty napis, gdy znacznika brak."""
    return (str(ts or "")[:13]) if ts else ""


def hourly_bars(rows: list[dict], hours: int = 24, now: str | None = None,
                width: int = 16) -> list[dict]:
    """Godziny z ostatnich `hours` — także te bez ruchu.

    Puste godziny są w wyniku celowo: dziura w słupkach to informacja („nikt
    nie pracował”), a widok bez nich kłamałby o tempie.
    """
    import datetime as _dt
    seen = {hour_key(r.get("hour") or r.get("ts")): float(r.get("weighted") or 0.0) for r in rows or []}
    if now:
        base = _dt.datetime.fromisoformat(str(now).replace("Z", "+00:00"))
    else:
        base = _dt.datetime.now(_dt.timezone.utc)
    base = base.replace(minute=0, second=0, microsecond=0)
    out = []
    top = max(seen.values()) if seen else 0.0
    for i in range(hours - 1, -1, -1):
        h = base - _dt.timedelta(hours=i)
        key = h.strftime("%Y-%m-%dT%H")
        val = seen.get(key, 0.0)
        if top <= 0:
            bar = ""
        else:
            filled = int(round(width * val / top))
            bar = "█" * filled
        out.append({"hour": key, "label": h.strftime("%H:00"), "weighted": round(val, 1), "bar": bar})
    return out


def agents_summary(by_login: list[dict], by_login_hour: list[dict] | None = None,
                   now: str | None = None, window_hours: int = 3) -> list[dict]:
    """Wiersz na agenta: tokeny ważone dziś, tempo z ostatnich godzin, ostatni sygnał.

    Tempo liczymy z okna `window_hours`, a nie ze średniej dnia — agent, który
    skończył trzy godziny temu, ma pokazywać zero, a nie swoją dzienną średnią.
    """
    import datetime as _dt
    if now:
        base = _dt.datetime.fromisoformat(str(now).replace("Z", "+00:00"))
    else:
        base = _dt.datetime.now(_dt.timezone.utc)
    base = base.replace(minute=0, second=0, microsecond=0)
    okno = {(base - _dt.timedelta(hours=i)).strftime("%Y-%m-%dT%H") for i in range(window_hours)}
    tempo: dict[str, float] = {}
    for r in by_login_hour or []:
        if hour_key(r.get("hour")) in okno:
            tempo[r.get("login", "")] = tempo.get(r.get("login", ""), 0.0) + float(r.get("weighted") or 0.0)
    out = []
    for r in by_login or []:
        login = r.get("login", "")
        out.append({"login": login,
                    "weighted": round(float(r.get("weighted") or 0.0), 1),
                    "per_hour": round(tempo.get(login, 0.0) / max(1, window_hours), 1),
                    "cost_usd": round(float(r.get("cost_usd") or 0.0), 4),
                    "last_ts": r.get("last_ts") or ""})
    out.sort(key=lambda r: r["weighted"], reverse=True)
    return out


# ── trwały stan wysyłki (restart zakładki nie może dublować) ─────────────────

#: Ile sesji trzymamy w pliku stanu. Starsze wypadają — plik ma nie rosnąć bez końca.
STATE_KEEP = 50


def state_path(login: str) -> str:
    """Plik stanu wysyłki dla loginu agenta (jeden na agenta, nie na zakładkę)."""
    import os
    from bterminal.config import CONFIG_DIR
    bezpieczny = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in (login or "agent"))
    return os.path.join(CONFIG_DIR, f"fleet_usage_{bezpieczny}.json")


def load_state(path: str) -> dict:
    """Ostatnio zgłoszone stany per `session_id`; pusty słownik, gdy pliku nie ma.

    Bez tego pliku restart zakładki zgłosiłby CAŁĄ sesję jako przyrost i policzył
    ją drugi raz — dlatego stan siedzi na dysku, a nie w pamięci procesu.
    """
    import json
    import os
    if not path or not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(path: str, state: dict, merge: bool = True) -> bool:
    """Zapis stanu; False, gdy się nie udało — pomiar nie może wywrócić zakładki.

    `merge=True` (domyślnie): zapis to odczyt-scalenie-zapis, bo plik jest jeden na
    LOGIN, a dwie zakładki tego samego agenta na jednej maszynie mają różne sesje
    (różne klucze). Nadpisanie całego pliku stanem z pamięci jednej zakładki cofałoby
    stan drugiej i jej delta poleciałaby drugi raz (AUDYT BTerminal 2026-09-08, R9).
    Przycinanie idzie po świeżości zapisu (`_saved_at`), nie po kolejności wstawienia
    — długo żyjąca sesja nie wypada z pliku przed krótką, ale nowszą (R10).
    """
    import json
    import os
    import time
    if not path:
        return False
    now = time.time()
    merged = load_state(path) if merge else {}
    for key, value in state.items():
        row = dict(value) if isinstance(value, dict) else {"value": value}
        row["_saved_at"] = now
        merged[key] = row
    if len(merged) > STATE_KEEP:
        newest = sorted(merged.items(), key=lambda kv: float((kv[1] or {}).get("_saved_at", 0) or 0)
                        if isinstance(kv[1], dict) else 0)[-STATE_KEEP:]
        merged = dict(newest)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(merged, fh)
        os.replace(tmp, path)
        return True
    except OSError:
        return False
