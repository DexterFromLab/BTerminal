"""Wieża Floty F1 (ZAD-060) — przeliczenia zużycia bez sieci i bez GTK.

Trzy warstwy: czyste funkcje (`comms/fleet.py`), zapis w bazie hubu wraz
z idempotentną migracją oraz kontrakt na kształt pliku sesji CLI. Ostatni
pilnuje rzeczy, której nie kontrolujemy — format JSONL jest nieoficjalny,
więc próbka w `tests/fixtures/` jest jedynym ostrzeżeniem, gdy się zmieni.
"""

import json
from pathlib import Path

import pytest

from bterminal.comms import fleet
from bterminal.comms.db import CommsDB

FIXTURE = Path(__file__).parent / "fixtures" / "claude_session_sample.jsonl"


@pytest.fixture(autouse=True)
def _stan_w_tmp(tmp_path, monkeypatch):
    """Stan wysyłki NIGDY nie może iść do prawdziwego ~/.config podczas testów.

    Bez tego jeden test zostawiał plik, a następny liczył od cudzego stanu —
    i zestaw dawał inny wynik uruchomiony w całości niż pojedynczo.
    """
    import bterminal.comms.fleet as fl
    monkeypatch.setattr(fl, "state_path", lambda login: str(tmp_path / f"stan_{login}.json"))


# ── delta zużycia ────────────────────────────────────────────────────────────

def test_delta_liczy_przyrost_a_nie_stan():
    prev = {"in_tok": 100, "out_tok": 20, "cache_r": 500, "cache_w": 10, "cost_usd": 0.5}
    curr = {"in_tok": 150, "out_tok": 25, "cache_r": 900, "cache_w": 10, "cost_usd": 0.7}
    d = fleet.usage_delta(prev, curr)
    assert (d["in_tok"], d["out_tok"], d["cache_r"], d["cache_w"]) == (50, 5, 400, 0)
    assert d["cost_usd"] == pytest.approx(0.2)


def test_dwa_kolejne_odczyty_daja_jedna_delte_a_nie_dwie():
    """Regresja: sumowanie stanów zamiast różnic podwajało zużycie w raporcie."""
    stany = [{"in_tok": 100, "out_tok": 10}, {"in_tok": 140, "out_tok": 18}]
    poprzedni, razem = None, {"in_tok": 0, "out_tok": 0}
    for s in stany:
        d = fleet.usage_delta(poprzedni, s)
        razem = {k: razem[k] + d[k] for k in razem}
        poprzedni = s
    assert razem == {"in_tok": 140, "out_tok": 18}      # tyle, ile mówi ostatni stan


def test_brak_zmiany_to_brak_zadania():
    assert fleet.is_empty(fleet.usage_delta({"in_tok": 5}, {"in_tok": 5}))
    assert not fleet.is_empty(fleet.usage_delta({"in_tok": 5}, {"in_tok": 6}))


def test_restart_zakladki_nie_dubluje_zuzycia():
    """Po restarcie klient nie pamięta stanu: pierwszy odczyt to CAŁA sesja.

    Delta liczona od zapisanego stanu per `session_id` daje wtedy zero, o ile
    plik się nie zmienił — inaczej sesja wjechałaby do raportu drugi raz.
    """
    stan = {"in_tok": 100, "out_tok": 20}
    assert fleet.is_empty(fleet.usage_delta(stan, dict(stan)))


def test_obciety_plik_liczy_sie_od_nowa_zamiast_ujemnie():
    d = fleet.usage_delta({"in_tok": 100, "out_tok": 50}, {"in_tok": 7, "out_tok": 3})
    assert (d["in_tok"], d["out_tok"]) == (7, 3)


# ── okna planu ───────────────────────────────────────────────────────────────

def test_plan_rows_mapuje_znane_okna():
    rows = fleet.plan_rows({"five_hour": {"utilization": 42, "resets_at": "2026-09-08T15:00:00Z"},
                            "seven_day": {"utilization": 11}, "plan": "max"})
    assert [(r["window"], r["utilization"]) for r in rows] == [("5h", 42.0), ("7d", 11.0)]
    assert rows[0]["resets_at"] == "2026-09-08T15:00:00Z"


