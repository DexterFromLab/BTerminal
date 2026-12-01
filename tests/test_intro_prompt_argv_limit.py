"""PRB-003: kontekst startowy większy niż limit argumentu execve.

Linux tnie POJEDYNCZY argument execve na MAX_ARG_STRLEN = 32 strony
pamięci = 128 KiB. Intro prompt jechał wewnątrz argumentu `bash -c`,
więc sesja projektu z dużym kontekstem ctx (149 kB) nie startowała w ogóle: execve kończyło się E2BIG, VTE nie
uruchamiała żadnego procesu, a zakładka zostawała pusta — bez procesu
i bez komunikatu, więc użytkownik nie miał z czego wnioskować.

Naprawa: taki prompt nie idzie do argv, tylko wchodzi przez PTY po
starcie CLI, tym samym slotem bezczynności co komunikator.
"""
from __future__ import annotations

import json
import stat
import time

import pytest

from bterminal.providers import (
    ProviderRegistry,
    load_providers_config,
    reset_registry,
)
from bterminal.ui.terminal_tab import (
    _INTRO_ARGV_MAX_BYTES,
    _INTRO_MAX_ATTEMPTS,
    _PASTE_BEGIN,
    _PASTE_END,
    TerminalTab,
    build_intro_inject_payload,
    cli_ready_for_intro,
    intro_delivery_probe,
    intro_prompt_fits_argv,
    intro_was_delivered,
)

#: Twardy limit jądra na pojedynczy argument execve (32 * PAGE_SIZE).
MAX_ARG_STRLEN = 128 * 1024

#: Rozmiar promptu, na którym bug wyszedł u użytkownika (2026-09-11).
LARGE_PROMPT_BYTES = 149_037


@pytest.fixture(autouse=True)
def _reset_registry_singleton():
    reset_registry()
    yield
    reset_registry()


@pytest.fixture
def claude_provider(tmp_path):
    fake = tmp_path / "claude"
    fake.write_text("#!/bin/sh\necho fake\n")
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    cfg = json.loads(json.dumps(load_providers_config()))
    cfg["providers"]["claude"]["binary"]["search_paths"] = [str(fake)]
    return ProviderRegistry(config=cfg).get("claude")


# ─── próg ───────────────────────────────────────────────────────────────────

def test_threshold_leaves_headroom_below_kernel_limit():
    """Zapas pokrywa prolog sudo, eksporty Comms i cytowanie shlex."""
    assert _INTRO_ARGV_MAX_BYTES < MAX_ARG_STRLEN


def test_prompt_at_threshold_fits_one_byte_over_does_not():
    assert intro_prompt_fits_argv("x" * _INTRO_ARGV_MAX_BYTES)
    assert not intro_prompt_fits_argv("x" * (_INTRO_ARGV_MAX_BYTES + 1))


