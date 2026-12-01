"""Estymata budżetu (Wieża Floty F4, ZAD-064) — czyste funkcje na syntetycznych seriach."""
from datetime import datetime, timedelta, timezone

from bterminal.comms import estimate as est

T0 = datetime(2026, 9, 8, 12, 0, tzinfo=timezone.utc)


def _seria(u0, pph, n=7, krok_min=30):
    return [(T0 + timedelta(minutes=i * krok_min), u0 + pph * (i * krok_min / 60.0)) for i in range(n)]


def test_tempo_z_regresji_i_brak_danych():
    assert abs(est.linear_rate(_seria(50, 2.0)) - 2.0) < 1e-6
    assert est.linear_rate(_seria(50, 0.0)) == 0.0
    assert est.linear_rate([(T0, 10.0)]) is None
    assert est.linear_rate([(T0, 10.0), (T0, 12.0)]) is None       # ten sam czas — brak nachylenia


def test_wyczerpanie_i_reset():
    teraz = T0 + timedelta(hours=3)
    w = est.exhaustion(70.0, 10.0, teraz, teraz + timedelta(days=1))
    assert w == teraz + timedelta(hours=3)
    assert est.exhaustion(70.0, 10.0, teraz, teraz + timedelta(hours=1)) is None   # reset pierwszy
    assert est.exhaustion(70.0, 0.0, teraz, None) is None and est.exhaustion(100.0, 1.0, teraz, None) == teraz


def test_ocena_regula_fable_10_punktow_i_fable_pierwszy():
    teraz = T0
    okna = {"7d": {"util": 59.0, "rate": 1.0, "exhaust_at": teraz + timedelta(hours=41), "allowed": 2.0},
            "7d_model": {"util": 68.0, "rate": 1.0, "exhaust_at": teraz + timedelta(hours=32), "allowed": 2.0}}
    o = est.assess(okna)
    assert o["level"] == "obniz" and any(i.startswith("fable_first") for i in o["issues"])
    assert not any(i.startswith("fable_gap") for i in o["issues"])                  # 9 pkt < 10
    okna["7d_model"]["util"] = 72.0
    assert any(i.startswith("fable_gap") for i in est.assess(okna)["issues"])
    okna = {"7d": {"util": 30.0, "rate": 1.0, "exhaust_at": None, "allowed": 2.0},
            "7d_model": {"util": 31.0, "rate": 0.5, "exhaust_at": None, "allowed": 2.0}}
    assert est.assess(okna)["level"] == "podnies"                                  # r/r* = 0.5 < 0.75
    okna["7d"]["rate"] = 2.0
    assert est.assess(okna)["level"] == "utrzymaj"


def test_propozycje_najpierw_zdejmuja_prace_z_fable():
    agenci = [{"login": "arch", "role": "architekt", "model_seen": "claude-fable-5-1", "desired": {"effort": "high"}, "per_hour": 900},
              {"login": "dev", "role": "programista", "model_seen": "claude-fable-5-1", "desired": {"effort": "high", "enabled": 1}, "per_hour": 500},
              {"login": "qa", "role": "tester", "model_seen": "claude-sonnet-5", "desired": {"effort": "high", "enabled": 1}, "per_hour": 100}]
    fokus = [{"login": "qa", "thread": "poboczny", "n": 8}, {"login": "qa", "thread": "glowny", "n": 2}]
    p = est.proposals("obniz", agenci, fokus)
    pary = [(x["login"], x["field"], x["value"]) for x in p]
    assert ("arch", "effort", "medium") in pary
    assert ("dev", "model", "claude-sonnet-5") in pary            # praca poza rolą Architekta nie na Fable
    assert ("qa", "enabled", False) in pary                        # 80% pobocznego → wstrzymać
    assert not any(x["login"] == "arch" and x["field"] == "model" for x in p)   # Architekt zostaje na Fable
    assert est.proposals("utrzymaj", agenci, fokus) == []
    assert ("qa", "enabled", True) in [(x["login"], x["field"], x["value"]) for x in est.proposals(
        "podnies", [{"login": "qa", "role": "tester", "desired": {"effort": "low", "enabled": 0}, "per_hour": 1}], [])]


def test_udzial_godzin_roboczych_i_dozwolone_tempo():
    assert est.working_share(10, 12) == est.DEFAULT_SHARE          # za krótka historia
    assert abs(est.working_share(84, 168) - 0.5) < 1e-9
    assert est.allowed_rate(60.0, 100.0, 20.0) == 2.0 and est.allowed_rate(60.0, 100.0, 0) is None
