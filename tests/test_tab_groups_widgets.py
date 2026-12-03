"""Grupy zakładek w oknie — prawdziwy Gtk.Notebook, VTE i procesy pod Xvfb.

Sprawdza zachowanie, którego nie widać przez REST: zakładki z interfejsu
trafiają do „Praca” (i przełączają na nią widok), otwarcie przez API nie
zmienia bieżącej karty, ukryta grupa dostaje znacznik aktywności, pusta
grupa znika, skróty krążą w obrębie grupy, a zakładka grupy po końcu procesu
zostaje z dopiskiem „· zakończono”.

    xvfb-run -a python3 -m pytest tests/test_tab_groups_widgets.py
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

if not os.environ.get("DISPLAY"):
    pytest.skip("testy grup zakładek potrzebują ekranu; uruchom pod `xvfb-run -a`",
                allow_module_level=True)

import gi  # noqa: E402

gi.require_version("Gtk", "3.0")
gi.require_version("Vte", "2.91")
from gi.repository import GLib, Gtk  # noqa: E402

from bterminal import tab_groups as tg  # noqa: E402
from bterminal.ui.tab_groups import TabGroups, group_of  # noqa: E402

WORK = tg.DEFAULT_GROUP


@pytest.fixture(autouse=True)
def _english_catalog(monkeypatch):
    """Dopisek „finished” i etykiety przez _() — bez katalogu z innego testu."""
    import gettext

    from bterminal import i18n
    monkeypatch.setattr(i18n, "_translation", gettext.NullTranslations())


def pump(seconds: float = 0.05) -> None:
    end = time.monotonic() + seconds
    while True:
        while Gtk.events_pending():
            Gtk.main_iteration()
        if time.monotonic() >= end:
            return
        time.sleep(0.005)


def wait_for(predicate, timeout: float = 10.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        pump(0.05)
        if predicate():
            return True
    return False


class FakeApp:
    """Tyle aplikacji, ile potrzebują TabGroups i TerminalTab z poleceniem."""

    def __init__(self):
        self.notebook = Gtk.Notebook()
        self.tab_groups = TabGroups(self, self.notebook)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.pack_start(self.tab_groups.bar, False, False, 0)
        box.pack_start(self.notebook, True, True, 0)
        self.window = Gtk.Window()
        self.window.set_default_size(900, 500)
        self.window.add(box)
        self.window.show_all()
        self.closed = []

    # — to, co woła TabGroups —
    def close_tab(self, page):
        idx = self.notebook.page_num(page)
        if idx >= 0:
            self.notebook.remove_page(idx)
            page.destroy()
        self.closed.append(page)

    def _update_window_title(self):
        pass

    def _build_tab_label(self, text, tab, tooltip=None, **_kw):
        label = Gtk.Label(label=text)
        label.show()
        tab._tab_label = label
        return label

    # — to, co woła TerminalTab —
    def on_tab_child_exited(self, tab):
        from bterminal.app import BTerminalApp
        BTerminalApp.on_tab_child_exited(self, tab)

    def update_tab_title(self, tab, title):
        pass

    # — zakładka „z interfejsu”: jak add_local_tab, bez przypisanej grupy —
    def ui_tab(self, name="ui"):
        page = Gtk.Box()
        page.set_name(name)
        page.show_all()
        idx = self.notebook.append_page(page, Gtk.Label(label=name))
        self.notebook.set_current_page(idx)
        pump()
        return page

    def destroy(self):
        self.window.destroy()
        pump()


@pytest.fixture
def app():
    fake = FakeApp()
    fake.ui_tab("praca-1")
    yield fake
    for page in list(fake.tab_groups.pages()):
        timer = getattr(page, "_dead_timer_id", None)
        if timer:
            GLib.source_remove(timer)
    fake.destroy()


def request(argv, title="agent", focus=False, env=None, cwd=None):
    req, err = tg.parse_open_request({"argv": argv, "title": title, "focus": focus,
                                      "env": env or {}, "cwd": cwd or str(REPO_ROOT)})
    assert err is None, err
    return req


def current(app):
    return app.notebook.get_nth_page(app.notebook.get_current_page())


def label_of(page):
    return page._tab_label.get_text()


# ── przełącznik i kierowanie zakładek ───────────────────────────────────────

def test_sama_praca_bez_przelacznika(app):
    assert app.tab_groups.groups == [WORK]
    assert not app.tab_groups.bar.get_visible()
    assert group_of(current(app)) == WORK
    assert current(app)._tab_id, "każda strona dostaje stały tab_id"


def test_otwarcie_przez_api_nie_zmienia_biezacej_karty_ani_widoku(app):
    before = current(app)
    tab = app.tab_groups.open_tab("Konsultacje", request(["sleep", "30"]))
    pump(0.2)
    assert current(app) is before
    assert app.tab_groups.active == WORK
    assert not tab.get_visible(), "karta grupy w tle jest ukryta"
    assert app.tab_groups.groups == [WORK, "Konsultacje"]
    assert app.tab_groups.bar.get_visible(), "przy dwóch grupach widać przełącznik"
    assert not tab.terminal.has_focus()


def test_zakladka_z_interfejsu_wraca_widokiem_na_prace(app):
    tab = app.tab_groups.open_tab("Konsultacje", request(["sleep", "30"]))
    assert app.tab_groups.show("Konsultacje")
    pump()
    assert current(app) is tab and app.tab_groups.active == "Konsultacje"
    page = app.ui_tab("praca-2")
    assert group_of(page) == WORK
    assert app.tab_groups.active == WORK
    assert current(app) is page
    assert not tab.get_visible()


def test_pokaz_grupe_ukrywa_reszte_i_pamieta_biezaca_karte(app):
    praca_2 = app.ui_tab("praca-2")
    a = app.tab_groups.open_tab("Konsultacje", request(["sleep", "30"], "A"))
    b = app.tab_groups.open_tab("Konsultacje", request(["sleep", "30"], "B"))
    app.tab_groups.show("Konsultacje")
    pump()
    assert all(p.get_visible() for p in (a, b))
    assert not praca_2.get_visible()
    app.notebook.set_current_page(app.notebook.page_num(b))
    app.tab_groups.show(WORK)
    pump()
    assert current(app) is praca_2, "Praca wraca na kartę oglądaną przed przełączeniem"
    app.tab_groups.show("Konsultacje")
    pump()
    assert current(app) is b


def test_focus_true_przelacza_widok_na_nowa_karte(app):
    tab = app.tab_groups.open_tab("Konsultacje", request(["sleep", "30"], focus=True))
    pump()
    assert app.tab_groups.active == "Konsultacje"
    assert current(app) is tab


def test_znacznik_aktywnosci_ukrytej_grupy_gasnie_po_obejrzeniu(app):
    app.tab_groups.open_tab("Konsultacje", request(["bash", "-c", "echo agent A; sleep 30"]))
    assert wait_for(lambda: app.tab_groups.has_activity("Konsultacje"))
    mark = app.tab_groups._buttons["Konsultacje"][2]
    assert mark.get_visible()
    app.tab_groups.show("Konsultacje")
    pump()
    assert not app.tab_groups.has_activity("Konsultacje")
    assert not mark.get_visible()


def test_pusta_grupa_znika_i_widok_wraca_na_prace(app):
    a = app.tab_groups.open_tab("Konsultacje", request(["sleep", "30"]))
    b = app.tab_groups.open_tab("Konsultacje", request(["sleep", "30"]))
    app.tab_groups.show("Konsultacje")
    pump()
    app.close_tab(a)
    pump()
    assert "Konsultacje" in app.tab_groups.groups
    app.close_tab(b)
    pump()
    assert app.tab_groups.groups == [WORK]
    assert app.tab_groups.active == WORK
    assert not app.tab_groups.bar.get_visible()
    assert group_of(current(app)) == WORK and current(app).get_visible()


def test_zamknij_wszystkie_zakladki_grupy_nie_rusza_pracy(app):
    praca = app.tab_groups.pages(WORK)
    for name in ("A", "B", "C"):
        app.tab_groups.open_tab("Konsultacje", request(["sleep", "30"], name))
    assert app.tab_groups.close_group("Konsultacje") == 3
    pump()
    assert app.tab_groups.pages() == praca
    assert app.tab_groups.close_group(WORK) == 0, "Pracy tak się nie zamyka"


def test_skroty_kraza_tylko_po_widocznej_grupie(app):
    praca_2 = app.ui_tab("praca-2")
    app.tab_groups.open_tab("Konsultacje", request(["sleep", "30"]))
    praca_1 = app.tab_groups.pages(WORK)[0]
    app.notebook.set_current_page(app.notebook.page_num(praca_2))
    app.tab_groups.cycle(1, wrap=False)       # Ctrl+PgDn na ostatniej karcie Pracy
    assert current(app) is praca_2
    app.tab_groups.cycle(1, wrap=True)        # Ctrl+Tab zawija w obrębie Pracy
    assert current(app) is praca_1
    app.tab_groups.cycle(-1, wrap=False)      # Ctrl+PgUp na pierwszej
    assert current(app) is praca_1


def test_pusta_praca_nie_oddaje_ukrytej_karty_jako_biezacej(app):
    tab = app.tab_groups.open_tab("Konsultacje", request(["sleep", "30"], focus=True))
    pump()
    app.close_tab(app.tab_groups.pages(WORK)[0])
    app.tab_groups.show(WORK)
    pump()
    assert app.tab_groups.active == WORK
    assert app.tab_groups.current_page() is None, "Ctrl+Shift+W nie zamknie niewidocznej karty"
    assert not tab.get_visible()


# ── zakładka grupy: proces, tekst, koniec procesu ───────────────────────────

def test_proces_dostaje_argv_bez_powloki_i_srodowisko(app, tmp_path):
    out = tmp_path / "out.txt"
    tab = app.tab_groups.open_tab("Konsultacje", request(
        ["sh", "-c", 'printf "%s|%s|%s|%s" "$1" "$KONS" "$BTERMINAL_TAB_GROUP" "$(pwd)" > "$2"',
         "sh", "$HOME;ls", str(out)], env={"KONS": "runda-1"}, cwd=str(tmp_path)))
    assert wait_for(lambda: out.exists() and out.read_text())
    arg, kons, group, cwd = out.read_text().split("|")
    assert arg == "$HOME;ls", "argument idzie do procesu dosłownie, bez interpolacji"
    assert (kons, group, cwd) == ("runda-1", "Konsultacje", str(tmp_path))
    assert tab._tab_id


def test_zakonczona_zakladka_grupy_zostaje_z_dopiskiem_i_kodem(app):
    tab = app.tab_groups.open_tab("Konsultacje", request(["bash", "-c", "echo koniec; exit 3"], "Claude"))
    assert wait_for(lambda: not tab.is_child_alive())
    pump(0.2)
    assert tab in app.tab_groups.pages("Konsultacje")
    assert getattr(tab, "_dead_timer_id", None) is None, "bez 30-sekundowego samozamknięcia"
    assert label_of(tab) == "Claude · finished"
    assert tg.exit_code(tab._exit_status) == 3
    app.tab_groups.set_title(tab, "Claude · runda 2")
    assert label_of(tab) == "Claude · runda 2 · finished"
    assert tab.get_label() == "Claude · runda 2"


def test_zakladka_pracy_po_koncu_procesu_nadal_odlicza_zamkniecie(app):
    from bterminal.ui.terminal_tab import TerminalTab

    tab = TerminalTab(app, command={"argv": ["/bin/sh", "-c", "exit 0"], "cwd": "/"})
    app.notebook.append_page(tab, app._build_tab_label("Terminal", tab))
    assert group_of(tab) == WORK
    assert wait_for(lambda: not tab.is_child_alive())
    pump(0.2)
    assert getattr(tab, "_dead_timer_id", None), "Praca: dotychczasowe zamknięcie po 30 s"


def test_tekst_ukrytej_karty_czytany_z_bufora(app):
    from bterminal import remote_routes

    tab = app.tab_groups.open_tab("Konsultacje", request(
        ["bash", "-c", "for i in 1 2 3; do echo linia-$i; sleep 0.2; done; sleep 30"]))
    assert wait_for(lambda: "linia-3" in remote_routes._screen(tab, 50), timeout=10)
    assert not tab.get_visible()
    text = remote_routes._screen(tab, 50)
    assert "linia-1" in text and "linia-2" in text


def test_tytul_od_api_nie_jest_nadpisywany_przez_program(app):
    tab = app.tab_groups.open_tab("Konsultacje", request(
        ["bash", "-c", r"printf '\033]0;tytul-z-programu\007'; sleep 30"], "Codex · runda 1"))
    pump(1.0)
    assert label_of(tab) == "Codex · runda 1"
    assert tab.get_label() == "Codex · runda 1"
