#!/usr/bin/env python3
"""Scenariusz e2e obecności agentów (R64 / ZAD-037).

Uruchamia hub w procesie, rejestruje dwóch agentów i sprawdza to, czego nie
złapią testy jednostkowe: że kółko przy agencie mówi prawdę o zakładce.
Osobny plik obok `comms_e2e_scenario.py`, który sprawdza ACL i wiadomości
przeciw DZIAŁAJĄCEMU hubowi w LAN — ten startuje własny hub i nie wymaga
żadnej konfiguracji.

    tools/comms_presence_scenario.py            # pełny przebieg, ~40 s
    tools/comms_presence_scenario.py --fast     # skrócone progi (~10 s)

Kroki:
  1. dwaj agenci: jeden „pracuje” (heartbeat busy), drugi bezczynny (free)
     → `btmsg who` pokazuje busy/free;
  2. zamknięcie zakładki (offline od klienta) → offline natychmiast;
  3. klient zabity bez zamknięcia (brak heartbeatu) → offline po progu;
  4. koniec starej sesji przy otwartej nowej nie gasi agenta;
  5. wybudzenie bez zakładki → no_tab, z zakładką i potwierdzeniem → delivered.

Kod wyjścia: 0 = wszystko przeszło, 1 = któryś krok zawiódł.
"""
from __future__ import annotations

import argparse
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bterminal.comms import presence                              # noqa: E402
from bterminal.comms.client import CommsClient                    # noqa: E402
from bterminal.comms.db import CommsDB                            # noqa: E402
from bterminal.comms.server import CommsServer                    # noqa: E402

OK, FAIL = "\033[32m✓\033[0m", "\033[31m✗\033[0m"
_failures: list[str] = []


def check(label: str, condition: bool, detail: str = "") -> None:
    print(f"  {OK if condition else FAIL} {label}" + (f" — {detail}" if detail else ""))
    if not condition:
        _failures.append(label)


def status_of(db: CommsDB, login: str) -> str:
    return db.get_agent(login)["status"]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--fast", action="store_true", help="krótsze progi (test dymny)")
    args = ap.parse_args(argv)

    stale_after = 3.0 if args.fast else presence.STALE_AFTER_SEC
    db = CommsDB(tempfile.mktemp(suffix=".db"))
    db.ensure_schema()
    hub = CommsServer(db, bind="127.0.0.1", port=0, admin_token="e2e-admin",
                      stale_after=stale_after).start()
    base = f"http://127.0.0.1:{hub.port}"
    print(f"hub na {base}, próg wygaszenia {stale_after:.0f} s\n")

    try:
        join = db.get_config("join_token") or hub.join_token
        pracuje = CommsClient(base)
        pracuje.register(join, "pracuje", role="dev", description="agent w trakcie zadania",
                         session_id="sess-pracuje")
        bezczynny = CommsClient(base)
        bezczynny.register(join, "bezczynny", role="dev", description="agent czekający",
                           session_id="sess-bezczynny")

        print("1. dwaj agenci: jeden pracuje, drugi czeka")
        pracuje.heartbeat("busy")
        bezczynny.heartbeat("free")
        who = CommsClient(base, "operator", "e2e-admin").get("/api/who")
        check("who pokazuje pracującego jako busy", "pracuje (dev, default) [busy]" in who)
        check("who pokazuje bezczynnego jako free", "bezczynny (dev, default) [free]" in who)

        print("2. zamknięcie zakładki")
        bezczynny.heartbeat("offline")
        check("offline natychmiast po zamknięciu", status_of(db, "bezczynny") == "offline")

        print("3. klient zabity bez zamknięcia zakładki")
        pracuje.heartbeat("busy")
        check("dopóki jest sygnał, agent zostaje busy", status_of(db, "pracuje") == "busy")
        deadline = time.monotonic() + stale_after + 5
        while time.monotonic() < deadline and status_of(db, "pracuje") != "offline":
            time.sleep(0.5)
        check(f"offline po ~{stale_after:.0f} s ciszy", status_of(db, "pracuje") == "offline",
              f"czekano {stale_after:.0f} s")

        print("4. przeładowanie agenta")
        stara = db.start_session("pracuje")
        nowa = db.start_session("pracuje")
        pracuje.heartbeat("busy")
        db.end_session(stara)
        check("koniec starej sesji nie gasi nowej zakładki", status_of(db, "pracuje") == "busy")
        db.end_session(nowa)
        check("koniec ostatniej sesji gasi agenta", status_of(db, "pracuje") == "offline")

        print("5. wybudzanie z panelu operatora")
        admin = CommsClient(base, "operator", "e2e-admin")
        bezczynny.end_session()          # zakładka zamknięta: nikt nie hostuje agenta
        res = admin.admin_wake("bezczynny", wait=1.0)
        check("bez zakładki: no_tab", res.get("result") == "no_tab", res.get("message", ""))

        db.start_session("bezczynny", session_id="sess-wake")
        done: dict = {}

        def klient():
            koniec = time.monotonic() + 8
            while time.monotonic() < koniec:
                data = bezczynny.unread()
                if data.get("wake_request"):
                    done["force"] = data.get("wake_force")
                    bezczynny.ack_wake(data["wake_request"], "delivered")
                    return
                time.sleep(0.2)

        t = threading.Thread(target=klient, daemon=True)
        t.start()
        res = admin.admin_wake("bezczynny", wait=8.0)
        t.join(timeout=2)
        check("z zakładką i potwierdzeniem: delivered", res.get("result") == "delivered",
              res.get("message", ""))
        check("wybudzenie niesie znacznik pominięcia strażnika", done.get("force") is True)
    finally:
        hub.stop()

    print()
    if _failures:
        print(f"{FAIL} nieudane kroki: {', '.join(_failures)}")
        return 1
    print(f"{OK} scenariusz przeszedł w całości")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
