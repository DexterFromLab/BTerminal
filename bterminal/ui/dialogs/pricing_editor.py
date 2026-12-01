"""Edytor cennika modeli (Opcje → Ceny modeli).

Cennik wbudowany (`bterminal.usage.pricing`) + ręczne zmiany użytkownika.
Do `~/.config/bterminal/pricing.json` trafiają TYLKO różnice względem
cennika wbudowanego (i modele dopisane ręcznie), więc aktualizacja
BTerminala z nowym cennikiem nie jest blokowana przez stare kopie stawek.
"""
from __future__ import annotations

from typing import Optional

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, Pango

from bterminal.i18n import _
from bterminal.usage import pricing

#: Kolumny modelu: klucz, dostawca, etykieta, 5 stawek, waga czcionki, podpowiedź
COL_KEY, COL_PROVIDER, COL_LABEL = 0, 1, 2
RATE_COLS = {"input": 3, "cache_read": 4, "cache_write_5m": 5,
             "cache_write_1h": 6, "output": 7}
COL_WEIGHT, COL_TIP = 8, 9

_PROVIDER_NAMES = {pricing.ANTHROPIC: "Anthropic", pricing.OPENAI: "OpenAI"}


def parse_price(text: str) -> Optional[float]:
    """„1,25” / „1.25” / „$1.25” → 1.25; pusty albo ujemny → None."""
    cleaned = (text or "").strip().replace("$", "").replace(" ", "").replace(",", ".")
    try:
        value = float(cleaned)
    except ValueError:
        return None
    return value if value >= 0 and value == value and value != float("inf") \
        else None


