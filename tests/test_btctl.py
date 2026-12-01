"""CLI btctl przeciw serwerowi sterowania w wątku (R65 / ZAD-041).

Serwer dostaje zaślepkę aplikacji zamiast okna GTK — sprawdzamy protokół,
politykę dostępu i wyjście CLI, a nie rysowanie.
"""

import importlib.util
import json
import os
import socket
import threading
import time
from pathlib import Path

import pytest

from bterminal import remote_control as rc

REPO_ROOT = Path(__file__).resolve().parent.parent


def load_btctl():
    spec = importlib.util.spec_from_loader(
        "btctl", loader=importlib.machinery.SourceFileLoader("btctl", str(REPO_ROOT / "tools" / "btctl")))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


import importlib.machinery  # noqa: E402

btctl = load_btctl()


# ── zaślepka tras: bez GTK, ten sam router ──────────────────────────────────

TABS = [{"idx": 0, "title": "Programista", "session": "Programista", "provider": "claude",
         "run_mode": "docker", "agent_login": "programista", "child_alive": True,
         "state": "working", "last_output_at": 3.0, "docker_container": "bt-programista-abc"}]
SESSIONS = [{"name": "Programista", "provider": "claude", "run_mode": "docker",
             "agent_login": "programista", "open_idx": 0}]
CALLS = []


def _r_tabs(h):
    h._send_json(200, {"tabs": TABS})


def _r_sessions(h):
    h._send_json(200, {"sessions": SESSIONS})


def _r_text(h, idx):
    h._send_json(200, {"idx": int(idx), "text": "ostatnie linie\nekranu", "state": "idle"},
                 headers={"X-Tab-State": "idle"})


def _r_login(h, idx):
    h._send_json(200, {"idx": int(idx), "url": "https://claude.ai/oauth/authorize?code=1",
                       "seen_at": "2026-09-07T12:00:00"})


def _r_open(h, name):
    body = h._body()
    CALLS.append(("open", name, body))
    h._send_json(200, {"idx": 2, "session": name})


def _r_input(h, idx):
    body = h._body()
    CALLS.append(("input", int(idx), body))
    h._send_json(200, {"idx": int(idx), "written": len((body.get("text") or "").encode()),
                       "enter": bool(body.get("enter", True))})


ROUTES_GET = [
    (r"/api/tabs", _r_tabs),
    (r"/api/sessions", _r_sessions),
    (r"/api/tabs/(?P<idx>\d+)/text", _r_text),
    (r"/api/tabs/(?P<idx>\d+)/login-url", _r_login),
]
def _r_work(h, login):
    body = h._body()
    CALLS.append(("work", login, body))
    h._send_json(200, {"login": login, "idx": 0, "state_before": "idle", "restarted": False,
                       "written": len((body.get("text") or "").encode()), "delivered": True, "enter_retried": False})


ROUTES_POST = [
    (r"/api/sessions/(?P<name>[^/]+)/open", _r_open),
    (r"/api/tabs/(?P<idx>\d+)/input", _r_input),
    (r"/api/agents/(?P<login>[A-Za-z0-9._-]+)/work", _r_work),
]
# Starszy serwer bez trasy pracy — btctl ma spaść na dwa wywołania /input (ZAD-111).
ROUTES_POST_OLD = [
    (r"/api/sessions/(?P<name>[^/]+)/open", _r_open),
    (r"/api/tabs/(?P<idx>\d+)/input", _r_input),
]


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture
def server(tmp_path, monkeypatch):
    CALLS.clear()
    token = "t" * 64
    srv = rc.RemoteControlServer(object(), token, bind="127.0.0.1", port=_free_port(),
                                 routes=(ROUTES_GET, ROUTES_POST))
    monkeypatch.setattr(rc, "log_path", lambda: str(tmp_path / "remote.log"))
    srv.start()
    cfg = tmp_path / "btctl.json"
    cfg.write_text(json.dumps({"bt1": {"url": f"http://127.0.0.1:{srv.port}", "token": token}}),
                   encoding="utf-8")
    monkeypatch.setattr(btctl, "CONFIG_FILE", str(cfg))
    monkeypatch.delenv("BTCTL_TOKEN", raising=False)
    try:
        yield srv, token
    finally:
        srv.stop()


def test_tabs_listing_is_readable(server, capsys):
    assert btctl.main(["-H", "bt1", "tabs"]) == 0
    out = capsys.readouterr().out
    assert "Programista" in out and "pracuje" in out and "docker" in out


def test_json_output_is_raw_server_answer(server, capsys):
    assert btctl.main(["-H", "bt1", "--json", "tabs"]) == 0
    assert json.loads(capsys.readouterr().out)["tabs"][0]["idx"] == 0


def test_sessions_listing_shows_open_tab(server, capsys):
    btctl.main(["-H", "bt1", "sessions"])
    assert "zakładka 0" in capsys.readouterr().out


