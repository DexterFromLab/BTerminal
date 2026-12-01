"""Kółko myszy nie zmienia list ani pól liczbowych w oknach (Opcje, sesja AI,
makra) oraz panel Konsultacje nie sypie Gtk-WARNING o kolorze gwiazdki.

GTK pod xvfb; zdarzenie przewinięcia jest syntetyczne i trafia wprost do
widżetu (bez propagacji do okna), więc test sprawdza samą decyzję widżetu:
z blokadą wartość zostaje, bez niej — zmienia się (próba kontrolna).
"""
from __future__ import annotations

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gtk  # noqa: E402

from bterminal.ui.wheel_guard import guard_scroll  # noqa: E402


def _drain():
    while Gtk.events_pending():
        Gtk.main_iteration_do(False)


def _scroll_down(widget) -> bool:
    ev = Gdk.Event.new(Gdk.EventType.SCROLL)
    ev.scroll.direction = Gdk.ScrollDirection.DOWN
    ev.scroll.window = widget.get_window()
    ev.scroll.send_event = 1
    seat = Gdk.Display.get_default().get_default_seat()
    ev.set_device(seat.get_pointer())
    return widget.event(ev)


def _combo_in_window():
    win = Gtk.Window()
    combo = Gtk.ComboBoxText()
    for i in range(4):
        combo.append(str(i), f"opcja {i}")
    combo.set_active_id("0")
    spin = Gtk.SpinButton.new_with_range(0, 100, 1)
    spin.set_value(50)
    box = Gtk.Box()
    box.pack_start(combo, False, False, 0)
    box.pack_start(spin, False, False, 0)
    win.add(box)
    win.show_all()
    _drain()
    return win, combo, spin


def test_without_guard_wheel_changes_values():
    """Próba kontrolna: syntetyczne zdarzenie rzeczywiście zmienia wartość."""
    win, combo, spin = _combo_in_window()
    try:
        _scroll_down(combo)
        _scroll_down(spin)
        _drain()
        assert combo.get_active_id() == "1"
        assert spin.get_value() == 49
    finally:
        win.destroy()
        _drain()


def test_guard_keeps_values_and_passes_event_up():
    win, combo, spin = _combo_in_window()
    try:
        assert guard_scroll(win) == 2
        assert guard_scroll(win) == 0          # idempotentne
        handled = (_scroll_down(combo), _scroll_down(spin))
        _drain()
        assert combo.get_active_id() == "0"
        assert spin.get_value() == 50
        # Nieobsłużone → GTK przekaże zdarzenie rodzicowi (ScrolledWindow).
        assert handled == (False, False)
    finally:
        win.destroy()
        _drain()


def _all_widgets(root):
    stack = [root]
    while stack:
        w = stack.pop()
        yield w
        if isinstance(w, Gtk.Container):
            stack.extend(w.get_children())


def test_options_dialog_guards_every_combo_and_spin(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    from bterminal.ui.dialogs.options import OptionsDialog

    dlg = OptionsDialog(None)
    try:
        # Sekcje budowane leniwie też muszą dostać blokadę.
        for name in ("_providers_expander", "_comms_expander", "_remote_expander"):
            getattr(dlg, name).set_expanded(True)
        _drain()
        guarded = [w for w in _all_widgets(dlg)
                   if isinstance(w, (Gtk.ComboBox, Gtk.SpinButton))]
        assert len(guarded) >= 5   # motyw, język, tryb Comms, 2 porty
        assert all(getattr(w, "_bt_wheel_guarded", False) for w in guarded)
        lang = dlg._language_combo
        before = lang.get_active_id()
        dlg.show_all()
        _drain()
        _scroll_down(lang)
        _drain()
        assert lang.get_active_id() == before
    finally:
        dlg.destroy()
        _drain()


def test_consult_panel_renders_without_color_warnings(tmp_path, monkeypatch, capfd):
    """Gwiazdka domyślnego modelu: tekst kolumny nie może iść do "foreground"."""
    from types import SimpleNamespace

    from bterminal import models
    from bterminal.ui.panels.consult import ConsultPanel

    monkeypatch.setattr(models, "CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(models, "CONSULT_CONFIG_FILE", str(tmp_path / "consult.json"))
    app = SimpleNamespace(claude_manager=SimpleNamespace(all=lambda: []))
    capfd.readouterr()
    win = Gtk.OffscreenWindow()
    panel = ConsultPanel(app)
    win.add(panel)
    win.show_all()
    _drain()
    try:
        stars = [row[1] for row in panel.store]
        assert any(s.strip() == "★" for s in stars)
        err = capfd.readouterr().err
        assert "Don't know color" not in err
    finally:
        win.destroy()
        _drain()
