"""Okno „Zużycie agentów” (Narzędzia → Zużycie agentów…).

Wszystkie sesje Claude Code, Codexa i Copilota na tym komputerze (także
uruchomione poza BTerminalem): tokeny, koszt według cennika API, tok/h,
podział na projekty, modele i subagentów, wykres tokenów w czasie i
historia limitów planu (5 h / 7 dni).

Dane: `bterminal.usage.index` (przyrostowy indeks logów w SQLite) i
`bterminal.usage.report`. Indeksowanie i raport liczą się w wątku
roboczym — GTK dostaje gotowy `Report` przez `GLib.idle_add`.
"""
from __future__ import annotations

import math
import threading
import time
from typing import Optional

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import GLib, GObject, Gtk, Pango

from bterminal.config import CATPPUCCIN
from bterminal.i18n import N_, _
from bterminal.ui.stats.base import format_usd
from bterminal.ui.stats.widget import _fmt_reset_time, _fmt_tok
from bterminal.usage import index as usage_index
from bterminal.usage import pricing
from bterminal.usage import report as usage_report

try:
    gi.require_foreign("cairo")
    _HAS_CAIRO = True
except (ImportError, TypeError):
    _HAS_CAIRO = False

PERIODS = (
    ("1d", N_("Last 24 hours"), usage_report.DAY),
    ("7d", N_("Last 7 days"), 7 * usage_report.DAY),
    ("30d", N_("Last 30 days"), 30 * usage_report.DAY),
    ("90d", N_("Last 90 days"), 90 * usage_report.DAY),
    ("all", N_("All history"), None),
)

PROVIDER_LABELS = {
    usage_index.CLAUDE: "Claude Code",
    usage_index.CODEX: "Codex",
    usage_index.COPILOT: "GitHub Copilot",
}
_PROVIDER_COLORS = {
    usage_index.CLAUDE: "peach",
    usage_index.CODEX: "green",
    usage_index.COPILOT: "mauve",
}
#: Automatyczne odświeżanie otwartego okna (s).
AUTO_REFRESH_SEC = 120


def _rgb(hex_color: str) -> tuple[float, float, float]:
    h = hex_color.lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))


def provider_color(provider: str) -> tuple[float, float, float]:
    return _rgb(CATPPUCCIN.get(_PROVIDER_COLORS.get(provider, "blue"), "#89b4fa"))


def _fg(widget) -> tuple[float, float, float]:
    c = widget.get_style_context().get_color(Gtk.StateFlags.NORMAL)
    return c.red, c.green, c.blue


def _time_label(ts: float, span: float) -> str:
    fmt = "%H:%M" if span <= 2 * usage_report.DAY else "%d.%m"
    return time.strftime(fmt, time.localtime(ts))


def _nice_max(value: float) -> float:
    """Zaokrąglenie skali osi Y w górę do 1/2/5 × 10^n."""
    if value <= 0:
        return 1.0
    exp = 10 ** math.floor(math.log10(value))
    for m in (1, 2, 5, 10):
        if value <= m * exp:
            return m * exp
    return 10 * exp


def _nice_ticks(y_max: float) -> int:
    """Liczba przedziałów osi Y, przy której podziałki są okrągłe."""
    mant = round(y_max / 10 ** math.floor(math.log10(y_max))) if y_max > 0 else 1
    return 4 if mant == 2 else 5


def fmt_int(n: int) -> str:
    """1940 → „1 940” (spacja jak w kartach okna)."""
    return f"{int(n):,}".replace(",", "\u202f")


def _short_path(path: str) -> str:
    home = GLib.get_home_dir()
    if path and home and (path == home or path.startswith(home + "/")):
        return "~" + path[len(home):]
    return path or "?"


# ─── Wykresy ────────────────────────────────────────────────────────────────

