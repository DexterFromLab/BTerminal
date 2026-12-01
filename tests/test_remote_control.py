"""Sterowanie zdalne: polityka dostępu, hasło, ekran i link logowania (R65 / ZAD-041).

Bez GTK i bez sieci — te części mają dać się sprawdzić same. Trasy dotykające
okna sprawdza test komponentowy pod Xvfb.
"""

from pathlib import Path

import pytest

from bterminal import remote_control as rc

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "login_screens"


def screen(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class Clock:
    def __init__(self, now: float = 1000.0):
        self.now = now

    def __call__(self) -> float:
        return self.now


# ── konfiguracja ────────────────────────────────────────────────────────────

def test_remote_control_is_off_unless_switched_on():
    """Sterowanie z sieci nie może włączyć się samo."""
    assert rc.options({})["enabled"] is False
    assert rc.options({"remote_control": {}})["enabled"] is False
    assert rc.options({"remote_control": {"enabled": True}})["enabled"] is True


def test_options_fall_back_to_private_networks_and_port():
    opts = rc.options({"remote_control": {"enabled": True}})
    assert opts["port"] == 7790 and opts["bind"] == "0.0.0.0"
    assert "192.168.0.0/16" in opts["allow_cidrs"] and "127.0.0.0/8" in opts["allow_cidrs"]


def test_broken_values_do_not_open_the_server_wider():
    opts = rc.options({"remote_control": {"enabled": True, "port": "nie-liczba",
                                          "allow_cidrs": []}})
    assert opts["port"] == 7790
    assert opts["allow_cidrs"] == list(rc.DEFAULT_CIDRS), "pusta lista nie znaczy „wpuszczaj wszystkich”"


# ── hasło ───────────────────────────────────────────────────────────────────

def test_token_file_is_private_and_stable(tmp_path):
    path = str(tmp_path / "remote_token")
    first = rc.load_or_create_token(path)
    assert len(first) == 64
    assert oct(Path(path).stat().st_mode & 0o777) == "0o600"
    assert rc.load_or_create_token(path) == first, "hasło ma przeżyć restart"
    assert rc.regenerate_token(path) != first, "„Wygeneruj” unieważnia stare hasło"


# ── polityka dostępu ────────────────────────────────────────────────────────

def test_address_outside_lan_is_refused_before_password_is_checked():
    policy = rc.AccessPolicy("sekret", clock=Clock())
    assert policy.check("8.8.8.8", "Bearer sekret") == (403, "adres spoza sieci lokalnej")
    assert policy.locked("8.8.8.8") == 0, "adres spoza sieci nie zajmuje licznika prób"


def test_private_and_loopback_addresses_pass():
    policy = rc.AccessPolicy("sekret", clock=Clock())
    for address in ("192.168.0.67", "10.1.2.3", "172.16.0.9", "127.0.0.1"):
        assert policy.check(address, "Bearer sekret")[0] == 200, address


def test_wrong_password_is_401_and_locks_after_five_tries():
    clock = Clock()
    policy = rc.AccessPolicy("sekret", clock=clock)
    for _ in range(4):
        assert policy.check("192.168.0.5", "Bearer złe")[0] == 401
    assert policy.check("192.168.0.5", "Bearer sekret")[0] == 200, "dobre hasło zeruje licznik"
    for _ in range(5):
        policy.check("192.168.0.5", "Bearer złe")
    status, message = policy.check("192.168.0.5", "Bearer sekret")
    assert status == 429 and "zablokowany" in message


def test_lockout_expires_and_other_addresses_are_untouched():
    clock = Clock()
    policy = rc.AccessPolicy("sekret", clock=clock, lockout_sec=600.0)
    for _ in range(5):
        policy.check("192.168.0.5", "Bearer złe")
    assert policy.check("192.168.0.6", "Bearer sekret")[0] == 200, "blokada dotyczy jednego adresu"
    clock.now += 601
    assert policy.check("192.168.0.5", "Bearer sekret")[0] == 200


def test_missing_or_malformed_header_is_not_a_crash():
    policy = rc.AccessPolicy("sekret", clock=Clock())
    assert policy.check("192.168.0.5", "")[0] == 401
    assert policy.check("192.168.0.5", "Bearer żółć")[0] == 401, "znaki spoza ASCII nie wywracają porównania"
    assert policy.check("nie-adres", "Bearer sekret")[0] == 403


def test_empty_token_never_authorises():
    policy = rc.AccessPolicy("", clock=Clock())
    assert policy.check("192.168.0.5", "Bearer ")[0] == 401


# ── ekran zakładki ──────────────────────────────────────────────────────────

def test_login_url_joined_from_two_wrapped_lines():
    url = rc.find_login_url(screen("claude_link_dwie_linie.txt"))
    assert url is not None
    assert url.startswith("https://claude.ai/oauth/authorize?client_id=9d1c250a")
    assert url.endswith("scope=org%3Acreate_api_key"), "ogon adresu z drugiej linii"
    assert " " not in url and "\n" not in url


def test_login_url_joined_from_three_wrapped_lines():
    url = rc.find_login_url(screen("claude_link_trzy_linie.txt"))
    assert url is not None
    assert url.startswith("https://console.anthropic.com/oauth/authorize?")
    assert "code=8f2b41c0-2c1d-4a11-9f0e-7d3c5a6b1e22" in url


def test_no_login_url_on_a_working_screen():
    assert rc.find_login_url(screen("bez_linku.txt")) is None


def test_awaiting_login_only_without_a_prompt():
    assert rc.awaiting_login(screen("claude_link_dwie_linie.txt")) is True
    assert rc.awaiting_login(screen("claude_link_trzy_linie.txt")) is True
    assert rc.awaiting_login(screen("bez_linku.txt")) is False
    assert rc.awaiting_login(screen("prompt_po_zalogowaniu.txt")) is False, \
        "prompt znaczy, że logowanie już się skończyło"


def test_wrapped_lines_are_left_alone_when_they_are_plain_text():
    lines = ["Otwórz adres:", "https://claude.ai/oauth/start", "Wklej kod:"]
    assert rc.join_wrapped_lines(lines) == lines


def test_tail_lines_respects_the_limit():
    text = "\n".join(str(i) for i in range(1, 501))
    assert rc.tail_lines(text, 3).splitlines() == ["498", "499", "500"]
    assert len(rc.tail_lines(text, 0).splitlines()) == rc.DEFAULT_TEXT_LINES, \
        "brak wartości znaczy „domyślne 200 linii”, nie „nic”"
    assert len(rc.tail_lines(text, 99999).splitlines()) == 500
    long_text = "\n".join(str(i) for i in range(1, 9000))
    assert len(rc.tail_lines(long_text, 99999).splitlines()) == rc.MAX_TEXT_LINES


# ── dziennik ────────────────────────────────────────────────────────────────

def test_audit_never_writes_the_input_text(tmp_path, monkeypatch):
    monkeypatch.setattr(rc, "log_path", lambda: str(tmp_path / "remote_control.log"))
    rc.audit("192.168.0.5", "POST", "/api/tabs/3/input", 200, "input idx 3, 42 bajtów, enter=True")
    written = (tmp_path / "remote_control.log").read_text(encoding="utf-8")
    assert "192.168.0.5" in written and "/api/tabs/3/input" in written
    assert "42 bajtów" in written


def test_audit_survives_an_unwritable_path(monkeypatch):
    monkeypatch.setattr(rc, "log_path", lambda: "/nie/ma/takiego/katalogu/remote.log")
    rc.audit("192.168.0.5", "POST", "/api/tabs/1/close", 200)     # nie wyrzuca wyjątku


def test_prompt_holds_rozpoznaje_niezatwierdzony_wpis():
    """ZAD-111: tekst siedzący w wierszu polecenia po ostatnim „❯” = Enter nie zadziałał."""
    tekst = "Polecenie architekta [ZAD-108]: brief zadania/ZAD-108.md jest w dev (git pull). Zacznij od razu."
    ekran_wisi = ("✻ done 7:47 AM\n──────\n❯ Polecenie architekta [ZAD-108]: brief zadania/ZAD-108.md jest w dev (git\n"
                  "  pull). Zacznij od razu.\n──────\n  ⏵⏵ bypass permissions on")
    ekran_ok = "● Zaczynam: git pull\n✻ Sautéing… (5s)\n──────\n❯ \n──────\n  ⏵⏵ bypass permissions on"
    assert rc.prompt_holds(ekran_wisi, tekst)
    assert not rc.prompt_holds(ekran_ok, tekst)
    assert not rc.prompt_holds("", tekst) and not rc.prompt_holds(ekran_wisi, "")
    assert rc.prompt_ready(ekran_ok) and not rc.prompt_ready("ładowanie…")
    assert rc.clamp_enter_delay(None) == rc.DEFAULT_ENTER_DELAY_MS
    assert rc.clamp_enter_delay(99999) == rc.MAX_ENTER_DELAY_MS and rc.clamp_enter_delay(-5) == 0
