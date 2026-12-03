"""Widok „Przegląd" w panelu Comms (Wieża Floty F3, ZAD-063) — prawdziwe widgety pod Xvfb.

Pomijane bez $DISPLAY — `xvfb-run -a pytest tests/test_comms_panel_przeglad.py`.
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
    pytest.skip("widok Przegląd potrzebuje ekranu; uruchom przez xvfb-run", allow_module_level=True)

import cairo  # noqa: E402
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
    p.stop_overview_refresh()


def _rows(store):
    return [[store[i][c] for c in range(store.get_n_columns())] for i in range(len(store))]


_PLAN = {"goal": "Cel tygodnia X",
         "nodes": [{"id": "CEL", "kind": "goal", "title": "Cel tygodnia X", "status": "", "thread": ""},
                   {"id": "K1", "kind": "milestone", "title": "Bezpieczeństwo", "status": "", "thread": ""},
                   {"id": "ZAD-100", "kind": "task", "title": "", "status": "w_pracy", "thread": "glowny"},
                   {"id": "ZAD-101", "kind": "task", "title": "", "status": "brak_briefu", "thread": "poboczny"}],
         "edges": [{"src": "CEL", "dst": "K1", "kind": "kamien"}, {"src": "K1", "dst": "ZAD-100", "kind": "kamien"},
                   {"src": "ZAD-100", "dst": "ZAD-101", "kind": "zalezy_od"}]}


def test_przeglad_jest_pierwsza_zakladka(panel):
    assert panel.notebook.get_tab_label_text(panel.notebook.get_nth_page(0)) == "Overview"


def test_pusty_stan_mowi_o_braku_planu(panel):
    panel._fill_overview({"overview": {}, "plan": {}})
    assert "no plan" in panel._ov_goal.get_text()
    assert "nothing needs a decision" in panel._ov_status.get_text()


def test_kafle_graf_i_kolejka_z_danych_hubu(panel):
    panel._fill_overview({"overview": {
        "goal": "Cel tygodnia X", "tasks_total": 2, "tasks_in_progress": ["ZAD-100"], "problems_open": [],
        "missing_brief": ["ZAD-101"],
        "open_decisions": [{"thread": "ZAD-100", "od": "dev", "tekst": "A czy B?"}],
        "alerts": [{"kind": "ping_pong", "thread": "ZAD-102", "detail": "posty na przemian (a ↔ b)", "info": "4 postów"}],
        "focus": {"share_main_pct": 75.0}, "usage_today_weighted": 12345.0}, "plan": _PLAN})
    assert "Cel tygodnia X" in panel._ov_goal.get_text()
    assert panel._ov_tiles["tasks"].get_text() == "1 / 2"
    assert panel._ov_tiles["focus"].get_text().startswith("75%")
    assert panel._ov_tiles["usage"].get_text() == "12 345"
    wiersze = _rows(panel._ov_queue_store)
    assert [w[0] for w in wiersze] == ["ping_pong", "decision", "missing brief"]
    assert wiersze[1][3].startswith("[ZAD-100] DECYZJA:")
    assert "3 items" in panel._ov_status.get_text()
    # graf rysuje się na powierzchni Cairo bez wyjątku (układ warstwowy + czerwona ramka braku briefu)
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, 600, 240)
    cr = cairo.Context(surf)
    panel._ov_canvas.set_size_request(600, 240)
    assert panel._draw_plan(panel._ov_canvas, cr) is False


def test_odswiezanie_przegladu(panel):
    panel.start_overview_refresh()
    assert panel._overview_timer_id is not None
    panel.stop_overview_refresh()
    assert panel._overview_timer_id is None


def test_dashboard_jako_duza_zakladka_bez_tokenow_i_ze_stopem():
    """2026-09-08: operator prosi o dashboard w pełnowymiarowej zakładce (panel boczny nieczytelny)."""
    from bterminal.app import BTerminalApp as App
    app = SimpleNamespace(comms_server=None)
    p = CommsPanel(app, dashboard=True)
    p.show_all()
    assert p.dashboard and not p._admin_row.get_visible() and not p._join_row.get_visible()
    assert p.notebook.get_tab_label_text(p.notebook.get_nth_page(p.notebook.get_current_page())) == "Overview"
    p._overview_timer_id = 1234  # udajemy tykający zegar: stop() ma go zdjąć bez wyjątku
    import gi
    from gi.repository import GLib
    p._overview_timer_id = GLib.timeout_add_seconds(3600, lambda: False)
    p.stop()
    assert p._overview_timer_id is None and p._tokens_timer_id is None and p._auto_refresh_id is None

    # App.open_fleet_dashboard: jedna instancja, ponowne wywołanie tylko ją pokazuje, close_tab ją zdejmuje.
    fake = SimpleNamespace(notebook=Gtk.Notebook(), comms_server=None,
                           _build_tab_label=lambda text, w, **kw: Gtk.Label(label=text),
                           _update_window_title=lambda: None)
    from bterminal.ui.tab_groups import TabGroups
    fake.tab_groups = TabGroups(fake, fake.notebook)  # jak w aplikacji (grupy zakładek)
    fake.notebook.append_page(Gtk.Label(label="Terminal"), Gtk.Label(label="Terminal"))
    v1 = App.open_fleet_dashboard(fake)
    v2 = App.open_fleet_dashboard(fake)
    assert v1 is v2 and fake.notebook.get_n_pages() == 2 and fake.notebook.get_current_page() == 1
    App.close_tab(fake, v1)
    assert fake.notebook.get_n_pages() == 1
    p_side = CommsPanel(app)
    assert not p_side.dashboard and p_side._admin_row.get_no_show_all() is False


def test_tabele_nie_zapadaja_kolumn_do_wielokropka():
    """2026-09-08: „sys…", „09-…" w każdej tabeli — tylko ostatnia (rozciągana) kolumna może skracać tekst."""
    store = Gtk.ListStore(str, str, str)
    tree, _sw = CommsPanel._tree(["Czas", "Login", "Szczegóły"], store)
    cols = tree.get_columns()
    first = cols[0].get_cells()[0]
    assert first.get_property("ellipsize") == 0 and cols[0].get_min_width() >= 44 and not cols[0].get_expand()
    assert cols[-1].get_expand() and cols[-1].get_cells()[0].get_property("ellipsize") != 0
    tree2, _ = CommsPanel._tree(["Id", "Why", "Status"], Gtk.ListStore(str, str, str), ellipsize=(1,))
    assert tree2.get_columns()[1].get_min_width() == 220
