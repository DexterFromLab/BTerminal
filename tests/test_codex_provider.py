"""Testy jednostkowe bterminal.providers.codex.CodexProvider.

Pilnują kontraktu argv wobec Codex CLI (zweryfikowanego na codex-cli
0.167.2) oraz tego, że wznowienie sesji nie dostaje intro promptu —
w `codex resume [SESSION_ID] [PROMPT]` pierwszy argument pozycyjny to
identyfikator sesji, więc intro zostałoby wzięte za nazwę sesji
(odpowiednik PRB-001 z Claude Code).
"""
from __future__ import annotations

import json
import stat

import pytest

from bterminal.providers import (
    ProviderRegistry,
    load_providers_config,
    removed_provider_message,
)
from bterminal.providers.base import ProviderCapabilities, SessionStats
from bterminal.providers.codex import CodexProvider


@pytest.fixture
def codex_config():
    return load_providers_config()["providers"]["codex"]


@pytest.fixture
def fake_binary(tmp_path):
    path = tmp_path / "codex"
    path.write_text("#!/bin/sh\necho fake codex\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


@pytest.fixture
def provider(codex_config, fake_binary):
    cfg = json.loads(json.dumps(codex_config))
    cfg["binary"]["search_paths"] = [str(fake_binary)]
    return CodexProvider(cfg)


def _argv(provider, opts, intro="INTRO"):
    return provider.build_argv({"provider_options": opts}, intro)


# ─── Konstrukcja i metadane ───────────────────────────────────────────────

def test_metadata(provider):
    assert provider.name == "codex"
    assert provider.display.short_label == "Codex"
    assert provider.display.long_label == "OpenAI Codex CLI"
    assert provider.display.icon_path == "icons/codex.svg"


def test_capabilities(provider):
    c = provider.capabilities
    assert isinstance(c, ProviderCapabilities)
    assert c.intro_prompt is True
    assert c.resume_flag is True
    assert c.continue_flag is True
    assert c.skip_permissions is True
    # Pod sudo Codex nie widziałby ~/.codex/auth.json użytkownika.
    assert c.supports_sudo is False
    assert c.rules_inject is True
    assert c.task_auto_trigger is True
    assert c.stats_bar is True
    # Limity planu są w logu sesji (rate_limits), koszt w USD — nie.
    assert c.stats_bar_no_plan_usage is False
    assert c.cost_in_log is False
    assert c.context_file == "AGENTS.md"


def test_registered_in_registry():
    reg = ProviderRegistry(config=load_providers_config())
    assert reg.has("codex")
    assert isinstance(reg.get("codex"), CodexProvider)
    assert not reg.has("aider")


def test_icon_file_exists():
    from pathlib import Path
    icon = Path(__file__).resolve().parent.parent / "defaults" / "icons" / "codex.svg"
    assert icon.is_file()
    assert icon.read_text().lstrip().startswith("<svg")


# ─── find_binary ──────────────────────────────────────────────────────────

def test_find_binary_uses_search_paths(provider, fake_binary):
    assert provider.find_binary() == str(fake_binary)


def test_find_binary_missing_returns_none(codex_config, tmp_path, monkeypatch):
    cfg = json.loads(json.dumps(codex_config))
    cfg["binary"]["search_paths"] = [str(tmp_path / "nope")]
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    assert CodexProvider(cfg).find_binary() is None
    assert CodexProvider(cfg).build_argv({}, "x") == []


# ─── build_argv ───────────────────────────────────────────────────────────

def test_new_session_intro_is_last_positional(provider, fake_binary):
    assert _argv(provider, {}) == [str(fake_binary), "INTRO"]


def test_empty_intro_not_appended(provider, fake_binary):
    assert _argv(provider, {}, intro="") == [str(fake_binary)]


def test_resume_opens_picker_without_intro(provider, fake_binary):
    assert _argv(provider, {"resume": True}) == [str(fake_binary), "resume"]


def test_continue_resumes_last_without_intro(provider, fake_binary):
    assert _argv(provider, {"continue": True}) == [
        str(fake_binary), "resume", "--last"]


def test_resume_wins_over_continue(provider, fake_binary):
    argv = _argv(provider, {"resume": True, "continue": True})
    assert argv == [str(fake_binary), "resume"]


def test_skip_permissions(provider):
    argv = _argv(provider, {"skip_permissions": True})
    assert "--dangerously-bypass-approvals-and-sandbox" in argv
    assert argv[-1] == "INTRO"


def test_model_and_search(provider):
    argv = _argv(provider, {"model": "gpt-x", "search": True})
    i = argv.index("-m")
    assert argv[i + 1] == "gpt-x"
    assert "--search" in argv
    assert argv[-1] == "INTRO"


def test_options_go_after_resume_subcommand(provider, fake_binary):
    argv = _argv(provider, {"continue": True, "skip_permissions": True,
                            "model": "m1"})
    assert argv[:3] == [str(fake_binary), "resume", "--last"]
    assert "--dangerously-bypass-approvals-and-sandbox" in argv[3:]
    assert "INTRO" not in argv


def test_sudo_flag_does_not_leak_into_argv(provider, fake_binary):
    assert _argv(provider, {"sudo": True}) == [str(fake_binary), "INTRO"]


def test_legacy_flat_config_supported(provider, fake_binary):
    """Sesja bez provider_options (stary format) — opcje na górnym poziomie."""
    argv = provider.build_argv({"skip_permissions": True}, "")
    assert argv == [str(fake_binary),
                    "--dangerously-bypass-approvals-and-sandbox"]


def test_intro_with_quotes_and_newlines_is_single_arg(provider):
    intro = "linia 1\n'cudzysłów' \"x\" $HOME `ls`"
    argv = _argv(provider, {}, intro=intro)
    assert argv[-1] == intro


# ─── Schemat dialogu ──────────────────────────────────────────────────────

def test_dialog_schema_keys(provider):
    keys = [e[0] for e in provider.get_dialog_schema()]
    assert keys == ["resume", "continue", "skip_permissions", "search"]
    for entry in provider.get_dialog_schema():
        assert entry[1] == "checkbox"


def test_schema_keys_are_provider_options():
    """Każdy klucz schematu musi trafić do provider_options — inaczej
    opcja zostaje na górnym poziomie sesji, a build_argv jej nie widzi."""
    from bterminal.ui.dialogs.ai_session import _PROVIDER_OPTION_KEYS
    reg = ProviderRegistry(config=load_providers_config())
    for key, *_rest in reg.get("codex").get_dialog_schema():
        assert key in _PROVIDER_OPTION_KEYS, key


# ─── Log sesji ────────────────────────────────────────────────────────────

def test_session_log_glob_points_at_codex_sessions(provider):
    glob_ = provider.session_log_glob("/any/project")
    assert glob_.endswith("/.codex/sessions/*/*/*/rollout-*.jsonl")


def test_parse_session_stats(provider, tmp_path):
    log = tmp_path / "rollout.jsonl"
    log.write_text("\n".join(json.dumps(e) for e in [
        {"timestamp": "2026-12-01T10:00:00.000Z", "type": "session_meta",
         "payload": {"cwd": "/p"}},
        {"timestamp": "2026-12-01T10:00:01.000Z", "type": "turn_context",
         "payload": {"model": "gpt-test"}},
        {"timestamp": "2026-12-01T10:00:05.000Z", "type": "event_msg",
         "payload": {"type": "token_count", "info": {"total_token_usage": {
             "input_tokens": 1000, "cached_input_tokens": 600,
             "output_tokens": 50, "total_tokens": 1050}}}},
        {"timestamp": "2026-12-01T10:00:06.000Z", "type": "event_msg",
         "payload": {"type": "task_complete"}},
    ]) + "\n")
    stats = provider.parse_session_stats(str(log))
    assert isinstance(stats, SessionStats)
    assert stats.input_tokens == 400
    assert stats.cache_read_tokens == 600
    assert stats.output_tokens == 50
    assert stats.response_count == 1
    assert stats.model == "gpt-test"
    assert stats.cost_usd == 0.0


def test_parse_session_stats_missing_file(provider, tmp_path):
    stats = provider.parse_session_stats(str(tmp_path / "missing.jsonl"))
    assert stats.input_tokens == 0 and stats.response_count == 0


# ─── Wycofany aider ───────────────────────────────────────────────────────

def test_removed_provider_message():
    msg = removed_provider_message("aider")
    assert msg and "aider" in msg
    assert removed_provider_message("codex") is None
    assert removed_provider_message("claude") is None


# ─── Tolerancja starych pól w providers.json ──────────────────────────────

def test_unknown_capability_is_ignored_not_fatal(codex_config, capsys):
    """Pole usunięte z BT (np. `local_endpoint_url` po aiderze), które
    zostało w providers.json użytkownika, nie wyrzuca providera z rejestru."""
    cfg = json.loads(json.dumps(codex_config))
    cfg["capabilities"]["local_endpoint_url"] = "http://localhost:11434/v1"
    prov = CodexProvider(cfg)
    assert prov.capabilities.intro_prompt is True
    assert not hasattr(prov.capabilities, "local_endpoint_url")
    assert "local_endpoint_url" in capsys.readouterr().err


def test_registry_keeps_claude_with_stale_capability_override():
    from bterminal.providers import _deep_merge
    cfg = _deep_merge(load_providers_config(), {
        "providers": {"claude": {"capabilities": {"local_endpoint_url": None}}}})
    reg = ProviderRegistry(config=cfg)
    assert reg.has("claude") and reg.has("codex") and reg.has("copilot")
