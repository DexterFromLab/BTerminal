"""Dyspozytor floty (Wieża Floty F7, ZAD-066): skrypt liczy, model ocenia — tylko na zdarzenie.

Pomiar z AUDYT-002 E9: budziki architekta co 10/30 min zjadły 39 % tokenów sesji i stały się nośnikiem
samodzielnej pracy. Dyspozytor odwraca podział pracy:

* **skrypt** (ta pętla, 0 tokenów, co 60 s): alarmy z hubu, estymata, otwarte decyzje, wiadomości
  `[OPERATOR]` bez potwierdzenia, zmiany ustawień operatora — i wykrywa ZDARZENIA (nowy alarm, nowy
  brak ACK, nowa zmiana celu/harmonogramu, digest co 2 h);
* **model** (`claude -p`, tani, bez narzędzi, `--max-turns 1`, limit kosztu) — wyłącznie na zdarzenie,
  z gotowym JSON-em zamiast dostępu do danych; odpowiada JSON-em `{"to_architekt": …, "to_operator": …}`;
* **wysyłkę robi skrypt** (tożsamość `dyspozytor`): DM do architekta z prefiksem `BLOKADA:`/`DECYZJA:`
  (jedyne dozwolone wołanie architekta wg §6a), DM do operatora, post `[FLEET]` na `#fleet`; brak ACK
  architekta na `[OPERATOR]` po `ack_min` → `POST /api/fleet/nudge/<architekt>`.

Dyspozytor niczego nie stosuje w `fleet_desired` — propozycje idą przez `POST /api/fleet/propose`
(status proposed), decyzja należy do operatora/architekta.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from datetime import datetime, timedelta, timezone

from bterminal.comms import estimate as est
from bterminal.comms.client import CommsClient, CommsClientError

DIGEST_EVERY_H = 2.0
ACK_MIN = 10
MODEL = "claude-sonnet-5"
BUDGET_USD = "0.50"
_OPERATOR_RE = re.compile(r"^\s*\[OPERATOR\]", re.I)


# ── czyste funkcje: zdarzenia i koperta dla modelu ──────────────────────────

def new_alerts(prev: set[tuple], alerts: list[dict]) -> list[dict]:
    """Alarmy, których klucza (kind, thread, detail) nie było w poprzednim obrocie."""
    return [a for a in alerts if (a.get("kind"), a.get("thread"), a.get("detail")) not in prev]


def alert_keys(alerts: list[dict]) -> set[tuple]:
    return {(a.get("kind"), a.get("thread"), a.get("detail")) for a in alerts}


def unacked_operator_messages(history: list[dict], now: datetime, ack_min: int = ACK_MIN,
                              operator: str = "operator") -> list[dict]:
    """Wiadomości `[OPERATOR]` od operatora do architekta, po których architekt nie odpisał w `ack_min` minut."""
    out = []
    rows = sorted(history, key=lambda m: m.get("created_at") or "")
    for i, m in enumerate(rows):
        if m.get("from_login") != operator or not _OPERATOR_RE.match(m.get("content") or ""):
            continue
        t = est.parse_ts(m.get("created_at"))
        if t is None or (now - t) < timedelta(minutes=ack_min):
            continue
        if any(r.get("from_login") != operator and (est.parse_ts(r.get("created_at")) or now) > t for r in rows[i + 1:]):
            continue
        out.append(m)
    return out


def events(state: dict, snapshot: dict, now: datetime) -> list[dict]:
    """Co się zmieniło od poprzedniego obrotu: nowe alarmy, brak ACK, zmiana celu/harmonogramu, digest co 2 h."""
    ev: list[dict] = []
    nowe = new_alerts(state.get("alerts", set()), snapshot.get("alerts") or [])
    if nowe:
        ev.append({"kind": "alerts", "items": nowe})
    unack = [m for m in unacked_operator_messages(snapshot.get("history") or [], now)
             if m.get("id") not in state.get("nudged", set())]
    if unack:
        ev.append({"kind": "unacked", "items": unack})
    if snapshot.get("goal") and snapshot.get("goal") != state.get("goal"):
        if state.get("goal") is not None:
            ev.append({"kind": "goal", "goal": snapshot["goal"]})
    if snapshot.get("schedule") and snapshot.get("schedule") != state.get("schedule"):
        if state.get("schedule") is not None:
            ev.append({"kind": "schedule", "schedule": snapshot["schedule"]})
    last = state.get("digest_at")
    # Pierwszy obrót nie jest digestem (state bez `digest_at`) — dyspozytor nie zaczyna dnia od raportu.
    if last is not None and (now - last) >= timedelta(hours=DIGEST_EVERY_H) and snapshot.get("digest"):
        ev.append({"kind": "digest", "digest": snapshot["digest"]})
    return ev


def model_payload(ev: list[dict], snapshot: dict) -> dict:
    """Koperta dla modelu: tylko to, co potrzebne do oceny — bez dostępu do bazy, bez narzędzi."""
    est_ = snapshot.get("estimate") or {}
    return {
        "zdarzenia": [{k: v for k, v in e.items()} for e in ev],
        "cel": snapshot.get("goal") or "",
        "ocena_budzetu": (est_.get("assessment") or {}),
        "okna": {w: {"util": o.get("util"), "exhaust_at": o.get("exhaust_at")} for w, o in (est_.get("windows") or {}).items()},
        "alarmy_otwarte": [{"kind": a.get("kind"), "thread": a.get("thread"), "detail": a.get("detail")} for a in (snapshot.get("alerts") or [])][:20],
    }


PROMPT = """Jesteś dyspozytorem floty agentów (BTerminal, projekt operaty). Dostajesz JSON ze zdarzeniami i stanem.
Odpowiedz WYŁĄCZNIE JSON-em: {"to_architekt": "<tekst albo pusty>", "to_operator": "<tekst albo pusty>", "fleet": "<post na #fleet albo pusty>"}.
Zasady: (1) do architekta piszesz tylko, gdy potrzebna jest jego decyzja albo jest blokada — zaczynasz od "DECYZJA: " z opcjami A/B
albo "BLOKADA: ", ≤ 600 znaków, po polsku; (2) do operatora piszesz krótko (≤ 500 znaków), po ludzku: co się dzieje i czy ma coś zrobić;
(3) ping-pong, wątek bez arbitra, praca bez briefu → do architekta; (4) różnica Fable/All, Fable wyczerpie się pierwszy, zmiana modelu
architekta → do operatora i do architekta; (5) digest → tylko do operatora; (6) nic nie stosujesz, tylko oceniasz i redagujesz;
(7) nie masz żadnych narzędzi ani dostępu do plików — nie próbuj ich używać, odpowiadasz z tego, co jest w danych.
Dane:
"""


def parse_model_output(text: str) -> dict:
    """JSON z odpowiedzi modelu (także gdy otoczony tekstem/`json` fence); pusty słownik, gdy nie ma."""
    if not text:
        return {}
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return {}
    try:
        d = json.loads(m.group(0))
    except ValueError:
        return {}
    return {k: str(d.get(k) or "").strip() for k in ("to_architekt", "to_operator", "fleet")}


def run_model(payload: dict, model: str = MODEL, budget: str = BUDGET_USD, binary: str = "claude",
              runner=None) -> dict:
    """`claude -p` bez narzędzi, jedna tura, limit kosztu; wynik = JSON z trzema polami."""
    # Prompt zaraz po `-p`: `--allowedTools` jest wieloargumentowe i połknęłoby prompt na końcu
    # („Input must be provided either through stdin or as a prompt argument”).
    # `--tools ""` wyłącza narzędzia naprawdę; samo `--allowedTools ""` zostawiało modelowi próbę
    # użycia narzędzia, co przy --max-turns 1 kończyło się stop_reason=tool_use i pustym wynikiem.
    argv = [binary, "-p", PROMPT + json.dumps(payload, ensure_ascii=False), "--model", model,
            "--max-turns", "1", "--max-budget-usd", budget, "--output-format", "json",
            "--tools", "", "--allowedTools", ""]
    runner = runner or (lambda a: subprocess.run(a, capture_output=True, text=True, timeout=120).stdout)
    try:
        out = runner(argv)
    except Exception as exc:                          # noqa: BLE001 — dyspozytor nie może paść na modelu
        return {"error": f"{type(exc).__name__}: {exc}"}
    stop = ""
    try:
        env = json.loads(out)
        if isinstance(env, dict):
            text, stop = env.get("result"), str(env.get("stop_reason") or "")
            if env.get("is_error"):
                return {"error": f"claude: {str(text)[:200]}"}
        else:
            text = out
    except ValueError:
        text = out
    odp = parse_model_output(str(text or ""))
    if not odp:
        return {"error": f"brak JSON w odpowiedzi (stop_reason={stop or '?'}): {str(text or out)[:200]!r}"}
    return odp


# ── pętla ─────────────────────────────────────────────────────────────────────

class Steward:
    def __init__(self, url: str, login: str, token: str, architekt: str = "architekt", runner=None,
                 log=print, model: str = MODEL):
        self.c = CommsClient(url, login, token, timeout=10.0)
        self.architekt = architekt
        self.runner = runner
        self.log = log
        self.model = model
        self.state: dict = {"alerts": set(), "nudged": set(), "goal": None, "schedule": None, "digest_at": None}

    def snapshot(self) -> dict:
        snap: dict = {}
        for key, fn in (("alerts", lambda: self._alerts()), ("estimate", self.c.fleet_estimate),
                        ("goal", self.c.fleet_goal), ("schedule", self.c.fleet_schedule),
                        ("history", lambda: self._history()), ("digest", lambda: self.c.fleet_digest(peek=True))):
            try:
                snap[key] = fn()
            except CommsClientError as exc:
                self.log(f"[dyspozytor] {key}: {exc.text}")
                snap[key] = None
        if isinstance(snap.get("goal"), str):
            snap["goal"] = snap["goal"].strip()
        if isinstance(snap.get("schedule"), dict):
            snap["schedule"] = {k: snap["schedule"].get(k) for k in ("enabled", "start", "end", "days")}
        return snap

    def _alerts(self) -> list[dict]:
        text = self.c.fleet_alerts(peek=True)
        out = []
        for line in (text or "").splitlines():
            m = re.match(r"^\s*(?:\[[^\]]*\]\s*)?([a-z_]+)\s+([^\s:]+)[:\s]+(.*)$", line)
            if m and m.group(1) in ("thread_no_arbiter", "ping_pong", "prb_without_zad", "work_without_brief",
                                    "wrong_channel", "architekt_model_drift", "fable_gap", "operator_unacked"):
                out.append({"kind": m.group(1), "thread": m.group(2), "detail": m.group(3).strip()})
        return out

    def _history(self) -> list[dict]:
        try:
            return json.loads(self.c.get("/api/admin/thread/operator/" + self.architekt))
        except Exception:                             # noqa: BLE001 — dyspozytor nie ma tokena admina
            return []

    def act(self, ev: list[dict], snap: dict, now: datetime) -> dict:
        wynik = {"sent": []}
        unack = [e for e in ev if e["kind"] == "unacked"]
        for e in unack:
            for m in e["items"]:
                try:
                    self.c.fleet_nudge(self.architekt)
                    self.c.send(self.architekt, f"BLOKADA: wiadomość operatora bez potwierdzenia od {ACK_MIN} min — odpowiedz: {str(m.get('content') or '')[:200]}")
                    self.state["nudged"].add(m.get("id"))
                    wynik["sent"].append("nudge")
                except CommsClientError as exc:
                    self.log(f"[dyspozytor] nudge: {exc.text}")
        oceniane = [e for e in ev if e["kind"] != "unacked"]
        if not oceniane:
            return wynik
        odp = run_model(model_payload(oceniane, snap), model=self.model, runner=self.runner)
        if odp.get("error"):
            self.log(f"[dyspozytor] model: {odp['error']}")
            return wynik
        if odp.get("to_architekt"):
            t = odp["to_architekt"]
            if not re.match(r"^(DECYZJA|BLOKADA):", t):
                t = "DECYZJA: " + t
            try:
                self.c.send(self.architekt, t[:1200]); wynik["sent"].append("architekt")
            except CommsClientError as exc:
                self.log(f"[dyspozytor] → architekt: {exc.text}")
        if odp.get("to_operator"):
            try:
                self.c.send("operator", "[FLEET] " + odp["to_operator"][:1200]); wynik["sent"].append("operator")
            except CommsClientError as exc:
                self.log(f"[dyspozytor] → operator: {exc.text}")
        if odp.get("fleet"):
            try:
                self.c.post_channel("[FLEET] " + odp["fleet"][:1100], channel="fleet"); wynik["sent"].append("fleet")
            except CommsClientError as exc:
                self.log(f"[dyspozytor] #fleet: {exc.text}")
        if any(e["kind"] == "digest" for e in oceniane):
            self.state["digest_at"] = now
        return wynik

    def tick(self, now: datetime | None = None) -> dict:
        now = now or datetime.now(timezone.utc)
        try:
            self.c.heartbeat("free", note="dyspozytor")   # bez tego `btmsg who` pokazuje dyspozytora jako offline
        except CommsClientError as exc:
            self.log(f"[dyspozytor] heartbeat: {exc.text}")
        snap = self.snapshot()
        ev = events(self.state, snap, now)
        wynik = self.act(ev, snap, now) if ev else {"sent": []}
        self.state["alerts"] = alert_keys(snap.get("alerts") or [])
        if snap.get("goal") is not None:
            self.state["goal"] = snap["goal"]
        if snap.get("schedule") is not None:
            self.state["schedule"] = snap["schedule"]
        if self.state["digest_at"] is None:
            self.state["digest_at"] = now          # pierwszy obrót nie jest digestem
        return {"events": [e["kind"] for e in ev], **wynik}

    def loop(self, interval: float = 60.0, once: bool = False) -> None:
        while True:
            try:
                r = self.tick()
                if r["events"]:
                    self.log(f"[dyspozytor] zdarzenia {r['events']} → {r['sent']}")
            except Exception as exc:                  # noqa: BLE001
                self.log(f"[dyspozytor] {type(exc).__name__}: {exc}")
            if once:
                return
            time.sleep(max(15.0, interval))


# ── tryb zakładki BTerminal (decyzja operatora 2026-09-08: żadnych agentów w tle) ──────────────
#: Stan między wywołaniami `btsteward` w zakładce: które alarmy już ocenione, cel, harmonogram, ostatni digest.
STATE_PATH = os.path.expanduser("~/.config/bterminal/steward_state.json")


def load_state(path: str = STATE_PATH) -> dict:
    """Stan z pliku → kształt `Steward.state` (zbiory i datetime); brak pliku = pierwszy obrót."""
    state: dict = {"alerts": set(), "nudged": set(), "goal": None, "schedule": None, "digest_at": None}
    try:
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, ValueError):
        return state
    state["alerts"] = {tuple(k) for k in raw.get("alerts") or [] if isinstance(k, list)}
    state["nudged"] = set(raw.get("nudged") or [])
    state["goal"], state["schedule"] = raw.get("goal"), raw.get("schedule")
    state["digest_at"] = est.parse_ts(raw.get("digest_at")) if raw.get("digest_at") else None
    return state


def save_state(state: dict, path: str = STATE_PATH) -> None:
    raw = {"alerts": [list(k) for k in state.get("alerts") or ()], "nudged": sorted(state.get("nudged") or ()),
           "goal": state.get("goal"), "schedule": state.get("schedule"),
           "digest_at": state["digest_at"].isoformat() if state.get("digest_at") else None}
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(raw, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def events_report(st: "Steward", now: datetime | None = None) -> tuple[list[dict], dict]:
    """Jeden obrót BEZ modelu i BEZ wysyłki: (zdarzenia, koperta) — model to sesja Claude w zakładce.

    Aktualizuje `st.state` tak jak `tick()`, więc kolejne wywołanie nie powtarza tych samych zdarzeń.
    """
    now = now or datetime.now(timezone.utc)
    snap = st.snapshot()
    ev = events(st.state, snap, now)
    st.state["alerts"] = alert_keys(snap.get("alerts") or [])
    if snap.get("goal") is not None:
        st.state["goal"] = snap["goal"]
    if snap.get("schedule") is not None:
        st.state["schedule"] = snap["schedule"]
    if st.state.get("digest_at") is None or any(e["kind"] == "digest" for e in ev):
        st.state["digest_at"] = now
    # Brak ACK zgłaszamy raz — eskalację (nudge + BLOKADA:) robi sesja w zakładce, nie skrypt.
    st.state["nudged"] = set(st.state.get("nudged") or ()) | {
        m.get("id") for e in ev if e["kind"] == "unacked" for m in e.get("items") or []}
    return ev, model_payload(ev, snap)


def format_report(ev: list[dict], payload: dict) -> str:
    """Koperta po ludzku dla sesji w zakładce; pełny JSON na końcu."""
    if not ev:
        return "Brak nowych zdarzeń — nic do oceny.\n" + json.dumps(payload, ensure_ascii=False, indent=1)
    lines = ["ZDARZENIA DO OCENY (" + ", ".join(e["kind"] for e in ev) + "):"]
    for e in ev:
        if e["kind"] == "alerts":
            for a in e.get("items") or []:
                lines.append(f"  - alarm {a.get('kind')} {a.get('thread')}: {a.get('detail')}")
        elif e["kind"] == "unacked":
            for m in e.get("items") or []:
                lines.append(f"  - bez ACK: {str(m.get('content') or '')[:120]}")
        else:
            lines.append(f"  - {e['kind']}: {json.dumps({k: v for k, v in e.items() if k != 'kind'}, ensure_ascii=False)[:200]}")
    oc = payload.get("ocena_budzetu") or {}
    if oc:
        lines.append(f"Ocena budżetu: {oc.get('level')} {oc.get('issues') or ''}")
    lines.append("Odpowiedz przez btmsg: DM architekt (DECYZJA:/BLOKADA:), DM operator ([FLEET] …), post #fleet. Nic nie stosuj.")
    return "\n".join(lines) + "\n" + json.dumps(payload, ensure_ascii=False, indent=1)