class PricingEditor(Gtk.Box):
    """Tabela stawek z edycją w miejscu."""

    def __init__(self, table: Optional[dict] = None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.set_border_width(12)
        self._builtin = pricing.builtin_table()
        self._dirty = False

        info = Gtk.Label(xalign=0, wrap=True, max_width_chars=60)
        info.set_text(_(
            "Prices in USD per 1 million tokens, used to estimate costs in the "
            "tab bar and in Tools → Agent usage. Built-in price list of {date}; "
            "your changes are saved in {path} and bold rows differ from the "
            "built-in list. Short / long cache write: Claude 5 min / 1 h, "
            "OpenAI 30 min / 12 h."
        ).format(date=pricing.PRICING_UPDATED,
                 path="~/.config/bterminal/pricing.json"))
        self.pack_start(info, False, False, 0)

        # FlowBox zawija linki, więc nie poszerzają okna Opcji.
        links = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE,
                            max_children_per_line=4, min_children_per_line=1)
        for name, url in pricing.PRICING_SOURCES:
            btn = Gtk.LinkButton.new_with_label(url, name)
            btn.set_tooltip_text(url)
            links.add(btn)
        self.pack_start(links, False, False, 0)

        self.store = Gtk.ListStore(str, str, str, float, float, float, float,
                                   float, int, str)
        self.view = Gtk.TreeView(model=self.store)
        self.view.set_tooltip_column(COL_TIP)
        # Dostawca wynika z nazwy modelu (Claude…/GPT-…) i jest w podpowiedzi
        # wiersza — bez osobnej kolumny 6 kolumn mieści się w oknie Opcji.
        cell = Gtk.CellRendererText(ellipsize=Pango.EllipsizeMode.END)
        column = Gtk.TreeViewColumn(_("Model"), cell, text=COL_LABEL,
                                    weight=COL_WEIGHT)
        column.set_resizable(True)
        column.set_expand(True)
        column.set_min_width(130)
        self.view.append_column(column)
        for title, key in ((_("Input"), "input"),
                           (_("Cache read"), "cache_read"),
                           (_("Cache write (short)"), "cache_write_5m"),
                           (_("Cache write (long)"), "cache_write_1h"),
                           (_("Output"), "output")):
            cell = Gtk.CellRendererText(editable=True, xalign=1.0)
            cell.connect("edited", self._on_edited, key)
            column = Gtk.TreeViewColumn(title, cell, weight=COL_WEIGHT)
            column.set_cell_data_func(cell, self._fmt_rate, RATE_COLS[key])
            column.set_resizable(True)
            # Nagłówek zawijany do 2 linii — 7 kolumn mieści się w Opcjach.
            header = Gtk.Label(label=title, wrap=True, max_width_chars=12,
                               justify=Gtk.Justification.CENTER)
            header.show()
            column.set_widget(header)
            self.view.append_column(column)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroll.set_min_content_height(260)
        scroll.add(self.view)
        self.pack_start(scroll, True, True, 0)

        buttons = Gtk.Box(spacing=6)
        self.add_btn = Gtk.Button(label=_("Add model…"))
        self.add_btn.connect("clicked", lambda _b: self._on_add())
        buttons.pack_start(self.add_btn, False, False, 0)
        self.reset_btn = Gtk.Button(label=_("Restore selected"))
        self.reset_btn.set_tooltip_text(
            _("Built-in prices for the selected model (a model you added "
              "yourself is removed)"))
        self.reset_btn.connect("clicked", lambda _b: self.restore_selected())
        buttons.pack_start(self.reset_btn, False, False, 0)
        self.reset_all_btn = Gtk.Button(label=_("Restore all defaults"))
        self.reset_all_btn.connect("clicked", lambda _b: self.restore_all())
        buttons.pack_start(self.reset_all_btn, False, False, 0)
        self.pack_start(buttons, False, False, 0)

        self._fill(pricing.effective_table() if table is None else table)

    # ── Model danych ────────────────────────────────────────────────────────

    def _fill(self, table: dict) -> None:
        self.store.clear()
        order = list(self._builtin) + sorted(k for k in table if k not in self._builtin)
        for key in order:
            rates = table.get(key) or self._builtin.get(key)
            if rates is None:
                continue
            self._append(key, rates)

    def _append(self, key: str, rates: dict):
        provider = rates.get("provider") or pricing.provider_of(key)
        row = [key, _PROVIDER_NAMES.get(provider, provider),
               rates.get("label") or key]
        row += [float(rates.get(k, 0.0)) for k in RATE_COLS]
        row += [int(Pango.Weight.NORMAL), key]
        it = self.store.append(row)
        self._restyle(it)
        return it

    def _restyle(self, it) -> None:
        key = self.store.get_value(it, COL_KEY)
        base = self._builtin.get(key)
        changed = base is None or any(
            abs(self.store.get_value(it, col) - float(base[k])) > 1e-9
            for k, col in RATE_COLS.items())
        self.store.set_value(it, COL_WEIGHT, int(
            Pango.Weight.BOLD if changed else Pango.Weight.NORMAL))
        tip = key if base is not None else _("{model} — added by you").format(model=key)
        self.store.set_value(it, COL_TIP,
                             f"{tip} · {self.store.get_value(it, COL_PROVIDER)}")

    @staticmethod
    def _fmt_rate(_col, cell, model, it, idx):
        value = model.get_value(it, idx)
        cell.set_property("text", f"{value:.4f}".rstrip("0").rstrip(".") or "0")

    def _find(self, key: str):
        it = self.store.get_iter_first()
        while it is not None:
            if self.store.get_value(it, COL_KEY) == key:
                return it
            it = self.store.iter_next(it)
        return None

    # ── Edycja ──────────────────────────────────────────────────────────────

    def set_rate(self, key: str, rate: str, value: float) -> bool:
        """Ustaw stawkę (także z testów). Zmiana ceny wejścia przesuwa
        stawki zapisu do cache, które wynikały z niej mnożnikiem."""
        it = self._find(key)
        if it is None or rate not in RATE_COLS or value < 0:
            return False
        if rate == "input":
            old = self.store.get_value(it, RATE_COLS["input"])
            m5, m1 = pricing.cache_write_mult(
                self._builtin.get(key) or pricing.resolve(key, self._builtin).rates)
            for k, mult in (("cache_write_5m", m5), ("cache_write_1h", m1)):
                col = RATE_COLS[k]
                if abs(self.store.get_value(it, col) - old * mult) < 1e-6:
                    self.store.set_value(it, col, round(value * mult, 6))
        self.store.set_value(it, RATE_COLS[rate], float(value))
        self._restyle(it)
        self._dirty = True
        return True

    def _on_edited(self, _cell, path, text, rate) -> None:
        value = parse_price(text)
        if value is None:
            return
        key = self.store.get_value(self.store.get_iter(path), COL_KEY)
        self.set_rate(key, rate, value)

    def add_model(self, key: str) -> bool:
        key = (key or "").strip().lower()
        if not key or self._find(key) is not None:
            return False
        provider = pricing.provider_of(key)
        rates = dict(pricing.resolve(key, self._builtin).rates)
        rates.update({"label": key, "provider": provider})
        it = self._append(key, rates)
        self.view.get_selection().select_iter(it)
        self.view.scroll_to_cell(self.store.get_path(it), None, False, 0, 0)
        self._dirty = True
        return True

    def _on_add(self) -> None:
        dlg = Gtk.Dialog(title=_("Add model"), transient_for=self.get_toplevel(),
                         modal=True)
        dlg.add_button(_("Cancel"), Gtk.ResponseType.CANCEL)
        dlg.add_button(_("Add"), Gtk.ResponseType.OK)
        dlg.set_default_response(Gtk.ResponseType.OK)
        box = dlg.get_content_area()
        box.set_border_width(12)
        box.set_spacing(6)
        box.pack_start(Gtk.Label(
            label=_("Model ID exactly as in the logs (e.g. gpt-6.3-sol):"),
            xalign=0), False, False, 0)
        entry = Gtk.Entry(activates_default=True)
        box.pack_start(entry, False, False, 0)
        box.pack_start(Gtk.Label(
            label=_("Starting prices are copied from the closest known model."),
            xalign=0), False, False, 0)
        dlg.show_all()
        if dlg.run() == Gtk.ResponseType.OK:
            self.add_model(entry.get_text())
        dlg.destroy()

    def restore_selected(self) -> None:
        model, it = self.view.get_selection().get_selected()
        if it is None:
            return
        key = model.get_value(it, COL_KEY)
        base = self._builtin.get(key)
        if base is None:
            self.store.remove(it)
        else:
            for k, col in RATE_COLS.items():
                self.store.set_value(it, col, float(base[k]))
            self._restyle(it)
        self._dirty = True

    def restore_all(self) -> None:
        self._fill(self._builtin)
        self._dirty = True

    # ── Wynik ───────────────────────────────────────────────────────────────

    def table(self) -> dict[str, dict]:
        out = {}
        it = self.store.get_iter_first()
        while it is not None:
            key = self.store.get_value(it, COL_KEY)
            out[key] = {k: self.store.get_value(it, col)
                        for k, col in RATE_COLS.items()}
            it = self.store.iter_next(it)
        return out

    def overrides(self) -> dict[str, dict]:
        return pricing.overrides_from_table(self.table())

    def is_dirty(self) -> bool:
        return self._dirty

    def save(self) -> Optional[str]:
        """Zapisz zmiany (gdy były). Zwraca ścieżkę pliku albo None."""
        if not self._dirty:
            return None
        path = pricing.save_overrides(self.overrides())
        self._dirty = False
        return path


__all__ = ["PricingEditor", "parse_price"]
