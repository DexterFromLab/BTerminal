"""Grupy zakładek w oknie — przełącznik nad paskiem kart i ukrywanie kart.

Jeden `Gtk.Notebook` na wszystkie zakładki; każda strona ma przypisaną
grupę (`page._tab_group`), a strony grupy, której użytkownik nie ogląda,
są ukryte (ukrycie dziecka strony ukrywa też jego kartę). Dzięki temu
indeksy notebooka, `close_tab`, statystyki, Comms i trasy po indeksie
działają bez zmian.

Zasady (konsylium, 2026-12):
- „Praca” istnieje zawsze; inne grupy powstają wyłącznie przez API
  i znikają, gdy nie mają już żadnej zakładki;
- strona bez przypisanej grupy (wszystko, co otwiera interfejs) trafia do
  „Praca”, a gdy użytkownik ogląda inną grupę, widok wraca na „Praca”;
- otwarcie zakładki w grupie przez API nie przełącza widoku i nie zabiera
  fokusu (chyba że `focus`);
- zakładka grupy innej niż „Praca” po zakończeniu procesu zostaje
  z wyjściem do wglądu, z dopiskiem „· zakończono” w tytule.
"""
from __future__ import annotations

import uuid

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gtk  # noqa: E402

from bterminal.i18n import N_, _, register_translatable  # noqa: E402
from bterminal.tab_groups import DEFAULT_GROUP  # noqa: E402

#: Znacznik nowego wyjścia na przycisku grupy, której nikt nie ogląda.
ACTIVITY_MARK = "●"


def group_of(page) -> str:
    """Grupa strony notebooka; strona bez przypisania należy do „Praca”."""
    return getattr(page, "_tab_group", None) or DEFAULT_GROUP


def tab_id_of(page) -> str | None:
    return getattr(page, "_tab_id", None)


