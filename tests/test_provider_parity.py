"""Provider parity matrix — Claude reference vs Codex equivalent (#19 / #91).

For each capability or behaviour Claude exhibits, assert that Codex
exhibits the same OBSERVABLE outcome — or, where it deliberately
diverges (no usage API, no cost in log, no sudo), pin the difference
so future changes have to acknowledge it.

(Do 2026-12 drugim providerem w tej macierzy był Aider — usunięty
razem z obsługą Ollamy; jego miejsce zajął OpenAI Codex CLI.)

The matrix:

| Aspect               | Claude              | Codex                   |
|----------------------|---------------------|-------------------------|
| intro_prompt cap     | True                | True (parity)           |
| rules_inject cap     | True                | True (parity)           |
| task_auto_trigger    | True                | True (parity)           |
| stats_bar cap        | True                | True (parity)           |
| session_log cap      | True                | True (parity, rollout JSONL) |
| skip_permissions     | True                | True (parity)           |
| build_argv shape     | binary + intro      | binary + intro (positional) |
| image_paste_template | null (native bytes) | null (bare path)        |
| should_inject_rules  | True for ai_config  | True for ai_config      |
| should_run_auto_...  | True for ai_config  | True for ai_config      |
| usage_api            | True                | False (limits in log)   |
| cost_in_log          | True                | False (tokens only)     |
| mcp_support          | True                | True                    |
| supports_sudo        | True                | False (auth in ~/.codex)|

Each parity row has a Claude reference assertion + a Codex equivalent
assertion. Divergence rows are also pinned — silent divergence is the
exact bug class this test exists to catch.
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent

# Module-scoped registry — get_registry() is a singleton, so tests share
# the same instance and don't pay the JSON-load cost per test.
from bterminal.providers import get_registry  # noqa: E402
from bterminal.ui.terminal_tab import (  # noqa: E402
    should_inject_rules,
    should_run_auto_trigger,
)
from bterminal.ui.stats import (  # noqa: E402
    create_stats_reader_for_ai_config,
    stats_widget_options_for_ai_config,
)

REGISTRY = get_registry()
CLAUDE = REGISTRY.get("claude")
CODEX = REGISTRY.get("codex")


def _ai_cfg(provider: str, project_dir: str = "/tmp/parity-test") -> dict:
    """Minimal ai_config for the dispatch helpers."""
    return {
        "id": f"{provider}-1",
        "name": f"{provider}Session",
        "provider": provider,
        "project_dir": project_dir,
        "color": "#888888",
        "provider_options": {},
    }


def _fake_binary(provider, name):
    """Force find_binary() to resolve so build_argv emits a real argv
    even if the test runner doesn't have claude/codex on PATH."""
    return patch.object(provider, "find_binary", return_value=f"/tmp/{name}")


# ─── Capability flag parity (canonical session machinery) ──────────────────


@pytest.mark.parametrize("cap_name", [
    "intro_prompt",
    "rules_inject",
    "task_auto_trigger",
    "stats_bar",
    "session_log",
    "skip_permissions",
    "resume_flag",
    "continue_flag",
])
def test_capability_flag_parity(cap_name):
    """For every capability flag below, both providers must agree.
    The point of these tests is that any session-machinery feature
    Claude has, Codex must have too — otherwise BT's dispatch layer
    silently drops Codex out of the codepath."""
    claude_val = getattr(CLAUDE.capabilities, cap_name)
    codex_val = getattr(CODEX.capabilities, cap_name)
    assert claude_val is True, (
        f"Claude lost {cap_name!r} — broader session machinery "
        f"likely broken across all providers"
    )
    assert codex_val is True, (
        f"Codex lost {cap_name!r} — capability gate will silently "
        f"skip Codex tabs in BT's dispatch layer"
    )


