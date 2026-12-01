"""Unit tests for ProviderRegistry — T1.5.

Covers: register/get/all/has/names/default_provider, auto-load from
config dict, unknown provider raises, default fallback when configured
default isn't registered, module-level singleton (get_registry +
reset_registry), unknown provider names in config are skipped with a
stderr warning, custom provider class registration via
register_provider_class.
"""
from __future__ import annotations

import json

import pytest

from bterminal.providers import (
    AIProvider,
    ClaudeProvider,
    CodexProvider,
    CopilotProvider,
    ProviderCapabilities,
    ProviderDisplay,
    ProviderRegistry,
    SessionStats,
    get_registry,
    load_providers_config,
    register_provider_class,
    removed_provider_message,
    reset_registry,
)


@pytest.fixture
def fresh_registry():
    """Build a registry from current defaults.json (no user override)."""
    return ProviderRegistry(config=load_providers_config())


@pytest.fixture(autouse=True)
def _reset_module_singleton():
    """Each test starts with a clean module-level singleton."""
    reset_registry()
    yield
    reset_registry()


# ─── Auto-load from config ───────────────────────────────────────────────────

def test_registry_loads_claude_copilot_and_codex_from_defaults(fresh_registry):
    assert fresh_registry.has("claude")
    assert fresh_registry.has("copilot")
    assert fresh_registry.has("codex")
    assert not fresh_registry.has("aider")  # wycofany 2026-12
    assert isinstance(fresh_registry.get("claude"), ClaudeProvider)
    assert isinstance(fresh_registry.get("copilot"), CopilotProvider)
    assert isinstance(fresh_registry.get("codex"), CodexProvider)


def test_registry_names_sorted(fresh_registry):
    # Alphabetical: claude before codex before copilot.
    assert fresh_registry.names() == ["claude", "codex", "copilot"]


def test_registry_all_returns_instances_sorted(fresh_registry):
    instances = fresh_registry.all()
    assert len(instances) == 3
    assert instances[0].name == "claude"
    assert instances[1].name == "codex"
    assert instances[2].name == "copilot"


# ─── get / has / KeyError ────────────────────────────────────────────────────

def test_register_and_get(fresh_registry):
    """register() replaces or adds, get() returns it."""
    class _Custom(ClaudeProvider):
        name = "custom"

    cfg = load_providers_config()["providers"]["claude"]
    fresh_registry.register(_Custom(cfg))
    assert fresh_registry.has("custom")
    assert fresh_registry.get("custom").name == "custom"


def test_unknown_provider_raises_keyerror(fresh_registry):
    # Use a future provider name for the "unknown" scenario.
    with pytest.raises(KeyError) as exc:
        fresh_registry.get("future-cli-2030")
    assert "future-cli-2030" in str(exc.value)
    assert "claude" in str(exc.value)  # error message lists registered names


def test_register_replaces_existing(fresh_registry):
    """Registering a provider with same name overwrites prior instance."""
    cfg = load_providers_config()["providers"]["claude"]
    new_claude = ClaudeProvider(cfg)
    fresh_registry.register(new_claude)
    assert fresh_registry.get("claude") is new_claude


# ─── default_provider ────────────────────────────────────────────────────────

def test_default_provider_returns_configured_default(fresh_registry):
    """defaults.json says default_provider = "claude"."""
    p = fresh_registry.default_provider()
    assert p.name == "claude"


def test_default_provider_falls_back_when_configured_missing():
    """User sets default_provider to a future-only name → fall back
    to the first registered alphabetically."""
    config = load_providers_config()
    config["default_provider"] = "future-cli-2030"  # not registered
    reg = ProviderRegistry(config=config)
    p = reg.default_provider()
    # Alphabetical first enabled provider: claude.
    assert p.name == "claude"


def test_default_provider_can_be_overridden_via_config():
    config = load_providers_config()
    config["default_provider"] = "copilot"
    reg = ProviderRegistry(config=config)
    assert reg.default_provider().name == "copilot"


def test_empty_registry_default_raises():
    reg = ProviderRegistry(config={"providers": {}, "default_provider": "x"})
    with pytest.raises(RuntimeError):
        reg.default_provider()


# ─── Unknown provider names in config gracefully skipped ─────────────────────

def test_unknown_provider_name_in_config_is_skipped(capsys):
    """Future-version config has a provider name with no class
    registered → skip + warning, don't crash."""
    config = load_providers_config()
    config["providers"]["future-cli-2030"] = {
        "display": {"icon": "🚀", "short_label": "FutureCLI",
                    "long_label": "Future CLI", "color": "#000"},
        "capabilities": {},
    }
    reg = ProviderRegistry(config=config)
    assert reg.has("claude")
    assert reg.has("copilot")
    assert reg.has("codex")  # bundled
    assert not reg.has("future-cli-2030")
    captured = capsys.readouterr()
    assert "WARN" in captured.err
    assert "future-cli-2030" in captured.err


