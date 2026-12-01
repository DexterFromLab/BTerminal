"""CommsView — operator's conversation view in the main notebook (Comms, etap B).

Three columns (Gtk.Paned × 2):
  left    conversations: "needs attention" (unread not injected / not read for
          too long, denied sends), DM pairs, group channels, offline agents
  center  thread rendered as bubbles with delivery state per message
          (hub → terminal → inbox → reply), compose box as operator
  right   agent card: role, group, host, session, notifier state, ACL peers,
          recent events, quick actions (open terminal, mute, nudge, reset token)

All hub access goes through CommsClient.admin() in worker threads; results are
applied on the GTK thread via GLib.idle_add. Live updates come from a long-poll
thread on GET /api/admin/events (20 s) that triggers a throttled refetch.
"""

from __future__ import annotations

import re
import threading
import urllib.parse
import time
from datetime import datetime, timezone

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GLib, Gtk, Pango

from bterminal.comms import OPERATOR_LOGIN, presence
from bterminal.comms.client import CommsClientError
from bterminal.comms.identity import admin_client, client_url
from bterminal.config import APP_VERSION, show_error_dialog, show_info_dialog
from bterminal.i18n import _

ATTENTION_NOT_INJECTED_SEC = 120     # accepted by hub but no [COMMS] injected yet
ATTENTION_NOT_READ_SEC = 600         # injected but agent never ran btmsg inbox

#: Ile szerokości wątku może zająć dymek (ZAD-043: na szerokim oknie dymki
#: kończyły się na ~520 px i zostawiały pustą przestrzeń).
BUBBLE_WIDTH_RATIO = 0.70
#: Poniżej tej szerokości dymek nie schodzi — wąskie okno ma być czytelne.
BUBBLE_MIN_PX = 320
#: Szerokość wątku użyta, zanim GTK rozłoży widżety.
BUBBLE_FALLBACK_WIDTH_PX = 900


#: Odstęp dymka od jego własnej krawędzi wątku.
BUBBLE_EDGE_PX = 6


def bubble_width_px(thread_width_px, ratio: float = BUBBLE_WIDTH_RATIO,
                    min_px: int = BUBBLE_MIN_PX) -> int:
    """Ile pikseli może zająć dymek w wątku tej szerokości."""
    try:
        width = float(thread_width_px)
    except (TypeError, ValueError):
        width = 0.0
    if width <= 1:
        width = BUBBLE_FALLBACK_WIDTH_PX
    return int(min(width, max(float(min_px), width * float(ratio))))


def bubble_side_margin(thread_width_px, ratio: float = BUBBLE_WIDTH_RATIO,
                       min_px: int = BUBBLE_MIN_PX) -> int:
    """Margines po przeciwnej stronie dymka.

    Dymek zawija się na szerokości, którą zostawi mu wiersz, więc sufit
    „do `ratio` szerokości wątku” ustawiamy marginesem od drugiej krawędzi —
    tak samo dla lewej i prawej strony. Krótkie wiadomości i tak zajmują
    tylko tyle, ile trzeba.
    """
    try:
        width = float(thread_width_px)
    except (TypeError, ValueError):
        width = 0.0
    if width <= 1:
        width = BUBBLE_FALLBACK_WIDTH_PX
    return max(BUBBLE_EDGE_PX, int(width - bubble_width_px(width, ratio, min_px)))


def _parse_ts(ts) -> float:
    try:
        return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc).timestamp()
    except (ValueError, TypeError):
        return 0.0


def _hhmm(ts) -> str:
    t = _parse_ts(ts)
    return datetime.fromtimestamp(t).strftime("%H:%M") if t else ""


