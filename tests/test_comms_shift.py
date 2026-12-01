"""Harmonogram zmian (Wieża Floty F6, ZAD-065) — czyste funkcje."""
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from bterminal.comms import fleet_control, shift

WAW = ZoneInfo("Europe/Warsaw")
S = {"enabled": True, "days": [0, 1, 2, 3, 4], "start": "07:00", "end": "16:00", "warn_min": 30,
     "checkpoint_min": 10, "compact_min": 5, "tz": "Europe/Warsaw"}


def _t(h, m, d=8):   # 2026-09-08 = wtorek
    return datetime(2026, 9, d, h, m, tzinfo=WAW)


def test_fazy_w_ciagu_dnia():
    assert shift.phase(S, _t(6, 59))["phase"] == "off"
    assert shift.phase(S, _t(7, 0))["phase"] == "work"
    assert shift.phase(S, _t(15, 29))["phase"] == "work"
    assert shift.phase(S, _t(15, 31))["phase"] == "warn"
    assert shift.phase(S, _t(15, 51))["phase"] == "checkpoint"
    assert shift.phase(S, _t(15, 56))["phase"] == "compact"
    p = shift.phase(S, _t(16, 0))
    assert p["phase"] == "off" and p["next_start"].startswith("2026-09-09T07:00")
    assert shift.phase(S, _t(12, 0, d=12))["phase"] == "off"          # sobota
    assert shift.phase(S, _t(12, 0, d=12))["next_start"].startswith("2026-09-14T07:00")   # poniedziałek
    assert shift.phase({**S, "enabled": False}, _t(3, 0))["phase"] == "work"


def test_harmonogram_walidacja():
    with pytest.raises(ValueError):
        shift.parse_schedule({**S, "start": "18:00"})
    with pytest.raises(ValueError):
        shift.parse_schedule({**S, "warn_min": 1, "checkpoint_min": 5})
    with pytest.raises(ValueError):
        shift.parse_schedule({**S, "tz": "Mars/Olympus"})
    s = shift.parse_schedule('{"enabled": "true", "days": [1, 1, 3]}')
    assert s["enabled"] is True and s["days"] == [1, 3] and s["start"] == "07:00"


def test_przejscia_faz_daja_dzialania_tylko_raz():
    assert fleet_control.plan_phase_actions("work", "work") == []
    w = fleet_control.plan_phase_actions("work", "warn", "2026-09-08T16:00:00+02:00")
    assert w[0]["text"].startswith("[FLEET] koniec zmiany o 16:00")
    assert "btfleet checkpoint" in fleet_control.plan_phase_actions("warn", "checkpoint")[0]["text"]
    assert fleet_control.plan_phase_actions("checkpoint", "compact")[0]["text"].startswith("/compact")
    off = fleet_control.plan_phase_actions("compact", "off")
    assert [a["type"] for a in off] == ["checkpoint", "pause", "inject"]
    on = fleet_control.plan_phase_actions("off", "work", card="- ZAD: ZAD-062")
    assert on[0]["type"] == "resume" and "ZAD-062" in on[1]["text"]
    assert fleet_control.plan_phase_actions(None, "work") == []        # pierwszy odczyt bez historii = nic
    assert shift.card_text("dev", "ZAD-1", "zad/1", "abc", "krok", "", "t").count("\n") >= 5