def test_open_sends_force_flag_and_url_encodes_the_name(server, capsys):
    btctl.main(["-H", "bt1", "open", "Programista 2", "--force"])
    kind, name, body = CALLS[-1]
    assert kind == "open" and name == "Programista%202" and body == {"force": True}
    assert "otwarta zakładka 2" in capsys.readouterr().out


def test_send_passes_text_and_enter(server, capsys):
    btctl.main(["-H", "bt1", "send", "3", "kod-logowania", "--no-enter"])
    kind, idx, body = CALLS[-1]
    assert (kind, idx) == ("input", 3)
    assert body == {"text": "kod-logowania", "enter": False, "enter_delay_ms": 250}
    assert "wpisane 13 bajtów" in capsys.readouterr().out


def test_text_and_login_url_print_plain_values(server, capsys):
    btctl.main(["-H", "bt1", "text", "0", "--lines", "5"])
    assert "ostatnie linie" in capsys.readouterr().out
    btctl.main(["-H", "bt1", "login-url", "0"])
    assert capsys.readouterr().out.strip() == "https://claude.ai/oauth/authorize?code=1"


def test_bad_password_ends_with_code_one(server, capsys, monkeypatch):
    monkeypatch.setenv("BTCTL_TOKEN", "nie-to-haslo")
    with pytest.raises(SystemExit) as exc:
        btctl.main(["-H", "bt1", "tabs"])
    assert exc.value.code == 1
    assert "401" in capsys.readouterr().err


def test_unknown_host_is_a_usage_error(server, capsys):
    with pytest.raises(SystemExit) as exc:
        btctl.main(["-H", "bt9", "tabs"])
    assert exc.value.code == 2
    assert "nie znam hosta" in capsys.readouterr().err


def test_token_can_come_from_a_file(server, tmp_path, monkeypatch, capsys):
    srv, token = server
    token_file = tmp_path / "remote_bt1"
    token_file.write_text(token + "\n", encoding="utf-8")
    cfg = tmp_path / "btctl.json"
    cfg.write_text(json.dumps({"bt1": {"url": f"http://127.0.0.1:{srv.port}",
                                       "token_file": str(token_file)}}), encoding="utf-8")
    monkeypatch.setattr(btctl, "CONFIG_FILE", str(cfg))
    assert btctl.main(["-H", "bt1", "tabs"]) == 0
    assert "Programista" in capsys.readouterr().out


def test_host_may_be_a_bare_url_with_env_token(server, monkeypatch, capsys):
    srv, token = server
    monkeypatch.setenv("BTCTL_TOKEN", token)
    assert btctl.main(["-H", f"http://127.0.0.1:{srv.port}", "tabs"]) == 0
    assert "Programista" in capsys.readouterr().out


def test_mutations_land_in_the_audit_log(server, tmp_path):
    btctl.main(["-H", "bt1", "send", "1", "tajny-kod"])
    # Dziennik pisze wątek serwera już po odesłaniu odpowiedzi — dajemy mu chwilę.
    log = tmp_path / "remote.log"
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not log.exists():
        time.sleep(0.05)
    written = log.read_text(encoding="utf-8")
    assert "/api/tabs/1/input" in written
    assert "tajny-kod" not in written, "treść wpisu nigdy nie trafia do dziennika"


def test_work_po_loginie_uzywa_trasy_serwera(server, capsys):
    srv, token = server
    assert btctl.main(["-H", "bt1", "work", "programista", "zacznij ZAD-1"]) == 0
    assert ("work", "programista", {"text": "zacznij ZAD-1", "restart_if_dead": True, "verify": True,
                                    "enter_delay_ms": 250}) in CALLS
    assert "dostarczone" in capsys.readouterr().out


def test_work_fallback_na_starym_serwerze(tmp_path, monkeypatch, capsys):
    """Serwer bez /api/agents/<login>/work: wpis bez Entera, potem Enter osobno, potem sprawdzenie ekranu."""
    CALLS.clear()
    token = "t" * 64
    srv = rc.RemoteControlServer(object(), token, bind="127.0.0.1", port=_free_port(),
                                 routes=(ROUTES_GET, ROUTES_POST_OLD))
    monkeypatch.setattr(rc, "log_path", lambda: str(tmp_path / "remote.log"))
    srv.start()
    cfg = tmp_path / "btctl.json"
    cfg.write_text(json.dumps({"bt1": {"url": f"http://127.0.0.1:{srv.port}", "token": token}}), encoding="utf-8")
    monkeypatch.setattr(btctl, "CONFIG_FILE", str(cfg))
    monkeypatch.setattr(btctl.time, "sleep", lambda s: None)
    try:
        assert btctl.main(["-H", "bt1", "work", "programista", "zacznij ZAD-1"]) == 0
    finally:
        srv.stop()
    inputs = [c for c in CALLS if c[0] == "input"]
    assert inputs == [("input", 0, {"text": "zacznij ZAD-1", "enter": False}),
                      ("input", 0, {"text": "", "enter": True})]
    assert "dostarczone" in capsys.readouterr().out
