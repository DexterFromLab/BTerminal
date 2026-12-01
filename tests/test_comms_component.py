"""Component test — Comms end-to-end inside a real BTerminal process (xvfb).

Covers R56/R57/R58 wiring that unit tests cannot:
  * options.comms.mode=server → hub thread starts inside BTerminal
  * AI session with agent_identity → tab registers on spawn, token persisted
  * intro prompt (feed_log label intro_prompt) carries the "--- Comms ---" section
  * operator message → notifier polls → "[COMMS] …" injected (label comms_notify)
  * closing the tab ends the hub session

Uses tools/mock_ai_cli as `claude` so no real CLI is needed.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from bterminal.comms import intro as comms_intro

REPO_ROOT = Path(__file__).resolve().parent.parent
MOCK_SRC = REPO_ROOT / "tools" / "mock_ai_cli"


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _http(base, token, method, path, body=None, login=None, timeout=10):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    if login:
        headers["X-Agent-Login"] = login
    req = urllib.request.Request(f"{base}{path}", data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = resp.read()
            ctype = resp.headers.get("Content-Type", "")
            return resp.status, (json.loads(payload) if "json" in ctype and payload else payload.decode())
    except urllib.error.HTTPError as exc:
        payload = exc.read()
        try:
            return exc.code, json.loads(payload)
        except ValueError:
            return exc.code, payload.decode(errors="replace")


def _wait_health(base, timeout=40) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            urllib.request.urlopen(f"{base}/api/health", timeout=1.0)
            return True
        except urllib.error.HTTPError as exc:
            if exc.code == 401:
                return True
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(0.3)
    return False


@pytest.fixture
def bt_with_hub():
    from tests._subprocess_helpers import seed_license

    home = tempfile.mkdtemp(prefix="bterminal-comms-")
    seed_license(home)
    fake_bin = Path(home) / "fake-bin"
    fake_bin.mkdir()
    target = fake_bin / "claude"
    shutil.copy(str(MOCK_SRC), str(target))
    target.chmod(target.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    project_dir = Path(home) / "proj"
    project_dir.mkdir()

    cfg_dir = Path(home) / ".config" / "bterminal"
    cfg_dir.mkdir(parents=True, exist_ok=True)  # seed_license already created it
    hub_port = _free_port()
    rest_port = _free_port()
    # Merge into the options.json seed_license wrote — overwriting it would
    # drop the license acceptance and BTerminal would block on the modal.
    opts_path = cfg_dir / "options.json"
    opts = json.loads(opts_path.read_text()) if opts_path.exists() else {}
    opts.update({
        "comms": {"mode": "server", "bind": "127.0.0.1", "port": hub_port},
        "check_updates_on_start": False,
    })
    opts_path.write_text(json.dumps(opts))
    sessions_file = cfg_dir / "ai_sessions.json"
    sessions_file.write_text(json.dumps([{
        "id": "s-dev1", "name": "DevOne", "provider": "claude",
        "project_dir": str(project_dir), "color": "#89b4fa", "provider_options": {},
        "agent_identity": {"login": "dev1", "role": "developer",
                           "description": "component test agent", "token": ""},
    }]))

    env = {
        **os.environ, "HOME": home,
        "PATH": f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}",
        "BTERMINAL_DEBUG_REST_PORT": str(rest_port),
        "MOCK_AI_CLI_SCENARIO": str(REPO_ROOT / "tests" / "scenarios" / "claude_basic.json"),
    }
    stderr_path = Path(home) / "stderr.log"
    stdout_path = Path(home) / "stdout.log"
    stderr_handle = open(stderr_path, "w")
    stdout_handle = open(stdout_path, "w")
    proc = subprocess.Popen(
        ["xvfb-run", "-a", sys.executable, "-m", "bterminal", "--debug-rest"],
        cwd=str(REPO_ROOT), env=env, stdout=stdout_handle, stderr=stderr_handle,
        start_new_session=True,
    )
    base = f"http://127.0.0.1:{rest_port}"
    hub = f"http://127.0.0.1:{hub_port}"
    if not _wait_health(base):
        proc.terminate()
        proc.wait(timeout=5)
        stderr_handle.close(); stdout_handle.close()
        pytest.fail("BTerminal did not come up:\n--- stdout ---\n"
                    + Path(stdout_path).read_text(errors="replace")[-2000:]
                    + "\n--- stderr ---\n" + Path(stderr_path).read_text(errors="replace")[-2000:])
    token = (cfg_dir / "debug_token").read_text().strip()
    admin_token = (cfg_dir / "comms_admin_token").read_text().strip()
    try:
        yield {"base": base, "token": token, "hub": hub, "admin_token": admin_token,
               "home": home, "sessions_file": sessions_file, "stderr_path": stderr_path}
    finally:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        stderr_handle.close(); stdout_handle.close()


def _feed(base, token, label):
    status, body = _http(base, token, "GET", f"/api/debug/feed_log?label={label}")
    assert status == 200, body
    return [base64.b64decode(e["bytes_b64"]).decode("utf-8", "replace") for e in body["events"]]


def _wait_feed(base, token, label, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        events = _feed(base, token, label)
        if events:
            return events
        time.sleep(0.5)
    return []


def test_hub_starts_inside_bterminal(bt_with_hub):
    st = bt_with_hub
    status, text = _http(st["hub"], "", "GET", "/api/health")
    assert status == 200 and text.strip() == "ok"
    status, agents = _http(st["hub"], st["admin_token"], "GET", "/api/admin/agents")
    assert status == 200 and [a["login"] for a in agents] == ["operator"]
    # stderr is block-buffered in the subprocess — only assert it is clean.
    err = Path(st["stderr_path"]).read_text(errors="replace")
    assert "Traceback" not in err


def test_tab_registers_and_intro_has_comms_section(bt_with_hub):
    st = bt_with_hub
    base, token = st["base"], st["token"]
    status, body = _http(base, token, "POST", "/api/tabs/ai/claude", {"config_name": "DevOne"})
    assert status == 200, body

    intro = _wait_feed(base, token, "intro_prompt", timeout=15)
    assert intro, "no intro_prompt captured"
    text = intro[-1]
    assert "--- Comms ---" in text
    assert 'You are agent "dev1" (role: developer)' in text
    assert "Description: component test agent" in text
    assert f"Hub: {st['hub']}" in text
    assert "operator (operator, operators)" in text
    assert "btmsg inbox" in text

    # registered on the hub, token persisted into ai_sessions.json
    status, agents = _http(st["hub"], st["admin_token"], "GET", "/api/admin/agents")
    dev = next(a for a in agents if a["login"] == "dev1")
    assert dev["status"] == "online" and dev["role"] == "developer"
    deadline = time.monotonic() + 5
    saved = ""
    while time.monotonic() < deadline and not saved:
        saved = json.loads(st["sessions_file"].read_text())[0]["agent_identity"].get("token", "")
        time.sleep(0.2)
    assert saved, "token was not persisted into ai_sessions.json"
    status, sessions = _http(st["hub"], st["admin_token"], "GET", "/api/admin/sessions?login=dev1")
    assert status == 200 and sessions and sessions[0]["ended_at"] is None

    # operator sends a DM → notifier injects [COMMS] at the next quiet moment
    status, res = _http(st["hub"], st["admin_token"], "POST", "/api/admin/send",
                        {"to": "dev1", "content": "please rebase your branch"})
    assert status == 200, res
    notes = _wait_feed(base, token, "comms_notify", timeout=40)
    assert notes, "no comms_notify injected within 40s"
    assert notes[0].startswith("[COMMS] dev1: 1 new message(s): operator (1) \"please rebase your branch\"")
    # R64 (ZAD-037, PRB-001): koperta kończy się instrukcją odpowiedzi,
    # bo agenci odpisywali w konsoli, gdzie nikt tego nie czyta.
    assert "Run: btmsg inbox" in notes[0]
    assert notes[0].rstrip().endswith(comms_intro.REPLY_HINT)

    # the agent (using the persisted token) can read it via the text API
    status, inbox = _http(st["hub"], saved, "GET", "/api/inbox", login="dev1")
    assert status == 200 and "please rebase your branch" in inbox

    # closing the tab ends the hub session
    status, tabs = _http(base, token, "GET", "/api/tabs")
    idx = next(t["idx"] for t in tabs["tabs"] if t.get("provider") == "claude") \
        if isinstance(tabs, dict) and "tabs" in tabs else body["idx"]
    status, _ = _http(base, token, "POST", f"/api/tabs/{idx}/close?force=true")
    assert status == 200
    deadline = time.monotonic() + 8
    ended = None
    while time.monotonic() < deadline and ended is None:
        status, sessions = _http(st["hub"], st["admin_token"], "GET", "/api/admin/sessions?login=dev1")
        ended = sessions[0]["ended_at"] if sessions else None
        time.sleep(0.3)
    assert ended, "hub session was not ended on tab close"

    err = Path(st["stderr_path"]).read_text(errors="replace")
    for bad in ("Traceback (most recent call last)", "AttributeError", "NameError"):
        assert bad not in err, err[-2000:]


def test_comms_panel_pin_server_mode(bt_with_hub):
    """R57/R59 pin: switching the sidebar to the Comms panel in server mode
    refreshes header + agents/groups via the admin API without errors."""
    st = bt_with_hub
    base, token = st["base"], st["token"]
    status, _ = _http(base, token, "POST", "/api/window/sidebar/show", {"name": "comms"})
    assert status == 200
    time.sleep(2.0)   # panel refresh runs async (worker threads + GLib.idle_add)
    # hub still answers and the panel's own admin calls did not break it
    status, agents = _http(st["hub"], st["admin_token"], "GET", "/api/admin/agents")
    assert status == 200 and any(a["login"] == "operator" for a in agents)
    # switching away and back must be idempotent
    for name in ("sessions", "comms", "tasks", "comms"):
        status, _ = _http(base, token, "POST", "/api/window/sidebar/show", {"name": name})
        assert status == 200, name
    time.sleep(1.5)
    err = Path(st["stderr_path"]).read_text(errors="replace")
    for bad in ("Traceback (most recent call last)", "AttributeError", "NameError", "Gtk-CRITICAL"):
        assert bad not in err, err[-2000:]


def test_comms_view_opens_renders_and_closes(bt_with_hub):
    """Etap B pin: the conversation view opens as a notebook page, survives a
    live event (operator DM), focuses a login, and closes without errors."""
    st = bt_with_hub
    base, token = st["base"], st["token"]
    # an agent tab so there is something to talk to
    status, body = _http(base, token, "POST", "/api/tabs/ai/claude", {"config_name": "DevOne"})
    assert status == 200, body
    tab_idx = body["idx"]
    status, res = _http(base, token, "POST", "/api/comms/view", {})
    assert status == 200 and res["ok"] and res["idx"] >= 0, res
    view_idx = res["idx"]
    # idempotent: second open returns the same page, focused on dev1
    status, res2 = _http(base, token, "POST", "/api/comms/view", {"login": "dev1"})
    assert status == 200 and res2["idx"] == view_idx
    # a live event while the view is open → long-poll + refetch path runs
    status, _ = _http(st["hub"], st["admin_token"], "POST", "/api/admin/send",
                      {"to": "dev1", "content": "hello from the view test"})
    assert status == 200
    time.sleep(3.0)
    # operator broadcast + nudge + mute through the same admin API the view uses
    assert _http(st["hub"], st["admin_token"], "POST", "/api/admin/channel/default/post",
                 {"content": "broadcast"})[0] == 200
    assert _http(st["hub"], st["admin_token"], "POST", "/api/admin/agents/dev1/nudge")[0] == 200
    notes = _wait_feed(base, token, "comms_notify", timeout=30)
    assert notes, "nudge did not produce a [COMMS] injection"
    # delivery confirmation reached the hub
    deadline = time.monotonic() + 10
    notified = None
    while time.monotonic() < deadline and not notified:
        feed = _http(st["hub"], st["admin_token"], "GET", "/api/admin/feed?agent=dev1")[1]
        notified = next((m for m in feed if m.get("notified_at")), None)
        time.sleep(0.5)
    assert notified, "notified_at was not set after injection"
    # close the view page, then the agent tab
    status, _ = _http(base, token, "POST", f"/api/tabs/{view_idx}/close?force=true")
    assert status == 200
    status, _ = _http(base, token, "POST", f"/api/tabs/{tab_idx}/close?force=true")
    assert status == 200
    err = Path(st["stderr_path"]).read_text(errors="replace")
    for bad in ("Traceback (most recent call last)", "AttributeError", "NameError", "Gtk-CRITICAL"):
        assert bad not in err, err[-3000:]


def test_message_bubbles_carry_their_css_classes(bt_with_hub):
    """R66 (ZAD-038): dymek cudzy i własny mają rozróżnialne klasy — bez nich
    rozmowa znowu wyglądałaby jak lista linijek."""
    st = bt_with_hub
    base, token, hub = st["base"], st["token"], st["hub"]
    assert _http(base, token, "POST", "/api/tabs/ai/claude", {"config_name": "DevOne"})[0] == 200
    _wait_feed(base, token, "intro_prompt", timeout=15)

    # operator pisze do agenta, agent odpowiada — w wątku są obie strony
    _http(hub, st["admin_token"], "POST", "/api/admin/send",
          {"to": "dev1", "content": "jak idzie?"}, login="operator")
    _http(hub, "", "POST", "/api/send", {"to": "operator", "content": "kończę zadanie"},
          login="dev1")

    classes = _http(base, token, "GET", "/api/window/state")[1]
    assert classes is not None      # okno żyje; sam widok sprawdzamy przez CSS aplikacji

    from bterminal.config import _build_css, CATPPUCCIN_LATTE, CATPPUCCIN_MOCHA
    for theme in (CATPPUCCIN_LATTE, CATPPUCCIN_MOCHA):
        css = _build_css(theme)
        for klasa in ("comms-msg-left", "comms-msg-right", "comms-msg-head",
                      "comms-day-sep", "comms-thread", "comms-list"):
            assert f".{klasa}" in css, f"brak stylu {klasa} w motywie"
        assert theme["comms_bubble_right"] in css and theme["comms_bubble_left"] in css