class _Chart(Gtk.DrawingArea):
    MARGIN = (52, 14, 30, 30)        # lewo, prawo, góra, dół

    def __init__(self, height: int = 260):
        super().__init__()
        self.set_size_request(-1, height)
        self.set_hexpand(True)
        self.since = 0.0
        self.until = 1.0
        if _HAS_CAIRO:
            self.connect("draw", self._on_draw)

    def _plot_box(self, w: int, h: int) -> tuple[float, float, float, float]:
        left, right, top, bottom = self.MARGIN
        return left, top, max(w - left - right, 10), max(h - top - bottom, 10)

    def _x(self, ts: float, x0: float, pw: float) -> float:
        span = max(self.until - self.since, 1.0)
        return x0 + (ts - self.since) / span * pw

    def _x_labels(self, x0: float, pw: float) -> list[tuple[float, str]]:
        span = max(self.until - self.since, 1.0)
        return [(self._x(self.since + span * i / 5, x0, pw),
                 _time_label(self.since + span * i / 5, span)) for i in range(6)]

    def _draw_axes(self, cr, fg, x0, y0, pw, ph, y_max, y_fmt,
                   ticks: int = 4) -> None:
        cr.set_line_width(1)
        cr.select_font_face("Sans")
        cr.set_font_size(10)
        for i in range(ticks + 1):
            frac = i / ticks
            y = y0 + ph - frac * ph
            cr.set_source_rgba(*fg, 0.12)
            cr.move_to(x0, y)
            cr.line_to(x0 + pw, y)
            cr.stroke()
            label = y_fmt(y_max * frac)
            ext = cr.text_extents(label)
            cr.set_source_rgba(*fg, 0.7)
            cr.move_to(x0 - ext.x_advance - 6, y + ext.height / 2)
            cr.show_text(label)
        for x, label in self._x_labels(x0, pw):
            ext = cr.text_extents(label)
            cr.set_source_rgba(*fg, 0.7)
            cr.move_to(min(max(x - ext.x_advance / 2, x0 - 10),
                           x0 + pw - ext.x_advance + 10), y0 + ph + 16)
            cr.show_text(label)

    def _draw_legend(self, cr, fg, x_right, y, items) -> None:
        cr.set_font_size(10)
        x = x_right
        for label, color, dashed in reversed(items):
            ext = cr.text_extents(label)
            x -= ext.x_advance + 26
            cr.set_source_rgb(*color)
            cr.set_line_width(2.5)
            cr.set_dash([4, 3] if dashed else [])
            cr.move_to(x, y - 4)
            cr.line_to(x + 16, y - 4)
            cr.stroke()
            cr.set_dash([])
            cr.set_source_rgba(*fg, 0.85)
            cr.move_to(x + 20, y)
            cr.show_text(label)

    def _on_draw(self, widget, cr) -> bool:
        try:
            self.draw_chart(cr, widget.get_allocated_width(),
                            widget.get_allocated_height())
        except Exception as exc:          # wykres nie może wywrócić okna
            print(f"[bterminal] WARN: usage chart: {exc}")
        return False

    def draw_chart(self, cr, w: int, h: int) -> None:  # pragma: no cover
        raise NotImplementedError