def _ago(ts) -> str:
    t = _parse_ts(ts)
    if not t:
        return ""
    d = int(time.time() - t)
    if d < 60:
        return _("{n}s ago").format(n=d)
    if d < 3600:
        return _("{n} min ago").format(n=d // 60)
    if d < 86400:
        return _("{n} h ago").format(n=d // 3600)
    return _("{n} d ago").format(n=d // 86400)


def _day_label(day: str) -> str:
    """Nagłówek separatora dnia: „dziś”, „wczoraj” albo dd.mm.rrrr."""
    import datetime as _dt

    try:
        d = _dt.date.fromisoformat(day)
    except ValueError:
        return day
    today = _dt.date.today()
    if d == today:
        return _("dziś")
    if (today - d).days == 1:
        return _("wczoraj")
    return d.strftime("%d.%m.%Y")


_MENTION_RE = re.compile(r"(?<![\w@])@([A-Za-z0-9._-]{2,32})")
_THREAD_RE = re.compile(r"\[([A-Z]{2,6}-\d{3,5})\]")


def _highlight(text: str) -> str:
    """Treść wiadomości z wyróżnieniem wzmianek i zadań (R66 / ZAD-038).

    `@login` pogrubione, `[ZAD-nnn]` jako odnośnik otwierający wątek zadania.
    """
    out = _esc(text)
    out = _MENTION_RE.sub(lambda m: f"<b>@{m.group(1)}</b>", out)
    out = _THREAD_RE.sub(
        lambda m: f'<a href="bterminal://thread/{m.group(1)}">[{m.group(1)}]</a>', out)
    return out


def avatars_sender_color(login: str) -> str:
    from bterminal.comms.avatars import sender_color

    return sender_color(login)


def _esc(s) -> str:
    return GLib.markup_escape_text(str(s or ""))


class CommsView(Gtk.Box):
    """Notebook page. Duck-typed like TerminalTab where app.py pokes at pages."""

    ai_config = None
    _task_project = None
    _task_session_id = None
    enabled_plugins = None

    def __init__(self, app, focus_login: str | None = None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.app = app
        self._stopped = False
        self._agents: dict[str, dict] = {}
        self._groups: list[dict] = []
        self._messages: list[dict] = []
        self._channels: dict[str, list[dict]] = {}   # "group" → msgs, "#name" → named channel msgs
        self._named_meta: dict[str, dict] = {}        # name → row from /api/admin/channels
        self._events: list[dict] = []
        self._last_event_id = 0
        # R64 (ZAD-037): diagnostyka nagłówka — ostatni błąd i rozjazd wersji.
        self._last_error = None
        self._hub_version_warning = None
        self._hub_version_checked = False
        self._selected: tuple | None = None        # ("dm", a, b) | ("chan", group)
        self._selected_msg: dict | None = None
        self._show_all_history = False
        # R66 (ZAD-038): avatary pobrane z hubu, per login; b"" znaczy „hub nie ma,
        # rysuj identikon” — żeby nie pytać o to samo przy każdym odświeżeniu.
        self._avatar_cache: dict = {}
        self._font_provider = None
        self.apply_font()
        self._pending_focus = focus_login
        self._refetch_scheduled = False
        self._badge_cb = None                      # set by app: callable(unread_total)
        self._build()
        self.refresh()
        self._start_event_loop()

    # ── public API used by app.py ────────────────────────────────────────

    def get_label(self) -> str:
        return "Comms"

    def stop(self) -> None:
        self._stopped = True

    def focus_login(self, login: str) -> None:
        """Select the operator↔login conversation (or the login's newest pair)."""
        self._pending_focus = login
        self._apply_pending_focus()

    # ── layout ───────────────────────────────────────────────────────────

    def _build(self):
        self.header = Gtk.Box(spacing=8)
        self.header.set_border_width(6)
        self.header_label = Gtk.Label(xalign=0)
        self.header_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.header.pack_start(self.header_label, True, True, 0)
        self.live_label = Gtk.Label(label="● " + _("live"))
        self.live_label.get_style_context().add_class("dim-label")
        self.header.pack_end(self.live_label, False, False, 0)
        btn_refresh = Gtk.Button(label=_("Refresh"))
        btn_refresh.connect("clicked", lambda _b: self.refresh())
        self.header.pack_end(btn_refresh, False, False, 0)
        self.pack_start(self.header, False, False, 0)

        outer = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        inner = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        outer.pack1(self._build_left(), resize=False, shrink=False)
        outer.pack2(inner, resize=True, shrink=False)
        inner.pack1(self._build_center(), resize=True, shrink=False)
        inner.pack2(self._build_right(), resize=False, shrink=False)
        outer.set_position(280)
        self._inner_paned = inner
        self.pack_start(outer, True, True, 0)
        self.show_all()
        GLib.idle_add(lambda: inner.set_position(max(400, inner.get_allocated_width() - 300)) or False)

    def _build_left(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.set_border_width(4)
        self.search = Gtk.SearchEntry()
        self.search.set_placeholder_text(_("search agent or text"))
        self.search.connect("search-changed", lambda _e: self._render_conversations())
        box.pack_start(self.search, False, False, 0)
        self.conv_list = Gtk.ListBox()
        self.conv_list.get_style_context().add_class("comms-list")
        self.conv_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.conv_list.connect("row-selected", self._on_conv_selected)
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sw.add(self.conv_list)
        box.pack_start(sw, True, True, 0)
        return box

    def _build_center(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.set_border_width(4)
        top = Gtk.Box(spacing=6)
        self.thread_title = Gtk.Label(xalign=0)
        self.thread_title.set_ellipsize(Pango.EllipsizeMode.END)
        top.pack_start(self.thread_title, True, True, 0)
        self.history_toggle = Gtk.CheckButton(label=_("all history"))
        self.history_toggle.set_tooltip_text(_("Default: since the agent's current session started (what btmsg history shows)"))
        self.history_toggle.connect("toggled", self._on_history_toggle)
        top.pack_end(self.history_toggle, False, False, 0)
        box.pack_start(top, False, False, 0)
        self.thread_sub = Gtk.Label(xalign=0)
        self.thread_sub.get_style_context().add_class("dim-label")
        self.thread_sub.set_ellipsize(Pango.EllipsizeMode.END)
        box.pack_start(self.thread_sub, False, False, 0)

        self.msg_list = Gtk.ListBox()
        self.msg_list.get_style_context().add_class("comms-thread")
        self.msg_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.msg_list.connect("row-selected", self._on_msg_selected)
        self.msg_scroll = Gtk.ScrolledWindow()
        self.msg_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.msg_scroll.add(self.msg_list)
        # Szerokość dymków idzie za szerokością wątku (ZAD-043).
        self._bubble_lines = []
        self._bubble_margin = 0
        self.msg_scroll.connect("size-allocate", self._on_thread_allocated)
        box.pack_start(self.msg_scroll, True, True, 0)

        self.reply_hint = Gtk.Label(xalign=0)
        self.reply_hint.get_style_context().add_class("dim-label")
        self.reply_hint.set_ellipsize(Pango.EllipsizeMode.END)
        box.pack_start(self.reply_hint, False, False, 0)

        compose = Gtk.Box(spacing=4)
        self.compose = Gtk.TextView()
        self.compose.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.compose.set_accepts_tab(False)
        self.compose.connect("key-press-event", self._on_compose_key)
        csw = Gtk.ScrolledWindow()
        csw.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        csw.set_min_content_height(48)
        csw.add(self.compose)
        compose.pack_start(csw, True, True, 0)
        btn_send = Gtk.Button(label=_("Send"))
        btn_send.set_tooltip_text(_("Enter sends, Ctrl+Enter inserts a newline"))
        btn_send.connect("clicked", lambda _b: self._send())
        compose.pack_start(btn_send, False, False, 0)
        box.pack_start(compose, False, False, 0)

        actions = Gtk.Box(spacing=4)
        for label, tip, cb in (
            (_("↩ Reply"), _("Reply to the selected message"), self._act_reply),
            (_("⟲ Retract"), _("Retract the selected message of yours (supersedes)"), self._act_retract),
            (_("🔔 Wybudź"), _("Wstrzyknij [COMMS] w zakładce agenta teraz (omija strażnika pisania)"), self._act_nudge),
            (_("📣 Group"), _("Broadcast to the selected agent's group channel"), self._act_broadcast),
        ):
            b = Gtk.Button(label=label)
            b.set_tooltip_text(tip)
            b.connect("clicked", cb)
            actions.pack_start(b, False, False, 0)
        box.pack_start(actions, False, False, 0)
        return box

    def _build_right(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_border_width(6)
        # R66 (ZAD-038): avatar 48 px obok nazwy agenta.
        card_head = Gtk.Box(spacing=8)
        box.get_style_context().add_class("comms-card")
        self.card_avatar = Gtk.Box()
        card_head.pack_start(self.card_avatar, False, False, 0)
        self.card_title = Gtk.Label(xalign=0)
        self.card_title.set_ellipsize(Pango.EllipsizeMode.END)
        card_head.pack_start(self.card_title, True, True, 0)
        box.pack_start(card_head, False, False, 0)
        self.card_body = Gtk.Label(xalign=0, yalign=0)
        self.card_body.set_line_wrap(True)
        self.card_body.set_selectable(True)
        box.pack_start(self.card_body, False, False, 0)
        box.pack_start(Gtk.Separator(), False, False, 2)
        lbl = Gtk.Label(label=_("Recent events"), xalign=0)
        lbl.get_style_context().add_class("dim-label")
        box.pack_start(lbl, False, False, 0)
        self.card_events = Gtk.Label(xalign=0, yalign=0)
        self.card_events.set_line_wrap(True)
        self.card_events.set_selectable(True)
        esw = Gtk.ScrolledWindow()
        esw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        esw.add(self.card_events)
        box.pack_start(esw, True, True, 0)
        grid = Gtk.Grid(column_spacing=4, row_spacing=4)
        for i, (label, cb) in enumerate((
            (_("Open terminal"), self._act_open_terminal),
            (_("Mute 30 min"), self._act_mute),
            (_("Unmute"), self._act_unmute),
            (_("Reset token"), self._act_reset_token),
            (_("Ustaw avatar…"), self._act_avatar_set),
            (_("Usuń avatar"), self._act_avatar_delete),
        )):
            b = Gtk.Button(label=label)
            b.connect("clicked", cb)
            grid.attach(b, i % 2, i // 2, 1, 1)
        box.pack_start(grid, False, False, 0)
        return box

    # ── data fetching ────────────────────────────────────────────────────

    def _client(self):
        return admin_client(self.app)

    def _async(self, fn, on_done):
        def _run():
            try:
                res = fn()
            except Exception as exc:  # noqa: BLE001
                GLib.idle_add(self._on_error, exc)
                return
            GLib.idle_add(on_done, res)
        threading.Thread(target=_run, name="comms-view", daemon=True).start()

    def _check_hub_version(self, client) -> None:
        """Porównanie wersji hubu i klienta — ostrzega, nie blokuje (R64 p. 8)."""
        if getattr(self, "_hub_version_checked", False):
            return
        self._hub_version_checked = True

        def _run():
            warning = None
            try:
                info = client.version()
            except CommsClientError:
                info = {}
            if info:
                if str(info.get("app") or "") and str(info["app"]) != APP_VERSION:
                    warning = f"hub {info['app']} ≠ klient {APP_VERSION} — zaktualizuj hub"
            else:
                warning = f"hub bez /api/version (starszy niż {APP_VERSION}) — zaktualizuj hub"
            GLib.idle_add(self._set_version_warning, warning)

        threading.Thread(target=_run, name="comms-version", daemon=True).start()

    def _set_version_warning(self, warning) -> bool:
        self._hub_version_warning = warning
        return False

    def _on_error(self, exc) -> bool:
        self._last_error = self._explain(exc)
        self.header_label.set_markup(self._header_markup(connected=False))
        self.live_label.set_text("○ " + _("offline"))
        self._render_conversations()
        return False

    @staticmethod
    def _explain(exc) -> str:
        """Błąd połączenia jednym zdaniem po polsku (R64 / ZAD-037 p. 9).

        „Comms puste, żadnych rozmów” nie mówiło, czy hub milczy, czy token
        jest zły — teraz nagłówek mówi to wprost.
        """
        status = getattr(exc, "status", None)
        text = str(exc)[:120]
        if status == 401:
            return "401 — zły token administratora"
        if status == 403:
            return "403 — hub odmówił dostępu temu kontu"
        if status == 404:
            return "404 — hub nie zna tego zasobu (starsza wersja?)"
        if status == 0 or "cannot reach" in text:
            return "hub nieosiągalny (timeout albo zły adres)"
        return text

    def _header_markup(self, connected: bool, online: int = 0) -> str:
        """Nagłówek: tryb, adres hubu, login, stan połączenia, ostatni błąd."""
        from bterminal.comms.identity import comms_options

        try:
            opts = comms_options()
        except Exception:
            opts = {}
        mode = (opts or {}).get("mode") or "?"
        mode_label = {"server": "hub", "client": "klient"}.get(mode, mode)
        url = client_url() or "(brak adresu)"
        who = (opts or {}).get("login") or OPERATOR_LOGIN
        state = _("połączono") if connected else _("brak połączenia")
        bits = [f"<b>Comms</b>", _esc(f"{mode_label} · {url} · {who} · {state}")]
        if connected:
            bits.append(_esc(f"{online} obecnych"))
        elif getattr(self, "_last_error", None):
            bits.append("<span foreground='#e07070'>" + _esc(self._last_error) + "</span>")
        if getattr(self, "_hub_version_warning", None):
            bits.append("<span foreground='#e0a03a'>" + _esc(self._hub_version_warning) + "</span>")
        return "  ·  ".join(bits)

    def refresh(self):
        c = self._client()
        if c is None:
            self._last_error = "brak tokenu administratora w options.json (Plik → Opcje → Comms)"
            self.header_label.set_markup(self._header_markup(connected=False))
            self._render_conversations()
            return
        self._check_hub_version(c)

        def fetch():
            agents = c.admin("GET", "/api/admin/agents")
            groups = c.admin("GET", "/api/admin/groups")
            feed = c.admin("GET", "/api/admin/feed?limit=1000")
            chans = {}
            for g in groups:
                if g["name"] == "operators":
                    continue
                try:
                    chans[g["name"]] = c.admin("GET", f"/api/admin/channel/{g['name']}?limit=200")
                except CommsClientError:
                    chans[g["name"]] = []
            named = {}
            try:
                for n in c.admin("GET", "/api/admin/channels") or []:
                    named[n["name"]] = n
                    try:
                        chans["#" + n["name"]] = c.admin("GET", f"/api/admin/channel/%23{n['name']}?limit=200")
                    except CommsClientError:
                        chans["#" + n["name"]] = []
            except CommsClientError:
                pass  # older hub without named channels
            events = c.admin("GET", f"/api/admin/events?since={max(0, self._last_event_id)}")
            return agents, groups, feed, chans, events, named
        self._async(fetch, self._apply_snapshot)

    def _apply_snapshot(self, res) -> bool:
        agents, groups, feed, chans, events, named = res
        self._agents = {a["login"]: a for a in agents}
        self._groups = groups
        self._messages = feed
        self._channels = chans
        self._named_meta = named
        if events and events.get("events"):
            for event in events["events"]:
                if event.get("kind") == "avatar":
                    self._forget_avatar(event.get("login") or "")
            self._events.extend(events["events"])
            self._events = self._events[-500:]
            self._last_event_id = events["last_id"]
        elif events:
            self._last_event_id = max(self._last_event_id, events.get("last_id", 0))
        online = sum(1 for a in agents if a.get("status") not in ("offline", "stopped"))
        self._last_error = None
        self.header_label.set_markup(self._header_markup(connected=True, online=online))
        self.live_label.set_text("● " + _("live"))
        self._render_conversations()
        self._apply_pending_focus()
        self._render_thread()
        self._render_card()
        self._update_badge()
        return False

    def _schedule_refetch(self):
        if self._refetch_scheduled:
            return
        self._refetch_scheduled = True

        def _go():
            self._refetch_scheduled = False
            self.refresh()
            return False
        GLib.timeout_add(400, _go)

    def _start_event_loop(self):
        def _loop():
            while not self._stopped:
                # Long-poll waits up to 20 s server-side → client timeout must be longer.
                c = admin_client(self.app, timeout=35.0)
                if c is None:
                    time.sleep(3)
                    continue
                try:
                    res = c.admin("GET", f"/api/admin/events?since={self._last_event_id}&wait=20")
                except Exception:
                    GLib.idle_add(lambda: self.live_label.set_text("○ " + _("reconnecting…")) or False)
                    time.sleep(3)
                    continue
                if self._stopped:
                    break
                if res and res.get("events"):
                    GLib.idle_add(self._on_events, res)
        threading.Thread(target=_loop, name="comms-events", daemon=True).start()

    def _on_events(self, res) -> bool:
        self._events.extend(res["events"])
        self._events = self._events[-500:]
        self._last_event_id = res["last_id"]
        self._schedule_refetch()
        return False

    # ── conversations (left) ─────────────────────────────────────────────

    def _pairs(self) -> dict[tuple, list[dict]]:
        pairs: dict[tuple, list[dict]] = {}
        for m in self._messages:
            key = tuple(sorted((m["from_login"], m["to_login"])))
            pairs.setdefault(key, []).append(m)
        return pairs

    def _attention(self) -> list[tuple[str, str, str]]:
        """[(login, reason, kind)] — kind: 'stuck' | 'ignored' | 'denied'"""
        out = []
        now = time.time()
        seen = set()
        for m in self._messages:
            if m.get("read_at"):
                continue
            age = now - _parse_ts(m["created_at"])
            to = m["to_login"]
            if to == OPERATOR_LOGIN or to in seen:
                continue
            if not m.get("notified_at") and age > ATTENTION_NOT_INJECTED_SEC:
                out.append((to, _("⏳ accepted, never injected · sent {t}").format(t=_ago(m["created_at"])), "stuck"))
                seen.add(to)
            elif m.get("notified_at") and now - _parse_ts(m["notified_at"]) > ATTENTION_NOT_READ_SEC:
                out.append((to, _("👀 injected, still unread · injected {t}").format(t=_ago(m["notified_at"])), "ignored"))
                seen.add(to)
        for e in reversed(self._events[-100:]):
            if e["kind"] == "send_denied" and e["login"] not in seen and now - _parse_ts(e["ts"]) < 3600:
                out.append((e["login"], "⛔ 403 " + _esc(e["data"].get("detail", ""))[:60], "denied"))
                seen.add(e["login"])
        return out

    def _render_conversations(self):
        q = (self.search.get_text() or "").strip().lower()
        for child in list(self.conv_list.get_children()):
            self.conv_list.remove(child)
        selected_key = self._selected

        def header(text):
            row = Gtk.ListBoxRow()
            row.set_selectable(False)
            row.set_activatable(False)
            lbl = Gtk.Label(xalign=0)
            lbl.set_markup(f"<span size='small' weight='bold' alpha='60%'>{_esc(text)}</span>")
            lbl.set_margin_top(6)
            lbl.set_margin_start(4)
            row.add(lbl)
            self.conv_list.add(row)

        def add_row(key, title, subtitle, unread=0, dot="", emphasis=False, avatar_login=None):
            if q and q not in title.lower() and q not in subtitle.lower():
                return
            row = Gtk.ListBoxRow()
            row.key = key
            # R66 (ZAD-038): avatar z kółkiem stanu w rogu, jak w komunikatorze.
            line = Gtk.Box(spacing=6)
            if avatar_login:
                line.pack_start(self._avatar_image(avatar_login, 32), False, False, 0)
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            box.set_margin_start(4)
            box.set_margin_end(4)
            top = Gtk.Box(spacing=4)
            t = Gtk.Label(xalign=0)
            t.set_ellipsize(Pango.EllipsizeMode.END)
            t.set_markup(f"{dot} <b>{_esc(title)}</b>" if emphasis else f"{dot} {_esc(title)}")
            top.pack_start(t, True, True, 0)
            if unread:
                b = Gtk.Label()
                b.set_markup(f"<span weight='bold' foreground='#e0a03a'> {unread} </span>")
                top.pack_end(b, False, False, 0)
            box.pack_start(top, False, False, 0)
            s = Gtk.Label(xalign=0)
            s.set_ellipsize(Pango.EllipsizeMode.END)
            s.set_markup(f"<span size='small' alpha='65%'>{_esc(subtitle)}</span>")
            box.pack_start(s, False, False, 0)
            line.pack_start(box, True, True, 0)
            row.add(line)
            self.conv_list.add(row)
            if key == selected_key:
                self.conv_list.select_row(row)

        def dot_for(login):
            """Kółko obecności jako markup Pango.

            R64 (ZAD-037): emoji renderowały się różnie zależnie od czcionki
            (stąd „białe kółka” w zgłoszeniu) i mieszały stan przejściowy
            z gotowością. Teraz kolor jest jeden, z jednego słownika.
            """
            a = self._agents.get(login, {})
            return presence.status_markup(a.get("status", "offline"))

        attention = self._attention()
        if attention:
            header(_("NEEDS ATTENTION"))
            for login, reason, kind in attention:
                add_row(("dm", OPERATOR_LOGIN, login), login, reason, emphasis=True,
                        avatar_login=login)

        pairs = self._pairs()
        header(_("CONVERSATIONS"))
        ordered = sorted(pairs.items(), key=lambda kv: kv[1][-1]["created_at"], reverse=True)
        for key, msgs in ordered:
            last = msgs[-1]
            unread = sum(1 for m in msgs if m["read_at"] is None and m["to_login"] != OPERATOR_LOGIN)
            title = " ↔ ".join(key)
            sub = f"{last['from_login']}: {last['content'].replace(chr(10), ' ')[:60]} · {_ago(last['created_at'])}"
            other = key[1] if key[0] == OPERATOR_LOGIN else key[0]
            add_row(("dm",) + key, title, sub, unread=unread, avatar_login=other)
        # agents without any conversation yet → operator can start one
        talked = {l for k in pairs for l in k}
        for login, a in sorted(self._agents.items()):
            if login == OPERATOR_LOGIN or login in talked:
                continue
            if a.get("status") in ("offline", "stopped"):
                continue
            add_row(("dm", OPERATOR_LOGIN, login), login,
                    _("{role} · no messages yet").format(role=a.get("role", "")),
                    avatar_login=login)

        if self._channels:
            header(_("CHANNELS"))
            for gname, msgs in sorted(self._channels.items()):
                last = msgs[-1] if msgs else None
                if gname.startswith("#"):
                    meta = self._named_meta.get(gname[1:], {})
                    sub = (f"{last['from_login']}: {last['content'][:50]} · {_ago(last['created_at'])}" if last
                           else (meta.get("description") or _("empty")))
                    add_row(("chan", gname), gname, sub)
                    continue
                members = next((g.get("members", 0) for g in self._groups if g["name"] == gname), 0)
                sub = (f"{last['from_login']}: {last['content'][:50]} · {_ago(last['created_at'])}" if last
                       else _("{n} member(s) · empty").format(n=members))
                add_row(("chan", gname), f"#{gname}", sub)

        offline = [l for l, a in sorted(self._agents.items())
                   if l != OPERATOR_LOGIN and a.get("status") in ("offline", "stopped") and l not in talked]
        if offline:
            header(_("OFFLINE"))
            for login in offline:
                a = self._agents[login]
                sub = _("last seen {t}").format(t=_ago(a.get("last_seen")))
                age = a.get("last_seen_age")
                if age is not None:
                    sub = f"{sub} · brak sygnału od {presence.humanize_age(age)}"
                add_row(("dm", OPERATOR_LOGIN, login), login, sub, avatar_login=login)

        # R64 (ZAD-037 p. 9): pusta lista przy błędzie połączenia pokazuje ten
        # błąd, a nie pustkę — użytkownik widział „comms puste” i nic więcej.
        if not self.conv_list.get_children():
            row = Gtk.ListBoxRow()
            row.set_selectable(False)
            lbl = Gtk.Label(xalign=0)
            lbl.set_line_wrap(True)
            if self._last_error:
                lbl.set_markup("<span foreground='#e07070'>" + _esc(self._last_error) + "</span>\n"
                               + _esc(_("Sprawdź adres hubu i token w Plik → Opcje → Comms.")))
            else:
                lbl.set_markup(_esc(_("Brak rozmów i kanałów. Hub odpowiada — nikt jeszcze nic nie napisał.")))
            lbl.set_margin_start(8)
            lbl.set_margin_top(8)
            row.add(lbl)
            self.conv_list.add(row)
        self.conv_list.show_all()

    def _apply_pending_focus(self):
        if not self._pending_focus or not self._agents:
            return
        login = self._pending_focus
        self._pending_focus = None
        # Nazwa z „#” wskazuje kanał, a nie agenta — inaczej „#zadania”
        # otwierało pustą rozmowę „operator ↔ #zadania” (ZAD-038).
        if str(login).startswith("#"):
            for row in self.conv_list.get_children():
                key = getattr(row, "key", None)
                if key and key[0] == "chan" and key[1].lstrip("#") == login.lstrip("#"):
                    self.conv_list.select_row(row)
                    return
            self._selected = ("chan", login)
            self._render_thread()
            self._render_card()
            return
        for row in self.conv_list.get_children():
            key = getattr(row, "key", None)
            if key and key[0] == "dm" and login in key[1:]:
                self.conv_list.select_row(row)
                return
        self._selected = ("dm", OPERATOR_LOGIN, login)
        self._render_thread()
        self._render_card()

    def _on_conv_selected(self, _list, row):
        if row is None or not hasattr(row, "key"):
            return
        if self._selected != row.key:
            self._selected = row.key
            self._selected_msg = None
            self.reply_hint.set_text("")
            self._render_thread()
            self._render_card()

    # ── thread (center) ──────────────────────────────────────────────────

    def _other_login(self) -> str | None:
        if not self._selected or self._selected[0] != "dm":
            return None
        a, b = self._selected[1], self._selected[2]
        if a == OPERATOR_LOGIN:
            return b
        if b == OPERATOR_LOGIN:
            return a
        return b

    def _session_start_for(self, login) -> float:
        for e in reversed(self._events):
            if e["kind"] == "session_start" and e["login"] == login:
                return _parse_ts(e["ts"])
        return 0.0

    def _thread_messages(self) -> list[dict]:
        if not self._selected:
            return []
        if self._selected[0] == "chan":
            return list(self._channels.get(self._selected[1], []))
        a, b = self._selected[1], self._selected[2]
        msgs = [m for m in self._messages if {m["from_login"], m["to_login"]} == {a, b}]
        if not self._show_all_history:
            other = self._other_login()
            since = self._session_start_for(other) if other else 0.0
            if since:
                msgs = [m for m in msgs if _parse_ts(m["created_at"]) >= since]
        return msgs

    def _delivery_line(self, m: dict) -> str:
        if m["to_login"] == OPERATOR_LOGIN:
            return _("✓ hub {t}").format(t=_hhmm(m["created_at"]))
        parts = [_("✓ hub {t}").format(t=_hhmm(m["created_at"]))]
        if m.get("notified_at"):
            parts.append(_("✓ terminal {t}").format(t=_hhmm(m["notified_at"])))
        else:
            parts.append(_("⏳ terminal"))
        if m.get("read_at"):
            parts.append(_("✓ inbox {t}").format(t=_hhmm(m["read_at"])))
        elif m.get("notified_at"):
            parts.append(_("⏳ inbox — unread for {t}").format(t=_ago(m["notified_at"])))
        replied = any(x.get("reply_to") == m["id"] for x in self._messages)
        if replied:
            parts.append(_("↩ replied"))
        return "  ".join(parts)

    def _render_thread(self):
        self._bubble_lines = []
        for child in list(self.msg_list.get_children()):
            self.msg_list.remove(child)
        if not self._selected:
            self.thread_title.set_markup("<b>" + _esc(_("Pick a conversation")) + "</b>")
            self.thread_sub.set_text("")
            return
        msgs = self._thread_messages()
        superseded = {m["supersedes"] for m in msgs if m.get("supersedes")}
        by_id = {m["id"]: m for m in msgs}
        if self._selected[0] == "chan":
            gname = self._selected[1]
            if gname.startswith("#"):
                meta = self._named_meta.get(gname[1:], {})
                self.thread_title.set_markup(f"<b>{_esc(gname)}</b>")
                self.thread_sub.set_text(_("channel · read: {r} · write: {w} · wake: {k}").format(
                    r=meta.get("read_groups") or "—", w=meta.get("write_groups") or "—",
                    k=meta.get("wake_groups") or "—"))
            else:
                self.thread_title.set_markup(f"<b>#{_esc(gname)}</b>")
                members = [l for l, a in self._agents.items() if a.get("group_name") == gname]
                self.thread_sub.set_text(_("group channel · members: {m}").format(m=", ".join(sorted(members)) or "—"))
        else:
            a, b = self._selected[1], self._selected[2]
            self.thread_title.set_markup(f"<b>{_esc(a)} ↔ {_esc(b)}</b>")
            other = self._other_login()
            ag = self._agents.get(other, {})
            self.thread_sub.set_text(
                _("{role} · group {g} · {host} · {n} messages").format(
                    role=ag.get("role", "?"), g=ag.get("group_name", "?"), host=ag.get("host") or "?", n=len(msgs)))
        left_party = None
        if self._selected[0] == "dm":
            a, b = self._selected[1], self._selected[2]
            left_party = a if a != OPERATOR_LOGIN else b  # agent po lewej, operator po prawej
        prev_from = None
        prev_day = None
        # R66 (ZAD-038): układ jak w komunikatorze — cudze po lewej z avatarem,
        # własne po prawej na żółto, nagłówek drobny i szary, dni oddzielone.
        if self._show_all_history is False and msgs:
            self.msg_list.add(self._day_separator(_("Wcześniejsze rozmowy"), clickable=True))
        for m in msgs:
            day = (m.get("created_at") or "")[:10]
            if day and day != prev_day:
                if prev_day is not None:
                    self.msg_list.add(self._day_separator(_day_label(day)))
                prev_day = day
            is_right = m["from_login"] == OPERATOR_LOGIN if self._selected[0] == "chan" \
                else (self._selected[0] == "dm" and m["from_login"] != left_party)
            same_sender = m["from_login"] == prev_from
            row = Gtk.ListBoxRow()
            row.msg = m
            row.set_selectable(True)
            self.msg_list.add(self._message_row(row, m, is_right, same_sender, by_id, superseded))
            prev_from = m["from_login"]
        self.msg_list.show_all()
        GLib.idle_add(self._scroll_bottom)

    # ─── szerokość dymków (ZAD-043) ────────────────────────────────────────

    def bubble_margin(self) -> int:
        """Margines wyznaczający sufit szerokości dymka dla bieżącego okna."""
        if not self._bubble_margin:
            self._bubble_margin = bubble_side_margin(
                self.msg_scroll.get_allocated_width())
        return self._bubble_margin

    @staticmethod
    def _apply_bubble_margin_to(line, is_right: bool, margin: int) -> None:
        line.set_margin_start(margin if is_right else BUBBLE_EDGE_PX)
        line.set_margin_end(BUBBLE_EDGE_PX if is_right else margin)

    def _on_thread_allocated(self, _widget, allocation) -> None:
        margin = bubble_side_margin(allocation.width)
        if margin == self._bubble_margin:
            return
        self._bubble_margin = margin
        # Poza samym rozkładaniem widżetów — zmiana marginesu w trakcie
        # size-allocate wymusiłaby kolejny przebieg w tym samym cyklu.
        GLib.idle_add(self._apply_bubble_margin, margin)

    def _apply_bubble_margin(self, margin: int) -> bool:
        for line, is_right in self._bubble_lines:
            self._apply_bubble_margin_to(line, is_right, margin)
        return False

    def apply_font(self) -> None:
        """Czcionka okna rozmowy z `options.json` — działa od razu po zapisie Opcji."""
        from bterminal.comms.identity import comms_font_css

        try:
            provider = Gtk.CssProvider()
            provider.load_from_data(comms_font_css().encode("utf-8"))
        except Exception:
            return
        screen = Gdk.Screen.get_default()
        if screen is None:
            return
        if self._font_provider is not None:
            Gtk.StyleContext.remove_provider_for_screen(screen, self._font_provider)
        Gtk.StyleContext.add_provider_for_screen(
            screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)
        self._font_provider = provider

    def _day_separator(self, text: str, clickable: bool = False) -> Gtk.ListBoxRow:
        """Poziomy separator dnia; „Wcześniejsze rozmowy” doczytuje historię."""
        row = Gtk.ListBoxRow()
        row.set_selectable(False)
        box = Gtk.Box(spacing=8)
        box.get_style_context().add_class("comms-day-sep")
        box.set_margin_top(10)
        box.set_margin_bottom(4)
        label = Gtk.Label()
        label.set_markup(f"<span size='small' alpha='60%'>{_esc(text)}</span>")
        if clickable:
            btn = Gtk.Button()
            btn.set_relief(Gtk.ReliefStyle.NONE)
            btn.add(label)
            btn.connect("clicked", self._on_load_history)
            btn.set_tooltip_text(_("Pokaż całą historię rozmowy"))
            box.set_center_widget(btn)
        else:
            box.set_center_widget(label)
        row.add(box)
        return row

    def _on_load_history(self, _btn) -> None:
        self._show_all_history = True
        if getattr(self, "_history_check", None) is not None:
            self._history_check.set_active(True)
        self._render_thread()

    def _avatar_image(self, login: str, size: int = 32, with_dot: bool = True) -> Gtk.Widget:
        """Avatar agenta z kółkiem stanu w prawym dolnym rogu (jak w GG)."""
        from bterminal.comms import avatars

        pb = avatars.pixbuf(login, size, self._avatar_bytes(login))
        image = Gtk.Image.new_from_pixbuf(pb) if pb is not None else Gtk.Label(label=login[:2])
        image.set_valign(Gtk.Align.START)
        if not with_dot:
            return image
        overlay = Gtk.Overlay()
        overlay.add(image)
        status = (self._agents.get(login, {}) or {}).get("status", "offline")
        dot = Gtk.Label()
        dot.set_markup(presence.status_markup(status, size="small"))
        dot.set_halign(Gtk.Align.END)
        dot.set_valign(Gtk.Align.END)
        dot.get_style_context().add_class(f"comms-presence-{status}")
        dot.set_tooltip_text(presence.status_sentence(
            status, (self._agents.get(login, {}) or {}).get("status_note", ""),
            (self._agents.get(login, {}) or {}).get("last_seen_age")))
        overlay.add_overlay(dot)
        overlay.set_valign(Gtk.Align.START)
        return overlay

    def _avatar_bytes(self, login: str) -> bytes | None:
        """Avatar z hubu (z cache tego widoku) albo None → identikon."""
        cached = self._avatar_cache.get(login)
        if cached is not None:
            return cached or None
        client = self._client()
        data = None
        if client is not None:
            try:
                data = client.avatar(login)
            except Exception:
                data = None
        self._avatar_cache[login] = data or b""
        return data

    def _message_row(self, row: Gtk.ListBoxRow, m: dict, is_right: bool, same_sender: bool,
                     by_id: dict, superseded: set) -> Gtk.ListBoxRow:
        """Jeden dymek: avatar (po lewej), nagłówek, treść, stan dostarczenia."""
        line = Gtk.Box(spacing=6)
        line.set_margin_top(2 if same_sender else 8)
        # Wolne miejsce po przeciwnej stronie wyznacza sufit szerokości dymka
        # (ZAD-043) — wcześniej stałe 60 px i 60 znaków tekstu.
        self._apply_bubble_margin_to(line, is_right, self.bubble_margin())
        self._bubble_lines.append((line, is_right))

        if not is_right:
            if same_sender:
                spacer = Gtk.Box()
                spacer.set_size_request(32, 1)
                line.pack_start(spacer, False, False, 0)
            else:
                line.pack_start(self._avatar_image(m["from_login"]), False, False, 0)

        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        column.set_halign(Gtk.Align.END if is_right else Gtk.Align.START)

        if not same_sender or m.get("reply_to") or m.get("supersedes"):
            head = Gtk.Label(xalign=1.0 if is_right else 0)
            head.get_style_context().add_class("comms-msg-head")
            bits = []
            if not is_right:
                color = avatars_sender_color(m["from_login"])
                bits.append(f"<b><span foreground='{color}'>{_esc(m['from_login'])}</span></b>")
            bits.append(_hhmm(m["created_at"]))
            if m.get("reply_to") and m["reply_to"] in by_id:
                bits.append("↪ " + _esc(by_id[m["reply_to"]]["content"][:40]))
            if m.get("supersedes"):
                bits.append(_("replaces {t}").format(
                    t=_hhmm(by_id.get(m["supersedes"], {}).get("created_at"))))
            head.set_markup("<span size='small' alpha='65%'>" + " ".join(bits) + "</span>")
            head.set_ellipsize(Pango.EllipsizeMode.END)
            column.pack_start(head, False, False, 0)

        body = Gtk.Label(xalign=1.0 if is_right else 0)
        body.set_line_wrap(True)
        body.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        body.set_selectable(True)
        content = _highlight(m["content"])
        if m["id"] in superseded:
            body.set_markup(f"<s><span alpha='55%'>{content}</span></s>  "
                            f"<span size='small' alpha='55%'>{_esc(_('RETRACTED'))}</span>")
        else:
            body.set_markup(content)
        bubble = Gtk.EventBox()
        bubble.get_style_context().add_class("comms-msg-right" if is_right else "comms-msg-left")
        bubble.add(body)
        column.pack_start(bubble, False, False, 0)

        if self._selected[0] == "dm":
            dl = Gtk.Label(xalign=1.0 if is_right else 0)
            dl.get_style_context().add_class("comms-msg-head")
            unread_pending = m["to_login"] != OPERATOR_LOGIN and m["read_at"] is None
            color = "#e0a03a" if unread_pending else None
            text = _esc(self._delivery_line(m))
            dl.set_markup(f"<span size='x-small' foreground='{color}'>{text}</span>" if color
                          else f"<span size='x-small' alpha='60%'>{text}</span>")
            column.pack_start(dl, False, False, 0)

        line.pack_start(column, False, False, 0)
        row.add(line)
        return row

    def _scroll_bottom(self) -> bool:
        adj = self.msg_scroll.get_vadjustment()
        adj.set_value(adj.get_upper() - adj.get_page_size())
        return False

    def _on_msg_selected(self, _list, row):
        self._selected_msg = getattr(row, "msg", None) if row else None

    def _on_history_toggle(self, chk):
        self._show_all_history = chk.get_active()
        self._render_thread()

    # ── agent card (right) ───────────────────────────────────────────────

    def _render_card(self):
        login = self._other_login()
        if not login:
            # Kanał nie jest agentem — bez avatara (identikon z „#zadania”
            # wyglądał jak kolejny rozmówca).
            for child in list(self.card_avatar.get_children()):
                self.card_avatar.remove(child)
            if self._selected and self._selected[0] == "chan":
                name = self._selected[1]
                if name.startswith("#"):
                    meta = self._named_meta.get(name[1:], {})
                    self.card_title.set_markup(f"<b>{_esc(name)}</b>")
                    self.card_body.set_text(
                        (meta.get("description") or "") + "\n"
                        + _("Named channel. Posts need a [ZAD-nnn] tag unless disabled for this channel. "
                            "Send as operator with the compose box."))
                else:
                    self.card_title.set_markup(f"<b>#{_esc(name)}</b>")
                    self.card_body.set_text(_("Group channel. Use 📣 Group to broadcast as operator."))
            else:
                self.card_title.set_text("")
                self.card_body.set_text("")
            self.card_events.set_text("")
            return
        a = self._agents.get(login, {})
        self.card_title.set_markup(f"<b>{_esc(login)}</b>  <span alpha='65%'>{_esc(a.get('role', ''))} · {_esc(a.get('group_name', ''))}</span>")
        for child in list(self.card_avatar.get_children()):
            self.card_avatar.remove(child)
        self.card_avatar.pack_start(self._avatar_image(login, 48), False, False, 0)
        self.card_avatar.show_all()
        peers = [l for l in self._agents if l != login and self._can(login, l)]
        muted = a.get("muted_until") and _parse_ts(a["muted_until"]) > time.time()
        lines = [
            # Stan słownie, tą samą frazą co w pasku i w `who` (ZAD-037).
            presence.status_sentence(a.get("status") or "offline", a.get("status_note") or "",
                                     a.get("last_seen_age")),
            _("host: {h}").format(h=a.get("host") or "?"),
            _("last seen: {t}").format(t=_ago(a.get("last_seen")) or "—"),
            _("muted until: {t}").format(t=_hhmm(a["muted_until"])) if muted else _("not muted"),
            _("unread from hub view: {n}").format(n=a.get("unread", 0)),
            "",
            _("can message: {p}").format(p=", ".join(sorted(peers)) or "—"),
        ]
        if a.get("description"):
            lines.insert(0, a["description"])
        self.card_body.set_text("\n".join(lines))
        ev_lines = []
        for e in reversed(self._events):
            if e["login"] != login and e["data"].get("to") != login:
                continue
            ev_lines.append(f"{_hhmm(e['ts'])} {self._event_text(e)}")
            if len(ev_lines) >= 15:
                break
        self.card_events.set_text("\n".join(ev_lines) or _("(no events yet)"))

    def _can(self, frm: str, to: str) -> bool:
        # Mirror of db._can_send_conn using the loaded groups/ACL is not available here;
        # keep it simple: same group or operator, explicit ACL is shown by the hub in `who`.
        if OPERATOR_LOGIN in (frm, to):
            return True
        return self._agents.get(frm, {}).get("group_name") == self._agents.get(to, {}).get("group_name")

    @staticmethod
    def _event_text(e: dict) -> str:
        k, d = e["kind"], e.get("data", {})
        if k == "message":
            return f"→ {d.get('to')}: {d.get('preview', '')[:50]}"
        if k == "channel":
            return f"#{d.get('channel') or d.get('group')}: {d.get('preview', '')[:50]}"
        if k == "read":
            return _("read {n} message(s)").format(n=d.get("count", 0))
        if k == "notified":
            return _("[COMMS] injected ({n})").format(n=len(d.get("ids", [])))
        if k == "register":
            return _("registered (new)") if d.get("created") else _("re-registered")
        if k == "session_start":
            return _("session started on {h}").format(h=d.get("host") or "?")
        if k == "session_end":
            return _("session ended")
        if k == "send_denied":
            return "⛔ " + str(d.get("detail", ""))[:60]
        if k == "status":
            return _("status {s}").format(s=d.get("status"))
        if k == "mute":
            return _("muted until {t}").format(t=_hhmm(d.get("until"))) if d.get("until") else _("unmuted")
        if k == "nudge":
            return _("nudged by operator")
        return k

    # ── actions ──────────────────────────────────────────────────────────

    def _compose_text(self) -> str:
        buf = self.compose.get_buffer()
        s, e = buf.get_bounds()
        return buf.get_text(s, e, False).strip()

    def _clear_compose(self):
        self.compose.get_buffer().set_text("")
        self.reply_hint.set_text("")
        self._reply_to = None
        self._supersedes = None

    def _on_compose_key(self, _w, event):
        """Enter wysyła, Shift+Enter (albo Ctrl+Enter) robi nową linię.

        R66 (ZAD-038): Shift+Enter to nawyk z komunikatorów; Ctrl+Enter
        zostaje, bo tak działało do tej pory.
        """
        if event.keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            newline_mask = Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK
            if event.state & newline_mask:
                return False  # nowa linia
            self._send()
            return True
        return False

    def _send(self):
        text = self._compose_text()
        c = self._client()
        if not text or c is None or not self._selected:
            return
        if self._selected[0] == "chan":
            group = urllib.parse.quote(self._selected[1], safe="")
            self._async(lambda: c.admin("POST", f"/api/admin/channel/{group}/post", {"content": text}),
                        lambda _r: (self._clear_compose(), self._schedule_refetch()) and False)
            return
        to = self._other_login()
        body = {"to": to, "content": text}
        if getattr(self, "_reply_to", None):
            body["reply_to"] = self._reply_to
        if getattr(self, "_supersedes", None):
            body["supersedes"] = self._supersedes
        self._async(lambda: c.admin("POST", "/api/admin/send", body),
                    lambda _r: (self._clear_compose(), self._schedule_refetch()) and False)

    def _act_reply(self, _b):
        m = self._selected_msg
        if not m:
            return
        self._reply_to = m["id"]
        self._supersedes = None
        self.reply_hint.set_text(_("Replying to {who}: {t}").format(who=m["from_login"], t=m["content"][:60]))
        self.compose.grab_focus()

    def _act_retract(self, _b):
        m = self._selected_msg
        if not m or m["from_login"] != OPERATOR_LOGIN:
            show_info_dialog(self.app, _("Retract"), _("Select one of your own messages first."))
            return
        self._supersedes = m["id"]
        self._reply_to = None
        self.reply_hint.set_text(_("Retracting: {t} — type the correction and send").format(t=m["content"][:60]))
        self.compose.get_buffer().set_text("CORRECTION: ")
        self.compose.grab_focus()

    def _act_nudge(self, _b):
        """„Wybudź”: wstrzyknięcie koperty w zakładce agenta, z potwierdzeniem.

        R64 (ZAD-037, PRB-002): dawniej ustawialiśmy flagę i nie wiadomo było,
        czy cokolwiek dotarło — strażnik pisania potrafił zatrzymać wiadomość
        po cichu. Teraz hub czeka na potwierdzenie klienta i zwraca wynik,
        a panel pokazuje go jednym zdaniem.
        """
        login = self._other_login()
        c = self._client()
        if not login or c is None:
            return
        self.header_label.set_markup(self._header_markup(connected=True)
                                     + "  ·  " + _esc(f"budzę {login}…"))
        self._async(lambda: c.admin_wake(login, force=True, wait=5.0), self._on_wake_result)

    def _on_wake_result(self, res) -> bool:
        message = (res or {}).get("message") or _("Brak odpowiedzi hubu.")
        result = (res or {}).get("result")
        color = {"delivered": "#3fb950", "no_tab": "#e0a03a"}.get(result, "#e07070")
        self.header_label.set_markup(
            self._header_markup(connected=True)
            + f"  ·  <span foreground='{color}'>" + _esc(message) + "</span>")
        self._schedule_refetch()
        return False

    def _act_broadcast(self, _b):
        login = self._other_login()
        group = self._agents.get(login, {}).get("group_name") if login else (self._selected[1] if self._selected and self._selected[0] == "chan" else None)
        text = self._compose_text()
        c = self._client()
        if not group or not text or c is None:
            show_info_dialog(self.app, _("Broadcast"), _("Type the message first; it goes to the agent's group channel."))
            return
        group = urllib.parse.quote(group, safe="")
        self._async(lambda: c.admin("POST", f"/api/admin/channel/{group}/post", {"content": text}),
                    lambda _r: (self._clear_compose(), self._schedule_refetch()) and False)

    def _act_open_terminal(self, _b):
        login = self._other_login()
        if not login:
            return
        nb = self.app.notebook
        for i in range(nb.get_n_pages()):
            page = nb.get_nth_page(i)
            ob = getattr(page, "_comms_onboarding", None)
            if ob and ob.get("login") == login:
                nb.set_current_page(i)
                return
        host = self._agents.get(login, {}).get("host") or "?"
        show_info_dialog(self.app, _("Open terminal"), _("{login} runs on {host}, not in this BTerminal.").format(login=login, host=host))

    def _act_mute(self, _b):
        self._mute(30)

    def _act_unmute(self, _b):
        self._mute(0)

    def _mute(self, minutes):
        login = self._other_login()
        c = self._client()
        if not login or c is None:
            return
        self._async(lambda: c.admin("POST", f"/api/admin/agents/{login}/mute", {"minutes": minutes}),
                    lambda _r: self._schedule_refetch() or False)

    def _act_reset_token(self, _b):
        login = self._other_login()
        c = self._client()
        if not login or c is None:
            return

        def done(res):
            show_info_dialog(self.app, _("Token reset"), _("New token for {login}:\n{token}").format(login=login, token=res["token"]))
            return False
        self._async(lambda: c.admin("POST", f"/api/admin/agents/{login}/reset_token"), done)

    # ── avatary (R66 / ZAD-038) ──────────────────────────────────────────

    def _act_avatar_set(self, _b):
        """Wgranie avatara agenta na hub — źródło prawdy dla całego zespołu."""
        import base64

        login = self._other_login()
        client = self._client()
        if not login or client is None:
            return
        dialog = Gtk.FileChooserDialog(title=_("Avatar agenta {login}").format(login=login),
                                       parent=self.app, action=Gtk.FileChooserAction.OPEN)
        dialog.add_buttons(_("Cancel"), Gtk.ResponseType.CANCEL,
                           _("Open"), Gtk.ResponseType.OK)
        images = Gtk.FileFilter()
        images.set_name(_("Obrazy (PNG, JPG)"))
        for pattern in ("*.png", "*.jpg", "*.jpeg"):
            images.add_pattern(pattern)
        dialog.add_filter(images)
        path = dialog.get_filename() if dialog.run() == Gtk.ResponseType.OK else None
        dialog.destroy()
        if not path:
            return
        try:
            with open(path, "rb") as fh:
                data = fh.read()
        except OSError as exc:
            show_error_dialog(self.app, _("Nie mogę odczytać pliku: {e}").format(e=exc))
            return
        if len(data) > 512 * 1024:
            show_error_dialog(self.app, _("Plik ma {n} kB — limit to 512 kB.").format(
                n=len(data) // 1024))
            return
        payload = base64.b64encode(data).decode()

        def done(_res):
            self._forget_avatar(login)
            self._render_conversations()
            self._render_thread()
            self._render_card()
            return False

        self._async(lambda: client.admin(
            "POST", f"/api/admin/avatar/{urllib.parse.quote(login)}",
            {"png_base64": payload}), done)

    def _act_avatar_delete(self, _b):
        """Usunięcie avatara — agent wraca do identikonu z loginu."""
        login = self._other_login()
        client = self._client()
        if not login or client is None:
            return

        def done(_res):
            self._forget_avatar(login)
            self._render_conversations()
            self._render_thread()
            self._render_card()
            return False

        self._async(lambda: client.admin(
            "DELETE", f"/api/admin/avatar/{urllib.parse.quote(login)}"), done)

    def _forget_avatar(self, login: str) -> None:
        """Zapomina obrazek po zmianie na hubie (zdarzenie `avatar` albo własna akcja)."""
        from bterminal.comms import avatars

        self._avatar_cache.pop(login, None)
        avatars.clear_cache(login)

    # ── badge ────────────────────────────────────────────────────────────

    def unread_total(self) -> int:
        return sum(1 for m in self._messages if m["read_at"] is None and m["to_login"] == OPERATOR_LOGIN)

    def _update_badge(self):
        cb = self._badge_cb
        if cb is not None:
            try:
                cb(self.unread_total(), len(self._attention()))
            except Exception:
                pass
