"""Unit tests for bterminal/comms/identity.py + intro.py — no GTK.

register_tab() is exercised against a real CommsServer on an ephemeral port
with duck-typed app/tab objects; everything else is pure.
"""

import types

import pytest

from bterminal.comms import identity, intro
from bterminal.comms.db import CommsDB
from bterminal.comms.server import CommsServer


# ── options / url ────────────────────────────────────────────────────────────

def test_comms_options_defaults_and_merge():
    o = identity.comms_options({})
    assert o["mode"] == "off" and o["port"] == 7781 and o["bind"] == "0.0.0.0"
    o = identity.comms_options({"comms": {"mode": "client", "url": "http://h:1/", "port": "9000", "junk": 1}})
    assert o["mode"] == "client" and o["port"] == 9000 and "junk" not in o
    o = identity.comms_options({"comms": {"port": "abc"}})
    assert o["port"] == 7781
    o = identity.comms_options({"comms": "not-a-dict"})
    assert o["mode"] == "off"


def test_client_url_per_mode():
    assert identity.client_url({"comms": {"mode": "off"}}) == ""
    assert identity.client_url({"comms": {"mode": "server", "port": 7799}}) == "http://127.0.0.1:7799"
    assert identity.client_url({"comms": {"mode": "client", "url": "http://hub:7781/"}}) == "http://hub:7781"
    assert identity.comms_enabled({"comms": {"mode": "client"}})
    assert not identity.comms_enabled({})


# ── identity / env ───────────────────────────────────────────────────────────

def test_get_identity_normalises():
    assert identity.get_identity(None) == {"login": "", "role": "agent", "description": "", "group": "", "token": ""}
    cfg = {"agent_identity": {"login": " dev ", "role": "", "description": " x ", "group": " devs ", "token": "t"}}
    assert identity.get_identity(cfg) == {"login": "dev", "role": "agent", "description": "x", "group": "devs", "token": "t"}
    assert identity.has_identity(cfg) and not identity.has_identity({"agent_identity": "bad"})


def test_spawn_env_exports_are_shell_safe():
    ident = {"login": "dev", "role": "lead reviewer", "token": "a'b$c", "description": ""}
    out = identity.spawn_env_exports(ident, "http://hub:7781", "sess123")
    assert "export BTERMINAL_COMMS_URL=http://hub:7781\n" in out
    assert "export BTERMINAL_AGENT_LOGIN=dev\n" in out
    assert "export BTERMINAL_AGENT_ROLE='lead reviewer'\n" in out
    assert "export BTERMINAL_AGENT_TOKEN='a'\"'\"'b$c'\n" in out
    assert "export BTERMINAL_SESSION_ID=sess123\n" in out
    assert identity.spawn_env_exports({"login": ""}, "http://x", "s") == ""
    assert identity.spawn_env_exports(ident, "", "s") == ""


# ── register_tab against a live hub ──────────────────────────────────────────

class _Manager:
    def __init__(self, sessions):
        self.sessions = sessions
        self.saved = 0

    def all(self):
        return self.sessions

    def save(self):
        self.saved += 1


@pytest.fixture
def hub(tmp_path):
    srv = CommsServer(CommsDB(str(tmp_path / "ctx.db")), bind="127.0.0.1", port=0, admin_token="adm").start()
    yield srv
    srv.stop()


def _app_and_tab(hub, login="dev", token=""):
    cfg = {"id": "s1", "provider": "claude", "project_dir": "/tmp/p",
           "agent_identity": {"login": login, "role": "developer", "description": "does API", "token": token}}
    app = types.SimpleNamespace(comms_server=None, claude_manager=_Manager([cfg]))
    tab = types.SimpleNamespace(ai_config=cfg)
    options = {"comms": {"mode": "client", "url": f"http://127.0.0.1:{hub.port}", "join_token": hub.join_token}}
    return app, tab, cfg, options


