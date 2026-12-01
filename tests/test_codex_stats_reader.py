"""Testy CodexStatsReader — pasek statystyk dla sesji Codex CLI.

Format logu odwzorowany z rzeczywistych plików
~/.codex/sessions/RRRR/MM/DD/rollout-*.jsonl (codex-cli 0.167.2).
"""
from __future__ import annotations

import json
import os
import time

import pytest

from bterminal.providers import ProviderRegistry, load_providers_config
from bterminal.ui.stats import (
    CodexStatsReader,
    create_stats_reader_for_ai_config,
    stats_widget_options_for_ai_config,
)
from bterminal.ui.stats.codex import parse_codex_log


def _meta(cwd, ts="2026-12-01T10:00:00.000Z"):
    return {"timestamp": ts, "type": "session_meta",
            "payload": {"session_id": "s1", "id": "s1", "cwd": cwd,
                        "cli_version": "0.167.2"}}


def _turn(model, ts="2026-12-01T10:00:01.000Z"):
    return {"timestamp": ts, "type": "turn_context",
            "payload": {"model": model, "cwd": "/x"}}


def _tokens(inp, cached, out, ts="2026-12-01T10:00:05.000Z", limits=None):
    payload = {"type": "token_count", "info": {
        "total_token_usage": {
            "input_tokens": inp, "cached_input_tokens": cached,
            "cache_write_input_tokens": 0, "output_tokens": out,
            "reasoning_output_tokens": 0, "total_tokens": inp + out},
        "last_token_usage": {}, "model_context_window": 258400}}
    if limits is not None:
        payload["rate_limits"] = limits
    return {"timestamp": ts, "type": "event_msg", "payload": payload}


def _done(ts="2026-12-01T10:00:06.000Z"):
    return {"timestamp": ts, "type": "event_msg",
            "payload": {"type": "task_complete"}}


def _write(path, events, newline_at_end=True):
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "\n".join(json.dumps(e) for e in events)
    path.write_text(text + ("\n" if newline_at_end else ""))
    return path


@pytest.fixture
def sessions(tmp_path):
    return tmp_path / "sessions"


def _rollout(sessions, name):
    return sessions / "2026" / "12" / "01" / f"rollout-{name}.jsonl"


def _reader(sessions, project, started_at=None):
    return CodexStatsReader(str(project), sessions_dir=str(sessions),
                            started_at=0.0 if started_at is None else started_at)


# ─── Tokeny ───────────────────────────────────────────────────────────────

def test_tokens_from_last_cumulative_event(sessions, tmp_path):
    proj = tmp_path / "proj"
    _write(_rollout(sessions, "a"), [
        _meta(str(proj)), _turn("gpt-a"),
        _tokens(100, 40, 10), _done(),
        _tokens(500, 300, 60, ts="2026-12-01T10:01:00.000Z"),
        _done(ts="2026-12-01T10:01:01.000Z"),
    ])
    s = _reader(sessions, proj).read_session_tokens()
    # input_tokens Codexa zawiera już cached — pasek pokazuje je osobno.
    assert s.input == 200
    assert s.cache_read == 300
    assert s.output == 60
    assert s.responses == 2
    assert s.model == "gpt-a"
    assert s.first_ts is not None and s.last_ts > s.first_ts


def test_no_matching_session_returns_zeros(sessions, tmp_path):
    _write(_rollout(sessions, "other"), [_meta("/somewhere/else"),
                                         _tokens(9, 0, 9)])
    s = _reader(sessions, tmp_path / "proj").read_session_tokens()
    assert (s.input, s.output, s.responses) == (0, 0, 0)


def test_missing_sessions_dir(tmp_path):
    r = _reader(tmp_path / "nope", tmp_path / "proj")
    assert r.read_session_tokens().input == 0
    assert r.read_plan_usage() is None


def test_trailing_slash_in_project_dir(sessions, tmp_path):
    proj = tmp_path / "proj"
    _write(_rollout(sessions, "a"), [_meta(str(proj) + "/"), _tokens(10, 0, 1)])
    assert _reader(sessions, str(proj) + "/").read_session_tokens().input == 10


def test_picks_newest_session_of_project(sessions, tmp_path):
    proj = tmp_path / "proj"
    old = _write(_rollout(sessions, "old"), [_meta(str(proj)), _tokens(1, 0, 1)])
    new = _write(_rollout(sessions, "new"), [_meta(str(proj)), _tokens(7, 0, 7)])
    now = time.time()
    os.utime(old, (now - 100, now - 100))
    os.utime(new, (now, now))
    assert _reader(sessions, proj).read_session_tokens().input == 7


def test_ignores_sessions_older_than_tab(sessions, tmp_path):
    """Stara sesja tego samego katalogu nie może podszyć się pod nową,
    zanim Codex zapisze pierwszą linię logu bieżącej sesji."""
    proj = tmp_path / "proj"
    old = _write(_rollout(sessions, "old"), [_meta(str(proj)), _tokens(5, 0, 5)])
    past = time.time() - 3600
    os.utime(old, (past, past))
    r = _reader(sessions, proj, started_at=time.time())
    assert r.read_session_tokens().input == 0


