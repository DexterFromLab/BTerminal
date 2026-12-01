"""Cennik OpenAI (Codex) w bterminal/usage/pricing.py, zapis nadpisań
z edytora cen i koszt na pasku zakładki Codexa."""
from __future__ import annotations

import json

import pytest

from bterminal.usage import pricing
from bterminal.usage.pricing import Usage
from tests._usage_fixtures import codex_meta, codex_session, codex_tokens, codex_turn


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path


# Stawki ze strony developers.openai.com/api/docs/pricing (Standard, 2026-12-01).
@pytest.mark.parametrize("model, inp, read, out, w_short, w_long", [
    ("gpt-6.2-astra", 8.0, 0.40, 40.0, 10.0, 20.0),
    ("gpt-6.2-sol", 2.0, 0.10, 10.0, 2.5, 5.0),
    ("gpt-6-astra", 10.0, 1.00, 50.0, 12.5, 25.0),
    ("gpt-6.1-terra", 1.0, 0.05, 5.0, 1.25, 2.5),
    ("gpt-6-luna", 0.10, 0.01, 0.50, 0.125, 0.25),
    ("gpt-5.6-sol", 5.0, 0.50, 30.0, 6.25, 12.5),
    ("gpt-5.3-codex", 1.75, 0.175, 14.0, 1.75, 1.75),
])
def test_builtin_openai_rates(model, inp, read, out, w_short, w_long):
    r = pricing.builtin_table()[model]
    assert r["provider"] == pricing.OPENAI
    assert (r["input"], r["cache_read"], r["output"]) == (inp, read, out)
    assert r["cache_write_5m"] == pytest.approx(w_short)
    assert r["cache_write_1h"] == pytest.approx(w_long)


def test_openai_sources_listed():
    urls = [url for _n, url in pricing.PRICING_SOURCES]
    assert "https://developers.openai.com/api/docs/pricing" in urls


@pytest.mark.parametrize("model, provider", [
    ("gpt-6-astra", "openai"), ("o4-mini", "openai"), ("codex-mini-latest", "openai"),
    ("claude-opus-5-5", "anthropic"), ("", "anthropic"),
])
def test_provider_of(model, provider):
    assert pricing.provider_of(model) == provider


def test_resolve_openai_snapshot_and_fallbacks():
    res = pricing.resolve("gpt-6-astra-2026-09-03")
    assert res.key == "gpt-6-astra" and res.exact
    sol = pricing.resolve("gpt-7-sol")
    assert sol.key == "gpt-6.2-sol" and not sol.exact
    other = pricing.resolve("gpt-9")
    assert other.key == pricing.OPENAI_DEFAULT_MODEL and not other.exact
    # Nieznany model Claude nadal wyceniany jak Claude.
    assert pricing.resolve("claude-future-99").rates is pricing.DEFAULT_RATES


def test_openai_long_context_prices():
    short = Usage(input=200_000, output=1_000)
    long_ = Usage(input=300_000, output=1_000)
    assert pricing.message_cost("gpt-6.2-astra", short) == \
        pytest.approx((200_000 * 8 + 1_000 * 40) / 1e6)
    assert pricing.message_cost("gpt-6.2-astra", long_) == \
        pytest.approx((300_000 * 16 + 1_000 * 60) / 1e6)
    rates = pricing.resolve("gpt-6.2-astra").rates
    # Suma wielu żądań: próg rozstrzyga flaga, a nie suma tokenów.
    assert pricing.usage_cost(rates, long_, long_context=False) == \
        pytest.approx((300_000 * 8 + 1_000 * 40) / 1e6)


def test_override_of_openai_input_moves_cache_writes_with_openai_multipliers():
    path = pricing.save_overrides({"gpt-6-astra": {"input": 20.0}})
    data = json.loads(open(path).read())
    assert data["models"] == {"gpt-6-astra": {"input": 20.0}}
    r = pricing.effective_table()["gpt-6-astra"]
    assert (r["cache_write_5m"], r["cache_write_1h"]) == (25.0, 50.0)


def test_overrides_from_table_keeps_only_differences_and_custom_models():
    table = {k: {rk: v[rk] for rk in pricing.RATE_KEYS}
             for k, v in pricing.builtin_table().items()}
    table["gpt-6-sol"]["output"] = 12.0
    table["my-model"] = {"input": 1.0, "output": 2.0, "cache_read": 0.1,
                         "cache_write_5m": 1.25, "cache_write_1h": 2.0}
    assert pricing.overrides_from_table(table) == {
        "gpt-6-sol": {"output": 12.0},
        "my-model": {"input": 1.0, "output": 2.0, "cache_read": 0.1,
                     "cache_write_5m": 1.25, "cache_write_1h": 2.0},
    }


def test_save_empty_overrides_removes_file():
    path = pricing.save_overrides({"gpt-6-sol": {"output": 1.0}})
    assert pricing.effective_table()["gpt-6-sol"]["output"] == 1.0
    pricing.save_overrides({})
    assert not __import__("os").path.exists(path)
    assert pricing.effective_table()["gpt-6-sol"]["output"] == 10.0


# ─── Pasek zakładki Codexa ──────────────────────────────────────────────────

def test_codex_bar_cost_per_request_model(tmp_path):
    from bterminal.ui.stats.codex import CodexStatsReader

    codex_session(tmp_path, "a", [
        codex_meta("/p"), codex_turn("gpt-6-astra"),
        codex_tokens(1000, 400, 100, last_input=1000),
        codex_tokens(1000, 400, 100, last_input=1000),      # powtórzone sumy
        codex_turn("gpt-6.1-sol"),
        codex_tokens(3000, 900, 300, last_input=2000),
    ])
    reader = CodexStatsReader("/p", sessions_dir=str(tmp_path / ".codex" / "sessions"),
                              started_at=0)
    stats = reader.read_session_tokens()
    want = (600 * 10 + 400 * 1 + 100 * 50 + 1500 * 2 + 500 * 0.1 + 200 * 10) / 1e6
    assert stats.cost_usd == pytest.approx(want)
    assert reader.read_session_cost(stats) == pytest.approx(want)
    label, tip = reader.cost_label(stats)
    assert label.startswith("💰 ~$")
    assert "OpenAI" in tip
    assert stats.approx_models == []


def test_codex_bar_without_tokens_falls_back_to_na(tmp_path):
    from bterminal.ui.stats.codex import CodexStatsReader

    reader = CodexStatsReader("/p", sessions_dir=str(tmp_path / "none"), started_at=0)
    assert reader.cost_label(reader.read_session_tokens()) is None