def test_plan_rows_nieznane_okno_zostaje_pod_swoja_nazwa():
    rows = fleet.plan_rows({"trzy_dni": {"utilization": 5}})
    assert rows[0]["window"] == "trzy_dni"


def test_plan_rows_bez_danych_daje_pusto_a_nie_zero_procent():
    assert fleet.plan_rows(None) == [] and fleet.plan_rows({}) == []
    assert fleet.plan_rows({"five_hour": {"resets_at": "x"}}) == []


# ── baza hubu ────────────────────────────────────────────────────────────────

def test_wagi_tokenow_z_konfiguracji(tmp_path):
    db = CommsDB(str(tmp_path / "c.db")); db.ensure_schema()
    assert db.fleet_weights() == {"out": 5.0, "in": 1.0, "cache_w": 1.25, "cache_r": 0.1}
    db.set_config("fleet_weight_out", "4")
    assert db.fleet_weights()["out"] == 4.0


def test_migracja_jest_idempotentna_i_nie_gubi_wierszy(tmp_path):
    """Baza hubu działa produkcyjnie — druga migracja nie może jej ruszyć."""
    path = str(tmp_path / "c.db")
    db = CommsDB(path); db.ensure_schema()
    db.record_fleet_usage("prog", [{"out_tok": 10}])
    db.record_plan_usage([{"window": "5h", "utilization": 1.0}])
    CommsDB(path).ensure_schema()
    db2 = CommsDB(path)
    assert db2.fleet_usage(group_by="login")[0]["out_tok"] == 10
    assert len(db2.plan_usage()) == 1


def test_grupowanie_po_loginie_i_godzinie(tmp_path):
    db = CommsDB(str(tmp_path / "c.db")); db.ensure_schema()
    db.record_fleet_usage("a", [{"ts": "2026-09-08T10:00:00Z", "out_tok": 10},
                                {"ts": "2026-09-08T11:00:00Z", "out_tok": 2}])
    db.record_fleet_usage("b", [{"ts": "2026-09-08T10:30:00Z", "out_tok": 6}])
    assert [(r["login"], r["out_tok"]) for r in db.fleet_usage(group_by="login")] == [("a", 12), ("b", 6)]
    assert [(r["hour"], r["out_tok"]) for r in db.fleet_usage(group_by="hour")] == [
        ("2026-09-08T10", 16), ("2026-09-08T11", 2)]
    pary = db.fleet_usage(group_by="login_hour")
    assert (pary[0]["login"], pary[0]["hour"]) == ("a", "2026-09-08T10")


def test_since_odcina_starsze_wiersze(tmp_path):
    db = CommsDB(str(tmp_path / "c.db")); db.ensure_schema()
    db.record_fleet_usage("a", [{"ts": "2026-09-07T10:00:00Z", "out_tok": 1},
                                {"ts": "2026-09-08T10:00:00Z", "out_tok": 2}])
    assert db.fleet_usage(since="2026-09-08T00:00:00Z", group_by="login")[0]["out_tok"] == 2


# ── kontrakt na plik sesji CLI ───────────────────────────────────────────────

