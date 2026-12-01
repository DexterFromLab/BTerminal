"""Unit tests for bterminal.docker_runtime — session run_mode + `docker run` argv (R63).

No GTK, no Docker daemon: everything here exercises the pure builders.
The component test (tests/test_docker_session_component.py) covers the
real container and skips when Docker is unavailable.
"""

import os
import pathlib
from pathlib import Path

import pytest

from bterminal import docker_runtime as dr


def session(**over):
    base = {
        "id": "abc123def456",
        "name": "Programista docker",
        "provider": "claude",
        "project_dir": "/tmp/projekt",
        "provider_options": {"run_mode": "docker"},
    }
    opts = dict(base["provider_options"])
    opts.update(over.pop("provider_options", {}))
    base.update(over)
    base["provider_options"] = opts
    return base


# ─── run_mode: migracja bezstratna ──────────────────────────────────────────

def test_session_without_run_mode_stays_native():
    """Sesja sprzed R63 nie ma klucza — musi startować natywnie."""
    assert dr.run_mode({"name": "stara", "provider_options": {"resume": True}}) == "native"
    assert dr.run_mode({}) == "native"
    assert dr.run_mode(None) == "native"
    assert dr.is_docker({"provider_options": {}}) is False


def test_run_mode_docker_recognised_case_insensitively():
    assert dr.run_mode(session()) == "docker"
    assert dr.is_docker(session(provider_options={"run_mode": "DOCKER"})) is True
    assert dr.run_mode(session(provider_options={"run_mode": "cokolwiek"})) == "native"


def test_only_claude_sessions_may_run_in_container():
    assert dr.supports_docker(session()) is True
    assert dr.supports_docker(session(provider="copilot")) is False
    ok, msg = dr.validate(session(provider="codex"))
    assert ok is False and "Claude Code" in msg


# ─── opcje kontenera ────────────────────────────────────────────────────────

def test_docker_options_fall_back_to_defaults():
    opts = dr.docker_options(session())
    assert opts["image"] == "bterminal/agent:base"
    assert opts["memory"] == "2g" and opts["cpus"] == "2" and opts["network"] == "host"
    assert opts["extra_mounts"] == []


def test_docker_options_take_session_values_and_ignore_blanks():
    s = session(provider_options={"docker": {
        "image": "bterminal/agent:java", "memory": "6g", "cpus": "", "network": "bridge",
        "extra_mounts": ["/a:/b:ro", "  "],
    }})
    opts = dr.docker_options(s)
    assert opts["image"] == "bterminal/agent:java"
    assert opts["memory"] == "6g"
    assert opts["cpus"] == "2", "puste pole nie kasuje wartości domyślnej"
    assert opts["network"] == "bridge"
    assert opts["extra_mounts"] == ["/a:/b:ro"]


def test_defaults_are_not_shared_between_sessions():
    dr.docker_options(session())["extra_mounts"].append("/skazony")
    assert dr.DEFAULT_DOCKER_OPTIONS["extra_mounts"] == []


# ─── nazwy i ścieżki stanu ──────────────────────────────────────────────────

def test_container_name_is_slugged_and_carries_session_id():
    assert dr.container_name(session()) == "bt-programista-docker-abc123de"
    assert dr.container_name({"id": "x", "name": "Ładne/imię: 2"}) == "bt-adne-imi-2-x"


def test_state_paths_live_under_config_dir(tmp_path):
    s = session()
    assert dr.home_dir(s, tmp_path) == tmp_path / "docker" / "abc123def456" / "home"
    assert dr.managed_settings_path(s, tmp_path).name == "managed-settings.json"
    assert dr.run_log_path(s, tmp_path).name == "run.log"


def test_prepare_state_creates_home_with_private_ssh_dir(tmp_path):
    paths = dr.prepare_state(session(), tmp_path, managed_settings='{"rola": "programista"}')
    assert paths["home"].is_dir()
    assert (paths["home"] / ".ssh").is_dir()
    assert paths["settings"].read_text(encoding="utf-8") == '{"rola": "programista"}'


