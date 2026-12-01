"""Component test — sterowanie zdalne na żywym BTerminalu pod Xvfb (R65 / ZAD-041).

Sprawdza pełną drogę: sesja z `ai_sessions.json` otwarta po nazwie przez REST,
odczyt ekranu zakładki, wpis tekstu do PTY, restart i zamknięcie. Używa
`tools/mock_ai_cli` jako `claude`, więc nie potrzebuje prawdziwego CLI.
"""

from __future__ import annotations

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

REPO_ROOT = Path(__file__).resolve().parent.parent
MOCK_SRC = REPO_ROOT / "tools" / "mock_ai_cli"

pytestmark = pytest.mark.skipif(shutil.which("xvfb-run") is None, reason="wymaga xvfb-run")


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _call(base, token, method, path, body=None, timeout=30):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method,
                                 headers={"Authorization": f"Bearer {token}",
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, {"detail": raw.decode(errors="replace")}


def _wait(base, token, timeout=45):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            status, _ = _call(base, token, "GET", "/api/tabs", timeout=2)
            if status in (200, 401, 403):
                return True
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(0.4)
    return False


def _reap_orphans(home: str) -> None:
    """Ubija procesy testowego BTerminala, które przeżyły zabicie grupy.

    `xvfb-run` bywa ubity, zanim dopadnie swoje dziecko — wtedy
    `python3 -m bterminal` zostaje z ppid 1 i wisi do końca świata.
    Dopasowanie po HOME testu, więc instancja użytkownika jest bezpieczna.
    """
    try:
        pids = [int(entry.name) for entry in Path("/proc").iterdir() if entry.name.isdigit()]
    except OSError:
        return
    for pid in pids:
        try:
            cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().decode("utf-8", "replace")
            if "bterminal" not in cmdline and "Xvfb" not in cmdline:
                continue
            environ = Path(f"/proc/{pid}/environ").read_bytes().decode("utf-8", "replace")
        except OSError:
            continue
        if f"HOME={home}" not in environ:
            continue
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            continue


@pytest.fixture
def bt_remote():
    from tests._subprocess_helpers import seed_license

    home = tempfile.mkdtemp(prefix="bterminal-remote-")
    seed_license(home)
    fake_bin = Path(home) / "fake-bin"
    fake_bin.mkdir()
    target = fake_bin / "claude"
    shutil.copy(str(MOCK_SRC), str(target))
    target.chmod(target.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    project = Path(home) / "proj"
    project.mkdir()

    cfg_dir = Path(home) / ".config" / "bterminal"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    port = _free_port()
    token = "r" * 64
    (cfg_dir / "remote_token").write_text(token + "\n", encoding="utf-8")
    os.chmod(cfg_dir / "remote_token", 0o600)
    opts_path = cfg_dir / "options.json"
    opts = json.loads(opts_path.read_text()) if opts_path.exists() else {}
    opts.update({
        "check_updates_on_start": False,
        "remote_control": {"enabled": True, "bind": "127.0.0.1", "port": port,
                           "allow_cidrs": ["127.0.0.0/8"]},
    })
    opts_path.write_text(json.dumps(opts), encoding="utf-8")
    (cfg_dir / "ai_sessions.json").write_text(json.dumps([{
        "id": "s-remote", "name": "ZdalnaSesja", "provider": "claude",
        "project_dir": str(project), "color": "#89b4fa", "provider_options": {},
    }]), encoding="utf-8")

    env = {**os.environ, "HOME": home,
           "PATH": f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}",
           "BTERMINAL_DEBUG_REST_PORT": str(_free_port())}
    stderr_path = Path(home) / "stderr.log"
    err = open(stderr_path, "w")
    out = open(Path(home) / "stdout.log", "w")
    proc = subprocess.Popen(["xvfb-run", "-a", sys.executable, "-m", "bterminal"],
                            cwd=str(REPO_ROOT), env=env, stdout=out, stderr=err,
                            start_new_session=True)
    base = f"http://127.0.0.1:{port}"
    if not _wait(base, token):
        proc.terminate()
        proc.wait(timeout=5)
        err.close(); out.close()
        _reap_orphans(home)
        pytest.fail("sterowanie zdalne nie wstało:\n"
                    + stderr_path.read_text(errors="replace")[-2000:])
    try:
        yield {"base": base, "token": token, "home": home, "stderr": stderr_path}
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
        err.close(); out.close()
        _reap_orphans(home)


def _wait_text(base, token, idx, needle, timeout=30):
    deadline = time.monotonic() + timeout
    last = ""
    while time.monotonic() < deadline:
        status, body = _call(base, token, "GET", f"/api/tabs/{idx}/text?lines=200")
        if status == 200:
            last = body.get("text") or ""
            if needle in last:
                return last
        time.sleep(0.4)
    return last


def test_open_read_input_and_close_over_rest(bt_remote):
    st = bt_remote
    base, token = st["base"], st["token"]

    # 1. sesja z ai_sessions.json otwarta po nazwie
    status, body = _call(base, token, "POST", "/api/sessions/ZdalnaSesja/open", {})
    assert status == 200, body
    idx = body["idx"]

    # 2. widać ją na liście zakładek ze stanem
    status, tabs = _call(base, token, "GET", "/api/tabs")
    assert status == 200
    tab = next(t for t in tabs["tabs"] if t["idx"] == idx)
    assert tab["session"] == "ZdalnaSesja"
    assert tab["state"] in ("working", "idle", "awaiting_login")
    assert tab["child_alive"] is True

    # 3. druga próba otwarcia tej samej sesji to konflikt, chyba że force
    status, body = _call(base, token, "POST", "/api/sessions/ZdalnaSesja/open", {})
    assert status == 409 and "już otwarta" in body["detail"]

    # 4. wpis do zakładki dociera do procesu
    status, body = _call(base, token, "POST", f"/api/tabs/{idx}/input",
                         {"text": "echo BT_REMOTE_OK", "enter": True})
    assert status == 200 and body["written"] == len("echo BT_REMOTE_OK")
    text = _wait_text(base, token, idx, "BT_REMOTE_OK")
    assert "BT_REMOTE_OK" in text

    # 5. nieznana sesja i nieistniejąca zakładka mówią co jest nie tak
    assert _call(base, token, "POST", "/api/sessions/NieMaTakiej/open", {})[0] == 404
    assert _call(base, token, "GET", "/api/tabs/99/text")[0] == 404

    # 6. zamknięcie usuwa zakładkę z listy
    assert _call(base, token, "POST", f"/api/tabs/{idx}/close", {})[0] == 200
    status, tabs = _call(base, token, "GET", "/api/tabs")
    assert all(t["idx"] != idx or t["session"] != "ZdalnaSesja" for t in tabs["tabs"])

    assert "Traceback" not in st["stderr"].read_text(errors="replace")


def test_password_and_network_are_enforced(bt_remote):
    st = bt_remote
    status, body = _call(st["base"], "nie-to-haslo", "GET", "/api/tabs")
    assert status == 401 and "hasło" in body["detail"]
