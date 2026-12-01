"""Component test — sesja agenta w kontenerze Docker (R63 / ZAD-036).

Uruchamia prawdziwy BTerminal pod Xvfb, otwiera zakładkę sesji z
`run_mode=docker` na obrazie `alpine` i sprawdza to, czego testy
jednostkowe nie ruszają: klasę CSS i dopisek na zakładce, wyjście
kontenera w VTE, działający kontener o oczekiwanej nazwie i sprzątanie
po zamknięciu zakładki.

Pomijany (skip, nie fail), gdy na maszynie nie ma Dockera albo obrazu
alpine — tak jak inne testy wymagające zewnętrznych zależności.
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
IMAGE = "alpine"
MARKER = "BT_DOCKER_OK"
CONTAINER_COMMAND = f"sh -c 'echo {MARKER}; sleep 30'"


def _docker_ready() -> bool:
    if not shutil.which("docker"):
        return False
    try:
        if subprocess.run(["docker", "info"], capture_output=True, timeout=15).returncode != 0:
            return False
        return subprocess.run(["docker", "image", "inspect", IMAGE],
                              capture_output=True, timeout=20).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


pytestmark = pytest.mark.skipif(
    not _docker_ready(),
    reason=f"wymaga działającego Dockera i obrazu {IMAGE} (docker pull {IMAGE})",
)


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _http(base, token, method, path, body=None, timeout=15):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    req = urllib.request.Request(f"{base}{path}", data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = resp.read()
            return resp.status, (json.loads(payload) if payload else None)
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


def _running_containers() -> list[str]:
    out = subprocess.run(["docker", "ps", "--format", "{{.Names}}"],
                         capture_output=True, text=True, timeout=15)
    return (out.stdout or "").split()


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
def bt_docker():
    from tests._subprocess_helpers import seed_license

    home = tempfile.mkdtemp(prefix="bterminal-docker-")
    seed_license(home)
    fake_bin = Path(home) / "fake-bin"
    fake_bin.mkdir()
    target = fake_bin / "claude"
    shutil.copy(str(MOCK_SRC), str(target))
    target.chmod(target.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    project_dir = Path(home) / "proj"
    project_dir.mkdir()

    cfg_dir = Path(home) / ".config" / "bterminal"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    rest_port = _free_port()
    opts_path = cfg_dir / "options.json"
    opts = json.loads(opts_path.read_text()) if opts_path.exists() else {}
    opts.update({"check_updates_on_start": False})
    opts_path.write_text(json.dumps(opts))
    (cfg_dir / "ai_sessions.json").write_text(json.dumps([{
        "id": "s-docker1", "name": "DockerOne", "provider": "claude",
        "project_dir": str(project_dir), "color": "#89b4fa",
        "provider_options": {
            "run_mode": "docker",
            "docker": {"image": IMAGE, "memory": "512m", "cpus": "1",
                       "network": "host", "command": CONTAINER_COMMAND},
        },
    }]))

    env = {
        **os.environ, "HOME": home,
        "PATH": f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}",
        "BTERMINAL_DEBUG_REST_PORT": str(rest_port),
    }
    stderr_path = Path(home) / "stderr.log"
    stderr_handle = open(stderr_path, "w")
    stdout_handle = open(Path(home) / "stdout.log", "w")
    proc = subprocess.Popen(
        ["xvfb-run", "-a", sys.executable, "-m", "bterminal", "--debug-rest"],
        cwd=str(REPO_ROOT), env=env, stdout=stdout_handle, stderr=stderr_handle,
        start_new_session=True,
    )
    base = f"http://127.0.0.1:{rest_port}"
    if not _wait_health(base):
        proc.terminate()
        proc.wait(timeout=5)
        stderr_handle.close(); stdout_handle.close()
        _reap_orphans(home)
        pytest.fail("BTerminal nie wstał:\n" + stderr_path.read_text(errors="replace")[-2000:])
    token = (cfg_dir / "debug_token").read_text().strip()
    try:
        yield {"base": base, "token": token, "home": home, "stderr_path": stderr_path,
               "cfg_dir": cfg_dir}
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
        _reap_orphans(home)
        subprocess.run(["docker", "rm", "-f", "bt-dockerone-s-docker"],
                       capture_output=True, timeout=30)


def _wait_text(base, token, idx, needle, timeout=45):
    deadline = time.monotonic() + timeout
    last = ""
    while time.monotonic() < deadline:
        status, body = _http(base, token, "GET", f"/api/tabs/{idx}/text")
        if status == 200:
            last = body.get("text") or ""
            if needle in last:
                return last
        time.sleep(0.5)
    return last


def test_docker_tab_runs_container_and_cleans_up(bt_docker):
    st = bt_docker
    base, token = st["base"], st["token"]

    status, body = _http(base, token, "POST", "/api/tabs/ai/claude", {"config_name": "DockerOne"})
    assert status == 200, body
    idx = body["idx"]

    # 1. zakładka oznaczona jako kontenerowa
    status, tabs = _http(base, token, "GET", "/api/tabs")
    assert status == 200
    tab = next(t for t in tabs["tabs"] if t["idx"] == idx)
    assert tab["run_mode"] == "docker"
    assert tab["tab_docker_class"] is True, "zakładka musi mieć klasę tab-docker (zielona ramka)"
    assert tab["docker_container"] == "bt-dockerone-s-docker"

    # 2. wyjście kontenera dociera do terminala zakładki
    text = _wait_text(base, token, idx, MARKER)
    assert MARKER in text, f"brak {MARKER} w terminalu; ostatnia treść:\n{text[-800:]}"

    # 3. kontener naprawdę działa pod oczekiwaną nazwą
    assert "bt-dockerone-s-docker" in _running_containers()

    # 4. log uruchomienia zapisany w katalogu sesji
    log = st["cfg_dir"] / "docker" / "s-docker1" / "run.log"
    assert log.is_file() and "docker run" in log.read_text(errors="replace")

    # 5. zamknięcie zakładki gasi kontener (--rm sprząta)
    status, _ = _http(base, token, "POST", f"/api/tabs/{idx}/close?force=true", {})
    assert status == 200
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if "bt-dockerone-s-docker" not in _running_containers():
            break
        time.sleep(1)
    assert "bt-dockerone-s-docker" not in _running_containers(), "kontener został po zamknięciu zakładki"

    assert "Traceback" not in st["stderr_path"].read_text(errors="replace")