def test_prepare_state_without_template_keeps_existing_settings(tmp_path):
    dr.prepare_state(session(), tmp_path, managed_settings='{"a": 1}')
    dr.prepare_state(session(), tmp_path, managed_settings=None)
    assert dr.managed_settings_path(session(), tmp_path).read_text(encoding="utf-8") == '{"a": 1}'


# ─── argv: to samo polecenie, tylko prefiks docker ──────────────────────────

def test_container_command_keeps_provider_argv_and_drops_host_path():
    argv = ["/home/agent/.npm-global/bin/claude", "--dangerously-skip-permissions",
            "--model", "opus", "intro prompt"]
    assert dr.container_command(argv) == ["claude", "--dangerously-skip-permissions",
                                          "--model", "opus", "intro prompt"]
    assert dr.container_command([]) == []


def test_build_argv_has_limits_user_workdir_and_image_before_command(tmp_path):
    s = session()
    argv = dr.build_argv(s, ["/usr/bin/claude", "intro"], config_dir=tmp_path,
                         uid=1000, gid=1000, agent_login="programista")
    assert argv[:4] == ["docker", "run", "-it", "--rm"]
    assert argv[argv.index("--name") + 1] == "bt-programista-docker-abc123de"
    assert argv[argv.index("--hostname") + 1] == "programista"
    assert argv[argv.index("--memory") + 1] == "2g"
    assert argv[argv.index("--cpus") + 1] == "2"
    assert argv[argv.index("--network") + 1] == "host"
    assert argv[argv.index("--user") + 1] == "1000:1000"
    assert argv[argv.index("-w") + 1] == "/work"
    # obraz stoi dokładnie przed poleceniem CLI
    assert argv[-3:] == ["bterminal/agent:base", "claude", "intro"]


def test_build_argv_mounts_project_home_and_settings(tmp_path):
    s = session(provider_options={"docker": {"extra_mounts": ["/home/agent/archiwum:/archiwum:ro"]}})
    dr.prepare_state(s, tmp_path, managed_settings="{}")
    argv = dr.build_argv(s, ["/usr/bin/claude"], config_dir=tmp_path, uid=1, gid=1)
    mounts = [argv[i + 1] for i, a in enumerate(argv) if a == "-v"]
    assert f"/tmp/projekt:{dr.WORKDIR}:rw" in mounts
    assert f"{dr.home_dir(s, tmp_path)}:{dr.CONTAINER_HOME}:rw" in mounts
    assert f"{dr.managed_settings_path(s, tmp_path)}:{dr.MANAGED_SETTINGS_TARGET}:ro" in mounts
    assert "/home/agent/archiwum:/archiwum:ro" in mounts


def test_build_argv_skips_settings_mount_when_file_absent(tmp_path):
    argv = dr.build_argv(session(), ["/usr/bin/claude"], config_dir=tmp_path)
    assert dr.MANAGED_SETTINGS_TARGET not in " ".join(argv)


def test_build_argv_passes_env_through_private_file(tmp_path):
    """Token agenta nie może iść w wierszu poleceń — widać go w `ps`
    i w `docker inspect`. Zmienne jadą plikiem 0600."""
    s = session()
    argv = dr.build_argv(s, ["/usr/bin/claude"], config_dir=tmp_path,
                         env={"BTERMINAL_AGENT_LOGIN": "programista",
                              "BTERMINAL_AGENT_TOKEN": "sekret",
                              "OPERATY_ROLA": "programista"})
    assert "-e" not in argv
    assert "sekret" not in " ".join(argv)
    path = pathlib.Path(argv[argv.index("--env-file") + 1])
    assert path == dr.env_file_path(s, tmp_path)
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    assert path.read_text(encoding="utf-8").splitlines() == [
        "BTERMINAL_AGENT_LOGIN=programista",
        "BTERMINAL_AGENT_TOKEN=sekret",
        "OPERATY_ROLA=programista",
    ]


