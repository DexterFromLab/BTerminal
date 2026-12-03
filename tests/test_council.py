"""Council (`consult council`): providers, the file protocol, the moderator's
rounds and the tabs — on fake `codex`/`claude`, without network, and with
BTerminal played by a small HTTP server that serves the tab-group routes.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from bterminal.council import labels, prompts, providers
from bterminal.council.providers import Consultant, EventReader, build_command, parse_consultant
from bterminal.council.store import Consultation, find, new_consultation

REPO = Path(__file__).resolve().parents[1]
CONSULT = REPO / "tools" / "consult"
FAKE_CLI = REPO / "tests" / "fixtures" / "council_fake_cli.py"


# ─── parsing consultants ───────────────────────────────────────────────────

def test_parse_consultant_with_effort():
    c = parse_consultant("Astra=codex:gpt-6.2-astra:xhigh")
    assert (c.name, c.provider, c.model, c.effort) == ("Astra", "codex", "gpt-6.2-astra", "xhigh")
    assert c.slug == "astra"


def test_parse_consultant_openrouter_model_with_slash_and_colon():
    c = parse_consultant("Pro=openrouter:openai/gpt-6.2-astra-pro:batch")
    assert c.model == "openai/gpt-6.2-astra-pro:batch" and c.effort == ""
    c2 = parse_consultant("Pro=openrouter:openai/gpt-6.2-astra-pro:high")
    assert c2.model == "openai/gpt-6.2-astra-pro" and c2.effort == "high"


@pytest.mark.parametrize("bad", ["no-equals", "A=codex", "A=foo:bar", "=codex:x", "A=codex:"])
def test_parse_consultant_rejects_bad_specs(bad):
    with pytest.raises(ValueError):
        parse_consultant(bad)


def test_slug_without_diacritics():
    assert Consultant("Żółć Łąka", "codex", "m").slug == "zolc-laka"


# ─── CLI commands ──────────────────────────────────────────────────────────

def test_codex_first_turn_read_only_images_last(tmp_path):
    c = Consultant("C", "codex", "gpt-6.2-astra", "high")
    argv, env, session = build_command(c, str(tmp_path), "", str(tmp_path / "o.md"), ["/a.png"])
    assert argv[:2] == ["codex", "exec"]
    assert argv[argv.index("-s") + 1] == "read-only"
    assert argv[argv.index("-C") + 1] == str(tmp_path)
    assert 'model_reasoning_effort="high"' in argv
    assert argv[-2:] == ["-i", "/a.png"], "nothing may follow -i (a multi-value option)"
    assert "-" not in argv and session == "" and env == {}


def test_codex_resumes_the_same_session(tmp_path):
    c = Consultant("C", "codex", "gpt-6.2-astra")
    argv, _, session = build_command(c, str(tmp_path), "abc-123", str(tmp_path / "o.md"))
    assert argv[:3] == ["codex", "exec", "resume"] and argv[-1] == "abc-123" and session == "abc-123"
    assert 'sandbox_mode="read-only"' in argv


def test_openrouter_key_only_in_environment(tmp_path, monkeypatch):
    cfg = tmp_path / "consult.json"
    cfg.write_text(json.dumps({"api_key": "sk-test-secret"}))
    monkeypatch.setattr(providers, "CONSULT_CONFIG", str(cfg))
    c = Consultant("P", "openrouter", "openai/gpt-6.2-astra-pro")
    argv, env, _ = build_command(c, str(tmp_path), "", str(tmp_path / "o.md"))
    assert env == {"OPENROUTER_API_KEY": "sk-test-secret"}
    assert not any("sk-test" in a for a in argv), "the key must not reach argv (visible in ps)"
    assert "model_provider=openrouter" in argv


def test_claude_session_read_tools_and_dirs(tmp_path):
    c = Consultant("O", "claude", "opus", "high")
    argv, env, session = build_command(c, str(tmp_path), "", "", read_dirs=["/mat"])
    assert argv[argv.index("--session-id") + 1] == session and len(session) == 36
    assert argv[argv.index("--tools") + 1] == "Read,Grep,Glob"
    assert argv[argv.index("/mat") - 1] == "--add-dir"
    assert env == {"CLAUDECODE": None}
    argv2, _, session2 = build_command(c, str(tmp_path), session, "")
    assert argv2[argv2.index("--resume") + 1] == session == session2


# ─── event reader ──────────────────────────────────────────────────────────

def test_reader_codex(tmp_path):
    r = EventReader("codex")
    shown = []
    for event in [{"type": "thread.started", "thread_id": "T1"},
                  {"type": "item.started", "item": {"type": "command_execution", "command": "/bin/bash -lc 'ls -la'"}},
                  {"type": "item.completed", "item": {"type": "agent_message", "text": "SUMMARY: ok"}},
                  {"type": "turn.completed", "usage": {"input_tokens": 100, "cached_input_tokens": 40,
                                                       "output_tokens": 5, "reasoning_output_tokens": 7}}]:
        shown += r.feed(json.dumps(event))
    assert ("command", "ls -la") in shown and ("session", "T1") in shown
    result = r.finish(str(tmp_path / "missing.md"))
    assert result.session == "T1" and result.answer == "SUMMARY: ok"
    assert result.usage == {"tokens_in": 100, "tokens_cached": 40, "tokens_out": 12}


def test_reader_codex_answer_file_wins(tmp_path):
    r = EventReader("codex")
    r.feed(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "interim"}}))
    (tmp_path / "o.md").write_text("final\n")
    assert r.finish(str(tmp_path / "o.md")).answer == "final"


def test_reader_claude_and_error():
    r = EventReader("claude")
    r.feed(json.dumps({"type": "system", "subtype": "init", "session_id": "S"}))
    shown = r.feed(json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "name": "Read", "input": {"file_path": "/x/y.md"}}]}}))
    assert shown == [("command", "Read /x/y.md")]
    r.feed(json.dumps({"type": "result", "is_error": False, "result": "OK",
                       "usage": {"input_tokens": 1, "cache_read_input_tokens": 2, "output_tokens": 3},
                       "total_cost_usd": 0.5}))
    result = r.finish()
    assert (result.session, result.answer, result.usage["cost_usd"]) == ("S", "OK", 0.5)
    r2 = EventReader("claude")
    r2.feed(json.dumps({"type": "result", "is_error": True, "result": "limit"}))
    assert r2.finish().error == "limit"


def test_reader_passes_plain_text():
    assert EventReader("codex").feed("CLI warning") == [("text", "CLI warning")]


# ─── markers and labels ────────────────────────────────────────────────────

def test_markers():
    text = "**SUMMARY:** main thesis\n**POSITION:** converged\n"
    assert prompts.summary(text) == "main thesis"
    assert prompts.position(text) == "CONVERGED"
    assert prompts.position("POSITION: DIVERGENT — because") == "DIVERGENT"
    assert prompts.verdict("VERDICT: Objections") == "OBJECTIONS"
    assert prompts.verdict("no marker") == ""
    assert prompts.summary("# Heading\n\nFirst sentence.") == "First sentence."


def test_labels_complete_in_every_language():
    data = json.loads((REPO / "bterminal" / "council" / "labels.json").read_text())
    base = set(data["en"])
    for lang, entries in data.items():
        assert set(entries) == base, f"{lang}: missing {base - set(entries)}, extra {set(entries) - base}"


def test_resolve_lang(monkeypatch):
    for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
        monkeypatch.delenv(var, raising=False)
    assert labels.resolve_lang("") == "en"
    monkeypatch.setenv("LANG", "pl_PL.UTF-8")
    assert labels.resolve_lang("") == "pl"
    assert labels.resolve_lang("en") == "en"
    assert labels.Labels("xx").lang == "en"


def test_prompts_ask_for_the_language_and_localised_headings():
    L = labels.Labels("pl")
    c = Consultant("A", "codex", "m")
    text = prompts.assess(c, [c, Consultant("B", "codex", "n")], "/k", L)
    assert "Write everything in Polish" in text and "## Ocena" in text and "B (codex: n)" in text


# ─── store ─────────────────────────────────────────────────────────────────

def test_store_turns_answers_and_lookup(tmp_path):
    cons = new_consultation(str(tmp_path), "Widok wyceny — ocena")
    assert cons.id.endswith("widok-wyceny-ocena")
    cons.save_state({"consultants": [Consultant("A", "codex", "m").to_dict()]})
    cons.order("a", 1, "assess", "Round 1", "text")
    assert cons.turn_order("a", 1)["stage"] == "assess"
    assert cons.answer("a", 1) == (None, "")
    cons.save_answer("a", 1, "answer", {"status": "ok"})
    assert cons.answer("a", 1) == ({"status": "ok"}, "answer")
    assert find("wyceny", str(tmp_path)).path == cons.path
    second = new_consultation(str(tmp_path), "Widok wyceny — ocena")
    assert second.path != cons.path
    second.save_state({"consultants": []})
    with pytest.raises(KeyError):
        find("wyceny", str(tmp_path))


# ─── end to end on fakes ───────────────────────────────────────────────────

@pytest.fixture
def fakes(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("codex", "claude"):
        (bin_dir / name).symlink_to(FAKE_CLI)
    os.chmod(FAKE_CLI, 0o755)
    log = tmp_path / "calls.jsonl"
    (tmp_path / "home").mkdir()
    env = dict(os.environ, PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}", FAKE_CLI_LOG=str(log),
               HOME=str(tmp_path / "home"))
    env.pop("BT_COUNCIL_URL", None)
    return env, log


def _council(env, *args, cwd, timeout=90, sub="council"):
    return subprocess.run([sys.executable, str(CONSULT), sub, *args], env=env, cwd=cwd,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)


def _calls(log):
    return [json.loads(line) for line in log.read_text().splitlines()]


def test_full_run_headless_in_polish(tmp_path, fakes):
    env, log = fakes
    (tmp_path / "mat.md").write_text("material")
    res = _council(env, "--no-tabs", "--root", str(tmp_path / "k"), "--rounds", "3", "--lang", "pl",
                   "-c", "Codex=codex:gpt-test:high", "-c", "Opus=claude:opus",
                   "--rapporteur", "Codex", "-f", str(tmp_path / "mat.md"),
                   "Jak poprawić widok wyceny?", cwd=tmp_path, sub="konsylium")
    assert res.returncode == 0, res.stderr
    cons = Consultation(next((tmp_path / "k").iterdir()))
    state = cons.state()
    assert state["status"] == "finished" and state["mode"] == "headless" and state["lang"] == "pl"
    # everyone CONVERGED after round 2 → round 3 skipped
    assert [s["stage"] for s in state["steps"]] == ["assess", "critique", "report", "dissent"]
    report = Path(cons.p("REPORT.md")).read_text()
    assert "SUMMARY: fake report" in report
    assert "## Zdania odrębne" in report and "### Opus — zastrzeżenia" in report and "1. B is missing" in report
    assert "| Codex | codex: gpt-test (high) | 3 |" in report
    assert os.path.islink(cons.p("material", "mat.md"))
    assert "Language of every answer and of the report: Polish." in Path(cons.p("TASK.md")).read_text()
    # sessions: codex resumes its thread, claude its session
    codex = [c for c in _calls(log) if c["tool"] == "codex"]
    assert [("resume" in c["argv"]) for c in codex] == [False, True, True]
    codex_session = Path(cons.cp("codex", "session.txt")).read_text().strip()
    assert all(c["argv"][-1] == codex_session for c in codex[1:])
    claude = [c for c in _calls(log) if c["tool"] == "claude"]
    assert "--session-id" in claude[0]["argv"] and all("--resume" in c["argv"] for c in claude[1:])
    # the summary for the caller (Polish labels)
    out = res.stdout
    assert out.startswith("KONSYLIUM — Jak poprawić widok wyceny?")
    assert "Runda 2 — wzajemna krytyka" in out and "[CONVERGED]" in out
    assert "[OBJECTIONS]" in out and f"RAPORT: {cons.p('REPORT.md')}" in out
    assert "tokeny łącznie:" in out and "status: zakończona" in out
    assert "Runda 1 — niezależna ocena: Codex, Opus pracują" in res.stderr
    # status rebuilds the same summary from the files
    status = _council(env, "status", cons.path, cwd=tmp_path)
    assert status.returncode == 0 and "Zdania odrębne" in status.stdout
    # agents finished, terminal.log readable
    assert "koniec konsultacji" in Path(cons.cp("opus", "terminal.log")).read_text()


def test_broken_consultant_does_not_stop_the_council(tmp_path, fakes):
    env, _ = fakes
    env["FAKE_CLI_BROKEN"] = "bad-model"
    res = _council(env, "--no-tabs", "--root", str(tmp_path / "k"), "--lang", "en",
                   "-c", "Good=codex:gpt-test", "-c", "Bad=codex:bad-model", "--rapporteur", "Bad",
                   "Problem", cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    cons = Consultation(next((tmp_path / "k").iterdir()))
    assert "Bad ✗" in res.stdout and "fake: broken model" in res.stdout
    # critique skipped (one consultant left), the report written by a stand-in
    assert [s["stage"] for s in cons.state()["steps"]] == ["assess", "report"]
    assert cons.state()["rapporteur_actual"] == "good"
    assert "None — the rapporteur was the only consultant left" in Path(cons.p("REPORT.md")).read_text()


def test_divergent_consultants_use_every_round(tmp_path, fakes):
    env, _ = fakes
    env["FAKE_CLI_POSITION"] = "DIVERGENT"
    res = _council(env, "--no-tabs", "--root", str(tmp_path / "k"), "--rounds", "3",
                   "-c", "A=codex:m1", "-c", "B=codex:m2", "Problem", cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    cons = Consultation(next((tmp_path / "k").iterdir()))
    assert [s["stage"] for s in cons.state()["steps"]] == ["assess", "critique", "critique", "report", "dissent"]


@pytest.mark.parametrize("args,message", [
    ([], "no problem statement"),
    (["-c", "A=codex:m", "Problem"], "at least two consultants"),
    (["-c", "A=codex:m", "-c", "B=codex:m", "--rapporteur", "C", "Problem"], "no consultant"),
    (["-c", "A=codex:m", "-c", "B=codex:m", "--rounds", "9", "Problem"], "1 to 6"),
    (["-c", "A=codex:m", "-c", "B=codex:m", "-f", "/no/such/path", "Problem"], "does not exist"),
    (["-c", "A=codex:m", "-c", "a=codex:m", "Problem"], "must differ"),
    (["-c", "A=codex:m", "-c", "B=codex:m", "--lang", "xx", "Problem"], "--lang"),
    (["--rapport", "A", "Problem"], "unrecognized arguments"),
])
def test_command_line_validation(tmp_path, fakes, args, message):
    env, log = fakes
    res = _council(env, "--root", str(tmp_path / "k"), *args, cwd=tmp_path, timeout=20)
    assert res.returncode == 2 and message in res.stderr
    assert not log.exists(), "no agent starts on a command-line error"


def test_help(tmp_path, fakes):
    env, _ = fakes
    for args in ([], ["-h"], ["--help", "-c", "x"]):
        res = _council(env, *args, cwd=tmp_path, timeout=20)
        assert res.returncode == 0 and "consult council status" in res.stdout


def test_socket_stdin_does_not_block(tmp_path, fakes):
    """AI agent shells give stdin as a socket that never closes."""
    env, _ = fakes
    a, b = socket.socketpair()
    try:
        res = subprocess.run([sys.executable, str(CONSULT), "council", "--root", str(tmp_path / "k"),
                              "-c", "A=codex:m", "Problem"], env=env, cwd=tmp_path, stdin=a,
                             capture_output=True, text=True, timeout=20)
    finally:
        a.close()
        b.close()
    assert res.returncode == 2 and "at least two consultants" in res.stderr


def test_piped_stdin_becomes_material(tmp_path, fakes):
    env, _ = fakes
    res = subprocess.run([sys.executable, str(CONSULT), "council", "--no-tabs", "--root", str(tmp_path / "k"),
                          "--rounds", "1", "-c", "A=codex:m1", "-c", "B=codex:m2", "Problem"],
                         env=env, cwd=tmp_path, input="log line\n", capture_output=True, text=True, timeout=90)
    assert res.returncode == 0, res.stderr
    cons = Consultation(next((tmp_path / "k").iterdir()))
    assert Path(cons.p("material", "stdin.txt")).read_text() == "log line\n"
    assert "material/stdin.txt" in Path(cons.p("TASK.md")).read_text()


# ─── tabs: BTerminal played by a server with the group routes ─────────────

class _FakeBT(BaseHTTPRequestHandler):
    tabs: dict = {}
    titles: list = []
    procs: list = []
    shows: list = []
    token = "test-token"

    def log_message(self, *a):
        pass

    def _reply(self, code, data):
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def _authorised(self):
        if self.headers.get("Authorization") != f"Bearer {self.token}":
            self._reply(401, {"error": "auth"})
            return False
        return True

    def do_GET(self):
        if not self._authorised():
            return
        if self.path == "/api/groups":
            return self._reply(200, [{"name": "Konsultacje", "tabs": len(self.tabs), "active": False}])
        self._reply(404, {"error": "none"})

    def do_POST(self):
        if not self._authorised():
            return
        body = self._body()
        if self.path == "/api/groups/Konsultacje/tabs":
            tab_id = f"t{len(self.tabs) + 1}"
            env = dict(os.environ, **(body.get("env") or {}))
            env.update(self.server.agent_env)
            out = open(os.path.join(body["cwd"], f"tab-{tab_id}.log"), "w")
            self.procs.append(subprocess.Popen(body["argv"], cwd=body["cwd"], env=env,
                                               stdin=subprocess.DEVNULL, stdout=out, stderr=out))
            self.tabs[tab_id] = body
            return self._reply(200, {"tab_id": tab_id, "idx": len(self.tabs), "group": "Konsultacje"})
        if self.path.startswith("/api/tabs/id/") and self.path.endswith("/title"):
            self.titles.append((self.path.split("/")[4], body["title"]))
            return self._reply(200, {"ok": True})
        if self.path == "/api/groups/Konsultacje/show":
            self.shows.append(True)
            return self._reply(200, {"ok": True})
        self._reply(404, {"error": "none"})


def test_run_in_group_tabs(tmp_path, fakes):
    env, _ = fakes
    _FakeBT.tabs, _FakeBT.titles, _FakeBT.procs = {}, [], []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeBT)
    server.agent_env = {k: env[k] for k in ("PATH", "FAKE_CLI_LOG", "HOME")}
    threading.Thread(target=server.serve_forever, daemon=True).start()
    token = tmp_path / "token"
    token.write_text("test-token\n")
    env = dict(env, BT_COUNCIL_URL=f"http://127.0.0.1:{server.server_address[1]}",
               BT_COUNCIL_TOKEN_FILE=str(token))
    try:
        res = _council(env, "--root", str(tmp_path / "k"), "--lang", "pl", "-c", "A=codex:m1",
                       "-c", "B=claude:sonnet", "Problem w zakładkach", cwd=tmp_path)
    finally:
        server.shutdown()
        for p in _FakeBT.procs:
            p.wait(timeout=10)
    assert res.returncode == 0, res.stderr
    cons = Consultation(next((tmp_path / "k").iterdir()))
    assert cons.state()["mode"] == "tabs" and set(cons.state()["tabs"]) == {"a", "b"}
    opened = list(_FakeBT.tabs.values())
    assert sorted(t["argv"][-1] for t in opened) == ["a", "b"]
    assert all(t["argv"][-2] == cons.path and t["focus"] is False and t["cwd"] == cons.path for t in opened)
    titles_a = [t for tab, t in _FakeBT.titles if tab == cons.state()["tabs"]["a"]]
    assert titles_a[0] == "A · R1 · pracuje" and "A · R1 ✓" in titles_a and titles_a[-1] == "A · koniec"
    assert "tryb: zakładki BTerminala" in res.stdout


def _fake_bt(env, tmp_path):
    _FakeBT.tabs, _FakeBT.titles, _FakeBT.procs, _FakeBT.shows = {}, [], [], []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeBT)
    server.agent_env = {k: env[k] for k in ("PATH", "FAKE_CLI_LOG", "HOME")}
    threading.Thread(target=server.serve_forever, daemon=True).start()
    token = tmp_path / "token"
    token.write_text("test-token\n")
    return server, dict(env, BT_COUNCIL_URL=f"http://127.0.0.1:{server.server_address[1]}",
                        BT_COUNCIL_TOKEN_FILE=str(token))


def test_replay_and_report_from_files_without_running_models(tmp_path, fakes):
    env, log = fakes
    res = _council(env, "--no-tabs", "--root", str(tmp_path / "k"), "--lang", "pl",
                   "-c", "Codex=codex:gpt-test", "-c", "Opus=claude:opus", "Problem", cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    cons = Consultation(next((tmp_path / "k").iterdir()))
    calls_before = log.read_text()
    replay = _council(env, "_replay", cons.path, "codex", cwd=tmp_path, timeout=20)
    assert replay.returncode == 0, replay.stderr
    out = replay.stdout
    assert "odtworzenie z plików" in out and "Runda 1 — niezależna ocena" in out
    assert "SUMMARY: assessment by gpt-test" in out and "$ cat TASK.md" in out
    assert "Codex — koniec konsultacji" in out and "✓ gotowe w" in out
    report = _council(env, "_report", cons.path, cwd=tmp_path, timeout=20)
    assert report.returncode == 0 and "SUMMARY: fake report" in report.stdout
    assert log.read_text() == calls_before, "replay must not call any model CLI"


def test_open_saved_consultation_in_group_tabs(tmp_path, fakes):
    env, log = fakes
    res = _council(env, "--no-tabs", "--root", str(tmp_path / "k"), "--lang", "pl",
                   "-c", "Codex=codex:gpt-test", "-c", "Opus=claude:opus", "Problem", cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    cons = Consultation(next((tmp_path / "k").iterdir()))
    calls_before = log.read_text()
    server, env_bt = _fake_bt(env, tmp_path)
    try:
        opened = _council(env_bt, "open", cons.path, "--show", cwd=tmp_path, timeout=30)
    finally:
        server.shutdown()
        for p in _FakeBT.procs:
            p.wait(timeout=10)
    assert opened.returncode == 0, opened.stderr
    assert "opened 3 tabs" in opened.stdout and _FakeBT.shows == [True]
    tabs = list(_FakeBT.tabs.values())
    assert [t["argv"][-3:] for t in tabs[:2]] == [["_replay", cons.path, "codex"], ["_replay", cons.path, "opus"]]
    assert tabs[2]["argv"][-2:] == ["_report", cons.path]
    assert tabs[0]["title"].startswith("Codex · ") and tabs[2]["title"].startswith("Raport · ")
    assert all(t["focus"] is False for t in tabs)
    assert log.read_text() == calls_before, "reopening must not call any model CLI"
    shown = (Path(cons.path) / "tab-t1.log").read_text()
    assert "Runda 1 — niezależna ocena" in shown and "koniec konsultacji" in shown


def test_open_needs_remote_control(tmp_path, fakes):
    env, _ = fakes
    res = _council(env, "--no-tabs", "--root", str(tmp_path / "k"), "--rounds", "1",
                   "-c", "A=codex:m1", "-c", "B=codex:m2", "Problem", cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    cons = Consultation(next((tmp_path / "k").iterdir()))
    opened = _council(env, "open", cons.path, cwd=tmp_path, timeout=20)
    assert opened.returncode == 2 and "remote control is disabled" in opened.stderr


def test_without_remote_control_runs_headless(tmp_path, fakes):
    env, _ = fakes
    res = _council(env, "--root", str(tmp_path / "k"), "--lang", "en", "-c", "A=codex:m1", "-c", "B=codex:m2",
                   "Problem", cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    assert "remote control is disabled" in res.stderr and "mode: headless" in res.stdout


# ─── consult: debate fixes ─────────────────────────────────────────────────

def test_debate_help_does_not_start_a_debate(tmp_path):
    env = dict(os.environ, HOME=str(tmp_path))
    res = subprocess.run([sys.executable, str(CONSULT), "debate", "--help"], env=env, capture_output=True,
                         text=True, timeout=20, stdin=subprocess.DEVNULL)
    assert res.returncode == 0 and "Debate options" in res.stdout


def test_debate_rejects_unknown_option(tmp_path):
    env = dict(os.environ, HOME=str(tmp_path))
    res = subprocess.run([sys.executable, str(CONSULT), "debate", "--unknown", "x", "problem"], env=env,
                         capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL)
    assert res.returncode == 2 and "unknown option" in res.stderr
