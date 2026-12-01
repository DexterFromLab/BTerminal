"""Cennik Claude (bterminal/usage/pricing.py): stawki, dopasowanie modelu,
koszt jednej odpowiedzi i nadpisania użytkownika."""
from __future__ import annotations

import json
import os

import pytest

from bterminal.usage import pricing
from bterminal.usage.pricing import Usage


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    """Nadpisania cen czytane z ~/.config/bterminal — zawsze z HOME testu."""
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path


def _write_overrides(home, models):
    cfg = home / ".config" / "bterminal"
    cfg.mkdir(parents=True, exist_ok=True)
    path = cfg / "pricing.json"
    path.write_text(json.dumps({"models": models}))
    return path


# ─── Cennik wbudowany ───────────────────────────────────────────────────────

@pytest.mark.parametrize("model, inp, out, read, w5, w1", [
    ("claude-fable-5-2", 8.0, 40.0, 0.20, 10.0, 16.0),
    ("claude-fable-5-1", 10.0, 50.0, 0.25, 12.5, 20.0),
    ("claude-opus-5-5", 4.0, 20.0, 0.20, 5.0, 8.0),
    ("claude-opus-5", 5.0, 25.0, 0.50, 6.25, 10.0),
    ("claude-opus-4-7", 5.0, 25.0, 0.50, 6.25, 10.0),
    ("claude-opus-4-1", 15.0, 75.0, 1.50, 18.75, 30.0),
    ("claude-sonnet-5-5", 2.0, 10.0, 0.10, 2.5, 4.0),
    ("claude-sonnet-5", 2.0, 10.0, 0.20, 2.5, 4.0),
    ("claude-sonnet-4-6", 3.0, 15.0, 0.30, 3.75, 6.0),
    ("claude-haiku-5-5", 0.10, 0.50, 0.01, 0.125, 0.20),
    ("claude-haiku-4-5", 1.0, 5.0, 0.10, 1.25, 2.0),
])
def test_builtin_rates_match_anthropic_price_list(model, inp, out, read, w5, w1):
    r = pricing.builtin_table()[model]
    assert (r["input"], r["output"], r["cache_read"]) == (inp, out, read)
    assert r["cache_write_5m"] == pytest.approx(w5)
    assert r["cache_write_1h"] == pytest.approx(w1)


def test_price_list_has_date_and_sources():
    assert pricing.PRICING_UPDATED.count("-") == 2
    assert all(url.startswith("https://") for _name, url in pricing.PRICING_SOURCES)


# ─── Dopasowanie modelu ─────────────────────────────────────────────────────

@pytest.mark.parametrize("raw, norm", [
    ("claude-sonnet-4-5-20250929", "claude-sonnet-4-5"),
    ("claude-opus-5-5[1m]", "claude-opus-5-5"),
    ("us.anthropic.claude-opus-4-1-20250805-v1:0", "claude-opus-4-1"),
    ("claude-opus-4-5@20251101", "claude-opus-4-5"),
    ("  Claude-Haiku-4-5 ", "claude-haiku-4-5"),
])
def test_normalize_model(raw, norm):
    assert pricing.normalize_model(raw) == norm


def test_resolve_exact_and_dated():
    assert pricing.resolve("claude-opus-5-5").key == "claude-opus-5-5"
    res = pricing.resolve("claude-opus-4-20250514")
    assert res.key == "claude-opus-4" and res.exact


def test_resolve_new_version_is_not_matched_to_older_prefix():
    """`claude-opus-4-9` to nie Opus 4 ($15/$75) — wycena przybliżona
    najnowszym Opusem, oznaczona jako nie-dokładna."""
    res = pricing.resolve("claude-opus-4-9")
    assert res.key == "claude-opus-5-5"
    assert res.exact is False


def test_resolve_unknown_model_falls_back_to_default():
    res = pricing.resolve("claude-future-99")
    assert res.key is None and res.exact is False
    assert res.rates["input"] == 3.0


# ─── Usage z API ────────────────────────────────────────────────────────────

def test_usage_from_api_splits_cache_writes():
    u = pricing.usage_from_api({
        "input_tokens": 2, "output_tokens": 211,
        "cache_read_input_tokens": 27641,
        "cache_creation_input_tokens": 50864,
        "cache_creation": {"ephemeral_5m_input_tokens": 0,
                           "ephemeral_1h_input_tokens": 50864},
        "server_tool_use": {"web_search_requests": 2},
        "speed": "standard", "inference_geo": "global",
    })
    assert (u.input, u.output, u.cache_read) == (2, 211, 27641)
    assert (u.cache_write_5m, u.cache_write_1h) == (0, 50864)
    assert u.web_search == 2 and u.speed == "standard"