def test_provider_instantiation_failure_is_skipped(capsys):
    """Bad config (missing required fields) → skip with warning."""
    config = {
        "default_provider": "claude",
        "providers": {
            "claude": {"display": {}, "capabilities": {}},  # missing fields
        },
    }
    reg = ProviderRegistry(config=config)
    assert not reg.has("claude")
    captured = capsys.readouterr()
    assert "WARN" in captured.err


# ─── Removed provider (aider) ─────────────────────────────────────────────────

def test_removed_aider_entry_in_config_is_skipped_silently(capsys):
    """Stary ~/.config/bterminal/providers.json może nadal mieć wpis
    `aider`. Rejestr pomija go bez ostrzeżenia na stderr (inaczej
    każdy start BT sypałby WARN), a pozostałe providery działają."""
    config = load_providers_config()
    config["providers"]["aider"] = {
        "display": {"icon": "🦫", "short_label": "Aider",
                    "long_label": "Aider", "color": "#fab387"},
        "capabilities": {"intro_prompt": True},
    }
    reg = ProviderRegistry(config=config)
    assert not reg.has("aider")
    assert reg.has("claude") and reg.has("codex") and reg.has("copilot")
    captured = capsys.readouterr()
    assert "aider" not in captured.err


def test_removed_provider_message_only_for_removed_names():
    msg = removed_provider_message("aider")
    assert msg and "aider" in msg
    assert removed_provider_message("claude") is None
    assert removed_provider_message("codex") is None
    assert removed_provider_message("future-cli-2030") is None


# ─── register_provider_class ─────────────────────────────────────────────────

class _PluginProvider(AIProvider):
    name = "plugin-cli"

    def __init__(self, config):
        self._config = config
        self.display = ProviderDisplay(**config["display"])
        self.capabilities = ProviderCapabilities(**config["capabilities"])
        self.pricing = config.get("pricing", {})

    def find_binary(self):
        return None

    def build_argv(self, config, intro_prompt):
        return []

    def session_log_glob(self, project_dir):
        return None

    def parse_session_stats(self, log_path):
        return SessionStats()


def test_register_provider_class_enables_new_provider():
    """Registering a class lets the registry instantiate it for any
    matching entry in the config dict."""
    # Save the original class (if any) so the cleanup restores the
    # module-level map exactly — later tests must not see the plugin.
    from bterminal.providers import _PROVIDER_CLASSES
    original_class = _PROVIDER_CLASSES.get("plugin-cli")

    register_provider_class("plugin-cli", _PluginProvider)
    try:
        config = load_providers_config()
        config["providers"]["plugin-cli"] = {
            "display": {"icon": "🛠", "short_label": "Plugin",
                        "long_label": "Plugin CLI", "color": "#f9e2af"},
            "capabilities": {"intro_prompt": True},
        }
        reg = ProviderRegistry(config=config)
        assert reg.has("plugin-cli")
        assert isinstance(reg.get("plugin-cli"), _PluginProvider)
        assert reg.get("plugin-cli").capabilities.intro_prompt is True
    finally:
        if original_class is not None:
            _PROVIDER_CLASSES["plugin-cli"] = original_class
        else:
            _PROVIDER_CLASSES.pop("plugin-cli", None)


# ─── Module-level singleton ──────────────────────────────────────────────────

def test_get_registry_returns_same_instance():
    a = get_registry()
    b = get_registry()
    assert a is b


def test_reset_registry_creates_fresh_instance():
    a = get_registry()
    reset_registry()
    b = get_registry()
    assert a is not b


def test_get_registry_loads_defaults():
    """Without USER_OVERRIDE_PATH file, registry loads defaults only."""
    reg = get_registry()
    assert reg.has("claude")
    assert reg.has("copilot")
    assert reg.default_provider().name == "claude"


def test_get_registry_picks_up_user_override(tmp_path, monkeypatch):
    """When USER_OVERRIDE_PATH points at a real file, it's merged."""
    user_file = tmp_path / "providers.json"
    user_file.write_text(json.dumps({"default_provider": "copilot"}))
    monkeypatch.setattr("bterminal.providers.USER_OVERRIDE_PATH", user_file)
    reset_registry()
    reg = get_registry()
    assert reg.default_provider().name == "copilot"
