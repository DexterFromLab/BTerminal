"""Kopiowanie z terminala i „Kopiuj adres logowania” (ZAD-047) — widgety.

Prawdziwe VTE, prawdziwy schowek i prawdziwy pasek InfoBar pod Xvfb.
Pomijane bez $DISPLAY — `xvfb-run -a pytest tests/test_copy_from_terminal_widgets.py`.
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

if not os.environ.get("DISPLAY"):
    pytest.skip(
        "testy widgetów kopiowania potrzebują ekranu; "
        "uruchom `xvfb-run -a pytest tests/test_copy_from_terminal_widgets.py`",
        allow_module_level=True,
    )

import gi  # noqa: E402

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("Vte", "2.91")
from gi.repository import Gdk, Gtk, Vte  # noqa: E402

from bterminal.i18n import _  # noqa: E402
from bterminal.ui import terminal_tab as tt  # noqa: E402

URL = ("https://claude.ai/oauth/authorize?code=true&client_id=9d1c250a-e61b-44d9"
       "-88ed-5944d1962f5e&response_type=code&redirect_uri=https%3A%2F%2Fconsole"
       ".anthropic.com%2Foauth%2Fcode%2Fcallback&scope=org%3Acreate_api_key")


def _pump(times: int = 200) -> None:
    """VTE przetwarza wsad w swoim rytmie — sama pętla zdarzeń nie wystarcza."""
    for _i in range(times):
        while Gtk.events_pending():
            Gtk.main_iteration()
        time.sleep(0.001)


def _clipboard_text() -> str | None:
    return Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).wait_for_text()


@pytest.fixture
def tab():
    """Zakładka bez procesu potomnego — same widgety i VTE."""
    widget = tt.TerminalTab.__new__(tt.TerminalTab)
    Gtk.Box.__init__(widget, orientation=Gtk.Orientation.VERTICAL)
    widget.app = SimpleNamespace()
    widget.terminal = Vte.Terminal()
    widget.pack_start(widget.terminal, True, True, 0)
    widget._login_bar = None
    widget._login_url = None
    widget._login_scan_timer = None
    widget._notice_bar = None
    widget._stats_bar = None
    widget._user_is_typing = False
    widget._last_key_ts = 0.0
    window = Gtk.Window()
    window.add(widget)
    window.show_all()
    _pump()
    yield widget
    window.destroy()
    _pump(5)


def _feed(widget, text: str) -> None:
    widget.terminal.feed(text.replace("\n", "\r\n").encode())
    _pump()


def _key_event(keyval):
    event = Gdk.Event.new(Gdk.EventType.KEY_PRESS)
    event.keyval = keyval
    event.state = Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK
    return event


def test_adres_logowania_czytany_z_zawinietego_ekranu(tab):
    _feed(tab, f"$ claude\n{URL}\n")
    assert tab.screen_login_url() == URL


def test_kopiuj_adres_logowania_wklada_pelny_url(tab):
    _feed(tab, f"$ claude\n{URL}\n")
    assert tab.copy_login_url() is True
    _pump()
    assert _clipboard_text() == URL


def test_pasek_pojawia_sie_z_adresem_i_znika_bez_niego(tab):
    _feed(tab, f"$ claude\n{URL}\n")
    tab._refresh_login_bar()
    _pump()
    assert tab._login_bar is not None
    assert tab._login_url == URL

    tab.terminal.reset(True, True)
    _pump()
    tab._refresh_login_bar()
    _pump()
    assert tab._login_bar is None


def test_ctrl_shift_c_kopiuje_zaznaczenie_bez_lamania(tab):
    _feed(tab, f"{URL}\n")
    tab.terminal.select_all()
    _pump()
    assert tab._on_key_press(tab.terminal, _key_event(Gdk.KEY_c)) is True
    _pump()
    assert (_clipboard_text() or "").strip() == URL


def test_ctrl_shift_c_bez_zaznaczenia_nic_nie_robi(tab):
    Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text("nietkniete", -1)
    _feed(tab, "$ echo bez zaznaczenia\n")
    tab.terminal.unselect_all()
    _pump()
    assert tab._on_key_press(tab.terminal, _key_event(Gdk.KEY_c)) is True
    _pump()
    assert _clipboard_text() == "nietkniete"
    assert tab._notice_bar is None


class _FakeMenu:
    """Podstawka pod Gtk.Menu — zbiera etykiety zamiast pokazywać menu."""

    def __init__(self):
        self.items = []

    def append(self, item):
        self.items.append(item)

    def show_all(self):
        pass

    def popup_at_pointer(self, event):
        pass


def _menu_labels(tab, monkeypatch):
    captured = {}

    def _factory():
        menu = _FakeMenu()
        captured["menu"] = menu
        return menu

    monkeypatch.setattr(tt.Gtk, "Menu", _factory)
    assert tab._on_button_press(tab.terminal, SimpleNamespace(button=3)) is True
    return [i.get_label() for i in captured["menu"].items
            if isinstance(i, Gtk.MenuItem) and not isinstance(i, Gtk.SeparatorMenuItem)]


def test_menu_ma_kopiuj_zaznacz_wszystko_i_adres_logowania(tab, monkeypatch):
    _feed(tab, f"$ claude\n{URL}\n")
    labels = _menu_labels(tab, monkeypatch)
    assert _("Copy") in labels
    assert _("Select All") in labels
    assert _("Copy login URL") in labels


def test_menu_bez_adresu_nie_pokazuje_pozycji_logowania(tab, monkeypatch):
    _feed(tab, "$ echo nic ciekawego\n")
    labels = _menu_labels(tab, monkeypatch)
    assert _("Copy") in labels
    assert _("Copy login URL") not in labels


def test_ctrl_shift_v_nadal_wkleja(tab):
    """Kopiowanie nie ruszyło wklejania — Ctrl+Shift+V idzie do VTE."""
    Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text("tekst do wklejenia", -1)
    _pump(20)
    calls = []
    tab.terminal.paste_clipboard = lambda: calls.append("paste")
    assert tab._on_key_press(tab.terminal, _key_event(Gdk.KEY_v)) is True
    assert calls == ["paste"]
