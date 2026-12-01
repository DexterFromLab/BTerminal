"""Okno „Zużycie agentów” i edytor cen (Opcje → Ceny modeli) — GTK pod xvfb,
dane syntetyczne w HOME testu."""
from __future__ import annotations

import json
import time

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk

import pytest

from tests._usage_fixtures import (
    claude_msg, claude_session, claude_subagent, codex_limits, codex_meta,
    codex_session, codex_tokens, codex_turn, copilot_session,
)

def _ts(hh: int) -> str:
    """Znacznik czasu z ostatnich godzin (okno domyślnie: ostatnie 7 dni)."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - hh * 3600))


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    claude_session(h, "/home/u/alfa", "s1", [
        claude_msg("A", "claude-opus-5-5", 1_000_000, 1000, ts=_ts(3), cwd="/home/u/alfa"),
        claude_msg("B", "claude-opus-5-5", 1000, 100, ts=_ts(2), cwd="/home/u/alfa"),
    ])
    claude_subagent(h, "/home/u/alfa", "s1", "x1", "Explore", [
        claude_msg("S", "claude-sonnet-5-5", 5000, 500, ts=_ts(2), cwd="/home/u/alfa")])
    codex_session(h, "a", [
        codex_meta("/home/u/beta", "c1", ts=_ts(5)), codex_turn("gpt-6-astra", ts=_ts(5)),
        codex_tokens(20_000, 5_000, 2_000, last_input=20_000, ts=_ts(5),
                     limits=codex_limits(30, 55)),
        codex_tokens(40_000, 9_000, 4_000, last_input=20_000, ts=_ts(4),
                     limits=codex_limits(45, 57)),
    ])
    copilot_session(h, "cp1", "/home/u/gamma", start=_ts(1), end=_ts(1))
    return h


def _drain():
    while Gtk.events_pending():
        Gtk.main_iteration_do(False)


def _rows(store):
    return [list(row) for row in store]


def test_usage_window_shows_all_agents(home):
    from bterminal.ui.dialogs.usage_window import UsageWindow

    w = UsageWindow(home=str(home), db_path=str(home / "usage.db"), autostart=False,
                    threaded=False)
    try:
        w.refresh(reindex=True)
        _drain()
        rep = w.report
        assert rep is not None
        assert set(rep.by_provider) == {"claude", "codex", "copilot"}
        projects = {r[0]: r for r in _rows(w.projects_store)}
        assert set(projects) == {"alfa", "beta", "gamma"}
        assert projects["gamma"][5] == -1.0          # Copilot: bez kwoty w $
        models = [r[0] for r in _rows(w.models_store)]
        assert "Claude Opus 5.5" in models and "GPT-6 Astra" in models
        agents = {r[0]: r for r in _rows(w.agents_store)}
        assert agents["Explore"][1] == 1             # jedno uruchomienie
        assert w.cards["premium"][0].get_visible()
        assert w.cards["premium"][1].get_text() == "3"
        assert w.cards["cost"][1].get_text().startswith("~$")
        assert "Codex" in w.limits_label.get_text()
        assert ("codex", "5h") in rep.limits

        w.provider_combo.set_active_id("codex")     # sygnał „changed” liczy raport
        assert set(w.report.by_provider) == {"codex"}
        w.period_combo.set_active_id("1d")
        assert w.report.bucket == 3600
    finally:
        w.destroy()
        _drain()


def test_usage_charts_draw_without_errors(home):
    import cairo

    from bterminal.ui.dialogs.usage_window import UsageWindow

    w = UsageWindow(home=str(home), db_path=str(home / "usage.db"), autostart=False,
                    threaded=False)
    try:
        w.refresh(reindex=True)
        surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 900, 300)
        for chart in (w.limits_chart, w.tokens_chart):
            chart.draw_chart(cairo.Context(surface), 900, 300)
        # Pusty okres też się rysuje (komunikat zamiast danych).
        w.limits_chart.set_data(0, 10, {})
        w.tokens_chart.set_data(0, 10, [], 3600)
        for chart in (w.limits_chart, w.tokens_chart):
            chart.draw_chart(cairo.Context(surface), 900, 300)
    finally:
        w.destroy()
        _drain()


def test_limits_chart_downsamples_long_history_keeping_peaks():
    from bterminal.ui.dialogs.usage_window import LimitsChart

    pts = [(float(t), float(t % 97)) for t in range(10_000)]
    out = LimitsChart.downsample(pts, 0, 10_000)
    assert len(out) <= LimitsChart.MAX_POINTS
    assert max(u for _t, u in out) == 96
    assert [t for t, _u in out] == sorted(t for t, _u in out)
    short = pts[:50]
    assert LimitsChart.downsample(short, 0, 10_000) is short


def test_tools_menu_has_agent_usage_item():
    from pathlib import Path

    src = (Path(__file__).resolve().parent.parent / "bterminal" / "app.py").read_text()
    menu = src[src.index("tools_menu = Gtk.Menu()"):src.index('N_("Tools")')]
    assert 'N_("Agent usage…")' in menu
    # Pierwsze cztery pozycje bez zmian (tools/test_tools_menu_vm.sh liczy strzałkami).
    assert menu.index("Install dependencies…") < menu.index("Agent usage…")


# ─── Edytor cen ─────────────────────────────────────────────────────────────

def test_pricing_editor_edits_save_only_differences(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    from bterminal.ui.dialogs.pricing_editor import PricingEditor, parse_price
    from bterminal.usage import pricing

    assert parse_price("1,25") == 1.25 and parse_price("$3") == 3.0
    assert parse_price("-1") is None and parse_price("abc") is None

    ed = PricingEditor()
    keys = [row[0] for row in ed.store]
    assert keys[:3] == list(pricing.builtin_table())[:3]
    assert "gpt-6-astra" in keys
    assert not ed.is_dirty() and ed.save() is None

    assert ed.set_rate("gpt-6-astra", "input", 20.0)
    row = ed.table()["gpt-6-astra"]
    assert (row["cache_write_5m"], row["cache_write_1h"]) == (25.0, 50.0)
    assert ed.add_model("gpt-6.3-sol")
    path = ed.save()
    saved = json.loads(open(path).read())["models"]
    assert saved["gpt-6-astra"] == {"input": 20.0, "cache_write_5m": 25.0,
                                    "cache_write_1h": 50.0}
    assert saved["gpt-6.3-sol"]["input"] == 2.0          # start od gpt-6.2-sol
    assert pricing.effective_table()["gpt-6-astra"]["input"] == 20.0

    ed2 = PricingEditor()
    assert ed2.table()["gpt-6-astra"]["input"] == 20.0
    ed2.restore_all()
    assert ed2.overrides() == {}
    ed2.save()
    assert pricing.effective_table()["gpt-6-astra"]["input"] == 10.0
    ed.destroy()
    ed2.destroy()


def test_options_dialog_has_lazy_model_prices_section(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    from bterminal.ui.dialogs.options import OptionsDialog

    dlg = OptionsDialog(None)
    try:
        assert dlg._pricing_expander.get_label() == "Model prices" or \
            dlg._pricing_expander.get_label()
        assert dlg._pricing_editor is None
        dlg._pricing_expander.set_expanded(True)
        _drain()
        assert dlg._pricing_editor is not None
        assert len(dlg._pricing_editor.store) > 40
    finally:
        dlg.destroy()
        _drain()
