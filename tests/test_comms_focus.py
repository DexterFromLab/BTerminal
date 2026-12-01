"""Fokus agenta (Wieża Floty F3, ZAD-063): czyste funkcje bez GTK i bez sieci."""
import json

from bterminal.comms import focus


def test_parse_focus_rozpoznaje_watek_i_zad():
    assert focus.parse_focus("[FOKUS: główny] [ZAD-063]\nreszta") == ("glowny", "ZAD-063")
    assert focus.parse_focus("[FOKUS: poboczny]") == ("poboczny", None)
    assert focus.parse_focus("[fokus: GLOWNY] [prb-019] x") == ("glowny", "PRB-019")
    assert focus.parse_focus("bez tagu") == ("nieznany", None)


def test_hook_settings_maja_oba_hooki_i_zero_sekretow():
    s = focus.hook_settings("btfocus")
    assert set(s["hooks"]) == {"UserPromptSubmit", "Stop", "PreToolUse"}
    tekst = focus.hook_settings_json()
    assert "btfocus prompt" in tekst and "btfocus stop" in tekst
    assert "TOKEN" not in tekst and "Bearer" not in tekst
    json.loads(tekst)


def test_prompt_context_niesie_cel_watek_i_instrukcje():
    t = focus.prompt_context("Operat dla Kajtka", "glowny", ["ZAD-058"])
    assert "Operat dla Kajtka" in t and "glowny" in t and "ZAD-058" in t and "[FOKUS:" in t
    assert "(nieustawiony)" in focus.prompt_context("", None, None)


def test_last_assistant_text_z_transkryptu(tmp_path):
    p = tmp_path / "t.jsonl"
    linie = [
        {"type": "user", "message": {"role": "user", "content": "pytanie"}},
        {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "[FOKUS: poboczny] pierwsza"}]}},
        "nie-json",
        {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "tool_use", "name": "x"}]}},
        {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "[FOKUS: główny] [ZAD-063] ostatnia"}]}},
    ]
    p.write_text("\n".join(json.dumps(l) if isinstance(l, dict) else l for l in linie), encoding="utf-8")
    assert focus.last_assistant_text(str(p)).startswith("[FOKUS: główny]")
    assert focus.last_assistant_text(str(tmp_path / "brak.jsonl")) == ""


def test_share_main_liczy_tylko_tury_z_tagiem():
    rows = [{"thread": "glowny", "n": 3}, {"thread": "poboczny", "n": 1}, {"thread": "nieznany", "n": 10}]
    assert focus.share_main(rows) == 75.0
    assert focus.share_main([{"thread": "nieznany", "n": 5}]) is None


def test_praca_zdejmuje_tryb_budzika():
    """ZAD-111: koperta [COMMS] z poleceniem [PRACA] od Architekta to pełna tura, nie budzik."""
    from bterminal.comms import focus
    assert focus.is_wake_prompt("[COMMS] junior1: 1 new message(s): koordynator (1) \"podzadanie A1\". Run: btmsg inbox")
    assert not focus.is_wake_prompt("[COMMS] junior1: 1 new message(s): architekt (1) \"[PRACA] zacznij ZAD-108 A1\". Run: btmsg inbox")
    assert not focus.is_wake_prompt("[PRACA] zwykłe polecenie z zakładki")
    assert not focus.is_wake_prompt("zwykłe polecenie bez koperty")