@pytest.mark.parametrize("cap_name, claude_expected, codex_expected, why", [
    ("usage_api", True, False,
        "Codex has no usage endpoint — plan limits come from the session log"),
    ("cost_in_log", True, False, "Codex session log carries tokens, not USD"),
    ("mcp_support", True, True, "Both speak MCP"),
    ("supports_sudo", True, False,
        "Codex auth lives in the user's ~/.codex — root would not see it"),
    ("granular_permissions", False, False, "Neither granular today"),
    ("autopilot", False, False, "Neither has autopilot mode"),
    ("plan_mode", False, False, "Neither — only Copilot does"),
    ("stats_bar_no_plan_usage", False, False,
        "Both show plan usage (Codex: rate_limits from the rollout log)"),
])
def test_capability_flag_intentional_divergence(
        cap_name, claude_expected, codex_expected, why):
    """Pin the deliberate divergences. Without these tests, someone
    flipping a flag in defaults.json wouldn't realize they crossed a
    semantic boundary — these locks force the change to be explicit."""
    claude_val = getattr(CLAUDE.capabilities, cap_name)
    codex_val = getattr(CODEX.capabilities, cap_name)
    assert claude_val is claude_expected, (
        f"Claude.{cap_name} drifted to {claude_val} (expected "
        f"{claude_expected}). Reason locked: {why}"
    )
    assert codex_val is codex_expected, (
        f"Codex.{cap_name} drifted to {codex_val} (expected "
        f"{codex_expected}). Reason locked: {why}"
    )


# ─── Dispatch helper parity ────────────────────────────────────────────────


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_should_inject_rules_returns_true_for_both(provider):
    """T3.7 capability dispatch — both providers must opt into the
    periodic rules re-injection codepath. If either flips False, BT
    stops feeding rules through PTY and the user sees rule drift."""
    cfg = _ai_cfg(provider)
    assert should_inject_rules(cfg, REGISTRY) is True


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_should_run_auto_trigger_returns_true_for_both(provider):
    """T3.6 capability dispatch — both providers must opt into the
    [AUTO-TRIGGER] codepath. Codex must not silently drop tasks just
    because the gate didn't recognize it."""
    cfg = _ai_cfg(provider)
    assert should_run_auto_trigger(cfg, REGISTRY) is True


def test_dispatch_helpers_skip_unknown_provider():
    """Negative parity — both helpers must return False for an
    unregistered provider, not blow up. This is the contract that
    keeps SSH / local tabs out of AI codepaths."""
    cfg = _ai_cfg("future-cli-2030")
    assert should_inject_rules(cfg, REGISTRY) is False
    assert should_run_auto_trigger(cfg, REGISTRY) is False


def test_dispatch_helpers_skip_removed_aider():
    """Sesja zapisana z wycofanym providerem `aider` nie wchodzi
    w ścieżki AI (reguły, auto-trigger) — provider nie jest w rejestrze."""
    cfg = _ai_cfg("aider")
    assert should_inject_rules(cfg, REGISTRY) is False
    assert should_run_auto_trigger(cfg, REGISTRY) is False


# ─── build_argv shape parity ───────────────────────────────────────────────


@pytest.mark.parametrize("provider_name", ["claude", "codex"])
def test_build_argv_emits_non_empty_list_starting_with_binary(provider_name):
    """Both providers must produce a non-empty argv whose first
    element is their binary path."""
    project_dir = "/tmp/parity-test-project"
    provider = REGISTRY.get(provider_name)
    with _fake_binary(provider, provider_name):
        argv = provider.build_argv(
            {"project_dir": project_dir, "provider_options": {}},
            intro_prompt="hello",
        )
    assert argv, f"{provider_name} build_argv returned empty list"
    assert argv[0].endswith(provider_name), (
        f"{provider_name} argv doesn't lead with the binary: {argv}"
    )


@pytest.mark.parametrize("provider_name", ["claude", "codex"])
def test_build_argv_passes_project_dir_via_cwd_not_argv(provider_name):
    """Both CLIs carry the intro_prompt positionally + rely on BT's
    spawn cwd to set project context — project_dir is NOT in argv.
    Pin this so anyone tempted to 'fix' it understands the convention."""
    project_dir = "/tmp/parity-cwd"
    provider = REGISTRY.get(provider_name)
    with _fake_binary(provider, provider_name):
        argv = provider.build_argv(
            {"project_dir": project_dir, "provider_options": {}},
            intro_prompt="hello",
        )
    assert project_dir not in argv, (
        f"{provider_name} argv unexpectedly carries project_dir: {argv}"
    )
    assert "hello" in argv