class TabGroups:
    """Stan grup i przełącznik nad paskiem kart jednego notebooka."""

    def __init__(self, app, notebook):
        self.app = app
        self.notebook = notebook
        self.groups = [DEFAULT_GROUP]
        self.active = DEFAULT_GROUP
        self._last_page = {}          # grupa → ostatnio oglądana strona
        self._activity = set()        # grupy z nowym wyjściem od ostatniego obejrzenia
        self._buttons = {}            # grupa → (przycisk, etykieta, znacznik)

        self.bar = Gtk.Box(spacing=2)
        self.bar.get_style_context().add_class("tab-group-bar")
        # Widoczny tylko przy więcej niż jednej grupie — `show_all()` okna
        # nie może go pokazać przy samej „Praca”.
        self.bar.set_no_show_all(True)

        notebook.connect("page-added", self._on_page_added)
        notebook.connect("page-removed", self._on_page_removed)

    # ── odczyt ──────────────────────────────────────────────────────────────

    def pages(self, group: str | None = None) -> list:
        """Strony notebooka (wszystkie albo jednej grupy) w kolejności kart."""
        nb = self.notebook
        out = []
        for i in range(nb.get_n_pages()):
            page = nb.get_nth_page(i)
            if group is None or group_of(page) == group:
                out.append(page)
        return out

    def visible_pages(self) -> list:
        return self.pages(self.active)

    def is_shown(self, page) -> bool:
        return page is not None and group_of(page) == self.active

    def current_page(self):
        """Bieżąca strona, o ile należy do oglądanej grupy.

        Gdy oglądana grupa jest pusta, GTK zostawia jako bieżącą ukrytą
        stronę innej grupy — wtedy zwracamy None, żeby skróty (zamknij,
        wklej) nie działały na niewidocznej zakładce.
        """
        idx = self.notebook.get_current_page()
        if idx < 0:
            return None
        page = self.notebook.get_nth_page(idx)
        if page is None or not page.get_visible() or not self.is_shown(page):
            return None
        return page

    def find(self, tab_id: str):
        """(idx, strona) zakładki o stałym identyfikatorze albo (None, None)."""
        nb = self.notebook
        for i in range(nb.get_n_pages()):
            page = nb.get_nth_page(i)
            if tab_id_of(page) == tab_id:
                return i, page
        return None, None

    def summary(self) -> list:
        return [{"name": g, "tabs": len(self.pages(g)), "active": g == self.active}
                for g in self.groups]

    def has_activity(self, group: str) -> bool:
        return group in self._activity

    def _display_name(self, group: str) -> str:
        return _("Work") if group == DEFAULT_GROUP else group

    # ── przełączanie ────────────────────────────────────────────────────────

    def show(self, group: str, focus: bool = True) -> bool:
        """Pokazuje zakładki grupy `group`, ukrywa pozostałe. False = brak grupy."""
        if group not in self.groups:
            return False
        was_active = group == self.active
        if not was_active:
            current = self.current_page()
            if current is not None:
                self._last_page[self.active] = current
            # Najpierw stan, potem widgety: `switch-page` wywołany niżej
            # musi już widzieć nową grupę jako oglądaną.
            self.active = group
        self._activity.discard(group)
        target = self.pages(group)
        for page in target:
            _reveal(page)
        pick = self.current_page() if was_active else self._last_page.get(group)
        if pick not in target:
            pick = target[0] if target else None
        if pick is not None:
            self.notebook.set_current_page(self.notebook.page_num(pick))
        for page in self.pages():
            if group_of(page) != group:
                _conceal(page)
        self._refresh()
        self._window_title()
        if focus and pick is not None and hasattr(pick, "terminal"):
            pick.terminal.grab_focus()
        return True

    def cycle(self, step: int, wrap: bool) -> None:
        """Ctrl+Tab / Ctrl+PgUp / Ctrl+PgDn w obrębie oglądanej grupy."""
        pages = self.visible_pages()
        if not pages:
            return
        current = self.current_page()
        i = pages.index(current) if current in pages else 0
        j = i + step
        if wrap:
            if len(pages) < 2:
                return
            j %= len(pages)
        elif j < 0 or j >= len(pages):
            return
        self.notebook.set_current_page(self.notebook.page_num(pages[j]))

    def present(self, page) -> None:
        """Przełącza widok na grupę strony i czyni ją bieżącą."""
        if not self.is_shown(page):
            self.show(group_of(page), focus=False)
        idx = self.notebook.page_num(page)
        if idx >= 0:
            self.notebook.set_current_page(idx)

    # ── zakładki grup (API) ─────────────────────────────────────────────────

    def open_tab(self, group: str, request, tab_id: str | None = None):
        """Nowa lokalna zakładka z procesem `request.argv` w grupie `group`.

        `request` to `bterminal.tab_groups.OpenRequest`. Zwraca zakładkę.
        Bez `request.focus` widok i fokus zostają tam, gdzie były.
        """
        from bterminal.tab_groups import child_env
        from bterminal.ui.terminal_tab import TerminalTab

        tab_id = tab_id or uuid.uuid4().hex
        env = dict(request.env)
        env.setdefault("BTERMINAL_TAB_ID", tab_id)
        env.setdefault("BTERMINAL_TAB_GROUP", group)
        tab = TerminalTab(self.app, command={
            "argv": list(request.argv),
            "cwd": request.cwd,
            "envv": child_env(env),
            "size": self._reference_size(),
        })
        tab._tab_id = tab_id
        tab._tab_group = group
        tab._fixed_title = request.title
        tab._group_finished = False

        tooltip = f"{group} · {request.cwd}\n" + " ".join(request.argv)[:400]
        label = self.app._build_tab_label(request.title, tab, tooltip=tooltip)
        if group != self.active:
            # Ukryta PRZED dodaniem — inaczej pusty notebook od razu ją pokaże.
            _conceal(tab)
        self.notebook.append_page(tab, label)
        self.notebook.set_tab_reorderable(tab, True)
        # Ukryta karta nie dostaje od notebooka rozmiaru ani realizacji;
        # realizujemy terminal od razu, żeby VTE przetwarzał wyjście jak
        # w każdej karcie w tle (tekst dla /text czyta remote_routes._screen).
        tab.terminal.realize()
        if request.focus:
            self.show(group, focus=False)
            self.notebook.set_current_page(self.notebook.page_num(tab))
            tab.terminal.grab_focus()
        self._window_title()
        return tab

    def keeps_finished(self, page) -> bool:
        """Czy zakładka po końcu procesu zostaje (grupy inne niż „Praca”)."""
        return group_of(page) != DEFAULT_GROUP

    def mark_finished(self, page) -> None:
        page._group_finished = True
        self._update_label(page)
        self._note_activity(page)

    def set_title(self, page, title: str) -> None:
        page._fixed_title = title
        self._update_label(page)
        self._window_title()

    def _update_label(self, page) -> None:
        label = getattr(page, "_tab_label", None)
        if label is not None:
            label.set_text(self._label_text(page))

    def _label_text(self, page) -> str:
        title = getattr(page, "_fixed_title", None) or (
            page.get_label() if hasattr(page, "get_label") else "")
        if getattr(page, "_group_finished", False):
            return f"{title} · {_('finished')}"
        return title

    def close_group(self, group: str) -> int:
        """Zamyka wszystkie zakładki grupy (nie „Praca”). Zwraca ich liczbę."""
        if group == DEFAULT_GROUP or group not in self.groups:
            return 0
        pages = self.pages(group)
        for page in pages:
            self.app.close_tab(page)
        return len(pages)

    # ── przełącznik ─────────────────────────────────────────────────────────

    def _refresh(self) -> None:
        """Przyciski przełącznika zgodne ze stanem grup."""
        for name in list(self._buttons):
            if name not in self.groups:
                button = self._buttons.pop(name)[0]
                self.bar.remove(button)
                button.destroy()
        for position, name in enumerate(self.groups):
            if name not in self._buttons:
                self._buttons[name] = self._make_button(name)
                self.bar.pack_start(self._buttons[name][0], False, False, 0)
            button, text, mark = self._buttons[name]
            self.bar.reorder_child(button, position)
            text.set_text(f"{self._display_name(name)} ({len(self.pages(name))})")
            ctx = button.get_style_context()
            if name == self.active:
                ctx.add_class("tab-group-active")
            else:
                ctx.remove_class("tab-group-active")
            mark.set_visible(name in self._activity and name != self.active)
        if len(self.groups) > 1:
            for button, _text, _mark in self._buttons.values():
                button.show()
            self.bar.show()
        else:
            self.bar.hide()

    def _make_button(self, name: str):
        button = Gtk.Button()
        button.set_relief(Gtk.ReliefStyle.NONE)
        button.set_focus_on_click(False)
        button.get_style_context().add_class("tab-group-btn")
        box = Gtk.Box(spacing=4)
        text = Gtk.Label()
        box.pack_start(text, False, False, 0)
        mark = Gtk.Label(label=ACTIVITY_MARK)
        mark.get_style_context().add_class("tab-group-activity")
        mark.set_no_show_all(True)
        mark.set_tooltip_text(_("New output in this group"))
        box.pack_start(mark, False, False, 0)
        button.add(box)
        box.show()
        text.show()
        button.connect("clicked", lambda _b, n=name: self.show(n))
        button.connect("button-press-event", self._on_button_press, name)
        if name == DEFAULT_GROUP:
            register_translatable(text, N_("Work"), lambda _w, _t: self._refresh())
        return button, text, mark

    def _on_button_press(self, _button, event, name):
        if event.type != Gdk.EventType.BUTTON_PRESS or event.button != 3:
            return False
        if name == DEFAULT_GROUP:
            return False
        menu = Gtk.Menu()
        item = Gtk.MenuItem(label=_("Close all tabs in this group"))
        item.connect("activate", lambda _i, n=name: self.close_group(n))
        menu.append(item)
        menu.show_all()
        menu.attach_to_widget(_button, None)
        menu.popup_at_pointer(event)
        return True

    # ── sygnały notebooka ───────────────────────────────────────────────────

    def _on_page_added(self, _nb, page, _idx):
        if not tab_id_of(page):
            page._tab_id = uuid.uuid4().hex
        group = group_of(page)
        page._tab_group = group
        if group not in self.groups:
            self.groups.append(group)
        terminal = getattr(page, "terminal", None)
        if terminal is not None and hasattr(terminal, "connect"):
            terminal.connect("contents-changed", lambda _t, p=page: self._note_activity(p))
        if group != self.active:
            if group == DEFAULT_GROUP:
                # Zakładka z interfejsu użytkownika: widok wraca na „Praca”.
                self.show(DEFAULT_GROUP, focus=False)
            else:
                _conceal(page)
        self._refresh()

    def _on_page_removed(self, nb, page, _idx):
        if nb.in_destruction():
            return
        group = group_of(page)
        if self._last_page.get(group) is page:
            del self._last_page[group]
        if group != DEFAULT_GROUP and group in self.groups and not self.pages(group):
            self.groups.remove(group)
            self._activity.discard(group)
            self._last_page.pop(group, None)
            if self.active == group:
                self.show(DEFAULT_GROUP)
        self._refresh()

    def _note_activity(self, page) -> None:
        group = group_of(page)
        if group == self.active or group in self._activity:
            return
        self._activity.add(group)
        entry = self._buttons.get(group)
        if entry is not None:
            entry[2].set_visible(True)

    # ── pomocnicze ──────────────────────────────────────────────────────────

    def _reference_size(self):
        """(kolumny, wiersze) widocznego terminala — ukryta karta startuje
        w tym rozmiarze, a nie w domyślnym 80×24."""
        page = self.current_page()
        terminal = getattr(page, "terminal", None)
        if terminal is None:
            return None
        try:
            cols, rows = terminal.get_column_count(), terminal.get_row_count()
        except Exception:
            return None
        return (cols, rows) if cols > 10 and rows > 3 else None

    def _window_title(self) -> None:
        update = getattr(self.app, "_update_window_title", None)
        if callable(update):
            update()


def _conceal(page) -> None:
    page.set_no_show_all(True)
    page.hide()


def _reveal(page) -> None:
    page.set_no_show_all(False)
    page.show()