# ─── Odczyt przyrostowy ───────────────────────────────────────────────────

def test_incremental_append(sessions, tmp_path):
    proj = tmp_path / "proj"
    path = _write(_rollout(sessions, "a"), [_meta(str(proj)), _tokens(10, 0, 1)])
    r = _reader(sessions, proj)
    assert r.read_session_tokens().input == 10
    with open(path, "a") as fh:
        fh.write(json.dumps(_tokens(30, 0, 3)) + "\n")
        fh.write(json.dumps(_done()) + "\n")
    s = r.read_session_tokens()
    assert s.input == 30 and s.responses == 1


def test_partial_last_line_waits_for_newline(sessions, tmp_path):
    proj = tmp_path / "proj"
    path = _write(_rollout(sessions, "a"), [_meta(str(proj)), _tokens(10, 0, 1)])
    r = _reader(sessions, proj)
    r.read_session_tokens()
    line = json.dumps(_tokens(99, 0, 9))
    with open(path, "a") as fh:
        fh.write(line[:20])
    assert r.read_session_tokens().input == 10
    with open(path, "a") as fh:
        fh.write(line[20:] + "\n")
    assert r.read_session_tokens().input == 99


def test_truncated_file_resets_state(sessions, tmp_path):
    proj = tmp_path / "proj"
    path = _write(_rollout(sessions, "a"),
                  [_meta(str(proj)), _tokens(10, 0, 1), _done(), _done()])
    r = _reader(sessions, proj)
    assert r.read_session_tokens().responses == 2
    _write(path, [_meta(str(proj)), _tokens(3, 0, 1)])
    s = r.read_session_tokens()
    assert s.input == 3 and s.responses == 0


def test_malformed_lines_are_skipped(sessions, tmp_path):
    proj = tmp_path / "proj"
    path = _rollout(sessions, "a")
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(_meta(str(proj))) + "\n{not json\n[1,2]\n"
                    + json.dumps({"type": "event_msg", "payload": "x"}) + "\n"
                    + json.dumps(_tokens(42, 0, 2)) + "\n")
    assert _reader(sessions, proj).read_session_tokens().input == 42


# ─── Limity planu ─────────────────────────────────────────────────────────

def test_weekly_primary_window_maps_to_seven_day(sessions, tmp_path):
    """Plan „prolite”: primary = 10080 min (tydzień), secondary puste."""
    proj = tmp_path / "proj"
    _write(_rollout(sessions, "a"), [_meta(str(proj)), _tokens(1, 0, 1, limits={
        "primary": {"used_percent": 82.0, "window_minutes": 10080,
                    "resets_at": 1764950400},
        "secondary": None, "plan_type": "prolite"})])
    plan = _reader(sessions, proj).read_plan_usage()
    assert plan.five_hour is None
    assert plan.seven_day == {"utilization": 82.0, "resets_at": 1764950400.0}


def test_short_and_weekly_windows(sessions, tmp_path):
    proj = tmp_path / "proj"
    _write(_rollout(sessions, "a"), [_meta(str(proj)), _tokens(1, 0, 1, limits={
        "primary": {"used_percent": 12.5, "window_minutes": 300},
        "secondary": {"used_percent": 40, "window_minutes": 10080}})])
    plan = _reader(sessions, proj).read_plan_usage()
    assert plan.five_hour == {"utilization": 12.5}
    assert plan.seven_day == {"utilization": 40.0}


def test_no_rate_limits_means_no_plan(sessions, tmp_path):
    proj = tmp_path / "proj"
    _write(_rollout(sessions, "a"), [_meta(str(proj)), _tokens(1, 0, 1)])
    assert _reader(sessions, proj).read_plan_usage() is None


def test_parse_codex_log_whole_file(sessions, tmp_path):
    path = _write(_rollout(sessions, "a"), [
        _meta("/p"), _turn("m"), _tokens(10, 5, 2), _done()])
    parsed = parse_codex_log(str(path))
    assert parsed["tokens"].input == 5
    assert parsed["tokens"].responses == 1
    assert parsed["plan"] is None


# ─── Wybór czytnika dla zakładki ──────────────────────────────────────────

def test_factory_returns_codex_reader():
    reg = ProviderRegistry(config=load_providers_config())
    cfg = {"provider": "codex", "project_dir": "/tmp/p"}
    reader = create_stats_reader_for_ai_config(cfg, reg)
    assert isinstance(reader, CodexStatsReader)
    opts = stats_widget_options_for_ai_config(cfg, reg)
    assert opts == {"hide_plan_usage": False, "cost_unavailable": True}


def test_factory_ignores_removed_aider():
    reg = ProviderRegistry(config=load_providers_config())
    cfg = {"provider": "aider", "project_dir": "/tmp/p"}
    assert create_stats_reader_for_ai_config(cfg, reg) is None
    assert stats_widget_options_for_ai_config(cfg, reg) == {}
