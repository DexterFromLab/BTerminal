"""Sesja kontenerowa w warstwie sesji i zakładki (R63 / ZAD-036) — bez Dockera.

Sprawdza to, co da się sprawdzić bez demona: normalizację schematu sesji,
skrypty startowe zakładki i wspólne źródło zmiennych środowiskowych dla
trybu natywnego i kontenerowego.
"""

from __future__ import annotations

import pytest

from bterminal import docker_runtime as dr
from bterminal.comms import identity as comms_identity
from bterminal.models import AISessionManager
from bterminal.ui.dialogs.ai_session import (
    _flatten_session_for_legacy_dialog,
    _split_provider_options_from_data,
)
from bterminal.ui.terminal_tab import TerminalTab


def manager():
    return AISessionManager.__new__(AISessionManager)


# ─── schemat sesji ──────────────────────────────────────────────────────────

def test_legacy_session_keeps_its_shape():
    """Migracja bezstratna: sesja bez run_mode nie dostaje nowych kluczy."""
    entry = {"name": "stara", "provider_options": {"resume": True, "sudo": True}}
    manager().validate_entry(entry)
    assert entry["provider_options"] == {"resume": True, "sudo": True}
    assert dr.run_mode(entry) == "native"


def test_docker_session_gets_full_option_set():
    entry = {"name": "d", "provider_options": {"run_mode": "docker", "docker": {"memory": "4g"}}}
    manager().validate_entry(entry)
    opts = entry["provider_options"]["docker"]
    assert opts == {"image": "bterminal/agent:base", "memory": "4g", "cpus": "2",
                    "network": "host", "extra_mounts": []}


def test_non_claude_provider_falls_back_to_native():
    entry = {"name": "c", "provider": "copilot", "provider_options": {"run_mode": "docker"}}
    manager().validate_entry(entry)
    assert entry["provider_options"]["run_mode"] == "native"
    assert "docker" not in entry["provider_options"]


def test_switching_back_to_native_drops_container_options():
    entry = {"name": "d", "provider_options": {"run_mode": "docker"}}
    manager().validate_entry(entry)
    entry["provider_options"]["run_mode"] = "native"
    manager().validate_entry(entry)
    assert entry["provider_options"] == {"run_mode": "native"}


def test_dialog_data_round_trips_through_provider_options():
    """Dialog oddaje płaskie klucze; schemat R4.2 chowa je w provider_options
    i z powrotem rozwija przy edycji."""
    data = {"name": "s", "project_dir": "/tmp", "sudo": True, "run_mode": "docker",
            "docker": {"image": "alpine", "memory": "", "cpus": ""}}
    session = _split_provider_options_from_data(data)
    assert session["provider_options"]["run_mode"] == "docker"
    assert session["provider_options"]["docker"]["image"] == "alpine"
    assert "run_mode" not in session
    flat = _flatten_session_for_legacy_dialog(session)
    assert flat["run_mode"] == "docker" and flat["docker"]["image"] == "alpine"


# ─── skrypty startowe zakładki ──────────────────────────────────────────────

def test_docker_script_runs_command_and_keeps_shell_alive():
    script = TerminalTab._build_docker_spawn_script(["docker", "run", "--rm", "alpine"])
    assert script.startswith("docker run --rm alpine")
    assert script.endswith("exec bash\n"), "zakładka ma zostać otwarta po wyjściu z kontenera"


def test_docker_script_logs_invocation_and_exit_code(tmp_path):
    log = tmp_path / "run.log"
    script = TerminalTab._build_docker_spawn_script(["docker", "run", "alpine"], log)
    assert str(log) in script
    assert "docker run alpine" in script
    assert "rc=$?" in script and "exit %s" in script


def test_docker_script_log_masks_secrets():
    """run.log zostaje na dysku i trafia do zgłoszeń — token w nim nie ląduje."""
    script = TerminalTab._build_docker_spawn_script(
        ["docker", "run", "-e", "BTERMINAL_AGENT_TOKEN=sekret", "alpine"], "/tmp/run.log")
    logged = [line for line in script.splitlines() if ">> /tmp/run.log" in line]
    assert logged and all("sekret" not in line for line in logged)
    assert any("BTERMINAL_AGENT_TOKEN=***" in line for line in logged)
    # samo wywołanie zostaje nietknięte
    assert "docker run -e BTERMINAL_AGENT_TOKEN=sekret alpine" in script


def test_docker_script_quotes_arguments_with_spaces():
    script = TerminalTab._build_docker_spawn_script(
        ["docker", "run", "alpine", "sh", "-c", "echo raz dwa"])
    assert "'echo raz dwa'" in script


def test_error_script_explains_and_offers_native():
    script = TerminalTab._build_docker_error_script("Brak obrazu bterminal/agent:base.", "/tmp/run.log")
    assert "nie wystartowała" in script
    assert "Brak obrazu bterminal/agent:base." in script
    assert "natywnie" in script
    assert "/tmp/run.log" in script
    assert script.endswith("exec bash\n")


# ─── środowisko: jedno źródło dla obu trybów ────────────────────────────────

def test_comms_env_map_matches_native_exports():
    identity = {"login": "programista", "role": "programista", "token": "t0k"}
    env = comms_identity.spawn_env_map(identity, "http://10.0.0.2:8765", "sess-1")
    exports = comms_identity.spawn_env_exports(identity, "http://10.0.0.2:8765", "sess-1")
    for key, value in env.items():
        assert f"export {key}={value}" in exports or f"export {key}='{value}'" in exports
    assert env["BTERMINAL_AGENT_LOGIN"] == "programista"
    assert env["BTERMINAL_SESSION_ID"] == "sess-1"


def test_comms_env_map_empty_without_identity():
    assert comms_identity.spawn_env_map({}, "http://x", "s") == {}
    assert comms_identity.spawn_env_map({"login": "a"}, "", "s") == {}


def test_session_env_adds_role_for_operaty_agents():
    tab = TerminalTab.__new__(TerminalTab)
    tab.app = object()
    env = tab._docker_session_env(
        {"provider_options": {}},
        {"BTERMINAL_AGENT_LOGIN": "programista", "BTERMINAL_AGENT_ROLE": "programista"},
    )
    assert env["OPERATY_ROLA"] == "programista"
    assert env["BTERMINAL_AGENT_LOGIN"] == "programista"


def test_session_env_without_comms_is_empty():
    tab = TerminalTab.__new__(TerminalTab)
    tab.app = object()
    assert tab._docker_session_env({"provider_options": {}}, None) == {}
