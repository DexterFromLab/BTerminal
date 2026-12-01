"""Widok „Tokeny" w panelu Comms (ZAD-060, kryt. 4) — prawdziwe widgety pod Xvfb.

Pomijane bez $DISPLAY — `xvfb-run -a pytest tests/test_comms_panel_tokeny.py`.
Sprawdzamy trzy rzeczy, których nie widać w testach czystych funkcji: że widok
w ogóle powstaje, że pusty stan mówi to po ludzku zamiast pokazywać pustkę
i że dane z hubu trafiają do tabel oraz na paski planu.
"""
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
    pytest.skip("widok Tokeny potrzebuje ekranu; uruchom przez xvfb-run",
                allow_module_level=True)

import gi  # noqa: E402

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk  # noqa: E402

from bterminal.ui.panels.comms import CommsPanel  # noqa: E402


@pytest.fixture
def panel():
    app = SimpleNamespace(comms_server=None)
    p = CommsPanel(app)
    yield p
    p.stop_tokens_refresh()


def _rows(store):
    return [[store[i][c] for c in range(store.get_n_columns())] for i in range(len(store))]


def test_zakladka_tokeny_istnieje(panel):
    etykiety = [panel.notebook.get_tab_label_text(panel.notebook.get_nth_page(i))
                for i in range(panel.notebook.get_n_pages())]
    assert "Tokens" in etykiety


def test_brak_danych_mowi_to_wprost_zamiast_pustego_widgetu(panel):
    panel._fill_tokens({"login": {"rows": []}, "login_hour": {"rows": []},
                        "hour": {"rows": []}, "plan": {"rows": []}})
    assert "no data" in panel._tokens_status.get_text()
    assert _rows(panel._tokens_store) == []
    for bar in panel._plan_bars.values():
        assert bar.get_text() == "no data" and bar.get_fraction() == 0.0


def test_dane_z_hubu_trafiaja_do_tabeli_i_na_paski(panel):
    panel._fill_tokens({
        "login": {"rows": [{"login": "prog", "weighted": 5825.0, "cost_usd": 1.5,
                            "last_ts": "2026-09-08T10:00:00.000000Z"},
                           {"login": "arch", "weighted": 250.0}]},
        "login_hour": {"rows": []},
        "hour": {"rows": [{"hour": "2026-09-08T10", "weighted": 100.0}]},
        "plan": {"rows": [{"window": "5h", "utilization": 42.0, "resets_at": "2026-09-08T15:00"},
                          {"window": "7d", "utilization": 11.0}]},
    })
    wiersze = _rows(panel._tokens_store)
    assert [w[0] for w in wiersze] == ["prog", "arch"]        # malejąco po zużyciu
    assert wiersze[0][1] == "5 825" and wiersze[0][3] == "1.50"
    assert "2 agents" in panel._tokens_status.get_text()
    assert panel._plan_bars["5h"].get_fraction() == pytest.approx(0.42)
    assert "42%" in panel._plan_bars["5h"].get_text()
    assert panel._plan_bars["7d_model"].get_text() == "no data"
    assert len(_rows(panel._hours_store)) == 24               # doba, także godziny bez ruchu


def test_odswiezanie_da_sie_wlaczyc_i_zatrzymac(panel):
    panel.start_tokens_refresh()
    assert panel._tokens_timer_id is not None
    panel.stop_tokens_refresh()
    assert panel._tokens_timer_id is None


def test_estymata_i_cel_budzetu_w_widoku(panel):
    panel._fill_estimate({"windows": {"7d": {"util": 59.0, "rate": 1.2, "allowed": 2.0, "exhaust_at": None},
                                      "7d_model": {"util": 68.0, "rate": 1.5, "allowed": 2.0, "exhaust_at": "2026-09-10T08:00:00+00:00"}},
                          "assessment": {"level": "obniz", "issues": ["fable_first: Fable wyczerpie się przed pozostałymi"]}},
                         {"target_pct": 90, "target_at": "2026-09-12T23:59:00+02:00"})
    t = panel._estimate_label.get_text()
    assert "7d_model: 68%" in t and "LOWER" in t and "fable_first" in t
    assert panel._budget_pct.get_value() == 90.0 and panel._budget_at.get_text().startswith("2026-09-12")
    panel._fill_estimate({}, {})
    assert "no plan samples" in panel._estimate_label.get_text()
