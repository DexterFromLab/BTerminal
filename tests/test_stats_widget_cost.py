"""Pasek statystyk: format kosztu i podpowiedzi z udziałem subagentów."""
from __future__ import annotations

from unittest.mock import MagicMock

from bterminal.ui.stats.base import TokenStats
from bterminal.ui.stats.widget import SessionStatsBar, _fmt_cost, _subagent_lines

_LABELS = ("dur", "prompts", "resp", "tok_in", "tok_out", "cache", "cost",
           "tok_h", "model", "usage_5h", "usage_7d")


def test_fmt_cost_marks_estimate_and_scales_precision():
    assert _fmt_cost(0.0) == "~$0.0000"
    assert _fmt_cost(0.01234) == "~$0.0123"
    assert _fmt_cost(12.5) == "~$12.50"
    assert _fmt_cost(1234.5) == "~$1,234.50"


def test_subagent_lines_empty_without_subagents():
    assert _subagent_lines(TokenStats()) == []


def _run_update(stats, cost, note="Cennik z 2026-12-01"):
    reader = MagicMock()
    reader.read_session_tokens.return_value = stats
    reader.read_session_cost.return_value = cost
    reader.cost_note.return_value = note
    reader.read_plan_usage.return_value = None
    fake = MagicMock()
    fake._reader = reader
    fake._prompt_count = 3
    fake._hide_plan_usage = True
    fake._cost_unavailable = False
    fake._labels = {k: MagicMock() for k in _LABELS}
    SessionStatsBar._update(fake)
    return fake._labels


def test_update_shows_subagent_share_in_tooltips():
    stats = TokenStats(input=1000, output=5000, cache_write=2000,
                       responses=4, model="claude-opus-5-5",
                       subagents=2, subagent_tokens=3000,
                       subagent_responses=7, subagent_cost=0.5,
                       approx_models=["claude-opus-4-9"])
    labels = _run_update(stats, cost=1.75)
    labels["cost"].set_text.assert_called_with("💰 ~$1.75")
    cost_tip = labels["cost"].set_tooltip_text.call_args[0][0]
    assert "Cennik z 2026-12-01" in cost_tip
    assert "2" in cost_tip and "~$0.5000" in cost_tip
    assert "claude-opus-4-9" in cost_tip
    tok_tip = labels["tok_out"].set_tooltip_text.call_args[0][0]
    assert "3.0K" in tok_tip and "7" in tok_tip
    resp_tip = labels["resp"].set_tooltip_text.call_args[0][0]
    assert "7" in resp_tip


def test_update_without_subagents_keeps_plain_tooltips():
    labels = _run_update(TokenStats(input=10, output=20), cost=0.001, note="")
    tok_tip = labels["tok_out"].set_tooltip_text.call_args[0][0]
    assert "\n" not in tok_tip
    labels["cost"].set_text.assert_called_with("💰 ~$0.0010")


def test_reader_cost_label_replaces_dollar_amount():
    """Copilot: pole kosztu pokazuje żądania premium zamiast kwoty w $."""
    reader = MagicMock()
    reader.read_session_tokens.return_value = TokenStats(output=5,
                                                         premium_requests=2.0)
    reader.read_session_cost.return_value = 0.0
    reader.cost_label.return_value = ("💰 2 premium req.", "Copilot tip")
    reader.read_plan_usage.return_value = None
    fake = MagicMock()
    fake._reader = reader
    fake._prompt_count = 0
    fake._hide_plan_usage = True
    fake._cost_unavailable = False
    fake._labels = {k: MagicMock() for k in _LABELS}
    SessionStatsBar._update(fake)
    fake._labels["cost"].set_text.assert_called_with("💰 2 premium req.")
    fake._labels["cost"].set_tooltip_text.assert_called_with("Copilot tip")
