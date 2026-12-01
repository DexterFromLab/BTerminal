"""Liczenie zużycia sesji Claude Code (bterminal/usage/claude_log.py) i jego
użycie w pasku statystyk oraz providerze.

Zgłoszenie: pasek nie liczył tokenów subagentów, a każdą odpowiedź API
liczył kilka razy (Claude Code zapisuje każdy blok treści w osobnej linii
z tym samym `message.id` i tym samym `usage`). Koszt liczył jednym,
ostatnim modelem według nieaktualnego cennika.
"""
from __future__ import annotations

import json

import pytest

from bterminal.ui.stats import ClaudeStatsReader
from bterminal.usage import pricing
from bterminal.usage.claude_log import (
    ClaudeSessionLog,
    parse_claude_session,
    subagent_dir,
)


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))


def _assistant(mid, model, usage, ts="2026-12-01T10:00:00Z", **extra):
    entry = {"type": "assistant", "timestamp": ts,
             "message": {"id": mid, "role": "assistant", "model": model,
                         "usage": usage}}
    entry.update(extra)
    return entry


def _user(ts="2026-12-01T09:59:00Z"):
    return {"type": "user", "timestamp": ts,
            "message": {"role": "user", "content": "hej"}}


def _write(path, entries, mode="w"):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, mode, encoding="utf-8") as fh:
        for e in entries:
            fh.write(json.dumps(e) + "\n")


U1 = {"input_tokens": 10, "output_tokens": 100,
      "cache_read_input_tokens": 1000, "cache_creation_input_tokens": 500,
      "cache_creation": {"ephemeral_5m_input_tokens": 0,
                         "ephemeral_1h_input_tokens": 500}}
U2 = {"input_tokens": 20, "output_tokens": 200,
      "cache_read_input_tokens": 2000, "cache_creation_input_tokens": 0}


@pytest.fixture
def session(tmp_path):
    """Główna sesja: 2 odpowiedzi (pierwsza w 3 liniach) + 2 subagentów."""
    main = tmp_path / "proj" / "sess-1.jsonl"
    _write(main, [
        _user(),
        _assistant("msg_A", "claude-opus-5-5", U1),   # thinking
        _assistant("msg_A", "claude-opus-5-5", U1),   # text
        _assistant("msg_A", "claude-opus-5-5", U1),   # tool_use
        _assistant("msg_B", "claude-opus-5-5", U2, ts="2026-12-01T10:05:00Z"),
        _assistant("syn", "<synthetic>", {"input_tokens": 0}),
    ])
    sub = subagent_dir(str(main))
    _write(tmp_path / "proj" / "sess-1" / "subagents" / "agent-x1.jsonl", [
        _assistant("msg_S1", "claude-sonnet-5-5", U2, isSidechain=True),
        _assistant("msg_S1", "claude-sonnet-5-5", U2, isSidechain=True),
    ])
    _write(tmp_path / "proj" / "sess-1" / "subagents" / "workflows" / "w1"
           / "agent-x2.jsonl", [
        _assistant("msg_S2", "claude-haiku-5-5", U1,
                   ts="2026-12-01T10:07:00Z", isSidechain=True),
    ])
    assert sub.endswith("sess-1/subagents")
    return main


def _cost(model, usage):
    return pricing.message_cost(model, usage)


def test_each_api_response_counted_once(session):
    s = parse_claude_session(str(session))
    assert s.main.responses == 2
    assert s.main.input == 30
    assert s.main.output == 300
    assert s.main.cache_read == 3000
    assert s.main.cache_write == 500


def test_subagents_counted_including_nested_workflow_dirs(session):
    s = parse_claude_session(str(session))
    assert s.subagent_count == 2
    assert s.subagents.responses == 2
    assert s.subagents.output == 200 + 100
    total = s.total
    assert total.output == 300 + 300
    assert total.responses == 4


def test_cost_priced_per_response_by_its_own_model(session):
    s = parse_claude_session(str(session))
    expected_main = _cost("claude-opus-5-5", U1) + _cost("claude-opus-5-5", U2)
    expected_sub = _cost("claude-sonnet-5-5", U2) + _cost("claude-haiku-5-5", U1)
    assert s.main.cost == pytest.approx(expected_main)
    assert s.subagents.cost == pytest.approx(expected_sub)
    assert s.total.cost == pytest.approx(expected_main + expected_sub)
    # Zapis cache 1 h liczony po stawce 1 h (2× wejścia), nie 5 min.
    assert _cost("claude-opus-5-5", U1) == pytest.approx(
        (10 * 4 + 100 * 20 + 1000 * 0.2 + 500 * 8) / 1_000_000)


def test_main_model_and_time_span(session):
    s = parse_claude_session(str(session))
    assert s.model == "claude-opus-5-5"  # nie model subagenta ani <synthetic>
    assert s.first_ts.isoformat().startswith("2026-12-01T09:59")
    assert s.last_ts.isoformat().startswith("2026-12-01T10:07")


def test_legacy_sidechain_lines_in_main_file_go_to_subagents(tmp_path):
    main = tmp_path / "old.jsonl"
    _write(main, [
        _assistant("m1", "claude-sonnet-4-5", U2),
        _assistant("m2", "claude-sonnet-4-5", U2, isSidechain=True),
    ])
    s = parse_claude_session(str(main))
    assert s.main.responses == 1
    assert s.subagents.responses == 1


