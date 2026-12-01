"""CommsPanel — operator view of the inter-agent messenger (Comms, 2026-09).

Talks to the hub exclusively through the JSON admin API (CommsClient.admin),
so it works the same whether the hub runs inside this BTerminal (mode=server,
localhost) or on another machine (mode=client + admin token). Every HTTP call
runs in a worker thread; results are applied on the GTK thread via
GLib.idle_add.

Tabs: Agents · Groups & ACL · Monitor · Audit · Tokens
"""

from __future__ import annotations

import threading
from datetime import datetime, timezone

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GLib, Gtk, Pango

from bterminal.comms import OPERATOR_LOGIN, fleet
from bterminal.comms.client import CommsClient, CommsClientError
from bterminal.comms.identity import client_url, comms_options
from bterminal.config import show_error_dialog, show_info_dialog
from bterminal.i18n import _

_ACL_STATES = ("default", "allow", "deny")


def _safe(fn, default=None):
    try:
        return fn()
    except Exception:                                # noqa: BLE001 — brak endpointu / ACL: pusty wynik
        return default if default is not None else ({} if fn.__name__.endswith(("estimate", "budget", "schedule")) else [])


def _json_or_empty(text) -> dict:
    import json
    try:
        return json.loads(text) if isinstance(text, str) else (text or {})
    except ValueError:
        return {}


def _fmt_ts(ts) -> str:
    try:
        return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S.%fZ").strftime("%m-%d %H:%M:%S")
    except (ValueError, TypeError):
        return ts or ""


