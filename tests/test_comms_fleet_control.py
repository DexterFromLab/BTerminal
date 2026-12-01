"""Sterowanie flotą (Wieża Floty F2, ZAD-062): planer działań, budżety, argv — bez GTK i bez sieci."""
import json

from bterminal.comms import fleet_control, focus


def test_pierwsze_zastosowanie_nie_wpisuje_effortu_ale_egzekwuje_pauze():
    assert fleet_control.plan_actions(None, {"version": 1, "effort": "low", "enabled": 1}) == []
    acts = fleet_control.plan_actions(None, {"version": 1, "enabled": 0})
    assert [a["type"] for a in acts] == ["pause", "inject"]


def test_zmiana_effortu_i_modelu_to_wpisy_do_terminala():
    prev = {"version": 1, "effort": "high", "model": "", "enabled": 1}
    new = {"version": 2, "effort": "low", "model": "claude-sonnet-5", "enabled": 1}
    acts = fleet_control.plan_actions(prev, new)
    assert [a["text"] for a in acts] == ["/effort low", "/model claude-sonnet-5"]
    assert fleet_control.plan_actions(new, new) == []              # ta sama wersja = nic


def test_pauza_i_wznowienie():
    prev = {"version": 3, "enabled": 1}
    acts = fleet_control.plan_actions(prev, {"version": 4, "enabled": 0})
    assert [a["type"] for a in acts] == ["pause", "inject"] and acts[1]["force"] is True
    acts = fleet_control.plan_actions({"version": 4, "enabled": 0}, {"version": 5, "enabled": 1})
    assert [a["type"] for a in acts] == ["resume", "inject"] and "btmsg inbox" in acts[1]["text"]


def test_effort_argv():
    assert fleet_control.effort_argv({"effort": "medium"}) == ["--effort", "medium"]
    assert fleet_control.effort_argv({"effort": "dziwny"}) == [] and fleet_control.effort_argv(None) == []


def test_budzik_liczy_narzedzia_i_odrzuca_zapisy():
    assert focus.is_wake_prompt("[COMMS] 2 nowe wiadomości") and not focus.is_wake_prompt("zrób X")
    assert focus.wake_tool_allowed("Bash", {"command": "btmsg inbox"}, 0, 4) == (True, "")
    ok, powod = focus.wake_tool_allowed("Bash", {"command": "git push origin dev"}, 1, 4)
    assert not ok and "zapis" in powod
    ok, powod = focus.wake_tool_allowed("Edit", {}, 1, 4)
    assert not ok
    ok, powod = focus.wake_tool_allowed("Read", {}, 4, 4)
    assert not ok and "limit" in powod


def test_budzet_tury_i_usage_z_transkryptu(tmp_path):
    assert focus.budget_decision(100, 0) is None and focus.budget_decision(100, 200) is None
    assert "przekroczono" in focus.budget_decision(3000, 2000)
    p = tmp_path / "t.jsonl"
    p.write_text(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": "x",
                                                                "usage": {"output_tokens": 777}}}) + "\n")
    assert focus.last_assistant_usage(str(p))["output_tokens"] == 777
    assert focus.last_assistant_usage(str(tmp_path / "brak")) == {}


def test_hooki_maja_pre_tool_use():
    assert "PreToolUse" in focus.hook_settings()["hooks"]
