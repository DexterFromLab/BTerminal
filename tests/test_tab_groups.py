"""Grupy zakładek — część bez GTK: nazwy grup, walidacja otwarcia, kod wyjścia.

To samo, co trasy `POST /api/groups/<grupa>/tabs` sprawdzają, zanim dotkną
pętli GTK (konsylium, 2026-12).
"""
from __future__ import annotations

import os
import signal

import pytest

from bterminal import remote_control as rc
from bterminal import tab_groups as tg


# ── nazwy grup ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name", [
    "Konsultacje", "Zażółć gęślą jaźń", "runda-2_v1.0", "A", "x" * tg.MAX_GROUP_NAME, "Konsylium 3",
])
def test_poprawne_nazwy_grup(name):
    assert tg.group_name_error(name) is None


@pytest.mark.parametrize("name", [
    "", " Konsultacje", "Konsultacje ", "a/b", "grupa!", "x" * (tg.MAX_GROUP_NAME + 1),
    "tab\tka", "nowa\nlinia", None, 5,
])
def test_niepoprawne_nazwy_grup(name):
    assert tg.group_name_error(name)


def test_praca_jest_zarezerwowana_bez_wzgledu_na_wielkosc_liter():
    assert tg.is_default_group("Praca")
    assert tg.is_default_group("praca")
    assert tg.is_default_group("PRACA")
    assert not tg.is_default_group("Konsultacje")
    assert not tg.is_default_group("Praca 2")


# ── ciało żądania otwarcia ──────────────────────────────────────────────────

def _which_all(program, path=None):
    return f"/usr/bin/{program}"


def test_poprawne_zadanie_daje_sciezke_programu_i_wartosci_domyslne(tmp_path):
    req, err = tg.parse_open_request(
        {"title": "Codex · runda 1", "argv": ["codex", "exec", "--json", "pytanie"],
         "cwd": str(tmp_path), "env": {"KONS_RUNDA": "1"}},
        environ={"HOME": "/", "PATH": "/usr/bin"}, which=_which_all)
    assert err is None
    assert req.argv == ["/usr/bin/codex", "exec", "--json", "pytanie"]
    assert req.cwd == str(tmp_path)
    assert req.env == {"KONS_RUNDA": "1"}
    assert req.title == "Codex · runda 1"
    assert req.focus is False


def test_bez_tytulu_i_cwd_bierze_nazwe_programu_i_home(tmp_path):
    req, err = tg.parse_open_request({"argv": ["bash", "-c", "echo"]},
                                     environ={"HOME": str(tmp_path)}, which=_which_all)
    assert err is None
    assert req.title == "bash" and req.cwd == str(tmp_path)


def test_prawdziwy_program_z_path_jest_znajdowany(tmp_path):
    req, err = tg.parse_open_request({"argv": ["sh", "-c", "true"], "cwd": str(tmp_path)})
    assert err is None
    assert os.path.isabs(req.argv[0]) and os.access(req.argv[0], os.X_OK)


@pytest.mark.parametrize("body, needle", [
    ([], "obiektem"),
    ({}, "argv"),
    ({"argv": []}, "argv"),
    ({"argv": "bash -c echo"}, "argv"),
    ({"argv": ["bash", 3]}, "napisów"),
    ({"argv": ["bash", "a\x00b"]}, "NUL"),
    ({"argv": [""]}, "pusty"),
    ({"argv": ["bash"], "env": ["A=1"]}, "env"),
    ({"argv": ["bash"], "env": {"1ZLA": "x"}}, "nazwa zmiennej"),
    ({"argv": ["bash"], "env": {"A-B": "x"}}, "nazwa zmiennej"),
    ({"argv": ["bash"], "env": {"A": 1}}, "wartość zmiennej"),
    ({"argv": ["bash"], "env": {"A": "x\x00"}}, "wartość zmiennej"),
    ({"argv": ["bash"], "focus": "tak"}, "focus"),
    ({"argv": ["bash"], "title": 7}, "title"),
    ({"argv": ["bash"], "cwd": 7}, "cwd"),
    ({"argv": ["bash"], "cwd": "wzgledna/sciezka"}, "bezwzględną"),
    ({"argv": ["bash"], "cwd": "/nie/ma/takiego/katalogu-kons"}, "nie istnieje"),
])
def test_niepoprawne_zadania_mowia_co_jest_zle(body, needle):
    req, err = tg.parse_open_request(body, environ={"HOME": "/"}, which=_which_all)
    assert req is None
    assert needle in err


