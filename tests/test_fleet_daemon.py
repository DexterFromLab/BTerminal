"""btfleetd (F6, ZAD-065): budowanie poleceń i pętla z atrapą wykonawcy — bez tmuksa i bez hubu."""
import json

from bterminal.fleet import daemon


def test_argv_sesji_z_resume_modelem_effortem_i_hookami():
    s = {"login": "dev", "token": "t", "role": "programista", "project_dir": "/tmp/p", "model": "claude-sonnet-5"}
    argv = daemon.claude_argv(s, {"effort": "low"}, resume_id="abc123")
    assert argv[:3] == ["claude", "--resume", "abc123"] and "--dangerously-skip-permissions" in argv
    assert argv[argv.index("--model") + 1] == "claude-sonnet-5" and argv[argv.index("--effort") + 1] == "low"
    assert "--settings" in argv and "btfocus" in argv[argv.index("--settings") + 1]
    cmd = daemon.tmux_start_cmd(s, "http://hub:1", "sid1", {"model": "claude-opus-5"})
    assert cmd[:5] == ["tmux", "new-session", "-d", "-s", "bt-dev"]
    assert "BTERMINAL_AGENT_LOGIN" in cmd[-1] and "claude-opus-5" in cmd[-1] and "sekret" not in cmd[-1]


def test_najnowszy_jsonl_projektu(tmp_path):
    proj = tmp_path / "-home-agent-operaty"
    proj.mkdir()
    (proj / "old.jsonl").write_text("{}")
    import os, time
    os.utime(proj / "old.jsonl", (1, 1))
    (proj / "new.jsonl").write_text("{}")
    sid, path = daemon.newest_jsonl("/home/agent/operaty", projects_dir=str(tmp_path))
    assert sid == "new" and path.endswith("new.jsonl")
    assert daemon.newest_jsonl("/nie/ma", projects_dir=str(tmp_path)) == ("", "")


def test_sesje_z_ai_sessions_gdy_brak_fleetd_json(tmp_path):
    sess = tmp_path / "ai_sessions.json"
    sess.write_text(json.dumps([{"name": "x", "project_dir": "/p", "agent_identity": {"login": "dev", "token": "t", "role": "programista"},
                                 "provider_options": {"model": "claude-sonnet-5"}}, {"name": "bez"}]))
    url, interval, s = daemon.load_sessions(config_path=str(tmp_path / "brak.json"), sessions_path=str(sess))
    assert [x["login"] for x in s] == ["dev"] and s[0]["model"] == "claude-sonnet-5"


class _Klient:
    def __init__(self, desired):
        self.desired, self.hb, self.applied, self.cp = desired, [], [], []

    def fleet_desired(self, login): return dict(self.desired)
    def heartbeat(self, status, note=""): self.hb.append(status)
    def fleet_applied(self, version, host="", pid=0, error=""): self.applied.append(version)
    def fleet_checkpoint_set(self, **f): self.cp.append(f)


class _KlientIntro(_Klient):
    def register(self, join, login, role="agent", description="", token=None, host="", session_id=None, group=None):
        self.reg = (join, login, role, token)
        return {"token": token or "nowy", "session": session_id or "s", "unread": "2", "channel_unread": "0", "created": "0"}
    def who(self): return "architekt (architekt, architects) [busy]"
    def channels(self): return "#zadania [rw]"
    def unread(self): return self._unread
    def post(self, path, **body): self.posted = (path, body); return "ok"


def test_petla_startuje_sesje_i_stosuje_pauze_i_faze_off(monkeypatch):
    calls = []
    alive = {"v": False}
    def run(argv):
        calls.append(argv)
        if argv[:2] == ["tmux", "has-session"]:
            return (0 if alive["v"] else 1), ""
        if argv[:2] == ["tmux", "new-session"]:
            alive["v"] = True
        if argv[:2] == ["tmux", "kill-session"]:
            alive["v"] = False
        return 0, ""
    s = {"login": "dev", "token": "t", "role": "programista", "project_dir": "/tmp/p"}
    k = _KlientIntro({"login": "dev", "version": 1, "enabled": 1, "phase": "work", "resume_id": "ses1"})
    k._unread = {"dm": 0, "channel": 0}
    d = daemon.Daemon("http://hub:1", [s], run=run, log=lambda *_: None)
    d._client = lambda _s: k
    monkeypatch.setattr(daemon.time, "sleep", lambda *_: None)
    d.tick()                                                  # brak sesji → start z --resume ses1
    assert any(a[:2] == ["tmux", "new-session"] and "ses1" in a[-1] for a in calls) and k.hb[-1] == "offline"
    k.desired = {"login": "dev", "version": 2, "enabled": 0, "phase": "work"}
    d.tick()                                                  # pauza → Escape + komunikat
    assert any(a[:3] == ["tmux", "send-keys", "-t"] and a[3] == "bt-dev" and a[4] == "Escape" for a in calls)
    # tekst po Esc idzie OSOBNYM wywołaniem (nie sklejony z Esc) i literalnie (-l)
    assert any(a[:4] == ["tmux", "send-keys", "-t", "bt-dev"] and a[4] == "-l" and "[FLEET]" in a[5] for a in calls)
    assert 2 in k.applied
    k.desired = {"login": "dev", "version": 2, "enabled": 0, "phase": "off"}
    monkeypatch.setattr(daemon.time, "sleep", lambda *_: None)
    k.desired = {"login": "dev", "version": 3, "enabled": 1, "phase": "work", "effort": "medium"}
    d.tick()                                                  # wznowienie + /effort → drugi Enter potwierdza okno
    idx = [i for i, a in enumerate(calls) if a[:4] == ["tmux", "send-keys", "-t", "bt-dev"] and a[4] == "-l" and a[5] == "/effort medium"]
    assert idx and calls[idx[0] + 1][-1] == "Enter" and calls[idx[0] + 2][-1] == "Enter"
    k.desired = {"login": "dev", "version": 3, "enabled": 1, "phase": "off"}
    d.tick()                                                  # koniec zmiany → checkpoint + kill-session
    assert k.cp and any(a[:2] == ["tmux", "kill-session"] for a in calls) and alive["v"] is False


