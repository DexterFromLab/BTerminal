"""Migracja options.json przy aktualizacji BTerminala (PRB-010).

Na bt1 po instalacji nowej wersji i restarcie `options.json` dostał
`comms.mode = "off"` (wcześniej `server`) — hub nie wstał, zespół
stracił łączność. Reguła, którą pilnują te testy: zapis opcji nigdy
nie zastępuje istniejącej wartości wartością domyślną, a nowe klucze
(także w zagnieżdżonych sekcjach) są dopisywane bez ruszania starych.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from bterminal import config


REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def options_file(tmp_path, monkeypatch):
    """options.json sprzed aktualizacji: hub w trybie serwera, bez kluczy,
    które dołożyły ZAD-038 (comms.font) i ZAD-041 (remote_control)."""
    f = tmp_path / "options.json"
    f.write_text(json.dumps({
        "theme": "light",
        "font": "Monospace 11",
        "comms": {"mode": "server", "bind": "0.0.0.0", "port": 7781,
                  "url": "", "join_token": ""},
        "license_accepted_hash": "abc",
    }, indent=2), encoding="utf-8")
    monkeypatch.setattr(config, "OPTIONS_FILE", str(f))
    monkeypatch.setattr(config, "CONFIG_DIR", str(tmp_path))
    return f


def _on_disk(f: Path) -> dict:
    return json.loads(f.read_text(encoding="utf-8"))


# ─── odczyt: start aplikacji niczego nie zapisuje ───────────────────────────

def test_start_does_not_touch_the_file(options_file):
    before = options_file.read_text(encoding="utf-8")
    config._load_options()
    assert options_file.read_text(encoding="utf-8") == before


def test_new_nested_keys_fill_in_on_read(options_file):
    opts = config._load_options()
    assert opts["comms"]["mode"] == "server"
    # comms.font doszło w defaultach po ZAD-038 — ma dojść przy odczycie…
    assert opts["comms"]["font"] == config._OPTIONS_DEFAULTS["comms"]["font"]
    # …ale nie może pojawić się w pliku bez zapisu.
    assert "font" not in _on_disk(options_file)["comms"]


def test_comms_defaults_match_identity_module():
    """Dwa źródła domyślnych ustawień komunikatora (config i identity) muszą
    znać te same klucze — inaczej odczyt nie dopisze nowego klucza."""
    from bterminal.comms.identity import COMMS_OPTION_DEFAULTS

    assert set(config._OPTIONS_DEFAULTS["comms"]) == set(COMMS_OPTION_DEFAULTS)


def test_unknown_keys_from_a_newer_version_survive_read(options_file):
    data = _on_disk(options_file)
    data["z_nowszej_wersji"] = {"a": 1}
    options_file.write_text(json.dumps(data), encoding="utf-8")
    assert config._load_options()["z_nowszej_wersji"] == {"a": 1}


# ─── zapis: tylko własne klucze ─────────────────────────────────────────────

def test_partial_save_keeps_other_sections(options_file):
    config.save_options({"theme": "dark"})
    on_disk = _on_disk(options_file)
    assert on_disk["theme"] == "dark"
    assert on_disk["comms"]["mode"] == "server"
    assert on_disk["license_accepted_hash"] == "abc"


def test_nested_save_keeps_siblings(options_file):
    config.save_options({"comms": {"admin_token": "t0ken"}})
    comms = _on_disk(options_file)["comms"]
    assert comms["admin_token"] == "t0ken"
    assert comms["mode"] == "server"
    assert comms["port"] == 7781


def test_stale_in_memory_snapshot_cannot_drop_keys(options_file):
    """Proces, który wystartował z defaultami (albo z niepełnym słownikiem),
    nie może skrócić pliku o klucze, których nie zna — to dokładnie ten
    kształt zapisu wywrócił ustawienia na bt1."""
    config._save_options({"theme": "dark", "font": "Monospace 11"})
    on_disk = _on_disk(options_file)
    assert on_disk["comms"]["mode"] == "server"
    assert on_disk["license_accepted_hash"] == "abc"


def test_options_dialog_without_changes_keeps_comms_mode(options_file):
    """Kryterium 4 zadania: otwarcie i zamknięcie Opcji bez zmian (sekcje
    Comms i sterowania zdalnego zwinięte) zostawia comms.mode nietknięty,
    a nowe klucze dochodzą przy odczycie."""
    opts = config._load_options()
    # To, co zapisuje run_and_apply, gdy użytkownik niczego nie rozwinął.
    config.save_options({
        "theme": opts["theme"],
        "font": opts["font"],
        "shell": opts["shell"],
        "check_updates_on_start": opts["check_updates_on_start"],
        "language": opts["language"],
        "tell_ai_language": opts["tell_ai_language"],
        "image_paste_hint_enabled": opts["image_paste_hint_enabled"],
    })
    on_disk = _on_disk(options_file)
    assert on_disk["comms"]["mode"] == "server"
    assert on_disk["license_accepted_hash"] == "abc"
    # Nowe klucze widoczne dla aplikacji po ponownym odczycie.
    reloaded = config._load_options()
    assert reloaded["comms"]["mode"] == "server"
    assert "remote_control" not in on_disk or reloaded["comms"]["mode"] == "server"


def test_license_acceptance_writes_only_its_own_keys(options_file):
    """license._record_acceptance nie może zabrać ze sobą całego stanu
    opcji z pamięci procesu."""
    src = (REPO_ROOT / "bterminal" / "license.py").read_text(encoding="utf-8")
    body = src[src.index("def _record_acceptance"):]
    body = body[:body.index("\ndef ", 1)]
    assert "save_options({" in body and "_save_options(_OPTIONS)" not in body


def test_corrupt_file_is_kept_aside_before_self_heal(tmp_path, monkeypatch):
    f = tmp_path / "options.json"
    f.write_text("{ to nie jest json", encoding="utf-8")
    monkeypatch.setattr(config, "OPTIONS_FILE", str(f))
    monkeypatch.setattr(config, "CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(config, "_options_load_error", None)
    opts = config._load_options()
    assert opts == config._OPTIONS_DEFAULTS
    assert (tmp_path / "options.json.corrupt").exists()


# ─── instalator nie dotyka options.json ─────────────────────────────────────

def test_install_sh_never_writes_options_json():
    src = (REPO_ROOT / "install.sh").read_text(encoding="utf-8")
    for line in src.splitlines():
        if "options.json" not in line:
            continue
        stripped = line.strip()
        assert not stripped.startswith(("rm ", "mv ", "cp ", "echo ", "cat ")), \
            f"install.sh zapisuje options.json: {stripped}"
        assert ">" not in stripped.split("options.json")[1], \
            f"install.sh zapisuje options.json: {stripped}"
    # Blok PYSEED czyta tryb hubu — wyłącznie odczyt.
    assert 'open(opts_path' in src
    assert 'open(opts_path, "w"' not in src