def test_cwd_musi_byc_katalogiem(tmp_path):
    plik = tmp_path / "plik"
    plik.write_text("x")
    req, err = tg.parse_open_request({"argv": ["bash"], "cwd": str(plik)},
                                     environ={"HOME": "/"}, which=_which_all)
    assert req is None and "nie istnieje" in err


def test_nieznany_program_to_blad_a_nie_pusta_zakladka(tmp_path):
    req, err = tg.parse_open_request({"argv": ["nie-ma-takiego-programu-kons"], "cwd": str(tmp_path)})
    assert req is None and "nie znaleziono programu" in err


def test_program_ze_sciezka_musi_byc_wykonywalny(tmp_path):
    skrypt = tmp_path / "agent.sh"
    skrypt.write_text("#!/bin/sh\necho hej\n")
    req, err = tg.parse_open_request({"argv": ["./agent.sh"], "cwd": str(tmp_path)})
    assert req is None and "wykonywalny" in err
    skrypt.chmod(0o755)
    req, err = tg.parse_open_request({"argv": ["./agent.sh"], "cwd": str(tmp_path)})
    assert err is None and req.argv[0] == str(skrypt)


def test_path_z_env_zadania_sluzy_do_szukania_programu(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    prog = bin_dir / "konsultant"
    prog.write_text("#!/bin/sh\n")
    prog.chmod(0o755)
    req, err = tg.parse_open_request({"argv": ["konsultant"], "cwd": str(tmp_path),
                                      "env": {"PATH": str(bin_dir)}}, environ={"PATH": "/nic"})
    assert err is None and req.argv[0] == str(prog)


def test_tytul_jest_jedna_linia_i_ma_limit():
    assert tg.clean_title("Codex\n· runda 2\t· pracuje") == "Codex · runda 2 · pracuje"
    assert tg.clean_title("   ") is None
    assert tg.clean_title(None) is None
    assert len(tg.clean_title("x" * 500)) == tg.MAX_TITLE


def test_srodowisko_procesu_to_bterminal_plus_dodatki():
    env = tg.child_env({"KONS": "1", "PATH": "/moj"}, environ={"PATH": "/usr/bin", "HOME": "/h"})
    assert sorted(env) == ["HOME=/h", "KONS=1", "PATH=/moj"]


# ── kod wyjścia z surowego statusu waitpid (VTE) ────────────────────────────

def test_kod_wyjscia_ze_statusu_waitpid():
    assert tg.exit_code(None) is None
    assert tg.exit_code(0) == 0
    assert tg.exit_code(3 << 8) == 3            # tak VTE podaje `exit 3`
    assert tg.exit_code(signal.SIGKILL) == 128 + signal.SIGKILL
    assert tg.exit_code("x") is None


# ── sterowanie zdalne tylko na pętli zwrotnej ───────────────────────────────

def test_ustawienie_tylko_loopback_nie_wpuszcza_sieci_lokalnej():
    opts = rc.options({"remote_control": {"enabled": True, "bind": "127.0.0.1",
                                          "allow_cidrs": ["127.0.0.0/8", "::1/128"]}})
    assert opts["enabled"] and opts["bind"] == "127.0.0.1" and opts["port"] == rc.DEFAULT_PORT
    policy = rc.AccessPolicy("t" * 64, opts["allow_cidrs"])
    assert policy.check("127.0.0.1", "Bearer " + "t" * 64)[0] == 200
    assert policy.check("192.168.1.10", "Bearer " + "t" * 64)[0] == 403


def test_brak_sekcji_remote_control_zostawia_serwer_wylaczony():
    assert rc.options({})["enabled"] is False
    assert rc.start_if_enabled(object(), {}) is None