def test_lines_without_ids_are_not_collapsed(tmp_path):
    main = tmp_path / "noid.jsonl"
    _write(main, [
        {"message": {"role": "assistant", "usage": {"input_tokens": 5}}},
        {"message": {"role": "assistant", "usage": {"input_tokens": 7}}},
    ])
    assert parse_claude_session(str(main)).main.input == 12


def test_unknown_model_reported_as_approximate(tmp_path):
    main = tmp_path / "x.jsonl"
    _write(main, [_assistant("m1", "claude-opus-4-9", U2)])
    s = parse_claude_session(str(main))
    assert s.approx_models == ["claude-opus-4-9"]


def test_incremental_refresh_and_partial_last_line(tmp_path):
    main = tmp_path / "live.jsonl"
    _write(main, [_assistant("m1", "claude-opus-5-5", U2)])
    log = ClaudeSessionLog(str(main))
    log.refresh()
    assert log.summary().main.responses == 1
    # Druga odpowiedź: najpierw niedopisana linia — nie może się policzyć.
    line = json.dumps(_assistant("m2", "claude-opus-5-5", U2))
    with open(main, "a", encoding="utf-8") as fh:
        fh.write(line[:40])
    log.refresh()
    assert log.summary().main.responses == 1
    with open(main, "a", encoding="utf-8") as fh:
        fh.write(line[40:] + "\n")
    # Kolejny blok tej samej odpowiedzi m2 — nadal jedna odpowiedź.
    _write(main, [_assistant("m2", "claude-opus-5-5", U2)], mode="a")
    log.refresh()
    assert log.summary().main.responses == 2
    assert log.summary().main.output == 400
    # Subagent pojawia się w trakcie sesji.
    _write(tmp_path / "live" / "subagents" / "agent-1.jsonl",
           [_assistant("s1", "claude-haiku-5-5", U2)])
    log.refresh()
    s = log.summary()
    assert s.subagent_count == 1 and s.total.output == 600


def test_truncated_file_is_recounted_from_scratch(tmp_path):
    main = tmp_path / "t.jsonl"
    _write(main, [_assistant("m1", "claude-opus-5-5", U2),
                  _assistant("m2", "claude-opus-5-5", U2)])
    log = ClaudeSessionLog(str(main))
    log.refresh()
    assert log.summary().main.responses == 2
    _write(main, [_assistant("m3", "claude-opus-5-5", U1)])
    log.refresh()
    s = log.summary()
    assert s.main.responses == 1 and s.main.output == 100


def test_missing_file_gives_empty_summary(tmp_path):
    s = parse_claude_session(str(tmp_path / "brak.jsonl"))
    assert s.total.responses == 0 and s.total.cost == 0.0


# ─── Pasek statystyk ────────────────────────────────────────────────────────

def test_stats_reader_includes_subagents_and_per_model_cost(
        session, tmp_path, monkeypatch):
    monkeypatch.setattr("bterminal.ui.stats.claude._CLAUDE_PROJECTS_DIR",
                        str(tmp_path))
    # Klucz katalogu projektu: "/x/proj" → "-x-proj"; podkładamy pod "proj".
    reader = ClaudeStatsReader("proj")
    s = reader.read_session_tokens()
    expected = parse_claude_session(str(session))
    assert s.output == expected.total.output == 600
    assert s.input == expected.total.input
    assert s.cache_read == expected.total.cache_read
    assert s.cache_write == expected.total.cache_write
    assert s.responses == 2
    assert s.model == "claude-opus-5-5"
    assert s.subagents == 2
    assert s.subagent_responses == 2
    assert s.subagent_tokens == expected.subagents.fresh_tokens
    assert reader.read_session_cost(s) == pytest.approx(expected.total.cost)
    assert s.subagent_cost == pytest.approx(expected.subagents.cost)


def test_stats_reader_cost_note_mentions_price_list_date(tmp_path):
    note = ClaudeStatsReader(str(tmp_path)).cost_note()
    assert pricing.PRICING_UPDATED in note


# ─── Provider (parse_session_stats) ─────────────────────────────────────────

def test_provider_parse_session_stats_includes_subagents(session):
    from bterminal.providers import load_providers_config
    from bterminal.providers.claude import ClaudeProvider

    provider = ClaudeProvider(load_providers_config()["providers"]["claude"])
    stats = provider.parse_session_stats(str(session))
    expected = parse_claude_session(str(session))
    assert stats.output_tokens == expected.total.output
    assert stats.response_count == 2
    assert stats.cost_usd == pytest.approx(expected.total.cost)


def test_provider_legacy_config_pricing_still_overrides(session):
    from bterminal.providers import load_providers_config
    from bterminal.providers.claude import ClaudeProvider

    cfg = json.loads(json.dumps(load_providers_config()["providers"]["claude"]))
    cfg["pricing"] = {"claude-opus-5-5": {"input": 0, "output": 0,
                                          "cache_read": 0, "cache_write": 0}}
    provider = ClaudeProvider(cfg)
    assert provider.pricing["claude-opus-5-5"]["output"] == 0
    stats = provider.parse_session_stats(str(session))
    expected_sub = parse_claude_session(str(session)).subagents.cost
    # Zostaje tylko koszt subagentów (Sonnet/Haiku), główna sesja za 0 —
    # poza zapisem 1 h, który nadpisanie w starym formacie wylicza z input=0.
    assert stats.cost_usd == pytest.approx(expected_sub)
