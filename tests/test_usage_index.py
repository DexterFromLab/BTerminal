"""Indeks zużycia agentów (bterminal/usage/index.py) i raport
(bterminal/usage/report.py) — na syntetycznych logach w HOME testu."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime

import pytest

from bterminal.usage import index as usage_index
from bterminal.usage import pricing
from bterminal.usage.report import DAY, HOUR, build_report
from tests._usage_fixtures import (
    append_jsonl, claude_msg, claude_session, claude_subagent, claude_user,
    codex_limits, codex_meta, codex_session, codex_tokens, codex_turn,
    copilot_session,
)

PROJ = "/home/u/proj"
T0 = datetime.fromisoformat("2026-12-01T00:00:00+00:00").timestamp()
SINCE, UNTIL = T0, T0 + DAY


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))       # pricing.json z HOME testu
    return h


def _index(home):
    with usage_index.UsageIndex(str(home / "usage.db"), str(home)) as idx:
        return idx.update()


def _report(home, **kw):
    kw.setdefault("since", SINCE)
    kw.setdefault("until", UNTIL)
    return build_report(db_path=str(home / "usage.db"), home=str(home), **kw)


def _db(home):
    return sqlite3.connect(str(home / "usage.db"))


# ─── Claude Code ────────────────────────────────────────────────────────────

def test_claude_repeated_lines_of_one_response_count_once_last_wins(home):
    claude_session(home, PROJ, "s1", [
        claude_user(PROJ, "2026-12-01T10:00:00Z"),
        claude_msg("A", "claude-opus-5-5", 100, 5, block="thinking"),
        claude_msg("A", "claude-opus-5-5", 100, 40, block="tool_use"),
        claude_msg("B", "claude-opus-5-5", 10, 7),
    ])
    _index(home)
    rep = _report(home)
    assert rep.total.input == 110
    assert rep.total.output == 47          # A: ostatnia linia (40) + B (7)
    assert rep.total.responses == 2
    # Ostatnia odpowiedź pliku czeka jako „otwarta”.
    with _db(home) as conn:
        assert conn.execute("SELECT COUNT(*) FROM pending").fetchone()[0] == 1


def test_claude_incremental_append_does_not_double_count(home):
    path = claude_session(home, PROJ, "s1", [
        claude_msg("A", "claude-opus-5-5", 100, 5),
    ])
    _index(home)
    append_jsonl(path, [
        claude_msg("A", "claude-opus-5-5", 100, 60),   # dalsza linia tej samej odpowiedzi
        claude_msg("B", "claude-sonnet-5-5", 20, 3),
    ])
    stats = _index(home)
    assert stats["files"] == 1
    rep = _report(home)
    assert (rep.total.input, rep.total.output, rep.total.responses) == (120, 63, 2)
    assert set(rep.by_model) == {"claude-opus-5-5", "claude-sonnet-5-5"}
    # Drugi przebieg bez zmian w plikach nic nie czyta.
    assert _index(home)["files"] == 0


def test_claude_subagents_by_type_and_project_from_cwd(home):
    claude_session(home, PROJ, "s1", [claude_msg("A", "claude-opus-5-5", 100, 10)])
    claude_subagent(home, PROJ, "s1", "x1", "Explore",
                    [claude_msg("S1", "claude-sonnet-5-5", 50, 5)])
    claude_subagent(home, PROJ, "s1", "x2", "Explore",
                    [claude_msg("S2", "claude-sonnet-5-5", 30, 5)])
    claude_subagent(home, PROJ, "s1", "x3", "general-purpose",
                    [claude_msg("S3", "claude-opus-5-5", 20, 5)])
    _index(home)
    rep = _report(home)
    assert set(rep.by_project) == {PROJ}
    explore = rep.by_agent[("Explore", True)]
    assert len(explore.runs) == 2 and explore.input == 80
    assert rep.by_agent[("general-purpose", True)].input == 20
    main = rep.by_agent[("", False)]
    assert main.input == 100 and len(main.sessions) == 1
    assert len(rep.total.sessions) == 1        # subagenci należą do sesji s1


def test_claude_cost_follows_price_list_and_overrides_without_reindex(home):
    claude_session(home, PROJ, "s1", [
        claude_msg("A", "claude-opus-5-5", 1_000_000, 0),
        claude_msg("B", "claude-opus-5-5", 0, 0),
    ])
    _index(home)
    assert _report(home).total.cost == pytest.approx(4.0)
    pricing.save_overrides({"claude-opus-5-5": {"input": 10.0}})
    assert _report(home).total.cost == pytest.approx(10.0)


def test_incomplete_last_line_waits_for_newline(home):
    path = claude_session(home, PROJ, "s1", [
        claude_msg("A", "claude-opus-5-5", 100, 1),
        claude_msg("B", "claude-opus-5-5", 50, 1),
    ], newline_at_end=False)
    _index(home)
    assert _report(home).total.input == 100
    with open(path, "a") as fh:
        fh.write("\n")
    _index(home)
    assert _report(home).total.input == 150


def test_truncated_file_is_counted_from_scratch(home):
    path = claude_session(home, PROJ, "s1", [
        claude_msg("A", "claude-opus-5-5", 100, 1),
        claude_msg("B", "claude-opus-5-5", 100, 1),
        claude_msg("C", "claude-opus-5-5", 100, 1),
    ])
    _index(home)
    claude_session(home, PROJ, "s1", [claude_msg("Z", "claude-opus-5-5", 7, 1)])
    _index(home)
    assert _report(home).total.input == 7


def test_deleted_logs_stay_in_history(home):
    path = claude_session(home, PROJ, "s1", [
        claude_msg("A", "claude-opus-5-5", 100, 1),
        claude_msg("B", "claude-opus-5-5", 100, 1),
    ])
    _index(home)
    path.unlink()
    _index(home)
    assert _report(home).total.input == 200


# ─── Codex ──────────────────────────────────────────────────────────────────

def test_codex_request_deltas_models_and_repeated_events(home):
    codex_session(home, "a", [
        codex_meta(PROJ, "c1"),
        codex_turn("gpt-6-astra"),
        codex_tokens(1000, 400, 100, last_input=1000, ts="2026-12-01T10:00:05Z"),
        codex_tokens(1000, 400, 100, last_input=1000, ts="2026-12-01T10:00:06Z"),
        codex_turn("gpt-6.1-sol", ts="2026-12-01T11:00:00Z"),
        codex_tokens(3000, 900, 300, last_input=2000, ts="2026-12-01T11:00:05Z"),
    ])
    _index(home)
    rep = _report(home, provider="codex")
    astra, sol = rep.by_model["gpt-6-astra"], rep.by_model["gpt-6.1-sol"]
    assert (astra.input, astra.cache_read, astra.output, astra.responses) == (600, 400, 100, 1)
    assert (sol.input, sol.cache_read, sol.output, sol.responses) == (1500, 500, 200, 1)
    want = (600 * 10 + 400 * 1 + 100 * 50 + 1500 * 2 + 500 * 0.1 + 200 * 10) / 1e6
    assert rep.total.cost == pytest.approx(want)
    assert set(rep.by_project) == {PROJ}
    assert rep.total.sessions == {("codex", "c1")}


def test_codex_long_context_request_uses_long_prices(home):
    codex_session(home, "a", [
        codex_meta(PROJ),
        codex_turn("gpt-6.2-astra"),
        codex_tokens(300_000, 0, 1000, last_input=300_000),
    ])
    _index(home)
    rep = _report(home)
    assert rep.total.cost == pytest.approx((300_000 * 16 + 1000 * 60) / 1e6)


def test_codex_rate_limits_history_is_deduplicated(home):
    codex_session(home, "a", [
        codex_meta(PROJ), codex_turn("gpt-6-astra"),
        codex_tokens(10, 0, 1, ts="2026-12-01T10:00:00Z", limits=codex_limits(10, 40)),
        codex_tokens(20, 0, 2, ts="2026-12-01T10:01:00Z", limits=codex_limits(10, 40)),
        codex_tokens(30, 0, 3, ts="2026-12-01T10:02:00Z", limits=codex_limits(12, 40)),
        codex_tokens(40, 0, 4, ts="2026-12-01T10:30:00Z", limits=codex_limits(12, 40)),
    ])
    _index(home)
    rep = _report(home)
    five = [used for _ts, used in rep.limits[("codex", "5h")]]
    week = [used for _ts, used in rep.limits[("codex", "7d")]]
    assert five == [10, 12, 12]         # zmiana + punkt po 10 min bez zmian
    assert week == [40, 40]
    assert rep.latest_limits[("codex", "5h")][1] == 12


def test_codex_limits_of_older_file_indexed_later_are_kept(home):
    """Kolejność plików jest dowolna (os.walk), a sesje się nakładają —
    punkty starszego pliku nie mogą przepaść, bo nowszy był pierwszy."""
    codex_session(home, "new", [
        codex_meta(PROJ, "n"), codex_turn("gpt-6-sol"),
        codex_tokens(10, 0, 1, ts="2026-12-01T20:00:00Z", limits=codex_limits(50, 70)),
    ])
    _index(home)
    codex_session(home, "old", [
        codex_meta(PROJ, "o"), codex_turn("gpt-6-sol"),
        codex_tokens(10, 0, 1, ts="2026-12-01T08:00:00Z", limits=codex_limits(5, 60)),
        codex_tokens(20, 0, 2, ts="2026-12-01T09:00:00Z", limits=codex_limits(9, 61)),
    ], day="2026/11/30")
    _index(home)
    rep = _report(home)
    assert [u for _t, u in rep.limits[("codex", "5h")]] == [5, 9, 50]
    assert rep.latest_limits[("codex", "5h")][1] == 50


# ─── Claude: próbki limitów ─────────────────────────────────────────────────

def test_claude_plan_samples_recorded_with_dedupe(home):
    db = str(home / "usage.db")
    sample = {"five_hour": {"utilization": 34.0,
                            "resets_at": "2026-12-01T15:00:00+00:00"},
              "seven_day": {"utilization": 61.0, "resets_at": None}}
    assert usage_index.record_claude_plan(db, sample, T0 + 10 * HOUR) == 2
    usage_index.record_claude_plan(db, sample, T0 + 10 * HOUR + 60)
    sample["five_hour"]["utilization"] = 40.0
    usage_index.record_claude_plan(db, sample, T0 + 10 * HOUR + 300)
    rep = _report(home)
    assert [u for _t, u in rep.limits[("claude", "5h")]] == [34.0, 40.0]
    assert [u for _t, u in rep.limits[("claude", "7d")]] == [61.0]
    assert rep.claude_history_since == int(T0 + 10 * HOUR)
    assert rep.latest_limits[("claude", "5h")][2] == int(
        datetime.fromisoformat("2026-12-01T15:00:00+00:00").timestamp())


def test_schema_change_rebuilds_index_but_keeps_limits(home):
    claude_session(home, PROJ, "s1", [claude_msg("A", "claude-opus-5-5", 5, 1),
                                      claude_msg("B", "claude-opus-5-5", 5, 1)])
    _index(home)
    usage_index.record_claude_plan(str(home / "usage.db"),
                                   {"five_hour": {"utilization": 5}}, T0 + HOUR)
    with _db(home) as conn:
        conn.execute("UPDATE meta SET value='0' WHERE key='schema'")
    _index(home)
    rep = _report(home)
    assert rep.total.input == 10
    assert ("claude", "5h") in rep.limits


# ─── Raport ─────────────────────────────────────────────────────────────────

def test_report_period_and_provider_filters(home):
    claude_session(home, PROJ, "old", [
        claude_msg("O", "claude-opus-5-5", 999, 1, ts="2026-11-20T10:00:00Z"),
        claude_msg("P", "claude-opus-5-5", 1, 1, ts="2026-11-20T10:00:01Z")])
    claude_session(home, PROJ, "new", [
        claude_msg("A", "claude-opus-5-5", 100, 1),
        claude_msg("B", "claude-opus-5-5", 100, 1)])
    codex_session(home, "a", [codex_meta("/home/u/other"), codex_turn("gpt-6-sol"),
                              codex_tokens(50, 0, 5)])
    _index(home)
    rep = _report(home)
    assert rep.total.input == 250
    assert set(rep.by_project) == {PROJ, "/home/u/other"}
    assert _report(home, provider="claude").total.input == 200
    assert _report(home, since=T0 - 30 * DAY).total.input == 1250


def test_report_series_buckets_and_tokens_per_hour(home):
    claude_session(home, PROJ, "s1", [
        claude_msg("A", "claude-opus-5-5", 100, 0, ts="2026-12-01T10:05:00Z"),
        claude_msg("B", "claude-opus-5-5", 100, 0, ts="2026-12-01T10:50:00Z"),
        claude_msg("C", "claude-opus-5-5", 100, 0, ts="2026-12-01T12:10:00Z"),
        claude_msg("D", "claude-opus-5-5", 0, 0, ts="2026-12-01T12:11:00Z"),
    ])
    _index(home)
    rep = _report(home)
    assert rep.bucket == HOUR and len(rep.series) == 24
    per_hour = {start: tokens.get("claude", 0) for start, tokens, _c in rep.series}
    assert per_hour[int(T0 + 10 * HOUR)] == 200
    assert per_hour[int(T0 + 12 * HOUR)] == 100
    assert rep.total.tokens_per_hour == pytest.approx(150)    # 300 / 2 aktywne godziny
    week = _report(home, since=T0 - 6 * DAY)
    assert week.bucket == DAY and 7 <= len(week.series) <= 8


def test_report_includes_copilot_tokens_and_premium_without_cost(home):
    copilot_session(home, "cp1", "/home/u/cop")
    rep = _report(home)
    cop = rep.by_provider["copilot"]
    assert cop.premium == 3 and cop.cost == 0
    assert cop.input == 4000 and cop.cache_read == 1000
    assert rep.total.premium == 3
    assert set(rep.by_project) == {"/home/u/cop"}
    assert _report(home, provider="claude").total.premium == 0