def test_codex_build_argv_intro_is_last_positional():
    """Codex: `codex [OPTIONS] [PROMPT]` — intro musi być ostatnim
    argumentem, po wszystkich opcjach."""
    with _fake_binary(CODEX, "codex"):
        argv = CODEX.build_argv(
            {"project_dir": "/tmp/p", "provider_options": {
                "skip_permissions": True, "model": "gpt-x", "search": True}},
            intro_prompt="hello",
        )
    assert argv[-1] == "hello", argv


@pytest.mark.parametrize("flag", ["resume", "continue"])
def test_codex_build_argv_drops_intro_when_resuming(flag):
    """`codex resume [SESSION_ID] [PROMPT]` — pierwszy argument
    pozycyjny to id/nazwa sesji, więc intro przy wznawianiu wypadłoby
    jako nazwa sesji (klasa błędu PRB-001). Intro nie może trafić do argv."""
    with _fake_binary(CODEX, "codex"):
        argv = CODEX.build_argv(
            {"project_dir": "/tmp/p", "provider_options": {flag: True}},
            intro_prompt="hello",
        )
    assert "hello" not in argv, argv
    assert argv[1] == "resume", argv


@pytest.mark.parametrize("provider_name", ["claude", "codex"])
def test_build_argv_returns_empty_when_binary_missing(provider_name):
    """Both providers must fail-soft when their binary isn't installed.
    Caller (BT spawn path) handles empty argv as 'show install hint'."""
    provider = REGISTRY.get(provider_name)
    with patch.object(provider, "find_binary", return_value=None):
        argv = provider.build_argv(
            {"project_dir": "/tmp/no-binary", "provider_options": {}},
            intro_prompt="",
        )
    assert argv == [], f"{provider_name} should return [] when binary missing"


# ─── session_log_glob parity ───────────────────────────────────────────────


@pytest.mark.parametrize("provider_name, expected_suffix", [
    ("claude", ".jsonl"),
    ("codex",  ".jsonl"),
])
def test_session_log_glob_resolves_to_expected_suffix(
        provider_name, expected_suffix):
    """Both providers must produce a non-None session log path when
    given a project_dir. Claude keys the path on project_dir; Codex
    keeps all sessions under ~/.codex/sessions/RRRR/MM/DD and the
    stats reader matches the project by `session_meta.cwd`."""
    provider = REGISTRY.get(provider_name)
    log = provider.session_log_glob("/tmp/parity-test-project")
    assert log is not None, f"{provider_name} session_log_glob returned None"
    assert log.endswith(expected_suffix), (
        f"{provider_name} session log path didn't end with "
        f"{expected_suffix}: {log}"
    )


def test_codex_session_log_glob_points_at_rollout_files():
    """Codex glob is project-independent and expanded (no `~`)."""
    log = CODEX.session_log_glob("/tmp/parity-test-project")
    assert "/.codex/sessions/" in log
    assert log.endswith("rollout-*.jsonl")
    assert not log.startswith("~")


def test_claude_session_log_glob_does_not_validate_project_dir():
    """Pin: Claude's session_log_glob accepts an empty project_dir
    and substitutes into its template, producing a useless glob like
    `~/.claude/projects//*.jsonl`. That's the current contract — if
    Claude tightens up to return None, this test must fail explicitly
    so the parity table gets re-balanced."""
    out = CLAUDE.session_log_glob("")
    assert out is not None, (
        "Claude tightened session_log_glob to validate project_dir — "
        "update this test and the parity table"
    )
    # Sanity: it really is the dummy-pattern case
    assert ".claude/projects" in out


# ─── image_paste_template parity (Codex matches Claude, not Copilot) ───────


def test_image_paste_template_copilot_has_hint_with_path_placeholder():
    """Copilot's argv spec includes an image_paste_template — when the
    user pastes an image, BT wraps the saved path with the template
    string before feeding to the CLI."""
    copilot = REGISTRY.get("copilot")
    template = copilot._argv_spec.get("image_paste_template")  # noqa: SLF001
    assert template and "{path}" in template, template
    assert len(template) > 30, (
        f"Copilot image_paste_template too short to be useful: {template!r}"
    )