def test_build_argv_without_env_has_no_env_file(tmp_path):
    argv = dr.build_argv(session(), ["/usr/bin/claude"], config_dir=tmp_path)
    assert "--env-file" not in argv
    assert not dr.env_file_path(session(), tmp_path).exists()


def test_env_file_is_rewritten_not_appended(tmp_path):
    s = session()
    dr.write_env_file(s, tmp_path, {"A": "1", "B": "2"})
    dr.write_env_file(s, tmp_path, {"A": "3"})
    assert dr.env_file_path(s, tmp_path).read_text(encoding="utf-8") == "A=3\n"


def test_mask_argv_hides_secrets_but_keeps_the_rest():
    masked = dr.mask_argv(["docker", "run", "-e", "BTERMINAL_AGENT_TOKEN=sekret",
                           "-e", "OPERATY_ROLA=programista", "--memory", "2g"])
    assert "sekret" not in " ".join(masked)
    assert "BTERMINAL_AGENT_TOKEN=***" in masked
    assert "OPERATY_ROLA=programista" in masked
    assert masked[:2] == ["docker", "run"]


def test_build_argv_uses_project_dir_override(tmp_path):
    argv = dr.build_argv(session(), ["/usr/bin/claude"], config_dir=tmp_path,
                         project_dir=str(tmp_path / "inny"))
    assert f"{tmp_path / 'inny'}:{dr.WORKDIR}:rw" in argv


def test_build_argv_defaults_uid_gid_to_current_user(tmp_path):
    argv = dr.build_argv(session(), ["/usr/bin/claude"], config_dir=tmp_path)
    assert argv[argv.index("--user") + 1] == f"{os.getuid()}:{os.getgid()}"


# ─── walidacja bez dockera ──────────────────────────────────────────────────

def test_validate_reports_missing_docker(monkeypatch):
    monkeypatch.setattr(dr.shutil, "which", lambda name: None)
    ok, msg = dr.validate(session())
    assert ok is False and "docker" in msg.lower()


def test_validate_reports_missing_image(monkeypatch):
    monkeypatch.setattr(dr.shutil, "which", lambda name: "/usr/bin/docker")
    monkeypatch.setattr(dr, "docker_available", lambda: True)
    monkeypatch.setattr(dr, "image_available", lambda image: False)
    ok, msg = dr.validate(session())
    assert ok is False and "Image bterminal/agent:base not found" in msg


def test_validate_passes_with_docker_and_image(monkeypatch):
    monkeypatch.setattr(dr.shutil, "which", lambda name: "/usr/bin/docker")
    monkeypatch.setattr(dr, "docker_available", lambda: True)
    monkeypatch.setattr(dr, "image_available", lambda image: True)
    assert dr.validate(session()) == (True, "")


def test_lifecycle_helpers_are_noops_without_docker(monkeypatch):
    monkeypatch.setattr(dr.shutil, "which", lambda name: None)
    assert dr.docker_available() is False
    assert dr.image_available("x") is False
    assert dr.stop_container("bt-x") is False
    assert dr.is_running("bt-x") is False


# ─── polecenie zastępcze w kontenerze ───────────────────────────────────────

def test_docker_command_overrides_provider_argv(tmp_path):
    """`docker.command` zastępuje CLI providera — sesja narzędziowa albo test
    na obrazie bez Claude Code."""
    s = session(provider_options={"docker": {"image": "alpine",
                                             "command": "sh -c 'echo BT_DOCKER_OK; sleep 30'"}})
    argv = dr.build_argv(s, ["/usr/bin/claude", "intro"], config_dir=tmp_path)
    assert argv[-4:] == ["alpine", "sh", "-c", "echo BT_DOCKER_OK; sleep 30"]
    assert "intro" not in argv


def test_without_command_provider_argv_wins(tmp_path):
    argv = dr.build_argv(session(), ["/usr/bin/claude", "intro"], config_dir=tmp_path)
    assert argv[-2:] == ["claude", "intro"]