def test_threshold_counts_bytes_not_characters():
    """Polski kontekst to 2 bajty na znak — liczenie len() przepuściłoby go."""
    prompt = "ą" * (_INTRO_ARGV_MAX_BYTES // 2 + 1)
    assert len(prompt) < _INTRO_ARGV_MAX_BYTES      # znaków mniej niż próg
    assert not intro_prompt_fits_argv(prompt)        # ale bajtów więcej


def test_empty_prompt_always_fits():
    assert intro_prompt_fits_argv("")
    assert intro_prompt_fits_argv(None)


# ─── dowód, że stary kształt spawnu faktycznie wysadzał execve ──────────────

def test_real_world_prompt_would_exceed_execve_limit(claude_provider):
    """Regresja: skrypt z promptem 149 kB nie zmieściłby się w argv."""
    prompt = "x" * LARGE_PROMPT_BYTES
    script = TerminalTab._build_spawn_script(claude_provider, {}, prompt)
    assert len(script.encode("utf-8")) > MAX_ARG_STRLEN
    assert not intro_prompt_fits_argv(prompt)


def test_spawn_script_without_prompt_fits_execve(claude_provider):
    """Po offloadzie prompt jest pusty, więc skrypt mieści się z zapasem."""
    script = TerminalTab._build_spawn_script(
        claude_provider, {"skip_permissions": True}, "")
    assert len(script.encode("utf-8")) < MAX_ARG_STRLEN


# ─── zatwierdzenie wklejenia ────────────────────────────────────────────────
#
# Enter szedł kiedyś osobnym, opóźnionym wywołaniem. VTE wypycha do PTY
# porcjami: 149 kB schodzi ~3,7 s, a Enter leciał po 1,55 s — lądował
# w środku strumienia, CLI brało go za kolejną linię wklejenia i nic się
# nie wysyłało. Teraz CR jedzie w tej samej porcji, za markerem końca.

def test_payload_ends_with_carriage_return():
    payload = build_intro_inject_payload("kontekst")
    assert payload.endswith(b"\r")


def test_payload_wraps_body_in_bracketed_paste():
    payload = build_intro_inject_payload("kontekst")
    assert payload.startswith(_PASTE_BEGIN)
    assert payload == _PASTE_BEGIN + b"kontekst" + _PASTE_END + b"\r"


def test_carriage_return_comes_after_every_byte_of_context():
    """Sedno naprawy: CR nie może wypaść przed końcem kontekstu."""
    payload = build_intro_inject_payload("x" * LARGE_PROMPT_BYTES)
    assert payload.index(b"\r") == len(payload) - 1
    assert payload.index(_PASTE_END) > LARGE_PROMPT_BYTES


def test_multiline_context_stays_one_paste():
    """Bez markerów każdy \n rozbijałby kontekst na osobne wiadomości."""
    payload = build_intro_inject_payload("linia 1\nlinia 2\nlinia 3")
    assert payload.count(_PASTE_BEGIN) == 1
    assert payload.count(_PASTE_END) == 1
    assert payload.count(b"\r") == 1          # tylko zatwierdzenie na końcu


def test_trailing_newlines_do_not_add_extra_submits():
    assert build_intro_inject_payload("tekst\n\n\n").count(b"\r") == 1


def test_empty_context_produces_no_payload():
    assert build_intro_inject_payload("") == b""
    assert build_intro_inject_payload(None) == b""


# ─── slot wstrzyknięcia po starcie (wzorzec komunikatora) ───────────────────

class _FakeTerminal:
    """Zbiera bajty, które BTerminal wysyła do CLI przez PTY."""

    def __init__(self):
        self.fed = []

    def feed_child(self, payload):
        self.fed.append(payload)


class _FakeTab:
    """Minimalny nośnik stanu — metody TerminalTab wołamy jako funkcje."""

    _IDLE_POLL_SEC = TerminalTab._IDLE_POLL_SEC

    def __init__(self, screen=""):
        self._screen = screen
        self._intro_text = ""
        self._intro_attempts = 0
        self._intro_pending = None
        self._intro_pending_ts = 0.0
        self._inject_pending = None
        self._comms_pending = None
        self._task_idle_timer = None
        self._task_project = None
        self.terminal = _FakeTerminal()

    def _idle_check_tick(self):        # pragma: no cover — nie odpalamy pętli
        return False

    def _do_inject_intro(self):
        TerminalTab._do_inject_intro(self)

    def _screen_text(self):
        return self._screen

    def _verify_intro_delivery(self):
        return TerminalTab._verify_intro_delivery(self)


def _drop_timer(tab):
    from gi.repository import GLib
    if tab._task_idle_timer is not None:
        GLib.source_remove(tab._task_idle_timer)
        tab._task_idle_timer = None


def test_queue_intro_prompt_arms_idle_poll():
    tab = _FakeTab()
    TerminalTab.queue_intro_prompt(tab, "wielki kontekst")
    try:
        assert tab._intro_pending == "wielki kontekst"
        assert tab._intro_pending_ts > 0
        assert tab._task_idle_timer is not None   # pętla bezczynności uzbrojona
    finally:
        _drop_timer(tab)


def test_queue_intro_prompt_ignores_empty_text():
    tab = _FakeTab()
    TerminalTab.queue_intro_prompt(tab, "")
    assert tab._intro_pending is None
    assert tab._task_idle_timer is None


def test_inject_feeds_whole_prompt_and_clears_slot():
    tab = _FakeTab()
    tab._intro_pending = "PROJEKT: demo\nDIR: /home/user\n"
    TerminalTab._do_inject_intro(tab)
    assert tab.terminal.fed == [
        _PASTE_BEGIN + b"PROJEKT: demo\nDIR: /home/user" + _PASTE_END + b"\r"
    ]
    assert tab._intro_pending is None        # slot nie wystrzeli drugi raz


def test_inject_is_noop_when_slot_empty():
    tab = _FakeTab()
    TerminalTab._do_inject_intro(tab)
    assert tab.terminal.fed == []


def test_intro_wins_over_rules_and_comms():
    """Reguły i komunikaty mają sens dopiero, gdy agent zna swój projekt."""
    tab = _FakeTab()
    tab._intro_pending = "kontekst"
    tab._inject_pending = ("bterminal", 5, 10)
    tab._comms_pending = "[COMMS] nowa wiadomość"
    TerminalTab._on_task_idle_timeout(tab)
    assert tab.terminal.fed == [
        _PASTE_BEGIN + b"kontekst" + _PASTE_END + b"\r"
    ]                                            # intro poszło
    assert tab._inject_pending == ("bterminal", 5, 10)   # reguły czekają
    assert tab._comms_pending == "[COMMS] nowa wiadomość"  # komunikat czeka


# ─── gotowość CLI: wklejenie przed narysowaniem pola wejścia przepada ───────
#
# Claude Code przełącza terminal w tryb surowy po 0,45 s, ale pole wejścia
# rysuje wiele sekund później. Slot strzelał raz, w tę lukę — kontekst ginął
# bez śladu, a `_intro_pending` było już puste, więc drugiej szansy nie było.

def test_empty_screen_is_not_ready():
    assert not cli_ready_for_intro("")
    assert not cli_ready_for_intro(None)


def test_starting_cli_is_not_ready():
    assert not cli_ready_for_intro("Claude Code v2.1.268\n~/workspace/projekt\n")


def test_drawn_input_field_is_ready():
    assert cli_ready_for_intro("  bypass permissions on (shift+tab to cycle)")
    assert cli_ready_for_intro("? for shortcuts")
    assert cli_ready_for_intro("\u276f Try \"create a util\"")


def test_codex_prompt_is_ready():
    """Stopka TUI Codexa: „100% context left” (i „? for shortcuts”)."""
    assert cli_ready_for_intro("\u203a Ask Codex to do anything\n"
                               "  100% context left")
    assert cli_ready_for_intro("  ? for shortcuts")


def test_removed_aider_prompt_is_not_a_ready_marker():
    """Znacznik `>>> ` był tylko dla aidera — po jego usunięciu sam
    znak zachęty REPL nie może zwalniać wklejenia intro."""
    assert not cli_ready_for_intro("aider v0.86\n>>> ")


def test_wait_reason_holds_until_cli_draws_its_prompt():
    tab = _FakeTab(screen="Claude Code v2.1.268")
    tab._intro_pending = "kontekst"
    tab._intro_pending_ts = time.monotonic()
    assert TerminalTab._intro_wait_reason(tab) is not None
    tab._screen = "  bypass permissions on (shift+tab to cycle)"
    assert TerminalTab._intro_wait_reason(tab) is None


def test_unknown_interface_stops_blocking_after_grace():
    """Nieznany interfejs nie może zablokować kontekstu na zawsze."""
    tab = _FakeTab(screen="jakis zupelnie inny interfejs")
    tab._intro_pending = "kontekst"
    tab._intro_pending_ts = time.monotonic() - 60      # ponad okres łaski
    assert TerminalTab._intro_wait_reason(tab) is None


# ─── potwierdzenie dostarczenia + ponowienie ────────────────────────────────

def test_probe_uses_tail_of_context():
    probe = intro_delivery_probe("nagłówek\n\nostatnia linia kontekstu projektu")
    assert probe == "ostatnia linia kontekstu projektu"


def test_probe_skips_short_trailing_lines():
    assert intro_delivery_probe("wystarczajaco dluga linia kontekstu\nok\n\n") \
        == "wystarczajaco dluga linia kontekstu"


def test_delivery_detected_when_context_visible():
    ctx = "nagłówek\nostatnia linia kontekstu projektu"
    assert intro_was_delivered("...\nostatnia linia kontekstu projektu\n", ctx)
    assert not intro_was_delivered("Claude Code v2.1.268\n", ctx)


def test_retry_requeues_when_context_never_arrived():
    tab = _FakeTab(screen="Claude Code v2.1.268")     # brak śladu kontekstu
    tab._intro_text = "nagłówek\nostatnia linia kontekstu projektu"
    tab._intro_attempts = 1
    TerminalTab._verify_intro_delivery(tab)
    assert tab._intro_pending == tab._intro_text      # wraca do kolejki
    _drop_timer(tab)


def test_no_retry_once_context_is_visible():
    ctx = "nagłówek\nostatnia linia kontekstu projektu"
    tab = _FakeTab(screen="echo: ostatnia linia kontekstu projektu")
    tab._intro_text = ctx
    tab._intro_attempts = 1
    TerminalTab._verify_intro_delivery(tab)
    assert tab._intro_pending is None
    assert tab._task_idle_timer is None


def test_retries_are_capped():
    tab = _FakeTab(screen="nic tu nie ma")
    tab._intro_text = "ostatnia linia kontekstu projektu xyz"
    tab._intro_attempts = _INTRO_MAX_ATTEMPTS
    TerminalTab._verify_intro_delivery(tab)
    assert tab._intro_pending is None                 # nie zapętla się