def test_register_tab_issues_and_persists_token(hub):
    app, tab, cfg, options = _app_and_tab(hub)
    ob = identity.register_tab(app, tab, options)
    assert ob and ob["login"] == "dev" and ob["created"] is True
    assert cfg["agent_identity"]["token"] and app.claude_manager.saved == 1
    assert tab._comms_session_id and ob["session"] == tab._comms_session_id
    assert "operator" in ob["who"]
    assert tab._comms_client.login == "dev"
    # second spawn reuses the token → not created, nothing re-saved
    tab2 = types.SimpleNamespace(ai_config=cfg)
    ob2 = identity.register_tab(app, tab2, options)
    assert ob2["created"] is False and app.claude_manager.saved == 1


def test_register_tab_hub_down_sets_error_not_exception(hub):
    app, tab, cfg, options = _app_and_tab(hub)
    options["comms"]["url"] = "http://127.0.0.1:1"
    assert identity.register_tab(app, tab, options) is None
    assert tab._comms_onboarding is None and "cannot reach" in tab._comms_error


def test_register_tab_bad_join_token(hub):
    app, tab, cfg, options = _app_and_tab(hub)
    options["comms"]["join_token"] = "wrong"
    assert identity.register_tab(app, tab, options) is None
    assert "join token" in tab._comms_error


def test_register_tab_skips_without_identity_or_comms(hub):
    app, tab, cfg, options = _app_and_tab(hub, login="")
    assert identity.register_tab(app, tab, options) is None
    app, tab, cfg, options = _app_and_tab(hub)
    assert identity.register_tab(app, tab, {"comms": {"mode": "off"}}) is None


def test_register_tab_server_mode_uses_local_hub_join_token(hub):
    app, tab, cfg, _ = _app_and_tab(hub)
    app.comms_server = hub
    options = {"comms": {"mode": "server", "port": hub.port}}
    ob = identity.register_tab(app, tab, options)
    assert ob and ob["url"] == f"http://127.0.0.1:{hub.port}"


def test_end_tab_session_is_safe_without_client():
    identity.end_tab_session(types.SimpleNamespace())


# ── intro section / notification ─────────────────────────────────────────────

def test_build_comms_section_full():
    ob = {"url": "http://hub:7781", "login": "dev", "role": "developer", "description": "API",
          "session": "abcdef1234567890", "unread": 2, "channel_unread": 1,
          "who": "lead (lead, leads) [online]\noperator (operator, operators) [online]", "created": True}
    s = intro.build_comms_section(ob)
    assert s.startswith("--- Comms ---")
    assert 'You are agent "dev" (role: developer).' in s
    assert "Description: API" in s
    assert "unread: 2" in s and "channel unread: 1" in s
    assert "  lead (lead, leads) [online]" in s
    assert "btmsg who" in s and "--supersedes" in s
    assert "You have 2 unread message(s)" in s


def test_build_comms_section_empty_and_error():
    assert intro.build_comms_section(None) == ""
    err = intro.build_comms_section(None, error="cannot reach", identity={"login": "dev"})
    assert "could not be reached" in err and "dev" in err
    assert intro.build_comms_section(None, error="x", identity={"login": ""}) == ""
    ob = {"url": "u", "login": "dev", "role": "agent", "description": "", "session": "s",
          "unread": 0, "channel_unread": 0, "who": "No agents you are allowed to message.", "created": False}
    s = intro.build_comms_section(ob)
    assert "No other agents are reachable" in s and "You have" not in s


def test_build_notification():
    assert intro.build_notification({"dm": 0, "channel": 0}, "dev") == ""
    n = intro.build_notification({"dm": 2, "channel": 0, "senders": [("lead", 2, "please stop")]}, "dev")
    # R64 (ZAD-037, PRB-001): koperta kończy się instrukcją odpowiedzi —
    # agenci odpisywali w konsoli, gdzie nikt tego nie czyta.
    assert n.startswith("[COMMS] dev: 2 new message(s): lead (2) \"please stop\"")
    assert "Run: btmsg inbox" in n
    assert n.endswith(intro.REPLY_HINT)
    n = intro.build_notification({"dm": 0, "channel": 3, "senders": []}, "dev")
    assert "3 new on your group channel" in n and "Run: btmsg read" in n