def test_usage_from_api_without_split_counts_writes_as_5m():
    u = pricing.usage_from_api({"cache_creation_input_tokens": 1000})
    assert (u.cache_write_5m, u.cache_write_1h) == (1000, 0)


def test_usage_from_api_tolerates_garbage():
    assert pricing.usage_from_api(None) == Usage()
    u = pricing.usage_from_api({"input_tokens": "x", "output_tokens": -5})
    assert u.input == 0 and u.output == 0


# ─── Koszt ──────────────────────────────────────────────────────────────────

def test_cost_uses_separate_5m_and_1h_write_rates():
    u = Usage(input=1_000_000, output=1_000_000, cache_read=1_000_000,
              cache_write_5m=1_000_000, cache_write_1h=1_000_000)
    # Opus 5.5: 4 + 20 + 0.20 + 5 + 8
    assert pricing.message_cost("claude-opus-5-5", u) == pytest.approx(37.2)


def test_fast_mode_and_us_geo_multipliers():
    base = Usage(output=1_000_000)
    assert pricing.message_cost("claude-opus-5-5", base) == pytest.approx(20.0)
    fast = Usage(output=1_000_000, speed="fast")
    assert pricing.message_cost("claude-opus-5-5", fast) == pytest.approx(40.0)
    us = Usage(output=1_000_000, geo="us")
    assert pricing.message_cost("claude-opus-5-5", us) == pytest.approx(22.0)
    # Model bez fast mode — mnożnik 1.
    assert pricing.message_cost("claude-sonnet-5-5", fast) == pytest.approx(10.0)


def test_web_search_billed_per_request():
    assert pricing.message_cost("claude-sonnet-5-5", Usage(web_search=3)) \
        == pytest.approx(0.03)


def test_haiku_55_long_prompt_tier():
    short = Usage(input=100_000, output=1_000_000)
    assert pricing.message_cost("claude-haiku-5-5", short) \
        == pytest.approx(0.01 + 0.50)
    # Próg liczy całe wejście razem z odczytem cache.
    long_ = Usage(input=100_000, cache_read=1, output=1_000_000)
    assert pricing.message_cost("claude-haiku-5-5", long_) \
        == pytest.approx(0.05 + 0.00000005 + 2.50)


def test_message_cost_accepts_raw_api_usage():
    raw = {"input_tokens": 1_000_000, "cache_creation_input_tokens": 1_000_000,
           "cache_creation": {"ephemeral_1h_input_tokens": 1_000_000}}
    assert pricing.message_cost("claude-sonnet-5-5", raw) == pytest.approx(2.0 + 4.0)


# ─── Nadpisania użytkownika ─────────────────────────────────────────────────

def test_override_input_recomputes_cache_write_rates(_isolated_home):
    _write_overrides(_isolated_home, {"claude-opus-5-5": {"input": 10.0}})
    r = pricing.effective_table()["claude-opus-5-5"]
    assert r["input"] == 10.0
    assert r["cache_write_5m"] == pytest.approx(12.5)
    assert r["cache_write_1h"] == pytest.approx(20.0)
    assert r["output"] == 20.0  # bez zmian
    assert r["overridden"] == ["input"]
    # Cennik wbudowany nietknięty.
    assert pricing.builtin_table()["claude-opus-5-5"]["input"] == 4.0


def test_override_adds_unknown_model(_isolated_home):
    _write_overrides(_isolated_home, {"claude-opus-6": {"input": 6.0,
                                                        "output": 30.0}})
    res = pricing.resolve("claude-opus-6")
    assert res.exact and res.rates["output"] == 30.0


def test_override_file_reloaded_after_change(_isolated_home):
    path = _write_overrides(_isolated_home, {"claude-opus-5-5": {"output": 1.0}})
    assert pricing.effective_table()["claude-opus-5-5"]["output"] == 1.0
    path.write_text(json.dumps({"models": {"claude-opus-5-5": {"output": 2.5}}}))
    st = os.stat(path)
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    assert pricing.effective_table()["claude-opus-5-5"]["output"] == 2.5


def test_broken_override_file_falls_back_to_builtin(_isolated_home, capsys):
    cfg = _isolated_home / ".config" / "bterminal"
    cfg.mkdir(parents=True)
    (cfg / "pricing.json").write_text("{nie json")
    assert pricing.effective_table()["claude-opus-5-5"]["input"] == 4.0
    assert "pricing.json" in capsys.readouterr().err


def test_override_rejects_negative_and_non_numeric(_isolated_home):
    _write_overrides(_isolated_home, {"claude-opus-5-5": {
        "input": -1, "output": "dużo", "cache_read": True}})
    r = pricing.effective_table()["claude-opus-5-5"]
    assert (r["input"], r["output"], r["cache_read"]) == (4.0, 20.0, 0.20)
