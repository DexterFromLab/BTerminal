"""Dispatch matrix: AISessionDialog field visibility per provider
(#66 / #138, audit § 4 integration matrix).

For each provider, pin which schema fields the dialog renders
when the user picks that provider in the dropdown:

  Claude   → resume, skip_permissions, sudo (3 checkboxes)
  Copilot  → skip_permissions, plan_mode (cap-gated),
             allowed_tools (cap-gated), image_paste_template
  Codex    → resume, continue, skip_permissions, search
             (no sudo — supports_sudo=False; no model combo)

Decision branches:
  (a) Capability-driven UI dispatch: plan_mode renders only
      when capabilities.plan_mode=True; allowed_tools only when
      granular_permissions=True; image_paste_template renders
      always for Copilot.
  (b) Provider switch in dropdown re-renders the schema
      container (no stale Claude widgets visible after switch
      to Copilot).
  (c) Claude has NO image_paste_template field — vision is
      native, no host-side hint template needed.
  (d) Codex: no model combo (model is picked inside the CLI via
      /model or ~/.codex/config.toml) and no sudo checkbox — pinned
      negatively so adding either is forced through this test file.

Manual VM smoke (open dialog for each provider type, observe
visible fields) — documented; the source-grep + capability-pin
matrix here covers the dispatch graph headlessly.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from bterminal.providers import (
    ProviderRegistry,
    load_providers_config,
    reset_registry,
)


REPO_ROOT = Path(__file__).resolve().parent.parent
PROVIDERS = ["claude", "copilot", "codex"]


@pytest.fixture(autouse=True)
def _reset_singleton():
    reset_registry()
    yield
    reset_registry()


@pytest.fixture
def reg():
    return ProviderRegistry(config=load_providers_config())


def _schema_keys(provider) -> set:
    """Helper: return set of config_keys in provider's dialog schema."""
    return {entry[0] for entry in provider.get_dialog_schema()}


def _schema_widget_types(provider) -> dict:
    """Helper: {key: widget_type} from provider's schema."""
    return {e[0]: e[1] for e in provider.get_dialog_schema()}


# ─── Claude schema ──────────────────────────────────────────────────


def test_claude_dialog_schema_has_skip_permissions(reg):
    """Cell (b): Claude shows skip_permissions checkbox."""
    keys = _schema_keys(reg.get("claude"))
    assert "skip_permissions" in keys
    types = _schema_widget_types(reg.get("claude"))
    assert types["skip_permissions"] == "checkbox"


def test_claude_dialog_schema_has_resume_checkbox(reg):
    """Cell: Claude exposes Resume checkbox (resume_flag=True)."""
    types = _schema_widget_types(reg.get("claude"))
    assert types.get("resume") == "checkbox"


def test_claude_dialog_schema_has_sudo_checkbox(reg):
    """Cell: Claude is sudo-aware (supports_sudo=True) — checkbox."""
    types = _schema_widget_types(reg.get("claude"))
    assert types.get("sudo") == "checkbox"


def test_claude_dialog_schema_does_NOT_show_image_paste_template(reg):
    """Cell (c)/(d): Claude has NO image_paste_template — vision
    is native (capabilities.image_paste_template_mode = builtin)."""
    keys = _schema_keys(reg.get("claude"))
    assert "image_paste_template" not in keys


def test_claude_dialog_schema_does_NOT_show_plan_mode(reg):
    """Cell: Claude doesn't have --plan (Copilot-only feature)."""
    keys = _schema_keys(reg.get("claude"))
    assert "plan_mode" not in keys


def test_claude_dialog_schema_does_NOT_show_allowed_tools(reg):
    """Cell: Claude doesn't surface granular_permissions
    in its dialog (capabilities.granular_permissions=False)."""
    keys = _schema_keys(reg.get("claude"))
    assert "allowed_tools" not in keys


# ─── Copilot schema ─────────────────────────────────────────────────


def test_copilot_dialog_schema_has_skip_permissions_yolo(reg):
    """Cell: Copilot's skip_permissions maps to --yolo / --allow-all."""
    types = _schema_widget_types(reg.get("copilot"))
    assert types.get("skip_permissions") == "checkbox"


