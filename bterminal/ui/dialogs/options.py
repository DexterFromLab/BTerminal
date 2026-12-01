"""OptionsDialog — File → Options dialog (theme/font/shell/check_updates).

Currently flat at repo root next to bterminal.py — collapses into the
target `bterminal/ui/dialogs/options.py` in a later migration etap.
"""

import os

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk

from bterminal.config import _OPTIONS, save_options
from bterminal.i18n import (
    _,
    SUPPORTED_LANGUAGES,
    current_language,
    init_locale,
    refresh_translatables,
)
from bterminal.ui.wheel_guard import guard_scroll

def _parse_font(description: str) -> dict:
    """Opis czcionki z `Gtk.FontButton` → {family, size}.

    „Sans 10” znaczy „systemowa bezszeryfowa, 10 pt”, więc rodzinę `Sans`
    zapisujemy jako pustą — inaczej wymuszalibyśmy konkretny krój.
    """
    parts = (description or "").strip().rsplit(" ", 1)
    size = 10
    family = (description or "").strip()
    if len(parts) == 2 and parts[1].isdigit():
        family, size = parts[0], int(parts[1])
    if family.lower() in ("sans", "sans-serif", ""):
        family = ""
    return {"family": family, "size": max(6, min(size, 24))}


class OptionsDialog(Gtk.Dialog):
    """File → Options dialog."""

    def __init__(self, parent):
        super().__init__(title=_("BTerminal Options"), transient_for=parent, modal=True)
        # Cap dialog height to 80% of monitor so expanded sections
        # don't push it off-screen (#152). Use Gdk.Display so it
        # respects multi-monitor + HiDPI.
        screen_h = 720  # safe fallback if Gdk geometry unavailable
        try:
            from gi.repository import Gdk as _Gdk
            display = _Gdk.Display.get_default()
            if display:
                monitor = display.get_primary_monitor() \
                          or display.get_monitor(0)
                if monitor:
                    geom = monitor.get_workarea()
                    screen_h = geom.height
        except Exception:
            pass
        # BUG#5 fix: PL strings are 30-40% wider than EN. Bumping
        # default size + min size from (560,…)/(560,480) to
        # (720,…)/(680,480) accommodates the longer labels in PL/DE/FR
        # locales without ucięcia (e.g. 'Sprawdzaj aktualizacje przy
        # starcie:' ≈ 240px just for the label column).
        self.set_default_size(720, min(720, int(screen_h * 0.8)))
        # #153: pin a floor on the dialog so expander collapse can't
        # shrink it below a usable height — otherwise Save/Cancel +
        # the other expander vanish into a 1-line window. Width 680
        # for PL fits; height 480 keeps top sections natural.
        self.set_size_request(680, 480)
        # BUG#5: allow user to expand wider if even 720 not enough
        # for their locale (e.g. some German strings exceed Polish).
        self.set_resizable(True)
        self.set_border_width(0)
        self._app = parent

        # Wrap the entire scrollable content in a ScrolledWindow so
        # expanded sections (AI Providers / Local Models) stay
        # navigable instead of overflowing the dialog (#152). Without
        # this, GtkExpander.set_resize_toplevel() pushed Save/Cancel
        # below the screen edge.
        outer_content = self.get_content_area()
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.AUTOMATIC,
                            Gtk.PolicyType.AUTOMATIC)
        # BUG#7: lower min-content-height so PL+expanded reliably
        # overflows → scrollbar visible. Was 560 which on 944px screen
        # left enough room for some content layouts to fit naturally.
        scrolled.set_min_content_height(min(440, int(screen_h * 0.55)))
        # propagate-natural-height=True would make the ScrolledWindow
        # grow to fit children → defeats the cap. Keep False so the
        # vertical scrollbar appears once content exceeds min height.
        scrolled.set_propagate_natural_height(False)
        # BUG#7 fix: GTK overlay scrolling makes scrollbars disappear
        # until hover, and the default GtkAdwaita "thin scrollbar" is
        # only ~5px wide. Force a usable persistent gutter.
        scrolled.set_overlay_scrolling(False)
        _scrollbar_css = Gtk.CssProvider()
        _scrollbar_css.load_from_data(
            b"scrolledwindow scrollbar, "
            b"scrolledwindow scrollbar slider { min-width: 12px; }"
        )
        scrolled.get_style_context().add_provider(
            _scrollbar_css,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )
        outer_content.pack_start(scrolled, True, True, 0)
        # All section widgets get packed into `content` (a vertical
        # box) which lives inside the ScrolledWindow.
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        scrolled.add(content)

        grid = Gtk.Grid(column_spacing=16, row_spacing=14)
        grid.set_border_width(20)

        row = 0

        # ── Appearance ────────────────────────────────────────────────────────
        section = Gtk.Label()
        section.set_markup("<b>" + _("Appearance") + "</b>")
        section.set_halign(Gtk.Align.START)
        grid.attach(section, 0, row, 2, 1)
        row += 1

        grid.attach(Gtk.Label(label=_("Theme:"), halign=Gtk.Align.END), 0, row, 1, 1)
        self._theme_combo = Gtk.ComboBoxText()
        self._theme_combo.append("dark", _("Dark (Mocha)"))
        self._theme_combo.append("light", _("Light (Latte)"))
        self._theme_combo.set_active_id(_OPTIONS.get("theme", "dark"))
        grid.attach(self._theme_combo, 1, row, 1, 1)
        row += 1

        grid.attach(Gtk.Label(label=_("Terminal font:"), halign=Gtk.Align.END), 0, row, 1, 1)
        self._font_btn = Gtk.FontButton(font=_OPTIONS.get("font", "Monospace 11"))
        self._font_btn.set_use_font(True)
        self._font_btn.set_hexpand(True)
        grid.attach(self._font_btn, 1, row, 1, 1)
        row += 1

        grid.attach(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL), 0, row, 2, 1)
        row += 1

        # ── Terminal ──────────────────────────────────────────────────────────
        section2 = Gtk.Label()
        section2.set_markup("<b>" + _("Terminal") + "</b>")
        section2.set_halign(Gtk.Align.START)
        grid.attach(section2, 0, row, 2, 1)
        row += 1

        grid.attach(Gtk.Label(label=_("Default shell:"), halign=Gtk.Align.END), 0, row, 1, 1)
        self._shell_entry = Gtk.Entry(hexpand=True)
        self._shell_entry.set_placeholder_text(
            _("default ({shell})").format(shell=os.environ.get("SHELL", "/bin/bash"))
        )
        self._shell_entry.set_text(_OPTIONS.get("shell", ""))
        grid.attach(self._shell_entry, 1, row, 1, 1)
        row += 1

        grid.attach(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL), 0, row, 2, 1)
        row += 1

        # ── General ───────────────────────────────────────────────────────────
        section3 = Gtk.Label()
        section3.set_markup("<b>" + _("General") + "</b>")
        section3.set_halign(Gtk.Align.START)
        grid.attach(section3, 0, row, 2, 1)
        row += 1

        grid.attach(
            Gtk.Label(label=_("Check for updates at startup:"), halign=Gtk.Align.END),
            0, row, 1, 1,
        )
        self._updates_switch = Gtk.Switch()
        self._updates_switch.set_active(_OPTIONS.get("check_updates_on_start", True))
        self._updates_switch.set_halign(Gtk.Align.START)
        grid.attach(self._updates_switch, 1, row, 1, 1)
        row += 1

        # ── Language ──────────────────────────────────────────────────────────
        grid.attach(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL), 0, row, 2, 1)
        row += 1

        section4 = Gtk.Label()
        section4.set_markup("<b>" + _("Language") + "</b>")
        section4.set_halign(Gtk.Align.START)
        grid.attach(section4, 0, row, 2, 1)
        row += 1

        grid.attach(
            Gtk.Label(label=_("Interface language:"), halign=Gtk.Align.END),
            0, row, 1, 1,
        )
        self._language_combo = Gtk.ComboBoxText()
        # First entry: Auto-detect (None) — fall through to LANGUAGE / LANG env.
        self._language_combo.append("__auto__", _("Auto-detect"))
        for code, native_name, _en_name in SUPPORTED_LANGUAGES:
            self._language_combo.append(code, native_name)
        # Persisted option uses None for "auto"; map back to sentinel for combo.
        saved_lang = _OPTIONS.get("language")
        self._language_combo.set_active_id(saved_lang or "__auto__")
        # Remember initial value so run_and_apply() can decide whether to
        # show the "Restart required" notice.
        self._initial_language = saved_lang
        grid.attach(self._language_combo, 1, row, 1, 1)
        row += 1

        # Inline notice — hidden until user picks a different language.
        self._lang_restart_lbl = Gtk.Label()
        self._lang_restart_lbl.set_markup(
            "<small><i>" + _("Restart BTerminal to apply language change.") + "</i></small>"
        )
        self._lang_restart_lbl.set_halign(Gtk.Align.START)
        self._lang_restart_lbl.set_xalign(0)
        self._lang_restart_lbl.set_no_show_all(True)
        self._lang_restart_lbl.hide()
        grid.attach(self._lang_restart_lbl, 1, row, 1, 1)
        row += 1
        # Show / hide on change.
        self._language_combo.connect(
            "changed", lambda _c: self._update_restart_notice()
        )

        # Tell-AI checkbox.
        self._tell_ai_check = Gtk.CheckButton(
            label=_("Tell the AI agent which language I speak"),
        )
        self._tell_ai_check.set_active(_OPTIONS.get("tell_ai_language", True))
        grid.attach(self._tell_ai_check, 1, row, 1, 1)
        row += 1

        # Task #70: image-paste vision hint toggle. Default ON —
        # Copilot needs the prefix to call Read tool reliably; Claude
        # ignores the prefix anyway because its template is null.
        # Toggling OFF makes BT paste bare path everywhere.
        self._image_hint_check = Gtk.CheckButton(
            label=_("Auto-add vision hint when pasting images "
                    "into Copilot sessions"),
        )
        self._image_hint_check.set_active(
            _OPTIONS.get("image_paste_hint_enabled", True),
        )
        grid.attach(self._image_hint_check, 1, row, 1, 1)
        row += 1
        # Długie etykiety zawijamy: inaczej po pojawieniu się pionowego
        # paska (rozwinięta sekcja) treść jest szersza niż okno i cała
        # zawartość dostaje poziome przewijanie.
        for chk in (self._tell_ai_check, self._image_hint_check):
            label = chk.get_child()
            label.set_line_wrap(True)
            label.set_max_width_chars(48)

        content.pack_start(grid, True, True, 0)

        # ── Comms (inter-agent messenger, 2026-09) ────────────────────────
        # Own grid inside a collapsed Expander so the base dialog keeps its
        # compact height (tests/e2e/test_options_scrollbar_when_expanded.py).
        self._comms_expander = Gtk.Expander(label=_("Comms (agent messenger)"))
        self._comms_expander.set_resize_toplevel(False)
        self._comms_built = False
        self._comms_expander.connect(
            "notify::expanded",
            lambda exp, _ps: self._lazy_build_comms(),
        )

        # Task #11 (#83): AI Providers — enable/disable bundled
        # providers. Hidden providers vanish from the Add AI Session
        # dropdown but existing sessions keep rendering. Lazy-built.
        self._providers_expander = Gtk.Expander(label=_("AI Providers"))
        # #153: collapse must NOT shrink the toplevel — otherwise the
        # other expander + Save/Cancel disappear. resize_toplevel=False
        # is the GTK default but we set it explicitly to pin behavior
        # in case a theme/style overrides.
        self._providers_expander.set_resize_toplevel(False)
        self._providers_built = False
        self._provider_checks: dict = {}
        self._providers_expander.connect(
            "notify::expanded",
            lambda exp, _ps: self._lazy_build_providers(),
        )
        content.pack_start(self._providers_expander, False, False, 0)

        # Comms expander after AI Providers (expander order is pinned by
        # tests/e2e/test_options_scrollbar_when_expanded.py).
        content.pack_start(self._comms_expander, False, False, 0)

        # ── Sterowanie zdalne (R65 / ZAD-041) ─────────────────────────────
        # Osobny ekspander na samym końcu, żeby nie przesunąć indeksów,
        # na których opierają się testy e2e opcji.
        self._remote_expander = Gtk.Expander(label=_("Remote control (LAN)"))
        self._remote_expander.set_resize_toplevel(False)
        self._remote_built = False
        self._remote_expander.connect(
            "notify::expanded", lambda exp, _ps: self._lazy_build_remote(),
        )
        content.pack_start(self._remote_expander, False, False, 0)

        # ── Ceny modeli (C2): cennik wbudowany + ręczne zmiany ────────────
        self._pricing_expander = Gtk.Expander(label=_("Model prices"))
        self._pricing_expander.set_resize_toplevel(False)
        self._pricing_editor = None
        self._pricing_expander.connect(
            "notify::expanded", lambda exp, _ps: self._lazy_build_pricing(),
        )
        content.pack_start(self._pricing_expander, False, False, 0)

        content.show_all()
        # Bug fix #115: ScrolledWindow itself wasn't getting show_all
        # so the entire viewport stayed hidden on real GTK + dark theme,
        # body rendering as solid black. content.show_all() recurses
        # only inside the box; the wrapping ScrolledWindow + Dialog
        # outer_content vbox need explicit show_all to make the
        # widget tree visible.
        scrolled.show_all()
        outer_content.show_all()
        # Kółko nad listą (np. językiem) przewija okno zamiast zmieniać
        # wartość; sekcje budowane leniwie zakładają to samo po zbudowaniu.
        guard_scroll(content)

        self.add_button(_("Cancel"), Gtk.ResponseType.CANCEL)
        btn_ok = self.add_button(_("Save"), Gtk.ResponseType.OK)
        btn_ok.get_style_context().add_class("suggested-action")
        self.set_default_response(Gtk.ResponseType.OK)

    def _update_restart_notice(self):
        """Toggle the inline 'Restart required' label whenever the user
        picks a language different from the one currently active."""
        picked = self._language_combo.get_active_id()
        new_lang = None if picked == "__auto__" else picked
        if new_lang != self._initial_language:
            self._lang_restart_lbl.show()
        else:
            self._lang_restart_lbl.hide()

    # ─── Task #11 (#83): AI Providers enable/disable ───────────────────────

    def _lazy_build_providers(self):
        """Populate the AI Providers expander on first open."""
        if self._providers_built:
            return
        if not self._providers_expander.get_expanded():
            return
        self._providers_built = True

        from bterminal.providers import get_registry
        registry = get_registry()
        disabled = set(_OPTIONS.get("disabled_providers") or [])

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        outer.set_border_width(8)

        info = Gtk.Label(xalign=0, wrap=True, max_width_chars=64)
        info.set_markup(
            _("<small>Untick a provider to hide it from the "
            "<b>Add AI Session</b> dropdown. Existing sessions keep "
            "working — only new-session UI filters.</small>")
        )
        outer.pack_start(info, False, False, 0)

        for p in registry.all():
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            chk = Gtk.CheckButton()
            chk.set_active(p.name not in disabled)
            chk.set_label(f"{p.display.icon} {p.display.long_label}")
            row.pack_start(chk, False, False, 0)

            # Status: binary present?
            binary = None
            try:
                binary = p.find_binary()
            except Exception:
                binary = None
            status = Gtk.Label(xalign=0)
            if binary:
                status.set_markup(
                    f'<small><span foreground="green">'
                    f'✓ {binary}</span></small>')
            else:
                status.set_markup(
                    _('<small><span foreground="orange">'
                    '⚠ binary not found on $PATH</span></small>'))
            row.pack_end(status, False, False, 0)

            outer.pack_start(row, False, False, 0)
            self._provider_checks[p.name] = chk

        # Warning when user disables every provider
        warn = Gtk.Label(xalign=0)
        warn.set_markup(
            _('<small><i>Disabling every provider leaves the dropdown '
            'empty — at least one must stay ticked.</i></small>'))
        warn.set_no_show_all(True)
        warn.hide()
        outer.pack_start(warn, False, False, 4)
        self._providers_warn_label = warn

        # Live update on toggle
        for chk in self._provider_checks.values():
            chk.connect(
                "toggled", lambda _w: self._update_providers_warning())
        self._update_providers_warning()

        self._providers_expander.add(outer)
        outer.show_all()
        guard_scroll(outer)

    def _update_providers_warning(self):
        if not self._provider_checks:
            return
        any_enabled = any(c.get_active()
                          for c in self._provider_checks.values())
        if any_enabled:
            self._providers_warn_label.hide()
        else:
            self._providers_warn_label.show()

    # ─── Comms section ─────────────────────────────────────────────────────

    def _lazy_build_comms(self):
        """Build the Comms grid on first expand (mirrors _lazy_build_providers:
        collapsed expanders must not hold unrealized labels — see
        tests/e2e/test_options_dialog_pl_no_overflow.py)."""
        if self._comms_built:
            return
        self._comms_built = True
        cgrid = Gtk.Grid(column_spacing=16, row_spacing=10)
        cgrid.set_border_width(12)
        crow = 0

        from bterminal.comms.identity import comms_options as _comms_options
        _c = _comms_options()
        cgrid.attach(Gtk.Label(label=_("Mode:"), halign=Gtk.Align.END), 0, crow, 1, 1)
        self._comms_mode_combo = Gtk.ComboBoxText()
        self._comms_mode_combo.append("off", _("Off"))
        self._comms_mode_combo.append("server", _("Server (this BTerminal is the hub)"))
        self._comms_mode_combo.append("client", _("Client (connect to a hub)"))
        self._comms_mode_combo.set_active_id(_c["mode"] if _c["mode"] in ("off", "server", "client") else "off")
        self._comms_mode_combo.set_halign(Gtk.Align.START)
        cgrid.attach(self._comms_mode_combo, 1, crow, 1, 1)
        crow += 1

        cgrid.attach(Gtk.Label(label=_("Server bind address:"), halign=Gtk.Align.END), 0, crow, 1, 1)
        self._comms_bind_entry = Gtk.Entry(hexpand=True)
        self._comms_bind_entry.set_text(str(_c["bind"]))
        self._comms_bind_entry.set_placeholder_text("0.0.0.0")
        cgrid.attach(self._comms_bind_entry, 1, crow, 1, 1)
        crow += 1

        cgrid.attach(Gtk.Label(label=_("Server port:"), halign=Gtk.Align.END), 0, crow, 1, 1)
        self._comms_port_spin = Gtk.SpinButton.new_with_range(1024, 65535, 1)
        self._comms_port_spin.set_value(int(_c["port"]))
        self._comms_port_spin.set_halign(Gtk.Align.START)
        cgrid.attach(self._comms_port_spin, 1, crow, 1, 1)
        crow += 1

        cgrid.attach(Gtk.Label(label=_("Hub URL (client mode):"), halign=Gtk.Align.END), 0, crow, 1, 1)
        self._comms_url_entry = Gtk.Entry(hexpand=True)
        self._comms_url_entry.set_text(str(_c["url"]))
        self._comms_url_entry.set_placeholder_text("http://192.168.0.41:7781")
        cgrid.attach(self._comms_url_entry, 1, crow, 1, 1)
        crow += 1

        cgrid.attach(Gtk.Label(label=_("Join token (client mode):"), halign=Gtk.Align.END), 0, crow, 1, 1)
        self._comms_join_entry = Gtk.Entry(hexpand=True)
        self._comms_join_entry.set_text(str(_c["join_token"]))
        self._comms_join_entry.set_visibility(False)
        cgrid.attach(self._comms_join_entry, 1, crow, 1, 1)
        crow += 1

        # R66 (ZAD-038): czcionka okna rozmowy — mała bezszeryfowa jak w GG.
        cgrid.attach(Gtk.Label(label=_("Messenger font:"), halign=Gtk.Align.END),
                     0, crow, 1, 1)
        font = _c.get("font") or {"family": "", "size": 10}
        self._comms_font_btn = Gtk.FontButton()
        self._comms_font_btn.set_font(
            f"{font.get('family') or 'Sans'} {int(font.get('size') or 10)}")
        self._comms_font_btn.set_halign(Gtk.Align.START)
        self._comms_font_btn.set_tooltip_text(
            _("Font family and size of the conversation window; “Sans” = the system sans-serif font"))
        cgrid.attach(self._comms_font_btn, 1, crow, 1, 1)
        crow += 1

        comms_hint = Gtk.Label(
            label=_("Changing the mode takes effect after restarting BTerminal. "
                    "In server mode the join token is shown in the Comms panel."),
            halign=Gtk.Align.START, xalign=0, wrap=True, max_width_chars=70,
        )
        comms_hint.get_style_context().add_class("dim-label")
        cgrid.attach(comms_hint, 0, crow, 2, 1)
        self._comms_expander.add(cgrid)
        cgrid.show_all()
        guard_scroll(cgrid)

    def _lazy_build_remote(self):
        """Sekcja „Sterowanie zdalne” budowana przy pierwszym rozwinięciu.

        Świadomie osobno od Comms: hub to kanał wiadomości między agentami,
        a to jest sterowanie procesem BTerminala na tej maszynie.
        """
        if self._remote_built:
            return
        self._remote_built = True
        from bterminal import remote_control

        opts = remote_control.options()
        grid = Gtk.Grid(column_spacing=16, row_spacing=10)
        grid.set_border_width(12)
        row = 0

        self._remote_check = Gtk.CheckButton(
            label=_("Allow controlling tabs from the local network"))
        self._remote_check.set_active(bool(opts["enabled"]))
        grid.attach(self._remote_check, 0, row, 2, 1)
        row += 1

        grid.attach(Gtk.Label(label=_("Listen address:"), halign=Gtk.Align.END), 0, row, 1, 1)
        self._remote_bind_entry = Gtk.Entry(hexpand=True)
        self._remote_bind_entry.set_text(str(opts["bind"]))
        self._remote_bind_entry.set_placeholder_text("0.0.0.0")
        grid.attach(self._remote_bind_entry, 1, row, 1, 1)
        row += 1

        grid.attach(Gtk.Label(label=_("Port:"), halign=Gtk.Align.END), 0, row, 1, 1)
        self._remote_port_spin = Gtk.SpinButton.new_with_range(1024, 65535, 1)
        self._remote_port_spin.set_value(int(opts["port"]))
        self._remote_port_spin.set_halign(Gtk.Align.START)
        grid.attach(self._remote_port_spin, 1, row, 1, 1)
        row += 1

        grid.attach(Gtk.Label(label=_("Password:"), halign=Gtk.Align.END), 0, row, 1, 1)
        token_box = Gtk.Box(spacing=6)
        self._remote_token_entry = Gtk.Entry(hexpand=True)
        self._remote_token_entry.set_visibility(False)
        self._remote_token_entry.set_editable(False)
        self._remote_token_entry.set_text(remote_control.load_or_create_token(
            remote_control.token_path(opts)))
        token_box.pack_start(self._remote_token_entry, True, True, 0)
        btn_show = Gtk.ToggleButton(label=_("Show"))
        btn_show.connect("toggled",
                         lambda b: self._remote_token_entry.set_visibility(b.get_active()))
        token_box.pack_start(btn_show, False, False, 0)
        btn_new = Gtk.Button(label=_("Generate"))
        btn_new.set_tooltip_text(_("New password; the old one stops working on all clients"))
        btn_new.connect("clicked", lambda _b: self._remote_token_entry.set_text(
            remote_control.regenerate_token(remote_control.token_path(remote_control.options()))))
        token_box.pack_start(btn_new, False, False, 0)
        grid.attach(token_box, 1, row, 1, 1)
        row += 1

        hint = Gtk.Label(
            label=_("The connection uses unencrypted HTTP, so only addresses from the local "
                    "network are let in. Never expose this port to the internet — the "
                    "password gives full control over the tabs. The change takes effect "
                    "after restarting BTerminal. Client: tools/btctl."),
            halign=Gtk.Align.START, xalign=0, wrap=True, max_width_chars=70,
        )
        hint.get_style_context().add_class("dim-label")
        grid.attach(hint, 0, row, 2, 1)
        self._remote_expander.add(grid)
        grid.show_all()
        guard_scroll(grid)

    def _lazy_build_pricing(self):
        """Tabela cen budowana przy pierwszym rozwinięciu sekcji."""
        if self._pricing_editor is not None:
            return
        from bterminal.ui.dialogs.pricing_editor import PricingEditor

        self._pricing_editor = PricingEditor()
        self._pricing_expander.add(self._pricing_editor)
        self._pricing_editor.show_all()

    def run_and_apply(self):
        if self.run() != Gtk.ResponseType.OK:
            self.destroy()
            return

        new_theme = self._theme_combo.get_active_id()
        new_font = self._font_btn.get_font()
        new_shell = self._shell_entry.get_text().strip()
        new_updates = self._updates_switch.get_active()
        picked_lang = self._language_combo.get_active_id()
        new_language = None if picked_lang == "__auto__" else picked_lang
        new_tell_ai = self._tell_ai_check.get_active()
        new_image_hint = self._image_hint_check.get_active()

        # PRB-010: zbieramy WYŁĄCZNIE pola, którymi steruje ten dialog, i
        # tylko je zapisujemy. Sekcje zwinięte (Comms, sterowanie zdalne)
        # nie trafiają do zapisu, więc nie mogą wrócić do defaultów.
        changes = {}
        _OPTIONS["theme"] = changes["theme"] = new_theme
        _OPTIONS["font"] = changes["font"] = new_font
        _OPTIONS["shell"] = changes["shell"] = new_shell
        _OPTIONS["check_updates_on_start"] = changes["check_updates_on_start"] = new_updates
        _OPTIONS["language"] = changes["language"] = new_language
        _OPTIONS["tell_ai_language"] = changes["tell_ai_language"] = new_tell_ai
        _OPTIONS["image_paste_hint_enabled"] = changes["image_paste_hint_enabled"] = new_image_hint
        # Comms (2026-09): instance-level messenger settings.
        if self._comms_built:
          _OPTIONS["comms"] = changes["comms"] = {
            "mode": self._comms_mode_combo.get_active_id() or "off",
            "bind": self._comms_bind_entry.get_text().strip() or "0.0.0.0",
            "port": int(self._comms_port_spin.get_value()),
            "url": self._comms_url_entry.get_text().strip().rstrip("/"),
            "join_token": self._comms_join_entry.get_text().strip(),
            "admin_token": str((_OPTIONS.get("comms") or {}).get("admin_token") or ""),
            "font": _parse_font(self._comms_font_btn.get_font()),
          }
        # R65 (ZAD-041): sterowanie zdalne — zapisujemy tylko, gdy użytkownik
        # rozwinął sekcję, żeby nie nadpisywać ustawień z pliku.
        if getattr(self, "_remote_built", False):
            from bterminal import remote_control

            previous = remote_control.options()
            _OPTIONS["remote_control"] = changes["remote_control"] = {
                "enabled": self._remote_check.get_active(),
                "bind": self._remote_bind_entry.get_text().strip() or "0.0.0.0",
                "port": int(self._remote_port_spin.get_value()),
                "token_file": previous.get("token_file", ""),
                "allow_cidrs": previous.get("allow_cidrs", list(remote_control.DEFAULT_CIDRS)),
            }
        # Task #11 (#83): collect provider enable/disable state from
        # the AI Providers expander (only if user opened it — _provider_
        # checks empty otherwise). Refuses to write a list that hides
        # every provider (warning shown live in the UI).
        if self._provider_checks:
            disabled_now = [
                name for name, chk in self._provider_checks.items()
                if not chk.get_active()
            ]
            # Safety: don't let the user save 'all disabled'. Keep the
            # previous list (or empty if first time) so the dropdown
            # never goes empty mid-session.
            from bterminal.providers import get_registry
            all_names = {p.name for p in get_registry().all()}
            if set(disabled_now) < all_names:
                _OPTIONS["disabled_providers"] = changes["disabled_providers"] = disabled_now
            # else: silently keep existing _OPTIONS value
        save_options(changes)
        # Ceny modeli: osobny plik pricing.json (tylko różnice od wbudowanych).
        if self._pricing_editor is not None:
            try:
                self._pricing_editor.save()
            except OSError as exc:
                from bterminal.config import show_error_dialog
                show_error_dialog(self, _("Could not save model prices: {error}")
                                  .format(error=exc))

        global FONT
        FONT = new_font

        # BUG#14 fix: target-driven setter so user's combo pick is
        # honored exactly, regardless of `_current_theme` global state.
        self._app._set_theme(new_theme)

        # Apply font to all open terminals
        self._app._apply_font(new_font)

        # Live language switch — re-init the gettext catalog and refresh
        # every widget that registered itself as translatable. Avoids the
        # restart users would otherwise need to see PL ↔ EN in menubar,
        # sidebar tabs, tooltips, etc. Newly-opened dialogs already use
        # the new locale via plain `_()`.
        if new_language != self._initial_language:
            init_locale(new_language)
            refresh_translatables()

        self.destroy()