def test_parse_session_stats_czyta_probke_z_biezacego_cli():
    """Format JSONL jest nieoficjalny: ta próbka jest jedynym sygnałem zmiany.

    Gdy test padnie, nie znaczy to, że kod jest zły — znaczy, że CLI zmieniło
    kształt pliku i trzeba sprawdzić, czy pola `usage` nadal nazywają się tak samo.
    """
    from bterminal.providers import get_registry
    stats = get_registry().get("claude").parse_session_stats(str(FIXTURE))
    oczekiwane = {"input_tokens": 0, "output_tokens": 0,
                  "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
    odpowiedzi = 0
    for line in FIXTURE.read_text(encoding="utf-8").splitlines():
        msg = json.loads(line).get("message", {})
        if msg.get("role") == "assistant":
            odpowiedzi += 1
        for k in oczekiwane:
            oczekiwane[k] += (msg.get("usage") or {}).get(k, 0)
    assert stats.input_tokens == oczekiwane["input_tokens"]
    assert stats.output_tokens == oczekiwane["output_tokens"]
    assert stats.cache_read_tokens == oczekiwane["cache_read_input_tokens"]
    assert stats.cache_creation_tokens == oczekiwane["cache_creation_input_tokens"]
    assert stats.response_count == odpowiedzi and stats.output_tokens > 0


def test_probka_nie_zawiera_tresci_ani_sciezek():
    """Wysyłamy i przechowujemy tylko liczby (decyzja domyślna briefu)."""
    tekst = FIXTURE.read_text(encoding="utf-8")
    assert "/home/" not in tekst and "cwd" not in tekst and "gitBranch" not in tekst
    for line in tekst.splitlines():
        assert json.loads(line)["message"].get("content") in (None, "(treść usunięta)")


# ── wysyłka z zakładki (cykl heartbeatu) ─────────────────────────────────────

class _FakeProvider:
    """Zwraca kolejne stany NARASTAJĄCE, tak jak rosnący plik sesji."""

    def __init__(self, stany):
        self.stany, self.i = stany, 0

    def parse_session_stats(self, _path):
        s = self.stany[min(self.i, len(self.stany) - 1)]
        self.i += 1
        return type("S", (), {"input_tokens": s[0], "output_tokens": s[1],
                              "cache_read_tokens": 0, "cache_creation_tokens": 0,
                              "cost_usd": 0.0, "model": "opus"})()


class _FakeReader:
    def _find_log_file(self):
        return "/tmp/projekt/abc-123.jsonl"


class _FakeClient:
    def __init__(self):
        self.wyslane = []

    def fleet_report_usage(self, entries):
        self.wyslane.extend(entries)
        return len(entries)


def _notifier(client, provider):
    from bterminal.comms.notifier import CommsNotifier
    tab = type("T", (), {"_stats_bar": type("B", (), {"_reader": _FakeReader()})()})()
    n = CommsNotifier(tab, client, "prog", interval=5.0)
    n._provider = lambda: provider
    return n


def _send(n):
    """Wysyłka jest w wątku — tu wołamy ją wprost, żeby test był deterministyczny."""
    import threading
    real = threading.Thread

    def fake(target=None, **kw):
        return type("T", (), {"start": lambda self: target()})()

    threading.Thread = fake
    try:
        n._send_usage()
    finally:
        threading.Thread = real


def test_dwa_odczyty_daja_dwie_delty_a_nie_dwa_stany():
    client = _FakeClient()
    n = _notifier(client, _FakeProvider([(100, 10), (140, 18)]))
    _send(n); _send(n)
    assert [(e["in_tok"], e["out_tok"]) for e in client.wyslane] == [(100, 10), (40, 8)]
    assert client.wyslane[0]["session_id"] == "abc-123"


def test_brak_przyrostu_nie_wysyla_zadania():
    client = _FakeClient()
    n = _notifier(client, _FakeProvider([(100, 10), (100, 10)]))
    _send(n); _send(n)
    assert len(client.wyslane) == 1


def test_zuzycie_jedzie_co_drugi_obrot_heartbeatu():
    """Kryt. 1: 60 s przy heartbeacie 30 s — bez drugiego wątku i drugiego zegara."""
    client = _FakeClient()
    n = _notifier(client, _FakeProvider([(10, 1)]))
    n.presence_now = lambda: "busy"
    n._send_presence = lambda *a, **k: None
    obroty = []
    n._send_usage = lambda: obroty.append(1)
    for _ in range(4):
        n._presence_tick()
    assert len(obroty) == 2


def test_stan_wysylki_przezywa_restart_zakladki():
    """Regresja kryt. 1: nowy obiekt notifiera nie może zgłosić sesji drugi raz.

    Stan w pamięci wystarczał do pierwszego zamknięcia zakładki — po restarcie
    delta liczyłaby się od zera i cała sesja wjechałaby do raportu ponownie.
    """
    client = _FakeClient()
    n1 = _notifier(client, _FakeProvider([(100, 10)]))
    _send(n1)
    assert len(client.wyslane) == 1

    n2 = _notifier(client, _FakeProvider([(100, 10)]))     # „restart” zakładki
    _send(n2)
    assert len(client.wyslane) == 1                         # nic nie doszło


def test_uszkodzony_plik_stanu_nie_wywraca_wysylki(tmp_path):
    zly = tmp_path / "stan.json"
    zly.write_text("{to nie jest json", encoding="utf-8")
    assert fleet.load_state(str(zly)) == {}
    assert fleet.load_state(str(tmp_path / "nie-ma.json")) == {}


def test_plik_stanu_nie_rosnie_bez_konca(tmp_path):
    sciezka = str(tmp_path / "stan.json")
    fleet.save_state(sciezka, {f"s{i}": {"in_tok": i} for i in range(fleet.STATE_KEEP + 20)})
    assert len(fleet.load_state(sciezka)) == fleet.STATE_KEEP


def test_zapis_stanu_scala_z_dyskiem_zamiast_nadpisywac(tmp_path):
    sciezka = str(tmp_path / "stan.json")
    fleet.save_state(sciezka, {"sesja-A": {"in_tok": 10}})
    fleet.save_state(sciezka, {"sesja-B": {"in_tok": 20}})
    stan = fleet.load_state(sciezka)
    assert stan["sesja-A"]["in_tok"] == 10 and stan["sesja-B"]["in_tok"] == 20


def test_przycinanie_stanu_po_swiezosci_nie_po_kolejnosci(tmp_path):
    sciezka = str(tmp_path / "stan.json")
    fleet.save_state(sciezka, {f"stara-{i}": {"in_tok": i} for i in range(fleet.STATE_KEEP)})
    fleet.save_state(sciezka, {"stara-0": {"in_tok": 999}})          # odświeżona, ma zostać
    fleet.save_state(sciezka, {"nowa": {"in_tok": 1}})
    stan = fleet.load_state(sciezka)
    assert len(stan) == fleet.STATE_KEEP and "stara-0" in stan and "nowa" in stan


def test_plan_rows_okno_fable_z_limits_weekly_scoped():
    """Prawdziwy kształt odpowiedzi (2026-09-08): okno Fable tylko w `limits`, nie w kluczach top-level."""
    data = {"five_hour": {"utilization": 24.0, "resets_at": "2026-09-08T20:00:00+00:00"},
            "seven_day": {"utilization": 63.0, "resets_at": "2026-09-11T22:00:00+00:00"},
            "limits": [{"kind": "session", "percent": 24, "scope": None},
                       {"kind": "weekly_all", "percent": 63, "scope": None},
                       {"kind": "weekly_scoped", "percent": 75, "resets_at": "2026-09-11T22:00:00+00:00",
                        "scope": {"model": {"id": None, "display_name": "Fable"}, "surface": None}}]}
    rows = {r["window"]: r for r in fleet.plan_rows(data, ts="t")}
    assert rows["7d_model"]["utilization"] == 75.0 and rows["7d_model"]["model"] == "fable"
    assert rows["7d"]["utilization"] == 63.0 and rows["5h"]["utilization"] == 24.0


def test_plan_rows_limits_nie_dubluje_okna_modelu_z_top_level():
    data = {"seven_day_opus": {"utilization": 70.0},
            "limits": [{"kind": "weekly_scoped", "percent": 75, "scope": {"model": {"display_name": "Fable"}}}]}
    rows = [r for r in fleet.plan_rows(data) if r["window"] == "7d_model"]
    assert len(rows) == 1 and rows[0]["utilization"] == 70.0
