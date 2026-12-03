"""Component test — grupy zakładek przez sterowanie zdalne na żywym BTerminalu (konsylium).

BTerminal pod Xvfb z osobnym HOME, sterowanie zdalne tylko na pętli zwrotnej
(tak samo jak włączy je konsylium) i debug REST do podglądu bieżącej karty.
Sprawdza trasy grup (lista, otwarcie, tekst, tytuł, zamknięcie, pokaż),
zakładkę po końcu procesu, kierowanie zakładek z interfejsu do „Praca”,
brak przełączania widoku przy otwarciu przez API i trasy po indeksie.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

import pytest

from tests.test_remote_control_component import _call, _free_port, _reap_orphans, _wait

REPO_ROOT = Path(__file__).resolve().parent.parent
GROUP = "Konsultacje"
G = urllib.parse.quote(GROUP)

pytestmark = pytest.mark.skipif(shutil.which("xvfb-run") is None, reason="wymaga xvfb-run")


@pytest.fixture(scope="module")
def bt():
    from tests._subprocess_helpers import seed_license

    home = tempfile.mkdtemp(prefix="bterminal-groups-")
    seed_license(home)
    cfg_dir = Path(home) / ".config" / "bterminal"
    port, dport = _free_port(), _free_port()
    token = "g" * 64
    (cfg_dir / "remote_token").write_text(token + "\n", encoding="utf-8")
    os.chmod(cfg_dir / "remote_token", 0o600)
    opts_path = cfg_dir / "options.json"
    opts = json.loads(opts_path.read_text())
    opts.update({
        "check_updates_on_start": False,
        # Dokładnie ustawienie z RAPORT-GRUPY.md: sam loopback.
        "remote_control": {"enabled": True, "bind": "127.0.0.1", "port": port,
                           "allow_cidrs": ["127.0.0.0/8", "::1/128"]},
    })
    opts_path.write_text(json.dumps(opts), encoding="utf-8")
    work = Path(home) / "konsylium"
    work.mkdir()

    env = {**os.environ, "HOME": home, "BTERMINAL_DEBUG_REST_PORT": str(dport), "GDK_BACKEND": "x11"}
    env.pop("WAYLAND_DISPLAY", None)
    stderr_path = Path(home) / "stderr.log"
    err = open(stderr_path, "w")
    out = open(Path(home) / "stdout.log", "w")
    proc = subprocess.Popen(["xvfb-run", "-a", sys.executable, "-m", "bterminal", "--debug-rest"],
                            cwd=str(REPO_ROOT), env=env, stdout=out, stderr=err,
                            start_new_session=True)
    base = f"http://127.0.0.1:{port}"
    if not _wait(base, token):
        proc.terminate()
        proc.wait(timeout=5)
        err.close(); out.close()
        _reap_orphans(home)
        pytest.fail("sterowanie zdalne nie wstało:\n" + stderr_path.read_text(errors="replace")[-2000:])
    debug_token = ""
    for _ in range(50):
        try:
            debug_token = (cfg_dir / "debug_token").read_text().strip()
        except OSError:
            debug_token = ""
        if debug_token:
            break
        time.sleep(0.2)
    try:
        yield {"base": base, "token": token, "dbase": f"http://127.0.0.1:{dport}",
               "dtoken": debug_token, "home": home, "work": str(work), "stderr": stderr_path}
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


def api(bt, method, path, body=None):
    return _call(bt["base"], bt["token"], method, path, body)


def debug(bt, method, path, body=None):
    return _call(bt["dbase"], bt["dtoken"], method, path, body)


def current_tab(bt) -> int:
    status, state = debug(bt, "GET", "/api/state")
    assert status == 200, state
    return state["current_tab"]


def groups(bt) -> dict:
    status, body = api(bt, "GET", "/api/groups")
    assert status == 200 and isinstance(body, list), body
    return {g["name"]: g for g in body}


def group_tabs(bt, name=GROUP) -> dict:
    status, body = api(bt, "GET", f"/api/groups/{urllib.parse.quote(name)}/tabs")
    assert status == 200 and isinstance(body, list), body
    return {t["tab_id"]: t for t in body}


def wait_until(predicate, timeout=20.0, step=0.3):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(step)
    return last


def open_tab(bt, argv, title="agent", group=GROUP, **extra):
    status, body = api(bt, "POST", f"/api/groups/{urllib.parse.quote(group)}/tabs",
                       {"title": title, "argv": argv, "cwd": bt["work"], **extra})
    assert status == 200, body
    assert body["group"] == group and isinstance(body["idx"], int)
    assert re.fullmatch(r"[0-9a-f]{32}", body["tab_id"])
    return body


def no_traceback(bt):
    log = bt["stderr"].read_text(errors="replace")
    assert "Traceback" not in log, log[-3000:]


# ── testy ───────────────────────────────────────────────────────────────────

def test_na_starcie_jest_tylko_praca(bt):
    assert groups(bt) == {"Praca": {"name": "Praca", "tabs": 1, "active": True}}
    status, body = api(bt, "GET", "/api/tabs")
    assert status == 200
    tab = body["tabs"][0]
    assert tab["group"] == "Praca" and re.fullmatch(r"[0-9a-f]{32}", tab["tab_id"])


def test_walidacja_nazw_grup_i_ciala_zadania(bt):
    ok_body = {"argv": ["true"], "cwd": bt["work"]}
    for name in ("Praca", "praca"):
        status, body = api(bt, "POST", f"/api/groups/{name}/tabs", ok_body)
        assert status == 409, (name, body)
    for raw in (urllib.parse.quote("zła!"), "x" * 41, urllib.parse.quote(" spacja")):
        status, body = api(bt, "POST", f"/api/groups/{raw}/tabs", ok_body)
        assert status == 400, (raw, body)
    for bad, needle in (({"argv": []}, "argv"),
                        ({"argv": ["nie-ma-takiego-programu-kons"]}, "nie znaleziono"),
                        ({"argv": ["true"], "cwd": "/nie/ma/katalogu-kons"}, "nie istnieje"),
                        ({"argv": ["true"], "env": {"ZŁA": "x"}}, "zmiennej"),
                        ({"argv": ["true"], "focus": "tak"}, "focus")):
        status, body = api(bt, "POST", f"/api/groups/{G}/tabs", bad)
        assert status == 400 and needle in body["detail"], (bad, body)
    status, body = api(bt, "POST", f"/api/groups/{G}/tabs", [1, 2])
    assert status == 400
    assert list(groups(bt)) == ["Praca"], "nieudane żądania nie tworzą grupy"
    assert api(bt, "GET", "/api/groups/Nieznana/tabs")[0] == 404
    assert api(bt, "POST", "/api/groups/Nieznana/show", {})[0] == 404
    assert api(bt, "GET", "/api/tabs/id/nieznany/text")[0] == 404
    assert api(bt, "POST", "/api/tabs/id/nieznany/title", {"title": "x"})[0] == 404
    assert api(bt, "POST", "/api/tabs/id/nieznany/close", {})[0] == 404
    no_traceback(bt)


def test_konsylium_przebieg_przez_api(bt):
    before = current_tab(bt)

    # otwarcie dwóch konsultantów: widok i bieżąca karta zostają
    a = open_tab(bt, ["bash", "-c", "echo agent A; echo runda=$KONS_RUNDA; sleep 120"],
                 "Codex · runda 1", env={"KONS_RUNDA": "1"})
    b = open_tab(bt, ["bash", "-c", "echo agent B; exit 3"], "Claude · runda 1")
    assert current_tab(bt) == before
    g = groups(bt)
    assert g["Praca"]["active"] is True and g[GROUP] == {"name": GROUP, "tabs": 2, "active": False}

    # lista zakładek grupy: zakończona B zostaje z kodem wyjścia
    finished = wait_until(lambda: group_tabs(bt)[b["tab_id"]]["state"] == "exited")
    assert finished, group_tabs(bt)
    tabs = group_tabs(bt)
    assert set(tabs) == {a["tab_id"], b["tab_id"]}
    assert tabs[b["tab_id"]]["child_alive"] is False and tabs[b["tab_id"]]["exit_status"] == 3
    assert tabs[a["tab_id"]]["child_alive"] is True and tabs[a["tab_id"]]["exit_status"] is None
    assert tabs[a["tab_id"]]["title"] == "Codex · runda 1"
    assert {t["idx"] for t in tabs.values()} == {a["idx"], b["idx"]}

    # tekst po tab_id (karta ukryta, nigdy nieoglądana) i po indeksie (stara trasa)
    def text_of(tab_id, query=""):
        status, body = api(bt, "GET", f"/api/tabs/id/{tab_id}/text{query}")
        assert status == 200, body
        return body

    assert wait_until(lambda: "runda=1" in text_of(a["tab_id"], "?lines=5")["text"]), text_of(a["tab_id"])
    text = text_of(a["tab_id"], "?lines=5")
    assert "agent A" in text["text"], text
    assert text["tab_id"] == a["tab_id"] and text["idx"] == a["idx"]
    assert wait_until(lambda: "agent B" in text_of(b["tab_id"])["text"])
    assert text_of(b["tab_id"])["state"] == "exited"
    status, by_idx = api(bt, "GET", f"/api/tabs/{a['idx']}/text?lines=200")
    assert status == 200 and "agent A" in by_idx["text"]

    # GET /api/tabs: nowe pola, stare bez zmian
    status, listing = api(bt, "GET", "/api/tabs")
    entry = next(t for t in listing["tabs"] if t["tab_id"] == a["tab_id"])
    assert entry["group"] == GROUP and entry["idx"] == a["idx"]
    assert {"session", "provider", "run_mode", "agent_login", "state", "child_alive"} <= set(entry)

    # tytuł karty
    status, body = api(bt, "POST", f"/api/tabs/id/{a['tab_id']}/title",
                       {"title": "Codex · runda 2 · pracuje"})
    assert status == 200 and body["title"] == "Codex · runda 2 · pracuje"
    assert group_tabs(bt)[a["tab_id"]]["title"] == "Codex · runda 2 · pracuje"
    assert api(bt, "POST", f"/api/tabs/id/{a['tab_id']}/title", {"title": "  "})[0] == 400

    # pokaż grupę
    status, body = api(bt, "POST", f"/api/groups/{G}/show", {})
    assert status == 200 and body == {"group": GROUP, "active": True}
    assert groups(bt)[GROUP]["active"] is True
    assert current_tab(bt) in (a["idx"], b["idx"])

    # zakładka z interfejsu (Ctrl+T / Plik → Nowa karta) wraca widokiem na „Praca”
    status, local = debug(bt, "POST", "/api/tabs/local")
    assert status == 200, local
    assert groups(bt)["Praca"]["active"] is True
    assert current_tab(bt) == local["idx"]

    # focus: true przełącza widok na nową kartę
    c = open_tab(bt, ["sleep", "120"], "Gemini", focus=True)
    assert groups(bt)[GROUP]["active"] is True
    assert current_tab(bt) == c["idx"]

    # zamknięcie po tab_id i po indeksie; ostatnia karta zabiera grupę
    status, body = api(bt, "POST", f"/api/tabs/id/{a['tab_id']}/close", {})
    assert status == 200 and body["closed"] is True
    assert set(group_tabs(bt)) == {b["tab_id"], c["tab_id"]}
    c_idx = group_tabs(bt)[c["tab_id"]]["idx"]
    assert api(bt, "POST", f"/api/tabs/{c_idx}/close", {})[0] == 200
    assert api(bt, "POST", f"/api/tabs/id/{b['tab_id']}/close", {})[0] == 200
    g = groups(bt)
    assert list(g) == ["Praca"] and g["Praca"]["active"] is True
    assert api(bt, "GET", f"/api/groups/{G}/tabs")[0] == 404
    no_traceback(bt)


def test_zamkniecie_po_tab_id_wysyla_procesowi_sighup(bt):
    marker = Path(bt["work"]) / "hup.txt"
    tab = open_tab(bt, ["sh", "-c", 'trap \'echo hup > "$1"; exit 0\' HUP; echo gotowy; '
                                    'while :; do sleep 0.1; done', "sh", str(marker)], "Strażnik")
    assert wait_until(lambda: "gotowy" in api(bt, "GET", f"/api/tabs/id/{tab['tab_id']}/text")[1]["text"])
    assert api(bt, "POST", f"/api/tabs/id/{tab['tab_id']}/close", {})[0] == 200
    assert wait_until(lambda: marker.exists() and marker.read_text().strip() == "hup", timeout=10)
    assert "Konsultacje" not in groups(bt)
    no_traceback(bt)


def test_btctl_przeciw_zywemu_bterminalowi(bt):
    env = {**os.environ, "BTCTL_TOKEN": bt["token"]}

    def btctl(*args):
        res = subprocess.run([sys.executable, str(REPO_ROOT / "tools" / "btctl"), "-H", bt["base"], *args],
                             capture_output=True, text=True, env=env, timeout=60)
        assert res.returncode == 0, res.stderr
        return res.stdout

    tab_id = btctl("group-open", "Narady", "--title", "Agent", "--cwd", bt["work"],
                   "--env", "KONS=btctl", "--", "bash", "-c", "echo z-btctl=$KONS; sleep 120").strip()
    assert re.fullmatch(r"[0-9a-f]{32}", tab_id)
    assert "Narady" in btctl("groups")
    assert tab_id in btctl("group-tabs", "Narady")
    assert wait_until(lambda: "z-btctl=btctl" in btctl("tab-text-id", tab_id, "--lines", "5"))
    btctl("tab-title", tab_id, "Agent · runda 2")
    assert "Agent · runda 2" in btctl("group-tabs", "Narady")
    assert "Narady" in btctl("group-show", "Narady")
    btctl("tab-close-id", tab_id)
    assert "Narady" not in btctl("groups")
    no_traceback(bt)


@pytest.mark.skipif(os.environ.get("BTERMINAL_GROUP_AUTOCLOSE_TEST") != "1",
                    reason="czeka 34 s na samozamknięcie karty — włącz BTERMINAL_GROUP_AUTOCLOSE_TEST=1")
def test_zakladka_grupy_przezywa_30_s_po_koncu_procesu(bt):
    """Na żywo: karta Pracy z zakończonym procesem znika po 30 s, karta grupy zostaje.

    To samo bez czekania sprawdza test widżetów (brak licznika `_dead_timer_id`
    w karcie grupy); tu — na całym BTerminalu, przez REST."""
    status, local = debug(bt, "POST", "/api/tabs/local")
    assert status == 200
    status, listing = api(bt, "GET", "/api/tabs")
    praca_id = next(t["tab_id"] for t in listing["tabs"] if t["idx"] == local["idx"])
    assert api(bt, "POST", f"/api/tabs/{local['idx']}/input", {"text": "exit", "enter": True})[0] == 200
    done = open_tab(bt, ["true"], "Skończony")
    time.sleep(34)
    status, listing = api(bt, "GET", "/api/tabs")
    ids = {t["tab_id"] for t in listing["tabs"]}
    assert praca_id not in ids, "Praca: dotychczasowe samozamknięcie po 30 s"
    assert done["tab_id"] in ids
    assert group_tabs(bt)[done["tab_id"]]["state"] == "exited"
    api(bt, "POST", f"/api/tabs/id/{done['tab_id']}/close", {})
    no_traceback(bt)