def test_copilot_dialog_schema_has_plan_mode_when_capability_true(reg):
    """Cell (c): plan_mode toggle present iff capabilities.plan_mode."""
    cap = reg.get("copilot").capabilities.plan_mode
    keys = _schema_keys(reg.get("copilot"))
    if cap:
        assert "plan_mode" in keys
        types = _schema_widget_types(reg.get("copilot"))
        assert types["plan_mode"] == "checkbox"
    else:
        assert "plan_mode" not in keys


def test_copilot_dialog_schema_has_image_paste_template(reg):
    """Cell (d): Copilot exposes image_paste_template Entry."""
    keys = _schema_keys(reg.get("copilot"))
    assert "image_paste_template" in keys
    types = _schema_widget_types(reg.get("copilot"))
    assert types["image_paste_template"] == "text"


def test_copilot_dialog_schema_has_allowed_tools_when_granular(reg):
    """Cell: granular_permissions cap → allowed_tools textarea."""
    cap = reg.get("copilot").capabilities.granular_permissions
    keys = _schema_keys(reg.get("copilot"))
    if cap:
        assert "allowed_tools" in keys
        types = _schema_widget_types(reg.get("copilot"))
        assert types["allowed_tools"] == "textarea"
    else:
        assert "allowed_tools" not in keys


def test_copilot_dialog_schema_does_NOT_show_sudo(reg):
    """Cell: Copilot has supports_sudo=False — no sudo checkbox."""
    keys = _schema_keys(reg.get("copilot"))
    assert "sudo" not in keys


def test_copilot_image_paste_template_uses_default_as_placeholder(reg):
    """Pin: Copilot's image_paste_template entry uses the
    `_argv_spec.image_paste_template` as placeholder (#71). Lets
    user see what they're overriding before typing."""
    schema = reg.get("copilot").get_dialog_schema()
    ipt_entry = next(e for e in schema if e[0] == "image_paste_template")
    # 4-tuple: (key, type, label, placeholder)
    assert len(ipt_entry) >= 4
    placeholder = ipt_entry[3]
    assert isinstance(placeholder, str)
    # Default template contains {path} placeholder
    if placeholder:
        assert "{path}" in placeholder


# ─── Codex schema ──────────────────────────────────────────────────


def test_codex_dialog_schema_fields(reg):
    """Cell (a): Codex renders exactly four checkboxes, in order:
    resume (`codex resume`), continue (`codex resume --last`),
    skip_permissions (--dangerously-bypass-approvals-and-sandbox),
    search (--search)."""
    schema = reg.get("codex").get_dialog_schema()
    assert [e[0] for e in schema] == [
        "resume", "continue", "skip_permissions", "search"]
    assert all(e[1] == "checkbox" for e in schema)


def test_codex_dialog_schema_does_NOT_show_sudo(reg):
    """Codex's auth lives in the user's ~/.codex — under sudo the CLI
    would not see it, so supports_sudo=False and no sudo checkbox."""
    assert reg.get("codex").capabilities.supports_sudo is False
    assert "sudo" not in _schema_keys(reg.get("codex"))


def test_codex_dialog_schema_does_NOT_show_model_or_plan(reg):
    """Model stays in the CLI (/model); Codex has no plan_mode flag
    in BT and no image hint template."""
    keys = _schema_keys(reg.get("codex"))
    for key in ("model", "plan_mode", "allowed_tools",
                "image_paste_template"):
        assert key not in keys, key


def test_codex_skip_permissions_label_names_the_real_flag(reg):
    """The label tells the user exactly which dangerous flag is used."""
    labels = {e[0]: e[2] for e in reg.get("codex").get_dialog_schema()}
    assert "--dangerously-bypass-approvals-and-sandbox" in \
        labels["skip_permissions"]


# ─── Cross-provider matrix: schema disjoint properties ─────────────


@pytest.mark.parametrize("provider", PROVIDERS)
def test_schema_returns_list_of_tuples(provider, reg):
    """Pin: every provider's get_dialog_schema returns a list
    of 3+-tuples (key, widget_type, label, [...extras])."""
    schema = reg.get(provider).get_dialog_schema()
    assert isinstance(schema, list)
    for entry in schema:
        assert isinstance(entry, tuple)
        assert len(entry) >= 3
        key, wtype, label = entry[0], entry[1], entry[2]
        assert isinstance(key, str) and key
        assert wtype in ("checkbox", "combo", "text", "textarea")
        assert isinstance(label, str) and label