@pytest.mark.parametrize("provider_name", ["claude", "codex"])
def test_image_paste_template_intentionally_null(provider_name):
    """Claude and Codex get the bare path — no hint template. Flipping
    this would change user behavior, so force the change to be explicit."""
    provider = REGISTRY.get(provider_name)
    template = provider._argv_spec.get("image_paste_template")  # noqa: SLF001
    assert template is None, (
        f"{provider_name} image_paste_template should stay null but "
        f"became: {template!r}"
    )


# ─── stats_bar dispatch parity ─────────────────────────────────────────────


def test_stats_bar_options_plan_usage_per_provider():
    """Claude and Codex show the plan-usage gauge (Codex: rate_limits
    from the rollout log), Copilot runs tokens-only. Codex has no USD
    in its log → cost 'n/a'. Pin all three so silent flips don't slip
    through."""
    claude_opts = stats_widget_options_for_ai_config(
        _ai_cfg("claude"), REGISTRY)
    codex_opts = stats_widget_options_for_ai_config(
        _ai_cfg("codex"), REGISTRY)
    copilot_opts = stats_widget_options_for_ai_config(
        _ai_cfg("copilot"), REGISTRY)

    assert claude_opts.get("hide_plan_usage") is False, claude_opts
    assert codex_opts.get("hide_plan_usage") is False, codex_opts
    assert copilot_opts.get("hide_plan_usage") is True, copilot_opts

    assert claude_opts.get("cost_unavailable") is False, claude_opts
    assert codex_opts.get("cost_unavailable") is True, codex_opts
    assert copilot_opts.get("cost_unavailable") is False, copilot_opts


def test_stats_reader_factory_returns_reader_for_all_three_providers():
    """All three bundled providers have a reader class registered in
    _READER_CLASSES, so the factory returns a non-None instance for each."""
    codex_reader = create_stats_reader_for_ai_config(
        _ai_cfg("codex"), REGISTRY)
    claude_reader = create_stats_reader_for_ai_config(
        _ai_cfg("claude"), REGISTRY)
    copilot_reader = create_stats_reader_for_ai_config(
        _ai_cfg("copilot"), REGISTRY)

    assert claude_reader is not None
    assert copilot_reader is not None
    assert codex_reader is not None, (
        "Codex reader is None — check "
        "bterminal/ui/stats/__init__.py:_READER_CLASSES"
    )
    # Sanity: bound to the right project_dir
    assert codex_reader.project_dir == "/tmp/parity-test"


def test_stats_reader_factory_returns_none_for_removed_aider():
    """Zapisana sesja aidera nie dostaje paska statystyk."""
    assert create_stats_reader_for_ai_config(
        _ai_cfg("aider"), REGISTRY) is None


# ─── Display parity (icon + color shape) ──────────────────────────────────


@pytest.mark.parametrize("provider_name", ["claude", "codex", "copilot"])
def test_display_metadata_complete(provider_name):
    """Each provider's display block has icon + label + color so the
    sidebar / dialogs render uniformly. Missing field → broken UI."""
    import json
    defaults_path = REPO_ROOT / "bterminal" / "providers" / "defaults.json"
    cfg = json.loads(defaults_path.read_text())["providers"][provider_name]
    display = cfg.get("display", {})
    for field in ("icon", "short_label", "long_label", "color"):
        assert display.get(field), (
            f"{provider_name}.display.{field} missing — UI fallback "
            f"will look inconsistent"
        )
    # Color must be a hex string — sidebar emits CSS for dot indicators
    assert display["color"].startswith("#"), (
        f"{provider_name} color isn't hex: {display['color']!r}"
    )
    icon_path = display.get("icon_path")
    if icon_path:
        assert (REPO_ROOT / "defaults" / icon_path).is_file(), (
            f"{provider_name}.display.icon_path points at a missing file: "
            f"{icon_path}"
        )
