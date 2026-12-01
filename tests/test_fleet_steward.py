"""Dyspozytor (F7, ZAD-066): zdarzenia, koperta dla modelu, pętla z atrapą hubu i modelu."""
import json
from datetime import datetime, timedelta, timezone

from bterminal.fleet import steward

T = datetime(2026, 9, 9, 10, 0, tzinfo=timezone.utc)


def test_nowe_alarmy_i_brak_ack():
    a = [{"kind": "ping_pong", "thread": "ZAD-1", "detail": "x"}]
    assert steward.new_alerts(set(), a) == a and steward.new_alerts(steward.alert_keys(a), a) == []
    hist = [{"id": "m1", "from_login": "operator", "content": "[OPERATOR] zmień cel", "created_at": (T - timedelta(minutes=20)).isoformat()},
            {"id": "m2", "from_login": "operator", "content": "[OPERATOR] drugie", "created_at": (T - timedelta(minutes=5)).isoformat()},
            {"id": "m3", "from_login": "operator", "content": "zwykła", "created_at": (T - timedelta(minutes=30)).isoformat()}]
    assert [m["id"] for m in steward.unacked_operator_messages(hist, T)] == ["m1"]      # m2 świeże, m3 bez [OPERATOR]
    hist.append({"id": "r", "from_login": "architekt", "content": "ok", "created_at": (T - timedelta(minutes=15)).isoformat()})
    assert steward.unacked_operator_messages(hist, T) == []                             # odpowiedź po m1


def test_zdarzenia_i_digest_co_dwie_godziny():
    state = {"alerts": set(), "nudged": set(), "goal": "A", "schedule": {"enabled": False}, "digest_at": T - timedelta(hours=3)}
    snap = {"alerts": [{"kind": "fable_gap", "thread": "budżet", "detail": "d"}], "goal": "B",
            "schedule": {"enabled": True}, "history": [], "digest": "[ZAD-1] 3 posty"}
    kinds = [e["kind"] for e in steward.events(state, snap, T)]
    assert kinds == ["alerts", "goal", "schedule", "digest"]
    state["digest_at"] = T
    assert "digest" not in [e["kind"] for e in steward.events(state, {**snap, "goal": "A", "schedule": {"enabled": False}, "alerts": []}, T)]


def test_koperta_i_odpowiedz_modelu():
    p = steward.model_payload([{"kind": "alerts", "items": []}], {"goal": "cel", "estimate": {"assessment": {"level": "obniz"}}})
    assert p["cel"] == "cel" and p["ocena_budzetu"]["level"] == "obniz"
    assert steward.parse_model_output('tekst ```json {"to_architekt": "DECYZJA: A/B", "to_operator": "", "fleet": "x"} ```') == \
        {"to_architekt": "DECYZJA: A/B", "to_operator": "", "fleet": "x"}
    assert steward.parse_model_output("bez json") == {}
    out = steward.run_model({"a": 1}, runner=lambda argv: json.dumps({"result": '{"to_operator": "cześć"}'}))
    assert out["to_operator"] == "cześć"
    assert "error" in steward.run_model({}, runner=lambda a: (_ for _ in ()).throw(OSError("brak claude")))


class _Hub:
    def __init__(self):
        self.sent, self.posts, self.nudges = [], [], []
        self.alerts_text = "[2026-09-09] ping_pong ZAD-7: posty na przemian (a ↔ b)"
        self.goal = "Cel X"

    def fleet_alerts(self, peek=False): return self.alerts_text
    def fleet_estimate(self): return {"assessment": {"level": "obniz", "issues": []}, "windows": {}}
    def fleet_goal(self): return self.goal
    def fleet_schedule(self): return {"enabled": False, "start": "07:00", "end": "16:00", "days": [0]}
    def fleet_digest(self, peek=False): return "[ZAD-7] 2 nowe"
    def get(self, path, **kw): return json.dumps([{"id": "m1", "from_login": "operator", "content": "[OPERATOR] halo",
                                                  "created_at": (T - timedelta(minutes=30)).isoformat()}])
    def send(self, to, content, **kw): self.sent.append((to, content)); return "ok"
    def post_channel(self, content, channel=None): self.posts.append((channel, content)); return "ok"
    def fleet_nudge(self, login): self.nudges.append(login); return "ok"
    def heartbeat(self, status, note=""): self.beats = getattr(self, "beats", []) + [(status, note)]; return "ok"


