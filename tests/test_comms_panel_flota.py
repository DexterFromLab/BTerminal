"""Widok „Fleet" w panelu Comms (Wieża Floty F2, ZAD-062) — pod Xvfb."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if not os.environ.get("DISPLAY"):
    pytest.skip("widok Fleet potrzebuje ekranu; uruchom przez xvfb-run", allow_module_level=True)

import gi  # noqa: E402

gi.require_version("Gtk", "3.0")
from bterminal.ui.panels.comms import CommsPanel  # noqa: E402


@pytest.fixture
def panel():
    p = CommsPanel(SimpleNamespace(comms_server=None))
    yield p
    p.stop_tokens_refresh()
    p.stop_overview_refresh()


def test_zakladka_fleet_jest_druga_i_pokazuje_rozjazd(panel):
    assert panel.notebook.get_tab_label_text(panel.notebook.get_nth_page(1)) == "Fleet"
    panel._fill_fleet({"status": [
        {"login": "dev", "host": "bt1", "role": "programista", "status": "busy", "model_seen": "claude-opus-5",
         "desired": {"version": 2, "effort": "low", "enabled": 0, "model": ""}, "applied": {"version": 1},
         "drift": True, "model_drift": False},
        {"login": "arch", "host": "host", "role": "architekt", "status": "free", "model_seen": "claude-sonnet-5",
         "desired": {}, "applied": {}, "drift": False, "model_drift": True}],
        "log": [{"ts": "2026-09-08T10:00:00Z", "login": "dev", "field": "effort", "old": "", "new": "low", "set_by": "arch"}]})
    rows = [[panel._fleet_store[i][c] for c in range(10)] for i in range(len(panel._fleet_store))]
    assert rows[0][0] == "dev" and rows[0][6] == "low" and rows[0][7] is True and rows[0][8] == "2/1"
    assert "not applied" in rows[0][9] and "MODEL" in rows[1][9]
    assert "2 with drift" in panel._fleet_status.get_text()
    assert len(panel._fleet_log_store) == 1


def test_pusta_flota(panel):
    panel._fill_fleet({"status": [], "log": []})
    assert "no agents" in panel._fleet_status.get_text()


def test_propozycje_w_zakladce_fleet(panel):
    panel._fill_fleet({"status": [], "log": [],
                       "proposals": [{"id": 7, "login": "dev", "field": "model", "value": "claude-sonnet-5",
                                      "why": "praca poza rolą Architekta na Fable", "status": "proposed"}]})
    assert len(panel._prop_store) == 1 and panel._prop_store[0][2] == "model → claude-sonnet-5"


def test_harmonogram_w_zakladce_fleet(panel):
    panel._fill_fleet({"status": [], "log": [], "proposals": [],
                       "schedule": {"enabled": True, "start": "08:00", "end": "17:00",
                                    "now_phase": {"phase": "warn", "minutes_left": 12}}})
    assert panel._sch_enabled.get_active() and panel._sch_start.get_text() == "08:00"
    assert "warn" in panel._sch_phase.get_text() and "12" in panel._sch_phase.get_text()


def test_tabela_floty_nie_skraca_loginow_i_modeli(panel):
    cols = panel._fleet_tree.get_columns()
    for c in cols[:6]:
        assert c.get_cells()[0].get_property("ellipsize") == 0 and c.get_min_width() >= 44
    assert cols[-1].get_expand()
