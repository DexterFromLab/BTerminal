#!/usr/bin/env python3
"""Zrzuty okna rozmowy przy kilku szerokościach (ZAD-043).

Renderuje wątek komunikatora bez hubu i zapisuje PNG dla każdej podanej
szerokości — do sprawdzenia, ile miejsca zajmują dymki.

    xvfb-run -a -s "-screen 0 2048x900x24" \
        python3 tools/comms_bubble_widths.py smoke-logs/zad-043 1280 1600 1900

Ekran Xvfb musi być szerszy od najszerszego zrzutu — inaczej okno nie
urośnie i prawa część obrazu wyjdzie czarna.
"""
from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bterminal.comms import OPERATOR_LOGIN                      # noqa: E402
from bterminal.config import CATPPUCCIN, _build_css             # noqa: E402

MESSAGES = [
    ("architekt", OPERATOR_LOGIN,
     "[ZAD-043] Docker pod prawym przyciskiem: pozycja „Uruchom w kontenerze "
     "Docker” ma uruchamiać sesję jednorazowo, bez zmiany zapisanego trybu."),
    (OPERATOR_LOGIN, "architekt", "Jasne."),
    (OPERATOR_LOGIN, "architekt",
     "Zrobione: menu sesji, „Add ▾”, menu paska i Ctrl+Shift+D. Nadpisanie "
     "trybu żyje w pamięci zakładki, ai_sessions.json zostaje bez zmian, a "
     "podpowiedź zakładki mówi wprost, że to uruchomienie jednorazowe."),
    ("architekt", OPERATOR_LOGIN,
     "A dymki? Na szerokim oknie kończyły się w połowie ekranu i zostawiały "
     "pustą przestrzeń po prawej stronie okna rozmowy."),
    (OPERATOR_LOGIN, "architekt",
     "Teraz dymek zajmuje do 70 % szerokości wątku, nie mniej niż 320 px, "
     "tak samo po obu stronach; przy zwężeniu okna zawijają się od nowa."),
]


def _messages() -> list[dict]:
    out = []
    for i, (frm, to, content) in enumerate(MESSAGES, start=1):
        out.append({
            "id": i, "from_login": frm, "to_login": to, "content": content,
            "created_at": f"2026-09-08T05:{i:02d}:00.000000Z",
            "read_at": None, "notified_at": None, "reply_to": None,
            "supersedes": None,
        })
    return out


def _apply_css() -> None:
    """Style aplikacji — bez nich dymki nie mają tła i zrzut nic nie mówi."""
    provider = Gtk.CssProvider()
    provider.load_from_data(_build_css(CATPPUCCIN).encode())
    Gtk.StyleContext.add_provider_for_screen(
        Gdk.Screen.get_default(), provider,
        Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)


def shoot(width: int, height: int, out_path: Path) -> None:
    from bterminal.ui.comms_view import CommsView

    app = MagicMock()
    app.comms_server = None
    view = CommsView(app)
    view._messages = _messages()
    view._agents = {"architekt": {"role": "architekt", "group_name": "architects",
                                  "status": "free", "host": "bt1"}}
    view._selected = ("dm", "architekt", OPERATOR_LOGIN)
    view._show_all_history = True
    view._render_thread()

    win = Gtk.Window()
    win.set_default_size(width, height)
    win.add(view)
    win.show_all()
    # Pompujemy pętlę główną: samo `events_pending` nie widzi źródeł idle,
    # a to w nich dopina się szerokość dymków po rozłożeniu okna.
    context = GLib.MainContext.default()
    for _ in range(200):
        while context.pending():
            context.iteration(False)
    gdk_window = win.get_window()
    pixbuf = Gdk.pixbuf_get_from_window(
        gdk_window, 0, 0, gdk_window.get_width(), gdk_window.get_height())
    out_path.parent.mkdir(parents=True, exist_ok=True)
    pixbuf.savev(str(out_path), "png", [], [])
    print(f"{out_path}  ({gdk_window.get_width()}x{gdk_window.get_height()}), "
          f"dymek do {view.bubble_margin()} px marginesu")
    view.stop()
    win.destroy()


def main() -> int:
    args = sys.argv[1:]
    out_dir = Path(args[0]) if args else Path("smoke-logs/zad-043-dymki")
    widths = [int(a) for a in args[1:]] or [1280, 1600, 1900]
    _apply_css()
    for width in widths:
        shoot(width, 800, out_dir / f"dymki-{width}.png")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
