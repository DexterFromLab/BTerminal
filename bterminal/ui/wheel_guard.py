"""Kółko myszy nie zmienia list rozwijanych ani pól liczbowych w oknach.

W GTK3 przewinięcie kółkiem nad Gtk.ComboBox albo Gtk.SpinButton zmienia
ich wartość. W oknach z przewijaną treścią (Opcje, sesja AI, makra) to
pułapka: użytkownik przewija okno, kursor przejeżdża nad listą języka i
po cichu ją przestawia. guard_scroll() oddaje takie zdarzenie rodzicowi,
więc okno się przewija, a wartość zostaje. Klik i klawiatura działają jak
dotąd.
"""
from __future__ import annotations

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk  # noqa: E402

_GUARDED = (Gtk.ComboBox, Gtk.SpinButton)
_FLAG = "_bt_wheel_guarded"


def _pass_to_parent(widget, _event):
    # Zatrzymanie emisji pomija domyślną obsługę (zmianę wartości), a
    # zwrócone False przekazuje zdarzenie wyżej, do ScrolledWindow.
    widget.stop_emission_by_name("scroll-event")
    return False


def guard_scroll(root) -> int:
    """Zakłada blokadę na wszystkie listy i pola liczbowe pod `root`.

    Idempotentne: można wołać ponownie po dobudowaniu sekcji (Opcje
    budują część pól dopiero przy rozwinięciu). Zwraca liczbę nowo
    zabezpieczonych widżetów.
    """
    added = 0
    stack = [root]
    while stack:
        widget = stack.pop()
        if isinstance(widget, _GUARDED) and not getattr(widget, _FLAG, False):
            widget.connect("scroll-event", _pass_to_parent)
            setattr(widget, _FLAG, True)
            added += 1
        if isinstance(widget, Gtk.Container):
            stack.extend(widget.get_children())
    return added
