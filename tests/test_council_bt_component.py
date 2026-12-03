"""Component test — `consult council` against a live BTerminal (tab groups).

BTerminal runs under Xvfb with its own HOME and remote control on the
loopback only (the `bt` fixture of test_remote_groups_component). The
council finds it through that HOME's options.json and token file, opens one
tab per consultant in the consultation group and drives them to the end;
the consultants are the fake CLIs from tests/fixtures/council_fake_cli.py.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from bterminal.council.store import Consultation
from tests.test_remote_groups_component import api, bt, debug, group_tabs, groups, no_traceback  # noqa: F401

REPO = Path(__file__).resolve().parents[1]
FAKE_CLI = REPO / "tests" / "fixtures" / "council_fake_cli.py"
SHOTS = os.environ.get("COUNCIL_SCREENSHOT_DIR", "")


def test_council_runs_in_group_tabs_of_a_live_bterminal(bt, tmp_path):  # noqa: F811
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("codex", "claude"):
        (bin_dir / name).symlink_to(FAKE_CLI)
    calls = tmp_path / "calls.jsonl"
    # The agents are started by BTerminal, so they would inherit ITS environment;
    # the council passes PATH (and BT_COUNCIL_PASS_ENV) in the tab request, so the
    # fake CLIs — not the real ones — answer in the tabs.
    env = {**os.environ, "HOME": bt["home"], "FAKE_CLI_LOG": str(calls),
           "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "BT_COUNCIL_PASS_ENV": "FAKE_CLI_LOG"}
    for var in ("BT_COUNCIL_URL", "BT_COUNCIL_TOKEN_FILE"):
        env.pop(var, None)
    res = subprocess.run(
        [sys.executable, str(REPO / "tools" / "consult"), "council", "--root", str(tmp_path / "k"),
         "--lang", "pl", "-c", "Codex=codex:gpt-test:medium", "-c", "Astra=codex:gpt-test-2:xhigh",
         "--rapporteur", "Astra", "Jak poprawić widok wyceny?"],
        env=env, cwd=str(tmp_path), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
    assert res.returncode == 0, res.stderr
    cons = Consultation(next((tmp_path / "k").iterdir()))
    state = cons.state()
    assert state["mode"] == "tabs", res.stderr
    assert state["status"] == "finished"
    assert "Konsultacje" in groups(bt)
    tabs = group_tabs(bt, "Konsultacje")
    ours = {tab_id: tabs[tab_id] for tab_id in state["tabs"].values()}
    assert len(ours) == 2
    titles = sorted(t["title"] for t in ours.values())
    assert all(title.startswith(("Astra · koniec", "Codex · koniec")) for title in titles), titles
    for tab_id in ours:
        status, body = api(bt, "GET", f"/api/tabs/id/{tab_id}/text?lines=400")
        assert status == 200
        assert "koniec konsultacji" in body["text"], body["text"][-800:]
    # the agents ran the fake CLI (first turn new session, then resume)
    lines = [json.loads(x) for x in calls.read_text().splitlines()]
    assert len([x for x in lines if "resume" in x["argv"]]) >= 3
    assert "tryb: zakładki BTerminala" in res.stdout
    if SHOTS:
        api(bt, "POST", "/api/groups/Konsultacje/show", {})
        status, shot = debug(bt, "GET", "/api/window/screenshot")
        if status == 200 and isinstance(shot, dict) and shot.get("path"):
            Path(SHOTS).mkdir(parents=True, exist_ok=True)
            shutil.move(shot["path"], Path(SHOTS) / "konsylium-w-zakladkach.png")
    no_traceback(bt)