@pytest.mark.parametrize("provider", PROVIDERS)
def test_schema_keys_are_unique(provider, reg):
    """Pin: no provider re-uses the same key — would shadow
    one widget with another at render time."""
    schema = reg.get(provider).get_dialog_schema()
    keys = [e[0] for e in schema]
    assert len(keys) == len(set(keys))


@pytest.mark.parametrize("provider", PROVIDERS)
def test_schema_keys_are_subset_of_provider_option_keys(provider, reg):
    """Pin: every schema key MUST appear in the canonical
    `_PROVIDER_OPTION_KEYS` list (so the dialog's get_data()
    correctly routes them under provider_options sub-dict
    rather than top-level)."""
    from bterminal.ui.dialogs.ai_session import _PROVIDER_OPTION_KEYS
    schema_keys = _schema_keys(reg.get(provider))
    for key in schema_keys:
        assert key in _PROVIDER_OPTION_KEYS, (
            f"{provider} schema key {key!r} missing from "
            f"_PROVIDER_OPTION_KEYS — get_data() will leave it "
            f"top-level (not under provider_options)"
        )


# ─── Capability-gated UI rendering: schema branches per cap ────────


@pytest.mark.parametrize("provider, cap_name, expected_key", [
    ("copilot", "plan_mode", "plan_mode"),
    ("copilot", "granular_permissions", "allowed_tools"),
    ("claude",  "supports_sudo", "sudo"),
    ("claude",  "resume_flag", "resume"),
    ("codex",   "supports_sudo", "sudo"),
    ("codex",   "resume_flag", "resume"),
    ("codex",   "continue_flag", "continue"),
])
def test_capability_gates_schema_field(
        provider, cap_name, expected_key, reg):
    """Combined cell: when capability flag is True, schema
    contains the corresponding key. Pin per known cap→field
    mapping. 7 (provider, cap, field) cells."""
    cap = getattr(reg.get(provider).capabilities, cap_name)
    keys = _schema_keys(reg.get(provider))
    if cap:
        assert expected_key in keys, (
            f"{provider}.{cap_name}=True but {expected_key!r} "
            f"missing from schema"
        )
    else:
        assert expected_key not in keys, (
            f"{provider}.{cap_name}=False but {expected_key!r} "
            f"present in schema"
        )


# ─── Source pin: AISessionDialog re-renders schema on switch ───────


def test_dialog_re_renders_schema_on_provider_change():
    """Pin: `_on_provider_changed` calls
    `_render_schema_for_current_provider` — without re-render,
    switching from Claude to Copilot would leave Claude widgets
    visible."""
    src = (REPO_ROOT / "bterminal" / "ui" / "dialogs" /
           "ai_session.py").read_text()
    handler_idx = src.find("def _on_provider_changed")
    body_end = src.find("\n    def ", handler_idx)
    body = src[handler_idx:body_end]
    assert "_render_schema_for_current_provider" in body


def test_dialog_preserves_widget_values_across_provider_switch():
    """Pin (#59 fix): `_render_schema_for_current_provider`
    snapshots prior_values + merges into _session_data BEFORE
    clearing widgets. Without this, switching Claude→Copilot→
    Claude would reset Claude-only fields to defaults."""
    src = (REPO_ROOT / "bterminal" / "ui" / "dialogs" /
           "ai_session.py").read_text()
    fn_idx = src.find("def _render_schema_for_current_provider")
    body_end = src.find("\n    def ", fn_idx)
    body = src[fn_idx:body_end]
    assert "_collect_current_schema_values" in body
    assert "_session_data.update(prior_values)" in body


