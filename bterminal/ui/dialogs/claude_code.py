"""ClaudeCodeDialog + _build_intro_prompt — Claude Code session config dialog.

The dialog collects: project_dir, name, color, prompt, resume flag,
skip_permissions flag, enabled_plugins (per-tab override).
_build_intro_prompt assembles the per-session header (rules block,
session context, Tools help) injected at session start.

Currently flat at repo root next to bterminal.py — collapses into the
target `bterminal/ui/dialogs/claude_code.py` in a later migration etap.
"""

import os
import re
import shlex
import subprocess
from datetime import datetime
from pathlib import Path

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, Pango

from bterminal.config import (
    CATPPUCCIN,
    CONFIG_DIR,
    CTX_DB,
    SESSIONS_FILE,
    _OPTIONS,
    _parse_color,
    show_error_dialog,
    show_info_dialog,
)
from bterminal.ctx.helpers import _resolve_ctx_project_name, _smart_project_name
from bterminal.docker_runtime import DEFAULT_DOCKER_OPTIONS as _DOCKER_DEFAULTS
from bterminal.i18n import _, current_language, language_english_name
from bterminal.ui.wheel_guard import guard_scroll


def _build_intro_prompt(project_name, provider_label="Claude"):
    """Build the standard intro prompt for an AI CLI session.

    Embeds ctx context directly + tool instructions for ctx, consult and tasks.

    provider_label: human-readable AI CLI name shown in the header
    sentence (e.g. "Claude Code", "GitHub Copilot CLI"). Default
    "Claude" preserves the pre-T1.9 wording so legacy callers (any
    that don't pass the new kwarg) keep their existing prompt text.
    """
    ctx_output = _fetch_ctx_output(project_name)
    tools = _tools_help(project_name)
    rules_block = _fetch_rules_block(project_name)
    global_rules = _read_global_rules()

    readme_path = Path(__file__).parent / "README.md"
    readme_hint = f" README: {readme_path}" if readme_path.exists() else ""
    header = (
        f"You are working inside BTerminal — an SSH/{provider_label} "
        f"terminal with built-in tools (ctx, consult, tasks, "
        f"memory_wizard, skills).{readme_hint}"
    )

    if ctx_output:
        base = f"{header}\n\nProject context ({project_name}):\n{ctx_output}\n\n--- Tools ---\n\n{tools}"
    else:
        base = f"{header}\n\nProject name in ctx/tasks: {project_name}\n\n--- Tools ---\n\n{tools}"

    if global_rules:
        base += "\n\n--- Global rules (BTerminal defaults) ---\n" + \
                "\n".join(f"- {r}" for r in global_rules)

    if rules_block:
        base += f"\n\n{rules_block}"

    # AI language hint (F5.c). Appended only when the user opted in
    # AND their UI language is something other than English. The hint
    # itself is always in English — it is part of the AI prompt, which
    # per project policy is locale-agnostic.
    if _OPTIONS.get("tell_ai_language", True):
        ui_lang = current_language()
        if ui_lang and ui_lang != "en":
            lang_name = language_english_name(ui_lang)
            base += (
                f"\n\n--- User language ---\n"
                f"The user prefers to communicate in {lang_name}. "
                f"Respond in that language unless the user switches."
            )

    return base


