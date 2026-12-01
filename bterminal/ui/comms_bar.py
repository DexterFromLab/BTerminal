"""CommsBar — slim Comms status strip at the bottom of an agent's tab (etap C).

Sits next to the SessionStatsBar and answers, without leaving the terminal:
  * who this tab is on the hub (login)
  * how many messages wait and from whom (last preview)
  * whether a [COMMS] line is queued for the next quiet moment
  * whether the hub is reachable

Fed by CommsNotifier.on_update (every poll, GTK thread). Clicking the bar opens
the operator conversation view focused on this agent.
"""

from __future__ import annotations

import time

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk, Pango

from bterminal.i18n import _


class CommsBar(Gtk.EventBox):
    def __init__(self, tab):
        super().__init__()
        self.tab = tab
        self._box = Gtk.Box(spacing=6)
        self._box.set_border_width(2)
        # R66 (ZAD-038): avatar nadawcy ostatniej nieprzeczytanej — widać, kto czeka.
        self._avatar = Gtk.Box()
        self._avatar_login = None
        self._box.pack_start(self._avatar, False, False, 2)
        self._label = Gtk.Label(xalign=0)
        self._label.set_ellipsize(Pango.EllipsizeMode.END)
        self._box.pack_start(self._label, True, True, 4)
        self._open = Gtk.Label()
        self._open.set_markup("<span size='small' alpha='70%'>↗ Comms</span>")
        self._box.pack_end(self._open, False, False, 4)
        # R64 (ZAD-037): wstrzymana koperta ma być widoczna i omijalna.
        self._deliver = Gtk.Button(label=_("Deliver now"))
        self._deliver.set_relief(Gtk.ReliefStyle.NONE)
        self._deliver.set_tooltip_text(
            _("Inject the waiting [COMMS] line now, even though you are typing"))
        self._deliver.connect("clicked", self._on_deliver)
        self._deliver.set_no_show_all(True)
        self._box.pack_end(self._deliver, False, False, 2)
        self.add(self._box)
        self.set_tooltip_text(_("Comms: click to open this agent's conversation (Ctrl+Shift+M)"))
        self.connect("button-press-event", self._on_click)
        self._tick_id = GLib.timeout_add_seconds(1, self._tick)
        self.update(getattr(tab, "_comms_notifier", None))
        self.show_all()

    def destroy(self):
        if self._tick_id is not None:
            GLib.source_remove(self._tick_id)
            self._tick_id = None
        super().destroy()

    # ── rendering ────────────────────────────────────────────────────────

    def _tick(self) -> bool:
        # Re-render every second so the "queued" hint and staleness stay honest.
        self.update(getattr(self.tab, "_comms_notifier", None))
        return True

    def update(self, notifier) -> None:
        ob = getattr(self.tab, "_comms_onboarding", None) or {}
        login = ob.get("login") or "?"
        if notifier is None:
            err = getattr(self.tab, "_comms_error", None)
            self._label.set_markup(
                f"📡 <b>{GLib.markup_escape_text(login)}</b>  "
                f"<span foreground='#e07070'>{GLib.markup_escape_text(_('hub unreachable'))}</span>"
                + (f" · {GLib.markup_escape_text(err[:60])}" if err else ""))
            return
        data = notifier.last_unread or {}
        dm, ch = data.get("dm", 0), data.get("channel", 0)
        senders = data.get("senders") or []
        self._set_avatar(senders[0][0] if (dm and senders) else None)
        parts = [f"📡 <b>{GLib.markup_escape_text(login)}</b>"]
        if notifier.last_error:
            parts.append(f"<span foreground='#e07070'>{GLib.markup_escape_text(_('hub unreachable'))}</span>")
        elif data.get("muted"):
            parts.append(f"<span alpha='70%'>{GLib.markup_escape_text(_('muted by operator'))}</span>")
        elif dm or ch:
            bits = []
            if dm:
                who, _cnt, prev = (data.get("senders") or [("?", 0, "")])[0]
                bits.append(_("{n} new from {who}").format(n=dm, who=who)
                            + (f" „{prev[:50]}”" if prev else ""))
            if ch:
                bits.append(_("{n} on channel").format(n=ch))
            parts.append("<span foreground='#e0a03a'>" + GLib.markup_escape_text(" · ".join(bits)) + "</span>")
        else:
            parts.append(f"<span alpha='70%'>{GLib.markup_escape_text(_('no new messages'))}</span>")
        hold = None
        if hasattr(self.tab, "comms_hold_reason"):
            hold = self.tab.comms_hold_reason()
        if hold:
            parts.append(f"<span foreground='#e0a03a'>⏳ {GLib.markup_escape_text(hold)}</span>")
        elif getattr(self.tab, "_comms_pending", None):
            parts.append(f"<span foreground='#e0a03a'>⏳ {GLib.markup_escape_text(_('[COMMS] queued for the next pause'))}</span>")
        self._deliver.set_visible(bool(getattr(self.tab, "_comms_pending", None)))
        age = time.monotonic() - notifier.last_poll_at if notifier.last_poll_at else None
        if age is not None and age > 3 * notifier.interval:
            parts.append(f"<span alpha='60%'>{GLib.markup_escape_text(_('poll {s}s ago').format(s=int(age)))}</span>")
        self._label.set_markup("  │  ".join(parts))

    def _set_avatar(self, login) -> None:
        """Obrazek nadawcy albo nic, gdy nie ma nieprzeczytanych."""
        if login == self._avatar_login:
            return
        self._avatar_login = login
        for child in list(self._avatar.get_children()):
            self._avatar.remove(child)
        if not login:
            self._avatar.hide()
            return
        from bterminal.comms import avatars

        pb = avatars.pixbuf(login, 16)
        if pb is not None:
            image = Gtk.Image.new_from_pixbuf(pb)
            image.set_tooltip_text(login)
            self._avatar.pack_start(image, False, False, 0)
            self._avatar.show_all()

    # ── interaction ──────────────────────────────────────────────────────

    def _on_deliver(self, _btn) -> None:
        """„Dostarcz teraz” — wstrzykuje czekającą kopertę mimo strażnika pisania."""
        flush = getattr(self.tab, "flush_comms_notification", None)
        if callable(flush):
            flush()
        self.update(getattr(self.tab, "_comms_notifier", None))

    def _on_click(self, _w, event):
        app = getattr(self.tab, "app", None)
        ob = getattr(self.tab, "_comms_onboarding", None) or {}
        if app is not None and hasattr(app, "open_comms_view"):
            app.open_comms_view(ob.get("login"))
            return True
        return False


def attach_comms_bar(tab) -> CommsBar | None:
    """Create the bar under the tab's terminal (below the stats bar) once the
    tab registered on the hub. Idempotent."""
    if getattr(tab, "_comms_bar", None) is not None:
        return tab._comms_bar
    if not getattr(tab, "_comms_onboarding", None):
        return None
    bar = CommsBar(tab)
    tab.pack_end(bar, False, False, 0)
    tab._comms_bar = bar
    notifier = getattr(tab, "_comms_notifier", None)
    if notifier is not None:
        notifier.on_update = lambda n: bar.update(n)
    return bar
