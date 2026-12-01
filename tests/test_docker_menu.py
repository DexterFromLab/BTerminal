"""Docker z menu kontekstowego paska sesji (ZAD-043).

Jednorazowe uruchomienie sesji w kontenerze (i z powrotem natywnie) nie
może ruszyć zapisanego wpisu w `ai_sessions.json`; pozycja menu ma być
nieaktywna z czytelną podpowiedzią, gdy Dockera nie da się użyć.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from bterminal import docker_runtime as dr
from bterminal.i18n import _
from bterminal.models import AISessionManager
from bterminal.ui import sidebar as sidebar_mod
from bterminal.ui.sidebar import docker_menu_state, resolve_last_session_id


REPO_ROOT = Path(__file__).resolve().parent.parent
APP_PY = REPO_ROOT / "bterminal" / "app.py"


@pytest.fixture(autouse=True)
def _clean_probe_cache():
    dr.reset_probe_cache()
    yield
    dr.reset_probe_cache()


def docker_session():
    entry = {"id": "c1", "name": "Programista", "provider": "claude",
             "project_dir": "/tmp", "provider_options": {"run_mode": "docker"}}
    AISessionManager.__new__(AISessionManager).validate_entry(entry)
    return entry


def native_session():
    return {"id": "c1", "name": "Programista", "provider": "claude",
            "project_dir": "/tmp", "provider_options": {"resume": True}}


# ─── nadpisanie trybu tylko na ten raz ──────────────────────────────────────

def test_override_does_not_touch_the_saved_entry():
    saved = native_session()
    before = repr(saved)
    clone = dr.with_run_mode(saved, "docker")
    assert dr.is_docker(clone)
    assert clone is not saved
    assert clone["provider_options"] is not saved["provider_options"]
    assert repr(saved) == before, "nadpisanie trybu zmieniło zapisaną sesję"


def test_override_keeps_other_session_options():
    clone = dr.with_run_mode(native_session(), "docker")
    assert clone["provider_options"]["resume"] is True
    assert clone["name"] == "Programista"


def test_override_back_to_native_drops_container_options():
    clone = dr.with_run_mode(docker_session(), "native")
    assert dr.run_mode(clone) == "native"
    assert "docker" not in clone["provider_options"]


def test_override_uses_default_image_when_session_has_none():
    clone = dr.with_run_mode(native_session(), "docker")
    assert dr.docker_options(clone)["image"] == dr.DEFAULT_DOCKER_OPTIONS["image"]


def test_unknown_mode_falls_back_to_native():
    assert dr.run_mode(dr.with_run_mode(native_session(), "kubernetes")) == "native"


# ─── stan pozycji menu ──────────────────────────────────────────────────────

def test_menu_item_disabled_with_validation_message(monkeypatch):
    monkeypatch.setattr(dr, "docker_available", lambda: True)
    monkeypatch.setattr(dr, "image_available", lambda image: False)
    ok, hint = docker_menu_state(native_session())
    assert ok is False
    assert dr.DEFAULT_DOCKER_OPTIONS["image"] in hint
    assert "build.sh" in hint


def test_menu_item_disabled_without_docker(monkeypatch):
    monkeypatch.setattr(dr.shutil, "which", lambda name: None)
    ok, hint = docker_menu_state(native_session())
    assert ok is False
    assert "docker" in hint.lower()


def test_menu_item_enabled_when_docker_is_ready(monkeypatch):
    monkeypatch.setattr(dr, "docker_available", lambda: True)
    monkeypatch.setattr(dr, "image_available", lambda image: True)
    monkeypatch.setattr(dr.shutil, "which", lambda name: "/usr/bin/docker")
    ok, hint = docker_menu_state(native_session())
    assert ok is True
    assert hint == _("Run this session in a container just this once — "
                     "session settings stay unchanged.")


def test_menu_item_disabled_for_provider_without_container_mode(monkeypatch):
    monkeypatch.setattr(dr, "docker_available", lambda: True)
    monkeypatch.setattr(dr, "image_available", lambda image: True)
    session = {**native_session(), "provider": "copilot"}
    ok, hint = docker_menu_state(session)
    assert ok is False
    assert "copilot" in hint.lower()


def test_probe_result_is_cached_so_the_menu_does_not_block(monkeypatch):
    """`docker info` potrafi mielić sekundy — menu kontekstowe nie może pytać
    o to przy każdym otwarciu."""
    calls = []
    monkeypatch.setattr(dr.shutil, "which", lambda name: "/usr/bin/docker")

    def fake_run(argv, **kwargs):
        calls.append(argv)
        return MagicMock(returncode=0)

    monkeypatch.setattr(dr.subprocess, "run", fake_run)
    for _ in range(5):
        dr.validate(native_session())
    assert len(calls) == 2, f"sondy powtórzone: {calls}"
    dr.reset_probe_cache()
    dr.validate(native_session())
    assert len(calls) == 4


# ─── ostatnia sesja ─────────────────────────────────────────────────────────

def test_last_session_prefers_the_one_from_this_process():
    assert resolve_last_session_id("c9", {"last_session_id": "c1"}) == "c9"


def test_last_session_falls_back_to_options():
    assert resolve_last_session_id("", {"last_session_id": "c1"}) == "c1"


def test_last_session_empty_when_nothing_was_opened():
    assert resolve_last_session_id(None, {}) == ""


# ─── kontrakt w app.py ──────────────────────────────────────────────────────

def test_open_claude_tab_accepts_run_mode_override():
    src = APP_PY.read_text(encoding="utf-8")
    assert re.search(r"def open_claude_tab\(self, config, run_mode_override=None\)", src)


def test_one_off_run_looks_like_a_container_tab():
    """Kryterium 3: uruchomienie jednorazowe dostaje ten sam dopisek „docker”
    (i zieloną ramkę, bo o klasie decyduje ten sam dopisek) co sesja zapisana
    jako kontenerowa — a podpowiedź mówi, że to na jeden raz."""
    from bterminal.app import docker_tab_decoration

    one_off = dr.with_run_mode(native_session(), "docker")
    badge, tooltip = docker_tab_decoration(one_off, "Programista", one_off=True)
    saved_badge, saved_tooltip = docker_tab_decoration(
        docker_session(), "Programista", one_off=False)

    assert badge == saved_badge == "docker"
    assert dr.container_name(one_off) in tooltip
    assert dr.docker_options(one_off)["image"] in tooltip
    assert tooltip.endswith(" " + _("(one-off)"))
    assert not saved_tooltip.endswith(" " + _("(one-off)"))


def test_native_tab_has_no_docker_badge():
    from bterminal.app import docker_tab_decoration

    badge, tooltip = docker_tab_decoration(native_session(), "Programista")
    assert badge is None
    assert tooltip == "Programista"


def test_one_off_native_run_says_it_is_one_off():
    """Druga strona: sesja zapisana jako kontenerowa, uruchomiona natywnie."""
    from bterminal.app import docker_tab_decoration

    one_off = dr.with_run_mode(docker_session(), "native")
    badge, tooltip = docker_tab_decoration(one_off, "Programista", one_off=True)
    assert badge is None
    assert tooltip == "Programista " + _("(one-off)")


def test_ctrl_shift_d_runs_selected_session_in_docker():
    src = APP_PY.read_text(encoding="utf-8")
    handler = src[src.index("def _on_key_press"):]
    handler = handler[:handler.index("\n    def ", 1)]
    assert "Gdk.KEY_D" in handler and "run_selected_session_in_docker" in handler


def test_last_session_id_is_persisted_partially():
    """Zapamiętanie ostatniej sesji nie może przepisać całych opcji."""
    src = APP_PY.read_text(encoding="utf-8")
    body = src[src.index("def _remember_last_ai_session"):]
    body = body[:body.index("\n    def ", 1)]
    assert 'save_options({"last_session_id": session_id})' in body


# ─── menu w prawdziwym pasku (GTK) ──────────────────────────────────────────

pytestmark_gtk = pytest.mark.skipif(
    not os.environ.get("DISPLAY"), reason="wymaga X (Xvfb)")


def _sidebar_with_session(session, monkeypatch):
    import gi
    gi.require_version("Gtk", "3.0")
    from bterminal.ui.sidebar import SessionSidebar

    app = MagicMock()
    app.session_manager.all.return_value = []
    app.ai_manager.all.return_value = [session]
    app.claude_manager = app.ai_manager
    app.claude_manager.get = lambda sid: session if sid == session["id"] else None
    app._last_ai_session_id = session["id"]
    return SessionSidebar(app), app


@pytestmark_gtk
def test_context_menu_runs_session_in_container_without_saving(monkeypatch):
    monkeypatch.setattr(dr, "docker_available", lambda: True)
    monkeypatch.setattr(dr, "image_available", lambda image: True)
    session = native_session()
    sidebar, app = _sidebar_with_session(session, monkeypatch)
    try:
        sidebar.run_claude_session("c1", "docker")
        app.open_claude_tab.assert_called_once()
        args, kwargs = app.open_claude_tab.call_args
        assert kwargs["run_mode_override"] == "docker"
        assert args[0] is session
        assert dr.run_mode(session) == "native", "zapisana sesja zmieniła tryb"
        app.claude_manager.update.assert_not_called()
    finally:
        sidebar.destroy()


@pytestmark_gtk
def test_bar_menu_offers_new_and_last_docker_session(monkeypatch):
    monkeypatch.setattr(dr, "docker_available", lambda: True)
    monkeypatch.setattr(dr, "image_available", lambda image: True)
    sidebar, app = _sidebar_with_session(native_session(), monkeypatch)
    try:
        labels = [i.get_label() for i in sidebar._docker_menu_items()]
        assert labels == [_("New session in Docker…"), _("Last session in Docker")]
        assert all(i.get_sensitive() for i in sidebar._docker_menu_items())
    finally:
        sidebar.destroy()


@pytestmark_gtk
def test_last_docker_session_disabled_without_history(monkeypatch):
    from bterminal import config as cfg

    monkeypatch.setattr(dr, "docker_available", lambda: True)
    monkeypatch.setattr(dr, "image_available", lambda image: True)
    monkeypatch.setitem(cfg._OPTIONS, "last_session_id", "")
    sidebar, app = _sidebar_with_session(native_session(), monkeypatch)
    app._last_ai_session_id = ""
    try:
        item_last = sidebar._docker_menu_items()[1]
        assert not item_last.get_sensitive()
    finally:
        sidebar.destroy()


@pytestmark_gtk
def test_ai_dialog_saves_container_mode(monkeypatch):
    """Regresja: dialog „AI Session” gubił run_mode przy zapisie (schemat
    providera go nie zna), więc sesja kontenerowa zakładała się jako natywna."""
    import gi
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk

    from bterminal.ui.dialogs.ai_session import AISessionDialog

    parent = Gtk.Window()
    parent.claude_manager = MagicMock()
    parent.claude_manager.all.return_value = []
    dlg = AISessionDialog(parent)
    try:
        dlg.preset_docker(True)
        dlg.entry_docker_image.set_text("bterminal/agent:java")
        entry = dlg.get_data()
        entry["name"] = "kontener"
        AISessionManager.__new__(AISessionManager).validate_entry(entry)
        assert dr.is_docker(entry)
        assert dr.docker_options(entry)["image"] == "bterminal/agent:java"
    finally:
        dlg.destroy()


@pytestmark_gtk
def test_new_docker_session_dialog_starts_with_container_mode(monkeypatch):
    import gi
    gi.require_version("Gtk", "3.0")
    from bterminal.ui.dialogs.ai_session import AISessionDialog

    from gi.repository import Gtk

    parent = Gtk.Window()
    parent.claude_manager = MagicMock()
    parent.claude_manager.all.return_value = []
    dlg = AISessionDialog(parent)
    try:
        assert dlg.chk_docker.get_active() is False
        dlg.preset_docker(True)
        assert dlg.chk_docker.get_active() is True
        assert dlg._docker_grid.get_sensitive() is True
        data = dlg.get_data()
        assert data["provider_options"]["run_mode"] == "docker"
        # Puste pola = wartości domyślne dokłada docker_runtime.
        assert dr.docker_options(data)["image"] == dr.DEFAULT_DOCKER_OPTIONS["image"]
    finally:
        dlg.destroy()