class ClaudeCodeDialog(Gtk.Dialog):
    """Dialog konfiguracji sesji Claude Code."""

    def __init__(self, parent, session=None):
        title = _("Edit Claude Session") if session else _("Add Claude Session")
        super().__init__(
            title=title,
            transient_for=parent,
            modal=True,
            destroy_with_parent=True,
        )
        # Stash for validate() — needed for duplicate-name check (#108).
        # Edit mode: skip self when checking duplicates by id; Add mode:
        # check against all existing sessions.
        self._editing_session = session
        self._parent_app = parent
        self.add_buttons(
            _("Cancel"), Gtk.ResponseType.CANCEL,
            _("OK"), Gtk.ResponseType.OK,
        )
        # Bug #53 (2026-05-07): with auto-fit (-1) the dialog grew to
        # ~700px on Copilot edit because the schema container + custom
        # prompt textview + plugin checkboxes pile up. On 768px laptop
        # screens this pushed the action area (Cancel/OK) off-screen
        # so users couldn't save. Cap the initial height + wrap content
        # in a ScrolledWindow so excess content scrolls instead of
        # pushing the buttons below the fold.
        self.set_default_size(460, 600)
        self.set_resizable(True)
        self.set_default_response(Gtk.ResponseType.OK)

        # Outer = real content_area (GtkBox above action_area).
        # Inner = scrollable VBox where all child widgets actually pack.
        # We override get_content_area() so existing pack_start calls
        # in this class and AISessionDialog land inside the scroll.
        outer = Gtk.Dialog.get_content_area(self)
        outer.set_border_width(0)
        outer.set_spacing(0)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        outer.pack_start(scrolled, True, True, 0)

        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        inner.set_border_width(12)
        scrolled.add(inner)

        # Stash so the override below can return it. Subclasses calling
        # self.get_content_area() get this inner box.
        self._content_inner = inner

        box = self._content_inner
        box.set_border_width(12)
        box.set_spacing(10)

        # Name, Folder, Color grid
        grid = Gtk.Grid(column_spacing=12, row_spacing=8)
        box.pack_start(grid, False, False, 0)

        for i, text in enumerate([_("Name:"), _("Folder:"), _("Project dir:")]):
            lbl = Gtk.Label(label=text, halign=Gtk.Align.END)
            grid.attach(lbl, 0, i, 1, 1)

        self.entry_name = Gtk.Entry(hexpand=True)
        grid.attach(self.entry_name, 1, 0, 1, 1)

        self.folder_combo = Gtk.ComboBoxText.new_with_entry()
        self.folder_combo.set_hexpand(True)
        for f in sorted({
            s.get("folder", "").strip()
            for s in parent.claude_manager.all()
            if s.get("folder", "").strip()
        }):
            self.folder_combo.append_text(f)
        self.folder_combo.get_child().set_placeholder_text(_("(optional) folder for grouping"))
        grid.attach(self.folder_combo, 1, 1, 1, 1)

        dir_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.entry_project_dir = Gtk.Entry(hexpand=True)
        self.entry_project_dir.set_placeholder_text(_("path to project directory (required)"))
        dir_box.pack_start(self.entry_project_dir, True, True, 0)
        btn_browse = Gtk.Button(label=_("Browse…"))
        btn_browse.connect("clicked", self._on_browse_dir)
        dir_box.pack_start(btn_browse, False, False, 0)
        grid.attach(dir_box, 1, 2, 1, 1)

        self.lbl_ctx_status = Gtk.Label(xalign=0)
        grid.attach(self.lbl_ctx_status, 1, 3, 1, 1)

        # ── Agent identity (Comms, 2026-09) ──────────────────────────────
        # Provider-agnostic, so it lives in the base dialog and is inherited
        # by AISessionDialog. Stored as session["agent_identity"].
        box.pack_start(Gtk.Separator(), False, False, 2)
        lbl_ident = Gtk.Label(label=_("Agent identity (Comms):"), halign=Gtk.Align.START)
        box.pack_start(lbl_ident, False, False, 0)
        lbl_ident_hint = Gtk.Label(
            label=_("Login registers this tab on the Comms hub so other agents can "
                    "message it. Leave empty to keep the session out of Comms."),
            halign=Gtk.Align.START, xalign=0, wrap=True, max_width_chars=60,
        )
        lbl_ident_hint.get_style_context().add_class("dim-label")
        box.pack_start(lbl_ident_hint, False, False, 0)

        ident_grid = Gtk.Grid(column_spacing=12, row_spacing=8)
        box.pack_start(ident_grid, False, False, 0)
        for i, text in enumerate([_("Login:"), _("Role:"), _("Description:"), _("Group:")]):
            ident_grid.attach(Gtk.Label(label=text, halign=Gtk.Align.END), 0, i, 1, 1)
        self.entry_agent_group = Gtk.Entry(hexpand=True)
        self.entry_agent_group.set_placeholder_text("default")
        ident_grid.attach(self.entry_agent_group, 1, 3, 1, 1)
        self.entry_agent_login = Gtk.Entry(hexpand=True)
        self.entry_agent_login.set_placeholder_text(_("e.g. backend-dev (unique on the hub)"))
        ident_grid.attach(self.entry_agent_login, 1, 0, 1, 1)
        self.combo_agent_role = Gtk.ComboBoxText.new_with_entry()
        self.combo_agent_role.set_hexpand(True)
        for role in ("agent", "lead", "developer", "reviewer", "qa", "writer", "researcher"):
            self.combo_agent_role.append_text(role)
        self.combo_agent_role.get_child().set_placeholder_text(_("role shown to other agents"))
        ident_grid.attach(self.combo_agent_role, 1, 1, 1, 1)
        self.entry_agent_desc = Gtk.Entry(hexpand=True)
        self.entry_agent_desc.set_placeholder_text(_("one line: what this agent works on"))
        ident_grid.attach(self.entry_agent_desc, 1, 2, 1, 1)
        self._agent_token = ""  # issued by the hub at first registration; preserved on edit

        # Separator
        box.pack_start(Gtk.Separator(), False, False, 2)

        # Sudo checkbox
        self.chk_sudo = Gtk.CheckButton(label=_("Run with sudo (asks for password)"))
        self.chk_sudo.set_active(True)
        box.pack_start(self.chk_sudo, False, False, 0)

        # Resume session checkbox
        self.chk_resume = Gtk.CheckButton(label=_("Resume last session (--resume)"))
        self.chk_resume.set_active(False)
        box.pack_start(self.chk_resume, False, False, 0)

        # Skip permissions checkbox
        self.chk_skip_perms = Gtk.CheckButton(label=_("Skip permissions (--dangerously-skip-permissions)"))
        self.chk_skip_perms.set_active(True)
        box.pack_start(self.chk_skip_perms, False, False, 0)

        # R63 (ZAD-036): tryb uruchomienia — natywnie albo w kontenerze.
        box.pack_start(Gtk.Separator(), False, False, 2)
        self.chk_docker = Gtk.CheckButton(label=_("Run in a Docker container"))
        self.chk_docker.set_tooltip_text(
            _("The session starts in an isolated container: the project directory is mounted at /work and the agent configuration lives in the session directory on the host.")
        )
        box.pack_start(self.chk_docker, False, False, 0)

        self._docker_grid = Gtk.Grid(column_spacing=12, row_spacing=6)
        self._docker_grid.set_margin_start(24)
        for i, text in enumerate([_("Image:"), _("Memory:"), _("CPU:")]):
            self._docker_grid.attach(Gtk.Label(label=text, halign=Gtk.Align.END), 0, i, 1, 1)
        self.entry_docker_image = Gtk.Entry(hexpand=True)
        self.entry_docker_image.set_placeholder_text(_DOCKER_DEFAULTS["image"])
        self._docker_grid.attach(self.entry_docker_image, 1, 0, 1, 1)
        self.entry_docker_memory = Gtk.Entry(hexpand=True)
        self.entry_docker_memory.set_placeholder_text(_DOCKER_DEFAULTS["memory"])
        self._docker_grid.attach(self.entry_docker_memory, 1, 1, 1, 1)
        self.entry_docker_cpus = Gtk.Entry(hexpand=True)
        self.entry_docker_cpus.set_placeholder_text(_DOCKER_DEFAULTS["cpus"])
        self._docker_grid.attach(self.entry_docker_cpus, 1, 2, 1, 1)
        box.pack_start(self._docker_grid, False, False, 0)
        self.chk_docker.connect(
            "toggled", lambda chk: self._docker_grid.set_sensitive(chk.get_active()),
        )
        self._docker_grid.set_sensitive(False)

        # Custom prompt (appended after standard intro)
        lbl = Gtk.Label(label=_("Custom prompt (optional, appended after standard intro):"), halign=Gtk.Align.START)
        box.pack_start(lbl, False, False, 0)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_min_content_height(80)
        self.textview = Gtk.TextView()
        self.textview.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        scrolled.add(self.textview)
        box.pack_start(scrolled, True, True, 0)

        # Per-tab plugin selector (Etap 8)
        box.pack_start(Gtk.Separator(), False, False, 2)
        lbl_plugins = Gtk.Label(
            label=_("Plugins for this project:"), halign=Gtk.Align.START,
        )
        box.pack_start(lbl_plugins, False, False, 0)
        lbl_plugins_hint = Gtk.Label(
            label=_("Untick plugins that should not be injected into this session's intro prompt. "
                  "Saved per project — reopening this session respects the choice."),
            halign=Gtk.Align.START,
            xalign=0,
            wrap=True,
            max_width_chars=60,
        )
        lbl_plugins_hint.get_style_context().add_class("dim-label")
        box.pack_start(lbl_plugins_hint, False, False, 0)

        self._plugin_checks: dict = {}
        saved_enabled = None
        if session and isinstance(session.get("enabled_plugins"), list):
            saved_enabled = set(session["enabled_plugins"])

        plugins_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        available = _list_available_plugins(parent) if hasattr(parent, "_plugins") else []
        for entry in available:
            name = entry["name"]
            tag = "[GTK]" if entry["type"] == "gtk" else "[sidecar]"
            label = f"{tag} {entry['title']}"
            if entry["title"] != name:
                label += f"  ({name})"
            chk = Gtk.CheckButton(label=label)
            if saved_enabled is not None:
                chk.set_active(name in saved_enabled)
            else:
                chk.set_active(False)
            self._plugin_checks[name] = chk
            plugins_box.pack_start(chk, False, False, 0)
        if not available:
            empty_lbl = Gtk.Label(
                label=_("(no plugins or sidecar manifests available)"),
                halign=Gtk.Align.START,
            )
            empty_lbl.get_style_context().add_class("dim-label")
            plugins_box.pack_start(empty_lbl, False, False, 0)

        plugins_scroll = Gtk.ScrolledWindow()
        plugins_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        plugins_scroll.set_min_content_height(120)
        plugins_scroll.add(plugins_box)
        box.pack_start(plugins_scroll, False, False, 0)

        # Edit mode: fill fields
        if session:
            self.entry_name.set_text(session.get("name", ""))
            self.folder_combo.get_child().set_text(session.get("folder", ""))
            self.chk_sudo.set_active(session.get("sudo", True))
            self.chk_resume.set_active(session.get("resume", True))
            self.chk_skip_perms.set_active(session.get("skip_permissions", True))
            self.entry_project_dir.set_text(session.get("project_dir", ""))
            ident = session.get("agent_identity") or {}
            if isinstance(ident, dict):
                self.entry_agent_login.set_text(ident.get("login", "") or "")
                self.combo_agent_role.get_child().set_text(ident.get("role", "") or "")
                self.entry_agent_desc.set_text(ident.get("description", "") or "")
                self.entry_agent_group.set_text(ident.get("group", "") or "")
                self._agent_token = ident.get("token", "") or ""
            self.chk_docker.set_active(session.get("run_mode") == "docker")
            self._docker_grid.set_sensitive(self.chk_docker.get_active())
            docker_cfg = session.get("docker") or {}
            self.entry_docker_image.set_text(str(docker_cfg.get("image", "") or ""))
            self.entry_docker_memory.set_text(str(docker_cfg.get("memory", "") or ""))
            self.entry_docker_cpus.set_text(str(docker_cfg.get("cpus", "") or ""))
            prompt = session.get("prompt", "")
            if prompt:
                self.textview.get_buffer().set_text(prompt)

        self.show_all()
        guard_scroll(self)
        self._update_ctx_status()

    def get_content_area(self):  # noqa: D401 — Gtk override
        """Return the scrollable inner box (bug #53 wrap). Subclasses
        call self.get_content_area() to add their widgets — those
        land inside the scroll, so the dialog never pushes its
        action area off-screen on tall content."""
        # During base __init__ self._content_inner doesn't exist yet —
        # fall through to the real Gtk content area for that early
        # call (we only set up self._content_inner after that point).
        inner = getattr(self, "_content_inner", None)
        if inner is not None:
            return inner
        return Gtk.Dialog.get_content_area(self)

    def get_data(self):
        buf = self.textview.get_buffer()
        start, end = buf.get_bounds()
        prompt = buf.get_text(start, end, False).strip()
        return {
            "name": self.entry_name.get_text().strip(),
            "folder": self.folder_combo.get_child().get_text().strip(),
            "sudo": self.chk_sudo.get_active(),
            "resume": self.chk_resume.get_active(),
            "skip_permissions": self.chk_skip_perms.get_active(),
            "prompt": prompt,
            "project_dir": self.entry_project_dir.get_text().strip(),
            "run_mode": "docker" if self.chk_docker.get_active() else "native",
            "docker": self._docker_data(),
            "enabled_plugins": sorted(
                name for name, chk in self._plugin_checks.items() if chk.get_active()
            ),
            "agent_identity": {
                "login": self.entry_agent_login.get_text().strip(),
                "role": self.combo_agent_role.get_child().get_text().strip(),
                "description": self.entry_agent_desc.get_text().strip(),
                "group": self.entry_agent_group.get_text().strip(),
                "token": self._agent_token,
            },
        }

    def preset_docker(self, enabled=True):
        """Zaznacz tryb kontenerowy w świeżym dialogu („Nowa sesja w
        Dockerze…”, ZAD-043). Obraz i limity zostają domyślne."""
        self.chk_docker.set_active(bool(enabled))
        self._docker_grid.set_sensitive(bool(enabled))

    def _docker_data(self):
        """Ustawienia kontenera z dialogu; puste pola zostawiamy pustym napisem,
        a wartości domyślne dokłada docker_runtime.docker_options."""
        return {
            "image": self.entry_docker_image.get_text().strip(),
            "memory": self.entry_docker_memory.get_text().strip(),
            "cpus": self.entry_docker_cpus.get_text().strip(),
        }

    def _docker_ready(self, data):
        """Docker w PATH, demon żyje, obraz jest — inaczej komunikat po polsku."""
        from bterminal import docker_runtime

        probe = {
            "provider": (self._editing_session or {}).get("provider", "claude"),
            "provider_options": {"run_mode": "docker", "docker": data.get("docker") or {}},
        }
        ok, message = docker_runtime.validate(probe)
        if not ok:
            self._show_error(
                f"{message}\n\n" + _("The session stays native — you can turn container "
                                        "mode back on once the condition is met.")
            )
        return ok

    def validate(self):
        data = self.get_data()
        # Clear any previous error highlight from the name entry
        # (so re-attempting after fixing the name removes the red border).
        self.entry_name.get_style_context().remove_class("error")
        if not data["name"]:
            self.entry_name.get_style_context().add_class("error")
            self._show_error(_("Name is required."))
            return False
        # #108: duplicate-name check. New session must NOT share name
        # with any existing saved session (across providers — names
        # are global). Edit mode: skip self by id.
        if self._parent_app and hasattr(self._parent_app, "claude_manager"):
            editing_id = (self._editing_session or {}).get("id")
            for s in self._parent_app.claude_manager.all():
                if s.get("id") == editing_id:
                    continue  # skip self when editing
                if s.get("name", "").strip() == data["name"]:
                    self.entry_name.get_style_context().add_class("error")
                    self._show_error(
                        _("Session name '{name}' is already in use. "
                          "Choose a unique name.").format(name=data['name'])
                    )
                    return False
        if not data["project_dir"]:
            self._show_error(_("Project directory is required."))
            return False
        if not os.path.isdir(data["project_dir"]):
            self._show_error(_("Directory does not exist:\n{path}").format(path=data['project_dir']))
            return False
        # R63: tryb kontenerowy zapisujemy tylko wtedy, gdy da się go
        # uruchomić — brak dockera albo obrazu zostawia sesję natywną,
        # zamiast dawać zakładkę, która wywali się przy starcie.
        if data.get("run_mode") == "docker" and not self._docker_ready(data):
            self.chk_docker.set_active(False)
            return False
        return True

    def _show_error(self, msg):
        show_error_dialog(self, msg)

    def _on_browse_dir(self, button):
        dlg = Gtk.FileChooserDialog(
            title=_("Select project directory"),
            parent=self,
            action=Gtk.FileChooserAction.SELECT_FOLDER,
        )
        dlg.add_buttons(
            _("Cancel"), Gtk.ResponseType.CANCEL,
            _("Open"), Gtk.ResponseType.OK,
        )
        if dlg.run() == Gtk.ResponseType.OK:
            path = dlg.get_filename()
            self.entry_project_dir.set_text(path)
            basename = os.path.basename(path.rstrip("/"))
            if not self.entry_name.get_text().strip():
                self.entry_name.set_text(basename)
            self._update_ctx_status()
        dlg.destroy()

    def _update_ctx_status(self):
        project_dir = self.entry_project_dir.get_text().strip()
        if not project_dir:
            self.lbl_ctx_status.set_text("")
            return
        name = os.path.basename(project_dir.rstrip("/"))
        if _is_ctx_project_registered(name):
            self.lbl_ctx_status.set_markup(
                "<small>\u2713 "
                + _('Ctx project "<b>{name}</b>" is registered').format(
                    name=GLib.markup_escape_text(name))
                + "</small>"
            )
        else:
            self.lbl_ctx_status.set_markup(
                _("<small>\u2139 New project \u2014 ctx wizard will guide you after save</small>")
            )