def test_petla_dyspozytora_eskaluje_brak_ack_i_wola_model_tylko_na_zdarzenie():
    hub = _Hub()
    wywolania = []
    def runner(argv):
        wywolania.append(argv)
        return json.dumps({"result": '{"to_architekt": "ping-pong w ZAD-7, A) przerwać B) zostawić", "to_operator": "jest ping-pong", "fleet": "alarm"}'})
    s = steward.Steward("http://hub", "dyspozytor", "t", runner=runner, log=lambda *_: None)
    s.c = hub
    r = s.tick(T)
    assert set(r["events"]) == {"alerts", "unacked"} and hub.nudges == ["architekt"]
    assert any(t == "architekt" and c.startswith("DECYZJA:") for t, c in hub.sent)       # prefiks wymuszony
    assert any(t == "operator" and c.startswith("[FLEET]") for t, c in hub.sent) and hub.posts[0][0] == "fleet"
    assert len(wywolania) == 1 and "--allowedTools" in wywolania[0] and "--max-turns" in wywolania[0]
    r2 = s.tick(T + timedelta(minutes=1))
    assert r2["events"] == [] and len(wywolania) == 1                                    # bez zdarzeń = bez modelu


def test_run_model_prompt_tuz_po_p_a_nie_za_allowedtools():
    """`--allowedTools` jest wieloargumentowe: prompt na końcu argv znika (błąd claude -p na bt1, 2026-09-08)."""
    seen = []
    steward.run_model({"x": 1}, runner=lambda a: (seen.append(a), '{"result":"{}"}')[1])
    a = seen[0]
    assert a[1] == "-p" and a[2].startswith(steward.PROMPT) and a[-4:] == ["--tools", "", "--allowedTools", ""]


def test_run_model_pusta_odpowiedz_to_blad_z_powodem_a_nie_cisza():
    """stop_reason=tool_use i brak JSON (bt1, 2026-09-08): pętla ma to zalogować, nie udawać braku decyzji."""
    env = '{"stop_reason":"tool_use","result":"","is_error":false}'
    odp = steward.run_model({"x": 1}, runner=lambda a: env)
    assert "tool_use" in odp["error"]
    err = steward.run_model({"x": 1}, runner=lambda a: '{"is_error":true,"result":"budget exceeded"}')
    assert err["error"].startswith("claude: budget")


def test_tick_melduje_heartbeat_zeby_dyspozytor_byl_online():
    h = _Hub()
    st = steward.Steward("http://x", "dyspozytor", "t", runner=lambda a: '{"result":"{}"}', log=lambda *_: None)
    st.c = h
    st.tick(T)
    assert h.beats and h.beats[0] == ("free", "dyspozytor")


def test_events_report_liczy_zdarzenia_bez_modelu_i_nie_powtarza_ich(tmp_path):
    """Tryb zakładki: pierwszy obrót zwraca alarm jako zdarzenie, drugi (ten sam stan hubu) nic; stan przeżywa zapis."""
    h = _Hub()
    st = steward.Steward("http://x", "dyspozytor", "t", log=lambda *_: None)
    st.c = h
    st.state = steward.load_state(str(tmp_path / "brak.json"))
    ev, payload = steward.events_report(st, T)
    assert "alerts" in [e["kind"] for e in ev] and payload["alarmy_otwarte"][0]["kind"] == "ping_pong"
    assert h.sent == [] and not getattr(h, "beats", [])          # nic nie wysyła, nie melduje — to robi zakładka
    steward.save_state(st.state, str(tmp_path / "s.json"))
    st2 = steward.Steward("http://x", "dyspozytor", "t", log=lambda *_: None)
    st2.c = h
    st2.state = steward.load_state(str(tmp_path / "s.json"))
    ev2, _ = steward.events_report(st2, T + timedelta(minutes=1))
    assert ev2 == []
    assert "ping_pong" in steward.format_report(ev, payload) and "btmsg" in steward.format_report(ev, payload)
    assert steward.format_report(ev2, payload).startswith("Brak nowych zdarzeń")


def test_btsteward_cli_odrzuca_tryb_petli(monkeypatch, capsys):
    import importlib.machinery, importlib.util, pathlib
    path = str(pathlib.Path(__file__).resolve().parents[1] / "tools" / "btsteward")
    loader = importlib.machinery.SourceFileLoader("btsteward_cli", path)
    spec = importlib.util.spec_from_loader("btsteward_cli", loader)
    mod = importlib.util.module_from_spec(spec); loader.exec_module(mod)
    assert mod.main(["--once"]) == 2 and "zakładce" in capsys.readouterr().err