class CommsPanel(Gtk.Box):
    def __init__(self, app, dashboard: bool = False):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.app = app
        #: Tryb „duża zakładka" (2026-09-08, prośba operatora: panel boczny za wąski, żeby to czytać):
        #: ten sam widget w stronie głównego notebooka, bez wierszy z tokenami, start na Przeglądzie.
        self.dashboard = bool(dashboard)
        self._client: CommsClient | None = None
        self._auto_refresh_id = None
        self._groups: list[dict] = []
        self._acl_widgets: dict[tuple[str, str], Gtk.ComboBoxText] = {}
        self._acl_suspend = False
        self._tokens_timer_id = None
        self._overview_timer_id = None

        self._build_header()
        self.notebook = Gtk.Notebook()
        self.notebook.set_scrollable(True)
        self.pack_start(self.notebook, True, True, 0)
        self._build_overview_tab()
        self._build_fleet_tab()
        self._build_agents_tab()
        self._build_groups_tab()
        self._build_monitor_tab()
        self._build_audit_tab()
        self._build_tokens_tab()
        self.notebook.connect("switch-page", lambda _nb, _pg, num: GLib.idle_add(self._refresh_page, num))
        if self.dashboard:
            self.notebook.set_current_page(0)          # Przegląd — od tego zaczyna się dashboard

    def stop(self) -> None:
        """Zamknięcie zakładki dashboardu: zdejmij wszystkie zegary odświeżania (bez tego tykałyby po destroy)."""
        self.stop_overview_refresh()
        self.stop_tokens_refresh()
        if self._auto_refresh_id is not None:
            GLib.source_remove(self._auto_refresh_id)
            self._auto_refresh_id = None

    # ── connection ───────────────────────────────────────────────────────

    def _admin_token(self) -> str:
        srv = getattr(self.app, "comms_server", None)
        if srv is not None:
            return srv.admin_token
        return self._admin_entry.get_text().strip()

    def _make_client(self) -> CommsClient | None:
        url = client_url()
        token = self._admin_token()
        if not url or not token:
            return None
        return CommsClient(url, OPERATOR_LOGIN, token, timeout=5.0)

    def _async(self, fn, on_done, on_error=None):
        """Run fn() in a thread; on_done(result) / on_error(exc) on the GTK thread."""
        def _run():
            try:
                res = fn()
            except CommsClientError as exc:
                GLib.idle_add(on_error or self._show_error, exc)
                return
            except Exception as exc:  # noqa: BLE001
                GLib.idle_add(on_error or self._show_error, exc)
                return
            GLib.idle_add(on_done, res)
        threading.Thread(target=_run, name="comms-panel", daemon=True).start()

    def _show_error(self, exc) -> bool:
        self._status_label.set_text(_("Hub error: {msg}").format(msg=str(exc)[:120]))
        return False

    # ── header ───────────────────────────────────────────────────────────

    def _build_header(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.set_border_width(6)
        self._status_label = Gtk.Label(xalign=0)
        self._status_label.set_line_wrap(True)
        self._status_label.set_ellipsize(Pango.EllipsizeMode.END)
        box.pack_start(self._status_label, False, False, 0)

        row = Gtk.Box(spacing=4)
        self._join_entry = Gtk.Entry()
        self._join_entry.set_editable(False)
        self._join_entry.set_placeholder_text(_("join token (server mode)"))
        row.pack_start(self._join_entry, True, True, 0)
        btn_copy = Gtk.Button(label=_("Copy"))
        btn_copy.set_tooltip_text(_("Copy join token to clipboard"))
        btn_copy.connect("clicked", self._on_copy_join)
        row.pack_start(btn_copy, False, False, 0)
        box.pack_start(row, False, False, 0)

        row2 = Gtk.Box(spacing=4)
        self._admin_entry = Gtk.Entry()
        self._admin_entry.set_visibility(False)
        self._admin_entry.set_placeholder_text(_("admin token of the remote hub (client mode)"))
        opts = comms_options()
        self._admin_entry.set_text(str(opts.get("admin_token") or ""))
        row2.pack_start(self._admin_entry, True, True, 0)
        btn_conn = Gtk.Button(label=_("Connect"))
        btn_conn.connect("clicked", self._on_connect)
        row2.pack_start(btn_conn, False, False, 0)
        box.pack_start(row2, False, False, 0)
        self._admin_row = row2
        self._join_row = row
        if self.dashboard:
            # Tokeny zostają w panelu bocznym; duża zakładka ma pokazywać dane, nie konfigurację.
            for r in (row, row2):
                r.set_no_show_all(True)
                r.hide()
        btn_open = Gtk.Button(label=_("💬 Open conversations (Ctrl+Shift+M)"))
        btn_open.get_style_context().add_class("sidebar-btn")
        btn_open.set_tooltip_text(_("Full-width conversation view with delivery state per message"))
        btn_open.connect("clicked", lambda _b: self.app.open_comms_view())
        if self.dashboard:
            box.pack_start(btn_open, False, False, 0)
        else:
            row3 = Gtk.Box(spacing=4)
            row3.pack_start(btn_open, True, True, 0)
            btn_dash = Gtk.Button(label=_("🗼 Open dashboard (Ctrl+Shift+F)"))
            btn_dash.get_style_context().add_class("sidebar-btn")
            btn_dash.set_tooltip_text(_("Fleet dashboard (Overview, Fleet, Tokens…) as a full-size tab"))
            btn_dash.connect("clicked", lambda _b: self.app.open_fleet_dashboard())
            row3.pack_start(btn_dash, True, True, 0)
            box.pack_start(row3, False, False, 0)
        self.pack_start(box, False, False, 0)

    def _on_connect(self, _btn):
        """Client mode: remember the remote hub's admin token in options.json."""
        from bterminal.config import _OPTIONS, save_options
        token = self._admin_entry.get_text().strip()
        cfg = dict(_OPTIONS.get("comms") or {})
        if cfg.get("admin_token") != token:
            cfg["admin_token"] = token
            _OPTIONS["comms"] = cfg
            try:
                # Sam token — reszta sekcji comms zostaje taka, jak w pliku.
                save_options({"comms": {"admin_token": token}})
            except Exception:
                pass
        self.refresh()

    def _on_copy_join(self, _btn):
        text = self._join_entry.get_text()
        if text:
            Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text(text, -1)

    def _update_header(self):
        opts = comms_options()
        url = client_url()
        srv = getattr(self.app, "comms_server", None)
        if opts["mode"] == "off" or not url:
            self._status_label.set_text(_("Comms is off. Enable it in File → Options → Comms."))
            self._join_entry.set_text("")
            self._admin_row.set_visible(False)
            return
        if srv is not None:
            self._status_label.set_text(_("Hub running here: {url}").format(url=url))
            self._join_entry.set_text(srv.join_token)
            self._admin_row.set_visible(False)
        else:
            self._status_label.set_text(_("Remote hub: {url}").format(url=url))
            self._join_entry.set_text("")
            self._admin_row.set_visible(True)

    # ── shared helpers ───────────────────────────────────────────────────

    @staticmethod
    def _tree(columns, store, ellipsize=()):
        """Tabela: ostatnia kolumna rośnie i skraca tekst „…"; pozostałe pokazują pełną treść.

        GTK3 przy elipsie liczy MINIMALNĄ szerokość komórki jako szerokość samego „…", więc przy jednej
        kolumnie rozciąganej wszystkie inne zapadały się do „sys…"/„09-…" (zgłoszenie operatora 2026-09-08).
        `ellipsize` = indeksy kolumn, które mimo to mają się skracać (długie opisy w środku tabeli).
        """
        tree = Gtk.TreeView(model=store)
        for i, title in enumerate(columns):
            r = Gtk.CellRendererText()
            last = i == len(columns) - 1
            col = Gtk.TreeViewColumn(title, r, text=i)
            col.set_resizable(True)
            col.set_expand(last)
            if last or i in ellipsize:
                r.set_property("ellipsize", Pango.EllipsizeMode.END)
                if not last:
                    col.set_min_width(220)
            else:
                col.set_sizing(Gtk.TreeViewColumnSizing.GROW_ONLY)
                col.set_min_width(max(44, 9 * len(title) + 20))
            tree.append_column(col)
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        sw.add(tree)
        return tree, sw

    @staticmethod
    def _button(label, cb):
        b = Gtk.Button(label=label)
        b.get_style_context().add_class("sidebar-btn")
        b.connect("clicked", cb)
        return b

    def _selected(self, tree, col=0):
        model, it = tree.get_selection().get_selected()
        return model[it][col] if it else None

    # ── Agents tab ───────────────────────────────────────────────────────

    def _build_agents_tab(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.set_border_width(4)
        self._agents_store = Gtk.ListStore(str, str, str, str, str, str)
        self._agents_tree, sw = self._tree(
            [_("Login"), _("Role"), _("Group"), _("Status"), _("Unread"), _("Description")],
            self._agents_store,
        )
        # Double-click an agent → conversation view focused on that agent.
        self._agents_tree.connect(
            "row-activated",
            lambda tree, path, _col: self.app.open_comms_view(self._agents_store[path][0]),
        )
        box.pack_start(sw, True, True, 0)
        btns = Gtk.Box(spacing=2)
        for label, cb in (
            (_("Refresh"), lambda _b: self._load_agents()),
            (_("New…"), self._on_agent_new),
            (_("Edit…"), self._on_agent_edit),
            (_("Reset token"), self._on_agent_reset),
            (_("Delete"), self._on_agent_delete),
        ):
            btns.pack_start(self._button(label, cb), True, True, 0)
        box.pack_start(btns, False, False, 0)
        send_row = Gtk.Box(spacing=2)
        self._send_entry = Gtk.Entry()
        self._send_entry.set_placeholder_text(_("message to selected agent (as operator)"))
        self._send_entry.connect("activate", self._on_send_operator)
        send_row.pack_start(self._send_entry, True, True, 0)
        send_row.pack_start(self._button(_("Send"), self._on_send_operator), False, False, 0)
        box.pack_start(send_row, False, False, 0)
        self.notebook.append_page(box, Gtk.Label(label=_("Agents")))

    def _load_agents(self):
        c = self._make_client()
        if c is None:
            return
        self._async(lambda: c.admin("GET", "/api/admin/agents"), self._fill_agents)

    def _fill_agents(self, rows) -> bool:
        self._agents_store.clear()
        for a in rows or []:
            status = a.get("status") or ""
            if a.get("status_note"):
                status += f' "{a["status_note"]}"'
            self._agents_store.append([
                a["login"], a.get("role", ""), a.get("group_name", ""), status,
                str(a.get("unread", 0)), a.get("description", ""),
            ])
        return False

    def _agent_dialog(self, title, login="", role="agent", desc="", group="default", login_editable=True):
        dlg = Gtk.Dialog(title=title, transient_for=self.app, modal=True)
        dlg.add_buttons(_("Cancel"), Gtk.ResponseType.CANCEL, _("OK"), Gtk.ResponseType.OK)
        grid = Gtk.Grid(column_spacing=10, row_spacing=8)
        grid.set_border_width(12)
        e_login, e_role, e_desc = Gtk.Entry(hexpand=True), Gtk.Entry(hexpand=True), Gtk.Entry(hexpand=True)
        e_login.set_text(login)
        e_login.set_sensitive(login_editable)
        e_role.set_text(role)
        e_desc.set_text(desc)
        combo = Gtk.ComboBoxText()
        for g in self._groups or [{"name": "default"}]:
            combo.append(g["name"], g["name"])
        combo.set_active_id(group)
        for i, (lbl, w) in enumerate(((_("Login:"), e_login), (_("Role:"), e_role),
                                      (_("Description:"), e_desc), (_("Group:"), combo))):
            grid.attach(Gtk.Label(label=lbl, halign=Gtk.Align.END), 0, i, 1, 1)
            grid.attach(w, 1, i, 1, 1)
        dlg.get_content_area().pack_start(grid, True, True, 0)
        dlg.show_all()
        ok = dlg.run() == Gtk.ResponseType.OK
        data = {"login": e_login.get_text().strip(), "role": e_role.get_text().strip() or "agent",
                "description": e_desc.get_text().strip(), "group": combo.get_active_id() or "default"}
        dlg.destroy()
        return data if ok else None

    def _on_agent_new(self, _b):
        data = self._agent_dialog(_("New agent"))
        c = self._make_client()
        if not data or not data["login"] or c is None:
            return

        def done(res):
            show_info_dialog(self.app, _("Agent created"),
                             _("Login: {login}\nToken (give it to the agent's session):\n{token}")
                             .format(login=res["login"], token=res["token"]))
            self._load_agents()
            return False
        self._async(lambda: c.admin("POST", "/api/admin/agents", data), done)

    def _on_agent_edit(self, _b):
        login = self._selected(self._agents_tree)
        if not login:
            return
        row = next((r for r in self._agents_store if r[0] == login), None)
        data = self._agent_dialog(_("Edit agent"), login, row[1], row[5], row[2], login_editable=False)
        c = self._make_client()
        if not data or c is None:
            return
        body = {"role": data["role"], "description": data["description"], "group": data["group"]}
        self._async(lambda: c.admin("POST", f"/api/admin/agents/{login}", body),
                    lambda _r: self._load_agents() or False)

    def _on_agent_reset(self, _b):
        login = self._selected(self._agents_tree)
        c = self._make_client()
        if not login or c is None or login == OPERATOR_LOGIN:
            return

        def done(res):
            show_info_dialog(self.app, _("Token reset"),
                             _("New token for {login}:\n{token}").format(login=login, token=res["token"]))
            return False
        self._async(lambda: c.admin("POST", f"/api/admin/agents/{login}/reset_token"), done)

    def _on_agent_delete(self, _b):
        login = self._selected(self._agents_tree)
        c = self._make_client()
        if not login or c is None or login == OPERATOR_LOGIN:
            return
        dlg = Gtk.MessageDialog(transient_for=self.app, modal=True, message_type=Gtk.MessageType.QUESTION,
                                buttons=Gtk.ButtonsType.YES_NO,
                                text=_("Delete agent {login} and all its messages?").format(login=login))
        ans = dlg.run()
        dlg.destroy()
        if ans != Gtk.ResponseType.YES:
            return
        self._async(lambda: c.admin("DELETE", f"/api/admin/agents/{login}"),
                    lambda _r: self._load_agents() or False)

    def _on_send_operator(self, _w):
        login = self._selected(self._agents_tree)
        text = self._send_entry.get_text().strip()
        c = self._make_client()
        if not login or not text or c is None:
            return

        def done(_r):
            self._send_entry.set_text("")
            self._load_agents()
            return False
        self._async(lambda: c.admin("POST", "/api/admin/send", {"to": login, "content": text}), done)

    # ── Groups & ACL tab ─────────────────────────────────────────────────

    def _build_groups_tab(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.set_border_width(4)
        self._groups_store = Gtk.ListStore(str, str, str)
        self._groups_tree, sw = self._tree([_("Group"), _("Members"), _("Description")], self._groups_store)
        sw.set_min_content_height(110)
        box.pack_start(sw, False, False, 0)
        btns = Gtk.Box(spacing=2)
        btns.pack_start(self._button(_("Refresh"), lambda _b: self._load_groups()), True, True, 0)
        btns.pack_start(self._button(_("New group…"), self._on_group_new), True, True, 0)
        btns.pack_start(self._button(_("Delete group"), self._on_group_delete), True, True, 0)
        box.pack_start(btns, False, False, 0)

        pol_row = Gtk.Box(spacing=4)
        pol_row.pack_start(Gtk.Label(label=_("Default policy:")), False, False, 0)
        self._policy_combo = Gtk.ComboBoxText()
        self._policy_combo.append("intra_allow_inter_deny", _("allow inside group, deny between groups"))
        self._policy_combo.append("allow", _("allow everything"))
        self._policy_combo.append("deny", _("deny everything"))
        self._policy_combo.connect("changed", self._on_policy_changed)
        pol_row.pack_start(self._policy_combo, True, True, 0)
        box.pack_start(pol_row, False, False, 0)

        lbl = Gtk.Label(label=_("ACL matrix: row = sender group, column = recipient group"), xalign=0)
        lbl.get_style_context().add_class("dim-label")
        box.pack_start(lbl, False, False, 0)
        self._acl_grid = Gtk.Grid(column_spacing=6, row_spacing=4)
        acl_sw = Gtk.ScrolledWindow()
        acl_sw.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        acl_sw.add(self._acl_grid)
        box.pack_start(acl_sw, True, True, 0)
        self.notebook.append_page(box, Gtk.Label(label=_("Groups & ACL")))

    def _load_groups(self):
        c = self._make_client()
        if c is None:
            return

        def fetch():
            return c.admin("GET", "/api/admin/groups"), c.admin("GET", "/api/admin/acl")
        self._async(fetch, self._fill_groups)

    def _fill_groups(self, res) -> bool:
        groups, acl = res
        self._groups = groups or []
        self._groups_store.clear()
        for g in self._groups:
            self._groups_store.append([g["name"], str(g.get("members", 0)), g.get("description", "")])
        self._acl_suspend = True
        self._policy_combo.set_active_id(acl.get("default_policy") or "intra_allow_inter_deny")
        for child in list(self._acl_grid.get_children()):
            self._acl_grid.remove(child)
        self._acl_widgets.clear()
        names = [g["name"] for g in self._groups if g["name"] != "operators"]
        rules = {(r["from_group"], r["to_group"]): r["allow"] for r in acl.get("rules", [])}
        for j, to in enumerate(names):
            hdr = Gtk.Label(label=to)
            hdr.set_angle(0)
            self._acl_grid.attach(hdr, j + 1, 0, 1, 1)
        for i, frm in enumerate(names):
            self._acl_grid.attach(Gtk.Label(label=frm, halign=Gtk.Align.END), 0, i + 1, 1, 1)
            for j, to in enumerate(names):
                combo = Gtk.ComboBoxText()
                for st in _ACL_STATES:
                    combo.append(st, {"default": "·", "allow": "✓", "deny": "✗"}[st])
                state = "default"
                if (frm, to) in rules:
                    state = "allow" if rules[(frm, to)] else "deny"
                combo.set_active_id(state)
                combo.connect("changed", self._on_acl_changed, frm, to)
                self._acl_widgets[(frm, to)] = combo
                self._acl_grid.attach(combo, j + 1, i + 1, 1, 1)
        self._acl_grid.show_all()
        self._acl_suspend = False
        return False

    def _on_policy_changed(self, combo):
        if self._acl_suspend:
            return
        c = self._make_client()
        pol = combo.get_active_id()
        if c is None or not pol:
            return
        self._async(lambda: c.admin("POST", "/api/admin/config", {"key": "default_policy", "value": pol}),
                    lambda _r: False)

    def _on_acl_changed(self, combo, frm, to):
        if self._acl_suspend:
            return
        c = self._make_client()
        if c is None:
            return
        state = combo.get_active_id()
        allow = None if state == "default" else (state == "allow")
        self._async(lambda: c.admin("POST", "/api/admin/acl", {"from": frm, "to": to, "allow": allow}),
                    lambda _r: False)

    def _on_group_new(self, _b):
        dlg = Gtk.Dialog(title=_("New group"), transient_for=self.app, modal=True)
        dlg.add_buttons(_("Cancel"), Gtk.ResponseType.CANCEL, _("OK"), Gtk.ResponseType.OK)
        grid = Gtk.Grid(column_spacing=10, row_spacing=8)
        grid.set_border_width(12)
        e_name, e_desc = Gtk.Entry(hexpand=True), Gtk.Entry(hexpand=True)
        grid.attach(Gtk.Label(label=_("Name:"), halign=Gtk.Align.END), 0, 0, 1, 1)
        grid.attach(e_name, 1, 0, 1, 1)
        grid.attach(Gtk.Label(label=_("Description:"), halign=Gtk.Align.END), 0, 1, 1, 1)
        grid.attach(e_desc, 1, 1, 1, 1)
        dlg.get_content_area().pack_start(grid, True, True, 0)
        dlg.show_all()
        ok = dlg.run() == Gtk.ResponseType.OK
        name, desc = e_name.get_text().strip(), e_desc.get_text().strip()
        dlg.destroy()
        c = self._make_client()
        if not ok or not name or c is None:
            return
        self._async(lambda: c.admin("POST", "/api/admin/groups", {"name": name, "description": desc}),
                    lambda _r: self._load_groups() or False)

    def _on_group_delete(self, _b):
        name = self._selected(self._groups_tree)
        c = self._make_client()
        if not name or c is None:
            return
        self._async(lambda: c.admin("DELETE", f"/api/admin/groups/{name}"),
                    lambda _r: self._load_groups() or False)

    # ── Monitor tab ──────────────────────────────────────────────────────

    def _build_monitor_tab(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.set_border_width(4)
        filt = Gtk.Box(spacing=2)
        self._mon_agent = Gtk.Entry()
        self._mon_agent.set_placeholder_text(_("agent"))
        self._mon_agent.set_width_chars(10)
        self._mon_text = Gtk.Entry()
        self._mon_text.set_placeholder_text(_("text contains"))
        for w in (self._mon_agent, self._mon_text):
            w.connect("activate", lambda _e: self._load_feed())
        filt.pack_start(self._mon_agent, False, False, 0)
        filt.pack_start(self._mon_text, True, True, 0)
        filt.pack_start(self._button(_("Refresh"), lambda _b: self._load_feed()), False, False, 0)
        box.pack_start(filt, False, False, 0)

        chan_row = Gtk.Box(spacing=2)
        self._mon_channel = Gtk.Entry()
        self._mon_channel.set_placeholder_text(_("group channel (e.g. default)"))
        self._mon_channel.connect("activate", lambda _e: self._load_channel())
        chan_row.pack_start(self._mon_channel, True, True, 0)
        chan_row.pack_start(self._button(_("Show channel"), lambda _b: self._load_channel()), False, False, 0)
        self._auto_check = Gtk.CheckButton(label=_("auto 5s"))
        self._auto_check.connect("toggled", self._on_auto_toggled)
        chan_row.pack_start(self._auto_check, False, False, 0)
        box.pack_start(chan_row, False, False, 0)

        self._feed_store = Gtk.ListStore(str, str, str, str, str)
        self._feed_tree, sw = self._tree([_("Time"), _("From"), _("To"), _("Flags"), _("Message")], self._feed_store)
        self._feed_tree.connect("row-activated", self._on_feed_row)
        box.pack_start(sw, True, True, 0)
        self.notebook.append_page(box, Gtk.Label(label=_("Monitor")))

    def _load_feed(self):
        c = self._make_client()
        if c is None:
            return
        agent = self._mon_agent.get_text().strip()
        text = self._mon_text.get_text().strip()
        import urllib.parse
        q = urllib.parse.urlencode({k: v for k, v in (("agent", agent), ("text", text), ("limit", 300)) if v})
        self._async(lambda: c.admin("GET", f"/api/admin/feed?{q}"), self._fill_feed)

    def _fill_feed(self, rows) -> bool:
        self._feed_store.clear()
        for m in rows or []:
            flags = []
            if m.get("reply_to"):
                flags.append("re")
            if m.get("supersedes"):
                flags.append("supersedes")
            if m.get("read_at") is None:
                flags.append("unread")
            self._feed_store.append([
                _fmt_ts(m["created_at"]), m["from_login"], m.get("to_login") or "",
                " ".join(flags), m["content"].replace("\n", " ⏎ "),
            ])
        return False

    def _load_channel(self):
        c = self._make_client()
        group = self._mon_channel.get_text().strip() or "default"
        if c is None:
            return
        self._async(lambda: c.admin("GET", f"/api/admin/channel/{group}"),
                    lambda rows: self._fill_feed([dict(m, to_login=f"#{group}") for m in rows or []]))

    def _on_feed_row(self, tree, path, _col):
        row = self._feed_store[path]
        a, b = row[1], row[2]
        c = self._make_client()
        if c is None or not a or not b or b.startswith("#"):
            return

        def show(rows):
            lines = [f"[{_fmt_ts(m['created_at'])}] {m['from_login']} → {m['to_login']}\n  {m['content']}"
                     for m in rows or []]
            show_info_dialog(self.app, _("Thread {a} ↔ {b}").format(a=a, b=b), "\n\n".join(lines) or _("(empty)"))
            return False
        self._async(lambda: c.admin("GET", f"/api/admin/thread/{a}/{b}"), show)

    def _on_auto_toggled(self, chk):
        if chk.get_active() and self._auto_refresh_id is None:
            self._auto_refresh_id = GLib.timeout_add_seconds(5, self._auto_tick)
        elif not chk.get_active() and self._auto_refresh_id is not None:
            GLib.source_remove(self._auto_refresh_id)
            self._auto_refresh_id = None

    def _auto_tick(self) -> bool:
        if not self._auto_check.get_active():
            self._auto_refresh_id = None
            return False
        self._load_feed()
        return True

    # ── Audit tab ────────────────────────────────────────────────────────

    def _build_audit_tab(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.set_border_width(4)
        self._audit_store = Gtk.ListStore(str, str, str, str)
        self._audit_tree, sw = self._tree([_("Time"), _("Login"), _("Action"), _("Detail")], self._audit_store)
        box.pack_start(sw, True, True, 0)
        box.pack_start(self._button(_("Refresh"), lambda _b: self._load_audit()), False, False, 0)
        self.notebook.append_page(box, Gtk.Label(label=_("Audit")))

    def _load_audit(self):
        c = self._make_client()
        if c is None:
            return
        self._async(lambda: c.admin("GET", "/api/admin/audit?limit=300"), self._fill_audit)

    def _fill_audit(self, rows) -> bool:
        self._audit_store.clear()
        for e in rows or []:
            self._audit_store.append([_fmt_ts(e["ts"]), e["login"], e["action"], e.get("detail", "")])
        return False

    # ── Tokens tab (Wieża Floty F1, ZAD-060) ─────────────────────────────

    #: Co ile sekund odświeżamy widok, gdy jest na wierzchu.
    TOKENS_REFRESH_SEC = 60

    def _build_tokens_tab(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.set_border_width(4)

        plan = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self._plan_bars = {}
        for key, label in (("5h", _("5 h window")), ("7d", _("7 d window")),
                           ("7d_model", _("7 d model window"))):
            row = Gtk.Box(spacing=6)
            row.pack_start(Gtk.Label(label=label, xalign=0), False, False, 0)
            bar = Gtk.ProgressBar()
            bar.set_show_text(True)
            bar.set_text(_("no data"))
            row.pack_start(bar, True, True, 0)
            self._plan_bars[key] = bar
            plan.pack_start(row, False, False, 0)
        box.pack_start(plan, False, False, 0)

        # F4 (ZAD-064): cel budżetu + estymata + rekomendacja
        bud = Gtk.Box(spacing=6)
        bud.pack_start(Gtk.Label(label=_("Budget target"), xalign=0), False, False, 0)
        self._budget_pct = Gtk.SpinButton.new_with_range(1, 100, 1)
        self._budget_pct.set_value(100)
        bud.pack_start(self._budget_pct, False, False, 0)
        bud.pack_start(Gtk.Label(label="% " + _("by"), xalign=0), False, False, 0)
        self._budget_at = Gtk.Entry()
        self._budget_at.set_placeholder_text("2026-09-12T23:59:00+02:00")
        self._budget_at.set_width_chars(26)
        bud.pack_start(self._budget_at, False, False, 0)
        bud.pack_start(self._button(_("Set"), self._on_budget_set), False, False, 0)
        bud.pack_start(self._button(_("Apply as proposal"), self._on_propose), False, False, 0)
        box.pack_start(bud, False, False, 0)
        self._estimate_label = Gtk.Label(xalign=0)
        self._estimate_label.set_line_wrap(True)
        self._estimate_label.set_text(_("estimate: no plan samples yet"))
        box.pack_start(self._estimate_label, False, False, 0)

        self._tokens_status = Gtk.Label(xalign=0)
        self._tokens_status.set_text(_("no data — hub has not collected usage yet"))
        box.pack_start(self._tokens_status, False, False, 0)

        self._tokens_store = Gtk.ListStore(str, str, str, str, str)
        self._tokens_tree, sw_a = self._tree(
            [_("Agent"), _("Weighted today"), _("Tok/h (3 h)"), _("USD"), _("Last signal")],
            self._tokens_store)
        box.pack_start(sw_a, True, True, 0)

        # Słupki godzinowe rysujemy blokami tekstu, nie cairo: widok jest
        # czytelny pod Xvfb i w zrzucie, a test może sprawdzić treść wiersza.
        self._hours_store = Gtk.ListStore(str, str, str)
        self._hours_tree, sw_h = self._tree([_("Hour"), _("Weighted"), ""], self._hours_store)   # "" bez _(): _("") = nagłówek .po
        box.pack_start(sw_h, True, True, 0)

        box.pack_start(self._button(_("Refresh"), lambda _b: self._load_tokens()), False, False, 0)
        self.notebook.append_page(box, Gtk.Label(label=_("Tokens")))

    def _load_tokens(self):
        c = self._make_client()
        if c is None:
            return
        def _fetch():
            since = datetime.now(timezone.utc).strftime("%Y-%m-%dT00:00:00Z")
            return {"login": c.fleet_usage(since=since, group_by="login"),
                    "login_hour": c.fleet_usage(since=since, group_by="login_hour"),
                    "hour": c.fleet_usage(since=since, group_by="hour"),
                    "plan": c.fleet_plan_usage(latest=True),
                    "estimate": _safe(c.fleet_estimate), "budget": _safe(c.fleet_budget)}
        self._async(_fetch, self._fill_tokens)

    def _fill_tokens(self, data) -> bool:
        data = data or {}
        agenci = fleet.agents_summary((data.get("login") or {}).get("rows") or [],
                                      (data.get("login_hour") or {}).get("rows") or [])
        self._tokens_store.clear()
        for a in agenci:
            self._tokens_store.append([a["login"], f"{a['weighted']:,.0f}".replace(",", " "),
                                       f"{a['per_hour']:,.0f}".replace(",", " "),
                                       f"{a['cost_usd']:.2f}", _fmt_ts(a["last_ts"])])
        godziny = fleet.hourly_bars((data.get("hour") or {}).get("rows") or [])
        self._hours_store.clear()
        for h in godziny:
            self._hours_store.append([h["label"], f"{h['weighted']:,.0f}".replace(",", " "), h["bar"]])

        plan_rows = {r.get("window"): r for r in (data.get("plan") or {}).get("rows") or []}
        for key, bar in self._plan_bars.items():
            r = plan_rows.get(key)
            if not r:
                bar.set_fraction(0.0)
                bar.set_text(_("no data"))
                continue
            util = float(r.get("utilization") or 0.0)
            bar.set_fraction(max(0.0, min(1.0, util / 100.0)))
            resets = r.get("resets_at")
            bar.set_text(f"{util:.0f}%" + (f" · {_('resets')} {resets}" if resets else ""))

        self._fill_estimate(data.get("estimate") or {}, data.get("budget") or {})
        if not agenci:
            self._tokens_status.set_text(_("no data — hub has not collected usage yet"))
        else:
            self._tokens_status.set_text(
                _("{n} agents · {total} weighted tokens today").format(
                    n=len(agenci), total=f"{sum(a['weighted'] for a in agenci):,.0f}".replace(",", " ")))
        return False

    # ── Wieża Floty F2 (ZAD-062): Flota — stan pożądany vs zastosowany ──────

    EFFORTS = ("", "low", "medium", "high", "xhigh", "max")

    def _build_fleet_tab(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.set_border_width(4)
        self._fleet_info = Gtk.Label(xalign=0)
        self._fleet_info.set_text(_("desired state lives in the hub; each tab applies it within 30 s"))
        box.pack_start(self._fleet_info, False, False, 0)

        # kolumny: login, host, rola, stan, model pożądany, model widziany, effort, pauza, wersje, rozjazd
        self._fleet_store = Gtk.ListStore(str, str, str, str, str, str, str, bool, str, str)
        self._fleet_tree = Gtk.TreeView(model=self._fleet_store)
        for i, title in enumerate((_("Agent"), _("Host"), _("Role"), _("Presence"), _("Model (desired)"),
                                   _("Model (seen)"))):
            r = Gtk.CellRendererText()          # bez elipsy: z nią GTK zapadał kolumny do „sys…" (2026-09-08)
            col = Gtk.TreeViewColumn(title, r, text=i)
            col.set_resizable(True)
            col.set_sizing(Gtk.TreeViewColumnSizing.GROW_ONLY)
            col.set_min_width(max(44, 9 * len(title) + 20))
            self._fleet_tree.append_column(col)
        ef = Gtk.CellRendererCombo()
        ef_store = Gtk.ListStore(str)
        for e in self.EFFORTS:
            ef_store.append([e or "-"])
        ef.set_property("model", ef_store)
        ef.set_property("text-column", 0)
        ef.set_property("editable", True)
        ef.set_property("has-entry", False)
        ef.connect("edited", self._on_fleet_effort_edited)
        self._fleet_tree.append_column(Gtk.TreeViewColumn(_("Effort"), ef, text=6))
        tg = Gtk.CellRendererToggle()
        tg.connect("toggled", self._on_fleet_pause_toggled)
        self._fleet_tree.append_column(Gtk.TreeViewColumn(_("Paused"), tg, active=7))
        for i, title in ((8, _("Version (desired/applied)")), (9, _("Drift"))):
            r = Gtk.CellRendererText()
            col = Gtk.TreeViewColumn(title, r, text=i)
            col.set_resizable(True)
            col.set_expand(i == 9)
            self._fleet_tree.append_column(col)
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        sw.add(self._fleet_tree)
        box.pack_start(sw, True, True, 0)

        # F4 (ZAD-064): propozycje zmian do zatwierdzenia
        self._prop_store = Gtk.ListStore(int, str, str, str, str)
        self._prop_tree, sw_p = self._tree([_("Id"), _("Agent"), _("Change"), _("Why"), _("Status")], self._prop_store,
                                           ellipsize=(3,))
        sw_p.set_size_request(-1, 130)
        pbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        pbox.pack_start(sw_p, True, True, 0)
        prow = Gtk.Box(spacing=6)
        prow.pack_start(self._button(_("Accept"), lambda _b: self._on_proposal(True)), False, False, 0)
        prow.pack_start(self._button(_("Reject"), lambda _b: self._on_proposal(False)), False, False, 0)
        pbox.pack_start(prow, False, False, 0)
        pexp = Gtk.Expander(label=_("Proposals (budget recommendations)"))
        pexp.set_expanded(True)
        pexp.add(pbox)
        box.pack_start(pexp, False, False, 0)         # propozycje nie zabierają miejsca tabeli agentów

        self._fleet_log_store = Gtk.ListStore(str, str, str, str, str)
        _tree, sw_l = self._tree([_("When"), _("Agent"), _("Field"), _("Change"), _("By")], self._fleet_log_store)
        sw_l.set_size_request(-1, 160)
        exp = Gtk.Expander(label=_("Fleet change log"))
        exp.add(sw_l)
        box.pack_start(exp, False, False, 0)         # tabela agentów dostaje resztę wysokości

        # F6 (ZAD-065): harmonogram zmian + „Start zmiany”
        sch = Gtk.Box(spacing=6)
        self._sch_enabled = Gtk.CheckButton(label=_("Shift schedule"))
        sch.pack_start(self._sch_enabled, False, False, 0)
        self._sch_start = Gtk.Entry(); self._sch_start.set_width_chars(6); self._sch_start.set_text("07:00")
        self._sch_end = Gtk.Entry(); self._sch_end.set_width_chars(6); self._sch_end.set_text("16:00")
        sch.pack_start(Gtk.Label(label=_("from")), False, False, 0); sch.pack_start(self._sch_start, False, False, 0)
        sch.pack_start(Gtk.Label(label=_("to")), False, False, 0); sch.pack_start(self._sch_end, False, False, 0)
        sch.pack_start(self._button(_("Save schedule"), self._on_schedule_save), False, False, 0)
        sch.pack_start(self._button(_("Start shift now"), self._on_shift_start), False, False, 0)
        self._sch_phase = Gtk.Label(xalign=0)
        sch.pack_start(self._sch_phase, True, True, 0)
        box.pack_start(sch, False, False, 0)

        row = Gtk.Box(spacing=6)
        row.pack_start(self._button(_("Refresh"), lambda _b: self._load_fleet()), False, False, 0)
        self._fleet_status = Gtk.Label(xalign=0)
        row.pack_start(self._fleet_status, True, True, 0)
        box.pack_start(row, False, False, 0)
        self.notebook.append_page(box, Gtk.Label(label=_("Fleet")))

    def _load_fleet(self):
        c = self._make_client()
        if c is None:
            return
        self._async(lambda: {"status": c.fleet_status(), "log": c.fleet_log(limit=100),
                             "proposals": _safe(c.fleet_proposals), "schedule": _safe(c.fleet_schedule)}, self._fill_fleet)

    def _fill_fleet(self, data) -> bool:
        data = data or {}
        self._fleet_store.clear()
        drift_n = 0
        for r in data.get("status") or []:
            d, ap = r.get("desired") or {}, r.get("applied") or {}
            roz = []
            if r.get("model_drift"):
                roz.append(_("MODEL ≠ Fable"))
            if r.get("drift"):
                roz.append(_("not applied"))
            drift_n += bool(roz)
            self._fleet_store.append([r.get("login", ""), r.get("host", "") or "", r.get("role", ""),
                                      r.get("status", ""), d.get("model") or "-", r.get("model_seen") or "-",
                                      d.get("effort") or "-", bool(d) and not int(d.get("enabled", 1)),
                                      f"{d.get('version', 0)}/{ap.get('version', 0)}" if d else "-",
                                      ", ".join(roz)])
        sch = data.get("schedule") or {}
        if sch:
            self._sch_enabled.set_active(bool(sch.get("enabled")))
            self._sch_start.set_text(str(sch.get("start") or "07:00"))
            self._sch_end.set_text(str(sch.get("end") or "16:00"))
            ph = sch.get("now_phase") or {}
            self._sch_phase.set_text((_("phase") + f": {ph.get('phase')}" + (f" · {_('minutes left')}: {ph.get('minutes_left')}" if ph.get("minutes_left") is not None else "")) if ph else "")
        self._prop_store.clear()
        for p in data.get("proposals") or []:
            self._prop_store.append([int(p.get("id") or 0), p.get("login", ""), f"{p.get('field', '')} → {p.get('value', '')}",
                                     p.get("why", ""), p.get("status", "")])
        self._fleet_log_store.clear()
        for r in data.get("log") or []:
            self._fleet_log_store.append([_fmt_ts(r.get("ts")), r.get("login", ""), r.get("field", ""),
                                          f"{r.get('old', '')} → {r.get('new', '')}", r.get("set_by", "")])
        n = len(self._fleet_store)
        self._fleet_status.set_text(_("{n} agents · {d} with drift").format(n=n, d=drift_n) if n
                                    else _("no agents on the hub"))
        return False

    def _on_schedule_save(self, _b):
        c = self._make_client()
        if c is None:
            return
        en, st, en_t = self._sch_enabled.get_active(), self._sch_start.get_text().strip(), self._sch_end.get_text().strip()
        self._async(lambda: c.fleet_schedule_set(enabled=en, start=st, end=en_t), lambda _r: self._load_fleet() or False)

    def _on_shift_start(self, _b):
        c = self._make_client()
        if c is None:
            return
        self._async(c.fleet_shift_start, lambda r: self._fleet_status.set_text(
            _("shift started: {n} resumed").format(n=(r or {}).get("resumed", 0))) or self._load_fleet() or False)

    def _on_proposal(self, accept: bool):
        model, it = self._prop_tree.get_selection().get_selected()
        c = self._make_client()
        if it is None or c is None:
            return
        pid = int(model[it][0])
        self._async(lambda: c.fleet_proposal_decide(pid, accept), lambda _r: self._load_fleet() or False)

    def _fleet_set(self, login: str, **changes):
        c = self._make_client()
        if c is None:
            return
        self._async(lambda: c.fleet_desired_set(login, **changes), lambda _r: self._load_fleet() or False)

    def _on_fleet_effort_edited(self, _cell, path, text):
        it = self._fleet_store.get_iter(path)
        login = self._fleet_store[it][0]
        wart = "" if text in ("-", "") else text
        self._fleet_store[it][6] = wart or "-"
        self._fleet_set(login, effort=wart)

    def _on_fleet_pause_toggled(self, _cell, path):
        it = self._fleet_store.get_iter(path)
        login = self._fleet_store[it][0]
        nowa = not self._fleet_store[it][7]
        self._fleet_store[it][7] = nowa
        self._fleet_set(login, enabled=(not nowa))

    # ── Wieża Floty F3 (ZAD-063): Przegląd — cel, graf, kolejka decyzji ─────

    def _build_overview_tab(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.set_border_width(4)

        self._ov_goal = Gtk.Label(xalign=0)
        self._ov_goal.set_line_wrap(True)
        self._ov_goal.set_markup("<b>" + _("Goal") + ":</b> " + _("no plan — import zadania/PLAN.md with btfleet"))
        box.pack_start(self._ov_goal, False, False, 0)
        # F7 (ZAD-066): zmiana celu przez operatora — strukturalna akcja (hub + DM do architekta), nie czat
        grow = Gtk.Box(spacing=6)
        self._goal_entry = Gtk.Entry()
        self._goal_entry.set_placeholder_text(_("new weekly goal (operator) — architect gets a DM to commit CEL.md"))
        self._goal_entry.set_width_chars(24)          # długi placeholder rozpychał wiersz i chował „Set goal"
        grow.pack_start(self._goal_entry, True, True, 0)
        grow.pack_start(self._button(_("Set goal"), self._on_goal_set), False, False, 0)
        box.pack_start(grow, False, False, 0)

        tiles = Gtk.Box(spacing=8)
        self._ov_tiles = {}
        for key, label in (("tasks", _("Tasks in progress")), ("problems", _("Open problems")),
                           ("decisions", _("Open decisions")), ("focus", _("Team focus")),
                           ("usage", _("Weighted tokens today"))):
            frame = Gtk.Frame(label=label)
            val = Gtk.Label(label="—")
            val.set_margin_start(8); val.set_margin_end(8); val.set_margin_top(2); val.set_margin_bottom(2)
            frame.add(val)
            tiles.pack_start(frame, True, True, 0)
            self._ov_tiles[key] = val
        box.pack_start(tiles, False, False, 0)

        # Graf: cel → kamienie → zadania. Rysowany Cairo w DrawingArea (bez nowych zależności),
        # układ warstwowy; dane trzymamy w self._ov_plan i przerysowujemy po odświeżeniu.
        self._ov_plan = {"goal": "", "nodes": [], "edges": []}
        self._ov_canvas = Gtk.DrawingArea()
        self._ov_canvas.set_size_request(-1, 380 if self.dashboard else 220)
        self._ov_canvas.connect("draw", self._draw_plan)
        sw_c = Gtk.ScrolledWindow()
        sw_c.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        sw_c.add(self._ov_canvas)
        box.pack_start(sw_c, False, False, 0)

        # Kolejka „Co wymaga decyzji": alarmy z F5 + otwarte DECYZJA: z przeglądu.
        self._ov_queue_store = Gtk.ListStore(str, str, str, str)     # rodzaj, wątek, treść, meldunek
        self._ov_queue, sw_q = self._tree([_("Kind"), _("Thread"), _("What needs a decision")],
                                          self._ov_queue_store)
        box.pack_start(sw_q, True, True, 0)

        row = Gtk.Box(spacing=6)
        row.pack_start(self._button(_("Copy report line"), self._on_copy_queue_item), False, False, 0)
        row.pack_start(self._button(_("Refresh"), lambda _b: self._load_overview()), False, False, 0)
        self._ov_status = Gtk.Label(xalign=0)
        row.pack_start(self._ov_status, True, True, 0)
        box.pack_start(row, False, False, 0)
        self.notebook.append_page(box, Gtk.Label(label=_("Overview")))

    def _load_overview(self):
        c = self._make_client()
        if c is None:
            return
        self._async(lambda: {"overview": c.fleet_overview(), "plan": _json_or_empty(c.fleet_plan())},
                    self._fill_overview)

    def _fill_overview(self, data) -> bool:
        data = data or {}
        o = data.get("overview") or {}
        plan = data.get("plan") or {}
        goal = (o.get("goal") or plan.get("goal") or "").strip()
        self._ov_goal.set_markup("<b>" + _("Goal") + ":</b> " + GLib.markup_escape_text(
            goal or _("no plan — import zadania/PLAN.md with btfleet")))
        w_toku = o.get("tasks_in_progress") or []
        self._ov_tiles["tasks"].set_text(f"{len(w_toku)} / {o.get('tasks_total', 0)}")
        self._ov_tiles["problems"].set_text(str(len(o.get("problems_open") or [])))
        self._ov_tiles["decisions"].set_text(str(len(o.get("open_decisions") or [])))
        udzial = (o.get("focus") or {}).get("share_main_pct")
        self._ov_tiles["focus"].set_text(_("no data") if udzial is None else f"{udzial:.0f}% " + _("main"))
        self._ov_tiles["usage"].set_text(f"{float(o.get('usage_today_weighted') or 0):,.0f}".replace(",", " "))

        self._ov_plan = {"goal": goal, "nodes": plan.get("nodes") or [], "edges": plan.get("edges") or []}
        self._ov_canvas.queue_draw()

        self._ov_queue_store.clear()
        for a in o.get("alerts") or []:
            meld = f"[{a.get('thread', '')}] DECYZJA: {a.get('detail', '')} · A) … B) …"
            self._ov_queue_store.append([a.get("kind", ""), a.get("thread", ""),
                                         f"{a.get('detail', '')} ({a.get('info', '')})" if a.get("info") else a.get("detail", ""),
                                         meld])
        for d in o.get("open_decisions") or []:
            meld = f"[{d.get('thread', '')}] DECYZJA: odpowiedź dla @{d.get('od', '')}: A) …"
            self._ov_queue_store.append([_("decision"), d.get("thread", ""),
                                         f"@{d.get('od', '')}: {d.get('tekst', '')}", meld])
        braki = o.get("missing_brief") or []
        if braki:
            self._ov_queue_store.append([_("missing brief"), ", ".join(braki),
                                         _("plan nodes without a ZAD card"), "[ZAD-nnn] STATUS: plan"])
        n = len(self._ov_queue_store)
        self._ov_status.set_text(_("nothing needs a decision") if n == 0 else
                                 _("{n} items need a decision").format(n=n))
        return False

    def _on_goal_set(self, _b):
        c = self._make_client()
        text = self._goal_entry.get_text().strip()
        if c is None or not text:
            return
        def _done(r):
            self._ov_status.set_text(_("goal set; notified: ") + ", ".join((r or {}).get("notified") or []))
            self._goal_entry.set_text("")
            self._load_overview()
            return False
        self._async(lambda: c.fleet_goal_set(text), _done)

    def _on_copy_queue_item(self, _b):
        sel = self._ov_queue.get_selection()
        model, it = sel.get_selected()
        if it is None:
            return
        tekst = model[it][3]
        try:
            clip = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
            clip.set_text(tekst, -1)
            self._ov_status.set_text(_("copied: ") + tekst[:60])
        except Exception:                                 # noqa: BLE001 — schowek bywa niedostępny (Xvfb)
            self._ov_status.set_text(tekst)

    def _draw_plan(self, area, cr):
        """Układ warstwowy: cel | kamienie | zadania; kolor = status, czerwona ramka = brak briefu."""
        plan = self._ov_plan
        nodes = plan.get("nodes") or []
        alloc = area.get_allocation()
        w, h = max(alloc.width, 300), max(alloc.height, 200)
        cr.set_source_rgb(0.12, 0.12, 0.13)
        cr.rectangle(0, 0, w, h)
        cr.fill()
        if not nodes:
            cr.set_source_rgb(0.7, 0.7, 0.7)
            cr.move_to(12, 24)
            cr.show_text(_("no plan loaded"))
            return False
        warstwy = {"goal": [], "milestone": [], "task": []}
        for n in nodes:
            warstwy["task" if n["kind"] in ("task", "problem") else n["kind"]].append(n)
        kol = {"goal": 0, "milestone": 1, "task": 2}
        pos = {}
        col_w = w / 3.0
        duzy = getattr(self, "dashboard", False) or w >= 900
        font, bh = (13.0, 26) if duzy else (10.0, 22)
        cr.set_font_size(font)
        for kind, lista in warstwy.items():
            if not lista:
                continue
            krok = h / (len(lista) + 1)
            for i, n in enumerate(lista, start=1):
                pos[n["id"]] = (kol[kind] * col_w + 16, i * krok, min(col_w - 32, 300 if duzy else 200), bh)
        cr.set_line_width(1.2)
        for e in plan.get("edges") or []:
            a, b = pos.get(e["src"]), pos.get(e["dst"])
            if not a or not b:
                continue
            cr.set_source_rgb(0.45, 0.45, 0.5) if e["kind"] == "kamien" else cr.set_source_rgb(0.85, 0.6, 0.2)
            cr.move_to(a[0] + a[2], a[1] + a[3] / 2)
            cr.line_to(b[0], b[1] + b[3] / 2)
            cr.stroke()
        kolor = {"wdrozone": (0.25, 0.6, 0.3), "w_dev": (0.3, 0.55, 0.75), "w_pracy": (0.85, 0.65, 0.2),
                 "do_zatwierdzenia": (0.6, 0.5, 0.8), "do_realizacji": (0.5, 0.5, 0.5), "nowe": (0.4, 0.4, 0.4)}
        for n in nodes:
            x, y, bw, bh = pos[n["id"]]
            szary = n.get("thread") == "poboczny"
            rgb = (0.3, 0.3, 0.32) if n["kind"] in ("goal", "milestone") else kolor.get(n.get("status") or "", (0.4, 0.4, 0.4))
            if szary:
                rgb = tuple(c * 0.6 for c in rgb)
            cr.set_source_rgb(*rgb)
            cr.rectangle(x, y, bw, bh)
            cr.fill()
            if n.get("status") == "brak_briefu":
                cr.set_source_rgb(0.9, 0.2, 0.2)
                cr.set_line_width(2.0)
                cr.rectangle(x, y, bw, bh)
                cr.stroke()
            cr.set_source_rgb(1, 1, 1)
            cr.move_to(x + 6, y + bh - 7)
            etyk = n["id"] if n["kind"] != "goal" else _("GOAL")
            if n["kind"] == "milestone" and n.get("title"):
                etyk += ": " + n["title"][:30 if duzy else 22]
            cr.show_text(etyk)
        return False

    def start_overview_refresh(self) -> None:
        if self._overview_timer_id is None:
            self._overview_timer_id = GLib.timeout_add_seconds(60, self._overview_tick)

    def stop_overview_refresh(self) -> None:
        if self._overview_timer_id is not None:
            GLib.source_remove(self._overview_timer_id)
            self._overview_timer_id = None

    def _overview_tick(self) -> bool:
        if self.notebook.get_current_page() == 0 and self._make_client() is not None:
            self._load_overview()
        return True

    def _fill_estimate(self, e: dict, budget: dict) -> None:
        if budget:
            try:
                self._budget_pct.set_value(float(budget.get("target_pct") or 100))
            except (TypeError, ValueError):
                pass
            self._budget_at.set_text(str(budget.get("target_at") or ""))
        okna = e.get("windows") or {}
        if not okna:
            self._estimate_label.set_text(_("estimate: no plan samples yet"))
            return
        linie = []
        for w, o in okna.items():
            r, a = o.get("rate"), o.get("allowed")
            linie.append(f"{w}: {float(o.get('util') or 0):.0f}% · " + _("rate") + f" {r:.2f}/h" if r is not None else f"{w}: {float(o.get('util') or 0):.0f}%")
            linie[-1] += (" · " + _("allowed") + f" {a:.2f}/h") if a is not None else ""
            linie[-1] += " · " + (_("exhausts") + f" {o.get('exhaust_at')}" if o.get("exhaust_at") else _("not before reset"))
        oc = e.get("assessment") or {}
        poziom = {"obniz": _("LOWER"), "podnies": _("RAISE"), "utrzymaj": _("KEEP")}.get(oc.get("level"), "?")
        linie.append(_("recommendation") + f": {poziom}" + ("; " + "; ".join(oc.get("issues") or []) if oc.get("issues") else ""))
        self._estimate_label.set_text("\n".join(linie))

    def _on_budget_set(self, _b):
        c = self._make_client()
        if c is None:
            return
        pct, at = float(self._budget_pct.get_value()), self._budget_at.get_text().strip()
        self._async(lambda: c.fleet_budget_set(pct, at), lambda _r: self._load_tokens() or False)

    def _on_propose(self, _b):
        c = self._make_client()
        if c is None:
            return
        def _done(p):
            n = len(p or [])
            self._tokens_status.set_text(_("{n} proposals waiting in Fleet tab").format(n=n) if n
                                         else _("no proposals — assessment: keep"))
            self._load_fleet()
            return False
        self._async(c.fleet_propose, _done)

    def start_tokens_refresh(self) -> None:
        """Odświeżanie co 60 s (kryt. 4). Wołane, gdy panel jest widoczny."""
        if self._tokens_timer_id is None:
            self._tokens_timer_id = GLib.timeout_add_seconds(
                self.TOKENS_REFRESH_SEC, self._tokens_tick)

    def stop_tokens_refresh(self) -> None:
        if self._tokens_timer_id is not None:
            GLib.source_remove(self._tokens_timer_id)
            self._tokens_timer_id = None

    def _tokens_tick(self) -> bool:
        if self.notebook.get_current_page() == self.notebook.get_n_pages() - 1:
            self._load_tokens()
        return True

    # ── panel API (called by app.py) ─────────────────────────────────────

    def _refresh_page(self, num) -> bool:
        loaders = (self._load_overview, self._load_fleet, self._load_agents, self._load_groups, self._load_feed, self._load_audit,
                   self._load_tokens)
        if 0 <= num < len(loaders) and self._make_client() is not None:
            loaders[num]()
        return False

    def refresh(self):
        self._update_header()
        self._admin_row.set_no_show_all(not self._admin_row.get_visible())
        if self._make_client() is None:
            return
        self._load_groups()          # groups first: agent dialogs need them
        self._refresh_page(self.notebook.get_current_page())
        # Zegar widoku Tokeny: tyka co 60 s, ale pobiera dane wyłącznie wtedy,
        # gdy ta zakładka jest na wierzchu (ZAD-060, kryt. 4).
        self.start_tokens_refresh()
        self.start_overview_refresh()

    def set_active_tab(self, tab):
        return