class LimitsChart(_Chart):
    """Linie % zużycia limitów planu (5 h ciągła, 7 dni przerywana)."""

    #: Przerwa między punktami, powyżej której nie łączymy ich linią.
    MAX_GAP = 6 * 3600
    #: Tyle punktów na serię wystarcza na szerokość okna; resztę zagęszczamy.
    MAX_POINTS = 1500

    def __init__(self):
        super().__init__()
        self.series: list[tuple[str, tuple, bool, list]] = []

    @classmethod
    def downsample(cls, pts: list, since: float, until: float) -> list:
        """Najwyżej MAX_POINTS punktów: w każdym przedziale czasu zostaje
        punkt z największym % (szczyt zużycia jest tu najważniejszy)."""
        if len(pts) <= cls.MAX_POINTS:
            return pts
        step = max(until - since, 1.0) / cls.MAX_POINTS
        best: dict[int, tuple] = {}
        for ts, used in pts:
            k = int((ts - since) // step)
            if k not in best or used > best[k][1]:
                best[k] = (ts, used)
        return [best[k] for k in sorted(best)]

    def set_data(self, since: float, until: float, limits: dict) -> None:
        self.since, self.until = since, until
        self.series = []
        for prov in usage_report.PROVIDERS:
            for window, dashed, label in (("5h", False, N_("5 h")),
                                          ("7d", True, N_("7 days"))):
                pts = self.downsample(limits.get((prov, window)) or [],
                                      since, until)
                if pts:
                    name = f"{PROVIDER_LABELS[prov]} {_(label)}"
                    self.series.append((name, provider_color(prov), dashed, pts))
        self.queue_draw()

    def draw_chart(self, cr, w, h) -> None:
        fg = _fg(self)
        x0, y0, pw, ph = self._plot_box(w, h)
        self._draw_axes(cr, fg, x0, y0, pw, ph, 100.0, lambda v: f"{v:.0f}%")
        if not self.series:
            cr.set_source_rgba(*fg, 0.6)
            cr.set_font_size(12)
            msg = _("No limit data in this period")
            ext = cr.text_extents(msg)
            cr.move_to(x0 + (pw - ext.x_advance) / 2, y0 + ph / 2)
            cr.show_text(msg)
            return
        for _name, color, dashed, pts in self.series:
            cr.set_source_rgb(*color)
            cr.set_line_width(2)
            cr.set_dash([5, 4] if dashed else [])
            prev_ts = None
            for ts, used in pts:
                x = self._x(ts, x0, pw)
                y = y0 + ph - min(max(used, 0.0), 100.0) / 100 * ph
                if prev_ts is None or ts - prev_ts > self.MAX_GAP:
                    cr.move_to(x, y)
                else:
                    cr.line_to(x, y)
                prev_ts = ts
            cr.stroke()
            cr.set_dash([])
            if len(pts) <= 40:
                for ts, used in pts:
                    cr.arc(self._x(ts, x0, pw),
                           y0 + ph - min(max(used, 0.0), 100.0) / 100 * ph,
                           2.2, 0, 2 * math.pi)
                    cr.fill()
        self._draw_legend(cr, fg, x0 + pw, 14,
                          [(n, c, d) for n, c, d, _p in self.series])


class TokensChart(_Chart):
    """Słupki świeżych tokenów w przedziałach czasu, warstwami per agent."""

    def __init__(self):
        super().__init__()
        self.buckets: list = []
        self.bucket = usage_report.DAY

    def set_data(self, since: float, until: float, series: list,
                 bucket: int) -> None:
        self.since, self.until = since, until
        self.buckets, self.bucket = series, bucket
        self.queue_draw()

    def _x_labels(self, x0: float, pw: float) -> list[tuple[float, str]]:
        """Etykieta pod środkiem słupka; co k-ty, żeby się nie nakładały."""
        n = len(self.buckets)
        if not n:
            return super()._x_labels(x0, pw)
        slot = pw / n
        every = max(1, math.ceil(n / max(int(pw // 60), 1)))
        fmt = "%H:%M" if self.bucket < usage_report.DAY else "%d.%m"
        return [(x0 + (i + 0.5) * slot, time.strftime(fmt, time.localtime(start)))
                for i, (start, _t, _c) in enumerate(self.buckets)
                if (n - 1 - i) % every == 0]

    def draw_chart(self, cr, w, h) -> None:
        fg = _fg(self)
        x0, y0, pw, ph = self._plot_box(w, h)
        peak = max((sum(tokens.values()) for _s, tokens, _c in self.buckets),
                   default=0)
        y_max = _nice_max(peak)
        self._draw_axes(cr, fg, x0, y0, pw, ph, y_max, lambda v: _fmt_tok(int(v)),
                        ticks=_nice_ticks(y_max))
        if peak <= 0:
            cr.set_source_rgba(*fg, 0.6)
            cr.set_font_size(12)
            msg = _("No usage in this period")
            ext = cr.text_extents(msg)
            cr.move_to(x0 + (pw - ext.x_advance) / 2, y0 + ph / 2)
            cr.show_text(msg)
            return
        n = max(len(self.buckets), 1)
        slot = pw / n
        bar = max(slot * 0.72, 1.0)
        present = set()
        for i, (_start, tokens, _costs) in enumerate(self.buckets):
            x = x0 + i * slot + (slot - bar) / 2
            y = y0 + ph
            for prov in usage_report.PROVIDERS:
                value = tokens.get(prov, 0)
                if value <= 0:
                    continue
                present.add(prov)
                hgt = value / y_max * ph
                cr.set_source_rgb(*provider_color(prov))
                cr.rectangle(x, y - hgt, bar, hgt)
                cr.fill()
                y -= hgt
        self._draw_legend(cr, fg, x0 + pw, 14,
                          [(PROVIDER_LABELS[p], provider_color(p), False)
                           for p in usage_report.PROVIDERS if p in present])


# ─── Tabele ─────────────────────────────────────────────────────────────────

def _fmt_cell(kind: str):
    def func(_col, cell, model, it, idx):
        value = model.get_value(it, idx)
        if kind == "tok":
            text = _fmt_tok(int(value))
        elif kind == "usd":
            text = "–" if value < 0 else format_usd(value)
        elif kind == "rate":
            text = f"{_fmt_tok(int(value))}/h"
        elif kind == "pct":
            text = f"{value:.1f}%"
        elif kind == "int":
            text = fmt_int(value)
        elif kind == "time":
            text = time.strftime("%Y-%m-%d %H:%M", time.localtime(value)) \
                if value > 0 else ""
        else:
            text = str(value)
        cell.set_property("text", text)
    return func


def _make_table(columns: list[tuple[str, str, type]]) -> tuple[Gtk.ScrolledWindow,
                                                               Gtk.ListStore,
                                                               Gtk.TreeView]:
    """columns: [(nagłówek, rodzaj formatowania, typ)]; ostatnia kolumna
    modelu to zawsze podpowiedź wiersza (str)."""
    types = [t for _h, _k, t in columns] + [str]
    store = Gtk.ListStore(*types)
    view = Gtk.TreeView(model=store)
    view.set_tooltip_column(len(columns))
    for idx, (header, kind, _typ) in enumerate(columns):
        cell = Gtk.CellRendererText()
        if kind != "text":
            cell.set_property("xalign", 1.0)
        elif idx == 0:
            cell.set_property("ellipsize", Pango.EllipsizeMode.MIDDLE)
        col = Gtk.TreeViewColumn(header, cell)
        if kind == "text":
            col.add_attribute(cell, "text", idx)
            col.set_expand(idx == 0)
            if idx == 0:
                col.set_min_width(140)
        else:
            col.set_cell_data_func(cell, _fmt_cell(kind), idx)
        col.set_resizable(True)
        col.set_sort_column_id(idx)
        view.append_column(col)
    scroll = Gtk.ScrolledWindow()
    scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
    scroll.add(view)
    return scroll, store, view


def agent_label(agent_type: str, is_sub: bool) -> str:
    if not is_sub:
        return _("Main session")
    return agent_type or _("Subagent (no type)")


# ─── Okno ───────────────────────────────────────────────────────────────────

class UsageWindow(Gtk.Window):
    """Narzędzia → Zużycie agentów…"""

    def __init__(self, parent=None, home: Optional[str] = None,
                 db_path: Optional[str] = None, autostart: bool = True,
                 threaded: bool = True):
        super().__init__(title=_("Agent usage"))
        if parent is not None:
            self.set_transient_for(parent)
        self.set_default_size(1040, 740)
        self._home = home
        self._db_path = db_path or usage_index.default_db_path(home)
        self._worker: Optional[threading.Thread] = None
        #: False — liczenie w wątku GTK (testy: wynik od razu po refresh()).
        self._threaded = threaded
        self._rerun: Optional[bool] = None
        self._stop = False
        self._closed = False
        self.report: Optional[usage_report.Report] = None

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        outer.set_border_width(12)
        self.add(outer)

        # ── Pasek filtrów ───────────────────────────────────────────────────
        bar = Gtk.Box(spacing=8)
        bar.pack_start(Gtk.Label(label=_("Period:")), False, False, 0)
        self.period_combo = Gtk.ComboBoxText()
        for pid, label, _secs in PERIODS:
            self.period_combo.append(pid, _(label))
        self.period_combo.set_active_id("7d")
        bar.pack_start(self.period_combo, False, False, 0)
        bar.pack_start(Gtk.Label(label=_("Agent:")), False, False, 6)
        self.provider_combo = Gtk.ComboBoxText()
        self.provider_combo.append("all", _("All agents"))
        for prov in usage_report.PROVIDERS:
            self.provider_combo.append(prov, PROVIDER_LABELS[prov])
        self.provider_combo.set_active_id("all")
        bar.pack_start(self.provider_combo, False, False, 0)
        self.refresh_btn = Gtk.Button(label=_("Refresh"))
        self.refresh_btn.set_tooltip_text(
            _("Read new entries from the session logs"))
        bar.pack_end(self.refresh_btn, False, False, 0)
        self.spinner = Gtk.Spinner()
        bar.pack_end(self.spinner, False, False, 0)
        self.status_label = Gtk.Label(xalign=1)
        self.status_label.get_style_context().add_class("dim-label")
        bar.pack_end(self.status_label, False, False, 0)
        outer.pack_start(bar, False, False, 0)

        # ── Karty z sumami ──────────────────────────────────────────────────
        cards = Gtk.FlowBox()
        cards.set_selection_mode(Gtk.SelectionMode.NONE)
        cards.set_max_children_per_line(7)
        cards.set_min_children_per_line(3)
        cards.set_column_spacing(8)
        cards.set_row_spacing(8)
        self.cards: dict[str, tuple[Gtk.Widget, Gtk.Label]] = {}
        for key, title, caption in (
                ("tokens", _("Tokens"), _("input + cache writes + output")),
                ("cache", _("Cache reads"), _("cheap re-reads of the context")),
                ("cost", _("Cost"), _("at API prices")),
                ("rate", _("Tokens per hour"), _("per active hour")),
                ("sessions", _("Sessions"), _("main sessions")),
                ("responses", _("Responses"), _("model requests")),
                ("premium", _("Premium requests"), "GitHub Copilot")):
            self.cards[key] = self._card(cards, title, caption)
        outer.pack_start(cards, False, False, 0)

        # ── Zakładki ────────────────────────────────────────────────────────
        self.notebook = Gtk.Notebook()
        outer.pack_start(self.notebook, True, True, 0)

        limits_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        limits_box.set_border_width(10)
        self.limits_chart = LimitsChart()
        limits_box.pack_start(self._chart_or_note(self.limits_chart), True, True, 0)
        self.limits_label = Gtk.Label(xalign=0, wrap=True)
        self.limits_label.set_selectable(True)
        limits_box.pack_start(self.limits_label, False, False, 0)
        self.limits_note = Gtk.Label(xalign=0, wrap=True)
        self.limits_note.get_style_context().add_class("dim-label")
        limits_box.pack_start(self.limits_note, False, False, 0)
        self.notebook.append_page(limits_box, Gtk.Label(label=_("Plan limits")))

        tokens_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        tokens_box.set_border_width(10)
        self.tokens_chart = TokensChart()
        tokens_box.pack_start(self._chart_or_note(self.tokens_chart), True, True, 0)
        self.tokens_note = Gtk.Label(xalign=0, wrap=True)
        self.tokens_note.get_style_context().add_class("dim-label")
        tokens_box.pack_start(self.tokens_note, False, False, 0)
        self.notebook.append_page(tokens_box, Gtk.Label(label=_("Tokens over time")))

        scroll, self.projects_store, self.projects_view = _make_table([
            (_("Project"), "text", str), (_("Agents"), "text", str),
            (_("Sessions"), "int", int), (_("Tokens"), "tok", GObject.TYPE_INT64),
            (_("Cache reads"), "tok", GObject.TYPE_INT64),
            (_("Cost"), "usd", float), (_("tok/h"), "rate", float),
            (_("Last activity"), "time", float)])
        self.notebook.append_page(scroll, Gtk.Label(label=_("Projects")))

        scroll, self.models_store, self.models_view = _make_table([
            (_("Model"), "text", str), (_("Agent"), "text", str),
            (_("Responses"), "int", int), (_("Input"), "tok", GObject.TYPE_INT64),
            (_("Output"), "tok", GObject.TYPE_INT64),
            (_("Cache reads"), "tok", GObject.TYPE_INT64),
            (_("Cache writes"), "tok", GObject.TYPE_INT64),
            (_("Cost"), "usd", float)])
        self.notebook.append_page(scroll, Gtk.Label(label=_("Models")))

        scroll, self.agents_store, self.agents_view = _make_table([
            (_("Agent type"), "text", str), (_("Runs"), "int", int),
            (_("Responses"), "int", int), (_("Tokens"), "tok", GObject.TYPE_INT64),
            (_("Cost"), "usd", float), (_("Share of tokens"), "pct", float)])
        self.notebook.append_page(scroll, Gtk.Label(label=_("Subagents")))

        footer = Gtk.Label(xalign=0, wrap=True)
        footer.get_style_context().add_class("dim-label")
        footer.set_markup("<small>" + GLib.markup_escape_text(_(
            "Costs are estimates at API list prices (price list of {date}, "
            "editable in Options → Model prices). On a subscription plan "
            "(Claude Pro/Max, ChatGPT) this is the API-equivalent value, "
            "not your bill. Copilot is billed in premium requests."
        ).format(date=pricing.PRICING_UPDATED)) + "</small>")
        outer.pack_start(footer, False, False, 0)

        self.period_combo.connect("changed", lambda _c: self.refresh(reindex=False))
        self.provider_combo.connect("changed", lambda _c: self.refresh(reindex=False))
        self.refresh_btn.connect("clicked", lambda _b: self.refresh(reindex=True))
        self.connect("destroy", self._on_destroy)
        self._auto = GLib.timeout_add_seconds(AUTO_REFRESH_SEC, self._on_auto)
        self.show_all()
        self.cards["premium"][0].hide()
        if autostart:
            self.refresh(reindex=True)

    # ── Budowa ──────────────────────────────────────────────────────────────

    @staticmethod
    def _card(flow: Gtk.FlowBox, title: str, caption: str):
        frame = Gtk.Frame()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.set_border_width(8)
        t = Gtk.Label(xalign=0)
        t.set_markup("<small>" + GLib.markup_escape_text(title) + "</small>")
        value = Gtk.Label(label="–", xalign=0)
        value.get_style_context().add_class("usage-card-value")
        attrs = Pango.AttrList()
        attrs.insert(Pango.attr_scale_new(1.5))
        attrs.insert(Pango.attr_weight_new(Pango.Weight.BOLD))
        value.set_attributes(attrs)
        c = Gtk.Label(xalign=0, wrap=True, max_width_chars=18)
        c.set_markup("<small>" + GLib.markup_escape_text(caption) + "</small>")
        c.get_style_context().add_class("dim-label")
        for w in (t, value, c):
            box.pack_start(w, False, False, 0)
        frame.add(box)
        frame.set_size_request(120, -1)
        child = Gtk.FlowBoxChild()
        child.add(frame)
        flow.add(child)
        return child, value

    @staticmethod
    def _chart_or_note(chart: Gtk.Widget) -> Gtk.Widget:
        if _HAS_CAIRO:
            return chart
        return Gtk.Label(label=_("Charts need the python3-gi-cairo package."))

    # ── Odświeżanie ─────────────────────────────────────────────────────────

    def _period(self) -> tuple[Optional[float], Optional[str]]:
        pid = self.period_combo.get_active_id() or "7d"
        secs = dict((p, s) for p, _l, s in PERIODS).get(pid)
        prov = self.provider_combo.get_active_id() or "all"
        return secs, (None if prov == "all" else prov)

    def refresh(self, reindex: bool = True) -> None:
        """Doczytaj logi (`reindex`) i przelicz raport."""
        if self._worker is not None and self._worker.is_alive():
            self._rerun = bool(self._rerun) or reindex
            return
        secs, prov = self._period()
        self._stop = False
        self.spinner.start()
        self.refresh_btn.set_sensitive(False)
        self.status_label.set_text(_("Reading session logs…") if reindex
                                   else _("Computing…"))
        if not self._threaded:
            self._work(secs, prov, reindex, sync=True)
            return
        self._worker = threading.Thread(
            target=self._work, args=(secs, prov, reindex), daemon=True)
        self._worker.start()

    def _post(self, func, *args) -> None:
        """Wywołaj `func(*args)` w wątku GTK (o ile okno jeszcze istnieje)."""
        def run():
            if not self._closed:
                func(*args)
            return False
        if not self._closed:
            GLib.idle_add(run)

    def _work(self, secs, prov, reindex, sync=False) -> None:
        call = (lambda f, *a: f(*a)) if sync else self._post
        try:
            if reindex:
                with usage_index.UsageIndex(self._db_path, self._home) as idx:
                    idx.update(progress=lambda i, n: call(self._on_progress, i, n)
                               if not sync else None,
                               should_stop=lambda: self._stop)
            now = time.time()
            since = now - secs if secs else self._earliest(now)
            rep = usage_report.build_report(since, now, prov, db_path=self._db_path,
                                            home=self._home)
            call(self._show_report, rep)
        except Exception as exc:          # noqa: BLE001 — pokaż, nie wywracaj
            call(self._show_error, str(exc))

    def _earliest(self, now: float) -> float:
        conn = usage_index.connect(self._db_path)
        try:
            row = conn.execute("SELECT MIN(hour) FROM usage").fetchone()
        finally:
            conn.close()
        first = row[0] if row and row[0] is not None else None
        return float(first) if first is not None else now - 7 * usage_report.DAY

    def _on_progress(self, done: int, total: int) -> None:
        if total:
            self.status_label.set_text(
                _("Reading session logs: {done} of {total} files").format(
                    done=done, total=total))

    def _finish(self) -> None:
        self.spinner.stop()
        self.refresh_btn.set_sensitive(True)
        if self._rerun is not None:
            reindex, self._rerun = self._rerun, None
            self.refresh(reindex=reindex)

    def _show_error(self, message: str) -> None:
        self.status_label.set_text(_("Error: {message}").format(message=message))
        self._finish()

    def _on_auto(self) -> bool:
        if self._closed:
            return False
        if self._worker is None or not self._worker.is_alive():
            self.refresh(reindex=True)
        return True

    def _on_destroy(self, _w) -> None:
        self._closed = True
        self._stop = True
        if self._auto:
            GLib.source_remove(self._auto)
            self._auto = 0

    # ── Prezentacja ─────────────────────────────────────────────────────────

    def _show_report(self, rep: usage_report.Report) -> None:
        self.report = rep
        tot = rep.total
        self._set_card("tokens", _fmt_tok(tot.fresh_tokens), "\n".join([
            _("Input: {n}").format(n=_fmt_tok(tot.input)),
            _("Cache writes: {n}").format(n=_fmt_tok(tot.cache_write)),
            _("Output: {n}").format(n=_fmt_tok(tot.output))]))
        self._set_card("cache", _fmt_tok(tot.cache_read))
        cost_tip = [_("Estimate at API list prices — the API-equivalent value "
                      "of the usage, not your bill.")]
        for prov, sub in sorted(rep.by_provider.items()):
            if prov != usage_index.COPILOT:
                cost_tip.append(f"{PROVIDER_LABELS.get(prov, prov)}: "
                                f"{format_usd(sub.cost)}")
        if rep.approx_models:
            cost_tip.append(_("Approximate price (model missing from the price "
                              "list): {models}").format(
                                  models=", ".join(sorted(rep.approx_models))))
        self._set_card("cost", format_usd(tot.cost), "\n".join(cost_tip))
        self._set_card("rate", _fmt_tok(int(tot.tokens_per_hour)),
                       _("Active hours in the period: {n}").format(n=len(tot.hours)))
        self._set_card("sessions", str(len(tot.sessions)))
        self._set_card("responses", fmt_int(tot.responses))
        premium = self.cards["premium"]
        if tot.premium > 0:
            n = int(tot.premium) if float(tot.premium).is_integer() \
                else round(tot.premium, 2)
            premium[1].set_text(str(n))
            premium[0].show()
        else:
            premium[0].hide()

        self.limits_chart.set_data(rep.since, rep.until, rep.limits)
        self.limits_label.set_text(self._limits_text(rep))
        self.limits_note.set_text(self._limits_note(rep))
        self.tokens_chart.set_data(rep.since, rep.until, rep.series, rep.bucket)
        self.tokens_note.set_text(
            _("Bars: tokens per hour") if rep.bucket == usage_report.HOUR
            else _("Bars: tokens per day"))

        self.projects_store.clear()
        for project, t in sorted(rep.by_project.items(),
                                 key=lambda kv: -kv[1].fresh_tokens):
            agents = ", ".join(PROVIDER_LABELS.get(p, p) for p in sorted(t.providers))
            cost = -1.0 if t.providers == {usage_index.COPILOT} else t.cost
            self.projects_store.append([
                GLib.path_get_basename(project) if project.startswith("/") else project,
                agents, len(t.sessions), t.fresh_tokens, t.cache_read, cost,
                t.tokens_per_hour, t.last_ts, _short_path(project)])
        self.models_store.clear()
        for model, t in sorted(rep.by_model.items(), key=lambda kv: -kv[1].cost):
            prov = rep.model_provider.get(model, "")
            label = pricing.effective_table().get(
                pricing.normalize_model(model), {}).get("label") or model
            name = label + (" ≈" if model in rep.approx_models else "")
            cost = -1.0 if prov == usage_index.COPILOT else t.cost
            tip = (_("{model} — price estimated from a similar model").format(
                       model=model)
                   if model in rep.approx_models else model)
            self.models_store.append([
                name, PROVIDER_LABELS.get(prov, prov), t.responses, t.input,
                t.output, t.cache_read, t.cache_write, cost, tip])
        self.agents_store.clear()
        total_tok = max(tot.fresh_tokens, 1)
        for (agent_type, is_sub), t in sorted(rep.by_agent.items(),
                                              key=lambda kv: -kv[1].fresh_tokens):
            runs = len(t.runs) if is_sub and agent_type else len(t.sessions)
            self.agents_store.append([
                agent_label(agent_type, is_sub), runs, t.responses,
                t.fresh_tokens, t.cost, 100.0 * t.fresh_tokens / total_tok,
                _("Subagent runs are counted separately from the main "
                  "sessions that started them.") if is_sub else
                _("Main sessions (without subagents)")])

        self.status_label.set_text(_("Updated {time}").format(
            time=time.strftime("%H:%M:%S")))
        self._finish()

    def _set_card(self, key: str, value: str, tooltip: str = "") -> None:
        child, label = self.cards[key]
        label.set_text(value)
        child.set_tooltip_text(tooltip or None)

    @staticmethod
    def _limits_text(rep: usage_report.Report) -> str:
        lines = []
        for prov in usage_report.PROVIDERS:
            parts = []
            for window, label in (("5h", _("5 h")), ("7d", _("7 days"))):
                latest = rep.latest_limits.get((prov, window))
                if not latest:
                    continue
                ts, used, resets = latest
                text = f"{label}: {used:.0f}%"
                if resets and resets > time.time():
                    text += " " + _("(resets in {time})").format(
                        time=_fmt_reset_time(resets))
                parts.append(text)
            if parts:
                lines.append(f"{PROVIDER_LABELS[prov]} — " + " · ".join(parts))
        return "\n".join(lines) or _("No plan limit data yet.")

    @staticmethod
    def _limits_note(rep: usage_report.Report) -> str:
        note = _("Codex history comes from its session logs. Claude reports "
                 "only the current state, so BTerminal records a sample every "
                 "5 minutes while it is running — gaps mean BTerminal was closed.")
        if rep.claude_history_since:
            note += " " + _("Claude history since {date}.").format(
                date=time.strftime("%Y-%m-%d %H:%M",
                                   time.localtime(rep.claude_history_since)))
        return note


__all__ = ["LimitsChart", "TokensChart", "UsageWindow", "agent_label"]