def test_start_rejestruje_i_daje_intro_z_rola_i_comms():
    calls = []
    def run(argv):
        calls.append(argv); return 0, ""
    s = {"login": "dev", "token": "t", "role": "programista", "prompt": "Jesteś programistą zespołu.", "project_dir": "/tmp/p"}
    k = _KlientIntro({"login": "dev", "version": 1, "enabled": 1, "phase": "work"})
    k._unread = {"dm": 0, "channel": 0}
    d = daemon.Daemon("http://hub:1", [s], run=run, log=lambda *_: None)
    d.join_token = "join"
    assert d.start(s, {"effort": "low"}, c=k)
    cmd = calls[-1][-1]
    assert "Jesteś programistą zespołu." in cmd and "--- Comms ---" in cmd and 'agent \\"dev\\"' in cmd.replace('"dev"', '\\"dev\\"')
    assert k.reg[0] == "join" and k.reg[1] == "dev" and "--resume" not in cmd
    # przy wznowieniu intro nie idzie (kontekst już jest w sesji)
    assert d.start(s, {}, resume_id="ses9", c=k) and "Jesteś programistą" not in calls[-1][-1] and "ses9" in calls[-1][-1]


def test_koperta_comms_trafia_do_tmux_raz_i_potwierdza_dostarczenie():
    calls = []
    s = {"login": "dev", "token": "t", "role": "programista", "project_dir": "/tmp/p"}
    k = _KlientIntro({"login": "dev"})
    k._unread = {"dm": 1, "channel": 0, "senders": [("arch", 1, "cześć")], "ids": ["m1"], "muted": False, "nudge": False,
                 "wake": {}, "mentions": [], "wake_request": None}
    d = daemon.Daemon("http://hub:1", [s], run=lambda a: (calls.append(a) or (0, "")), log=lambda *_: None)
    d.notify_unread(s, k)
    assert any(a[:2] == ["tmux", "send-keys"] and a[4] == "-l" and "[COMMS]" in a[5] for a in calls) and k.posted[0] == "/api/notified"
    n = len(calls)
    d.notify_unread(s, k)                      # ta sama koperta w ciągu 10 min — bez powtórki
    assert len(calls) == n
    k._unread = {"dm": 0, "channel": 0}
    d.notify_unread(s, k)
    assert d.state["dev"]["fp"] is None


def test_raport_zuzycia_z_jsonl_projektu(tmp_path, monkeypatch):
    proj = tmp_path / "-tmp-p"
    proj.mkdir()
    (proj / "ses1.jsonl").write_text("{}")
    monkeypatch.setattr(daemon, "newest_jsonl", lambda cwd, projects_dir=None: ("ses1", str(proj / "ses1.jsonl")))
    class _Stats:  # jak SessionStats providera
        model, input_tokens, output_tokens, cache_read_tokens, cache_creation_tokens, cost_usd = "claude-sonnet-5", 100, 40, 0, 0, 0.01
    class _Prov:
        def parse_session_stats(self, path): return _Stats()
    class _Reg:
        def get(self, name): return _Prov()
    import bterminal.providers as prov
    monkeypatch.setattr(prov, "get_registry", lambda: _Reg())
    monkeypatch.setattr(daemon.fleet, "state_path", lambda login: str(tmp_path / f"stan-{login}.json"))
    k = _KlientIntro({}); k.usage = []
    k.fleet_report_usage = lambda entries: k.usage.append(entries)
    d = daemon.Daemon("http://hub", [{"login": "dev", "token": "t", "project_dir": "/tmp/p"}], run=lambda a: (0, ""), log=lambda *_: None)
    d.report_usage({"login": "dev", "project_dir": "/tmp/p"}, k)
    assert k.usage and k.usage[0][0]["out_tok"] == 40 and k.usage[0][0]["model"] == "claude-sonnet-5"
    d.report_usage({"login": "dev", "project_dir": "/tmp/p"}, k)      # bez przyrostu = bez raportu
    assert len(k.usage) == 1