def test_dialog_hides_legacy_static_claude_checkboxes():
    """Pin: parent's hardcoded chk_sudo / chk_resume /
    chk_skip_perms are hidden — schema-driven widgets are the
    SOLE source of truth."""
    src = (REPO_ROOT / "bterminal" / "ui" / "dialogs" /
           "ai_session.py").read_text()
    fn_idx = src.find("def _hide_legacy_provider_widgets")
    body_end = src.find("\n    def ", fn_idx)
    body = src[fn_idx:body_end]
    assert "chk_sudo" in body
    assert "chk_resume" in body
    assert "chk_skip_perms" in body
    assert "set_visible(False)" in body


# ─── get_data() routes schema-driven values under provider_options ─


def test_get_data_drops_parent_static_keys_before_schema_read():
    """Pin: get_data() pops every _PROVIDER_OPTION_KEYS from
    the parent's base dict BEFORE reading schema widgets, so
    the schema is the source of truth even when the parent
    static checkboxes still emit values."""
    src = (REPO_ROOT / "bterminal" / "ui" / "dialogs" /
           "ai_session.py").read_text()
    fn_idx = src.find("    def get_data(self) -> dict:")
    # get_data is the last method in the class — slice to next
    # top-level construct (`__all__` or end of file)
    body_end = src.find("\n__all__", fn_idx)
    if body_end < 0:
        body_end = len(src)
    body = src[fn_idx:body_end]
    assert "for key in _PROVIDER_OPTION_KEYS:" in body
    assert "base.pop(key, None)" in body
    assert "_collect_current_schema_values()" in body
    assert "_split_provider_options_from_data" in body


def test_split_provider_options_routes_schema_keys_to_subdict():
    """Cell-level pin: every key the schema can produce ends
    up under `provider_options` after get_data(), not
    top-level. Tests _split_provider_options_from_data
    directly — pure helper, no GTK."""
    from bterminal.ui.dialogs.ai_session import (
        _split_provider_options_from_data,
        _PROVIDER_OPTION_KEYS,
    )
    flat = {
        "name": "test", "color": "#000",
        "skip_permissions": True, "plan_mode": False,
        "allowed_tools": "shell", "image_paste_template": "x",
        "model": "gpt-x", "sudo": True, "resume": True,
        "continue": True, "search": True,
    }
    result = _split_provider_options_from_data(flat)
    # Top-level: only name, color
    assert set(result.keys()) - {"provider_options"} == {"name", "color"}
    # All schema-routed keys under provider_options
    opts = result["provider_options"]
    for key in ("skip_permissions", "plan_mode", "allowed_tools",
                "image_paste_template", "model", "sudo", "resume",
                "continue", "search"):
        assert key in opts
        assert key in _PROVIDER_OPTION_KEYS


# ─── Self-pin: every (provider, audit-listed field) cell tested ────


AUDIT_DIALOG_MATRIX = [
    # (provider, field_key, expected_present)
    # — Claude column
    ("claude",  "resume",                True),
    ("claude",  "skip_permissions",      True),
    ("claude",  "sudo",                  True),
    ("claude",  "plan_mode",             False),
    ("claude",  "allowed_tools",         False),
    ("claude",  "image_paste_template",  False),
    ("claude",  "model",                 False),
    # — Copilot column
    ("copilot", "skip_permissions",      True),
    ("copilot", "plan_mode",             True),
    ("copilot", "allowed_tools",         True),
    ("copilot", "image_paste_template",  True),
    ("copilot", "sudo",                  False),
    ("copilot", "resume",                False),
    ("copilot", "model",                 False),
    # — Codex column
    ("codex",   "resume",                True),
    ("codex",   "continue",              True),
    ("codex",   "skip_permissions",      True),
    ("codex",   "search",                True),
    ("codex",   "sudo",                  False),
    ("codex",   "plan_mode",             False),
    ("codex",   "model",                 False),
    ("codex",   "image_paste_template",  False),
]


@pytest.mark.parametrize("provider, field, expected", AUDIT_DIALOG_MATRIX)
def test_audit_dialog_field_visibility_matrix(
        provider, field, expected, reg):
    """Combined matrix: 22 cells (claude 7, copilot 7, codex 8).
    Every audit-listed field is pinned to its expected
    visibility state per provider."""
    keys = _schema_keys(reg.get(provider))
    actual = field in keys
    assert actual is expected, (
        f"{provider}.{field}: expected_visible={expected} "
        f"actual_in_schema={actual}"
    )
