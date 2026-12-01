"""Trasy sterowania zdalnego dotykające GTK (R65 / ZAD-041).

Wydzielone z `remote_control.py`, żeby polityka dostępu, sklejanie linii
i szukanie linku logowania dały się testować bez okna. Każda mutacja idzie
przez pętlę GTK (`_via_glib_idle`), tak samo jak w `debug_rest`.
"""
from __future__ import annotations

import time

from bterminal import remote_control as rc
from bterminal.comms import presence


def _via_glib_idle(callable_, timeout: float = 10.0):
    from bterminal.debug_rest import _via_glib_idle as bridge

    return bridge(callable_, timeout)


def _terminal_tab_class():
    from bterminal import TerminalTab

    return TerminalTab


def _tab_at(app, idx: int):
    if idx < 0 or idx >= app.notebook.get_n_pages():
        return None
    return app.notebook.get_nth_page(idx)


def _screen(tab, lines: int = rc.DEFAULT_TEXT_LINES) -> str:
    """Widoczna treść terminala zakładki (tekst, bez sekwencji sterujących)."""
    import gi

    gi.require_version("Vte", "2.91")
    from gi.repository import Vte

    try:
        text = tab.terminal.get_text_format(Vte.Format.TEXT)
    except Exception:
        return ""
    if isinstance(text, (list, tuple)):
        text = text[0]
    return rc.tail_lines(text or "", lines)


def _state(tab, screen: str) -> str:
    """Stan zakładki tym samym słownikiem, co obecność agenta (ZAD-037)."""
    if not bool(getattr(tab, "is_child_alive", lambda: True)()):
        return "exited"
    if rc.awaiting_login(screen):
        return "awaiting_login"
    status = presence.presence_from_signals(
        True, getattr(tab, "_last_content_change", 0.0) or None,
        not bool(getattr(tab, "_user_is_typing", False)), time.monotonic(),
    )
    return "working" if status == presence.STATUS_BUSY else "idle"


def _tab_info(app, idx: int, tab, with_screen: bool = True) -> dict:
    from bterminal import docker_runtime

    cfg = getattr(tab, "ai_config", None) or {}
    ident = cfg.get("agent_identity") or {}
    screen = _screen(tab, 60) if with_screen else ""
    last_output = getattr(tab, "_last_content_change", 0.0) or 0.0
    return {
        "idx": idx,
        "title": tab.get_label() if hasattr(tab, "get_label") else "",
        "session": cfg.get("name"),
        "provider": cfg.get("provider") if cfg else None,
        "run_mode": docker_runtime.run_mode(cfg) if cfg else "native",
        "agent_login": (ident.get("login") or None) if isinstance(ident, dict) else None,
        "child_alive": bool(getattr(tab, "is_child_alive", lambda: True)()),
        "state": _state(tab, screen),
        "last_output_at": round(max(0.0, time.monotonic() - last_output), 1) if last_output else None,
        "docker_container": getattr(tab, "_docker_container", None),
    }


# ─── odczyt ─────────────────────────────────────────────────────────────────

def r_tabs(h) -> None:
    app = h.server.app
    TerminalTab = _terminal_tab_class()

    def _gather():
        out = []
        for idx in range(app.notebook.get_n_pages()):
            tab = app.notebook.get_nth_page(idx)
            if not isinstance(tab, TerminalTab):
                continue
            out.append(_tab_info(app, idx, tab))
        return out

    h._send_json(200, {"tabs": _via_glib_idle(_gather)})


def r_sessions(h) -> None:
    """Sesje z `ai_sessions.json` z informacją, czy któraś jest już otwarta."""
    app = h.server.app
    from bterminal import docker_runtime

    def _gather():
        open_by_name = {}
        TerminalTab = _terminal_tab_class()
        for idx in range(app.notebook.get_n_pages()):
            tab = app.notebook.get_nth_page(idx)
            if isinstance(tab, TerminalTab) and getattr(tab, "ai_config", None):
                open_by_name.setdefault(tab.ai_config.get("name"), idx)
        out = []
        for cfg in app.claude_manager.all():
            ident = cfg.get("agent_identity") or {}
            out.append({
                "name": cfg.get("name"),
                "provider": cfg.get("provider", "claude"),
                "run_mode": docker_runtime.run_mode(cfg),
                "agent_login": (ident.get("login") or None) if isinstance(ident, dict) else None,
                "open_idx": open_by_name.get(cfg.get("name")),
            })
        return out

    h._send_json(200, {"sessions": _via_glib_idle(_gather)})


def r_tab_text(h, idx: str) -> None:
    app = h.server.app
    lines = h._int_param("lines", rc.DEFAULT_TEXT_LINES)
    idx_int = int(idx)

    def _read():
        tab = _tab_at(app, idx_int)
        if tab is None or not isinstance(tab, _terminal_tab_class()):
            return None
        screen = _screen(tab, lines)
        return {"text": screen, "state": _state(tab, screen)}

    data = _via_glib_idle(_read)
    if data is None:
        h._send_error(404, f"nie ma zakładki o numerze {idx_int}")
        return
    h._send_json(200, {"idx": idx_int, "text": data["text"], "state": data["state"]},
                 headers={"X-Tab-State": data["state"]})


def r_login_url(h, idx: str) -> None:
    app = h.server.app
    idx_int = int(idx)

    def _read():
        tab = _tab_at(app, idx_int)
        if tab is None or not isinstance(tab, _terminal_tab_class()):
            return None
        return _screen(tab, 300)

    screen = _via_glib_idle(_read)
    if screen is None:
        h._send_error(404, f"nie ma zakładki o numerze {idx_int}")
        return
    url = rc.find_login_url(screen)
    if not url:
        h._send_error(404, "brak linku logowania na ekranie")
        return
    h._send_json(200, {"idx": idx_int, "url": url, "seen_at": time.strftime("%Y-%m-%dT%H:%M:%S")})


# ─── mutacje ────────────────────────────────────────────────────────────────

def _open_session(app, name: str, force: bool = False):
    """Otwiera sesję po nazwie — tą samą drogą co kliknięcie w pasku sesji."""
    TerminalTab = _terminal_tab_class()
    for idx in range(app.notebook.get_n_pages()):
        tab = app.notebook.get_nth_page(idx)
        if isinstance(tab, TerminalTab) and (getattr(tab, "ai_config", None) or {}).get("name") == name:
            if not force:
                return ("conflict", idx)
    for cfg in app.claude_manager.all():
        if cfg.get("name") != name:
            continue
        app.open_claude_tab(dict(cfg))
        return ("ok", app.notebook.get_current_page())
    return ("not_found", None)


def r_session_open(h, name: str) -> None:
    import urllib.parse

    app = h.server.app
    body = h._body()
    if body is None:
        return
    session_name = urllib.parse.unquote(name)
    force = bool(body.get("force"))
    status, idx = _via_glib_idle(lambda: _open_session(app, session_name, force), timeout=30.0)
    if status == "not_found":
        h._send_error(404, f"nie ma sesji „{session_name}” w ai_sessions.json")
        return
    if status == "conflict":
        h._send_error(409, f"sesja „{session_name}” jest już otwarta w zakładce {idx}"
                           f" — powtórz z {{\"force\": true}}")
        return
    h._audit_detail = f"open {session_name} -> idx {idx}"
    h._send_json(200, {"idx": idx, "session": session_name})


def r_tab_close(h, idx: str) -> None:
    app = h.server.app
    body = h._body()
    if body is None:
        return
    idx_int = int(idx)
    kill = bool(body.get("kill"))

    def _close():
        tab = _tab_at(app, idx_int)
        if tab is None or not isinstance(tab, _terminal_tab_class()):
            return "not_found"
        if kill:
            _kill_child(tab)
        app.close_tab(tab)
        return "ok"

    status = _via_glib_idle(_close, timeout=30.0)
    if status == "not_found":
        h._send_error(404, f"nie ma zakładki o numerze {idx_int}")
        return
    h._audit_detail = f"close idx {idx_int}" + (" (kill)" if kill else "")
    h._send_json(200, {"idx": idx_int, "closed": True, "kill": kill})


def _kill_child(tab) -> None:
    """SIGKILL na proces zakładki — gdy zwykłe zamknięcie nie działa."""
    import os
    import signal

    pid = getattr(tab, "_child_pid", None)
    if not pid:
        return
    try:
        os.killpg(os.getpgid(int(pid)), signal.SIGKILL)
    except (OSError, ProcessLookupError, PermissionError):
        try:
            os.kill(int(pid), signal.SIGKILL)
        except OSError:
            pass


def r_tab_restart(h, idx: str) -> None:
    """Zamknięcie zakładki i otwarcie tej samej sesji na nowo."""
    app = h.server.app
    body = h._body()
    if body is None:
        return
    idx_int = int(idx)

    def _restart():
        tab = _tab_at(app, idx_int)
        if tab is None or not isinstance(tab, _terminal_tab_class()):
            return ("not_found", None)
        status, _tab2 = _restart_tab(app, tab)
        return (status, app.notebook.get_current_page() if status == "ok" else None)

    status, new_idx = _via_glib_idle(_restart, timeout=45.0)
    if status == "not_found":
        h._send_error(404, f"nie ma zakładki o numerze {idx_int}")
        return
    if status == "not_session":
        h._send_error(400, f"zakładka {idx_int} nie pochodzi z zapisanej sesji")
        return
    h._audit_detail = f"restart idx {idx_int} -> {new_idx}"
    h._send_json(200, {"idx": new_idx, "restarted_from": idx_int})


def _feed(tab, payload: bytes, enter: bool, enter_delay_ms: int) -> None:
    """Wpis do PTY; Enter osobno i z opóźnieniem — natychmiastowe \\r CLI wkleja jako nową linię."""
    tab.terminal.feed_child(payload)
    if not enter:
        return
    if enter_delay_ms <= 0:
        tab.terminal.feed_child(b"\r")
        return
    try:
        from gi.repository import GLib
    except Exception:  # noqa: BLE001 — bez GLib (testy) piszemy od razu
        tab.terminal.feed_child(b"\r")
        return
    GLib.timeout_add(enter_delay_ms, lambda: tab.terminal.feed_child(b"\r") or False)


def r_tab_input(h, idx: str) -> None:
    """Wpis do PTY zakładki — z pominięciem strażnika pisania (to operator).

    W dzienniku zapisujemy wyłącznie długość tekstu: przez tę trasę idzie
    kod logowania. `enter_delay_ms` (domyślnie 250) — Enter po wpisie.
    """
    app = h.server.app
    body = h._body()
    if body is None:
        return
    text = str(body.get("text") or "")
    enter = body.get("enter", True)
    delay = rc.clamp_enter_delay(body.get("enter_delay_ms"))
    payload = text.encode("utf-8")
    if len(payload) > rc.MAX_INPUT_BYTES:
        h._send_error(413, f"tekst dłuższy niż {rc.MAX_INPUT_BYTES} bajtów")
        return
    idx_int = int(idx)

    def _write():
        tab = _tab_at(app, idx_int)
        if tab is None or not isinstance(tab, _terminal_tab_class()):
            return "not_found"
        _feed(tab, payload, bool(enter), delay)
        return "ok"

    status = _via_glib_idle(_write)
    if status == "not_found":
        h._send_error(404, f"nie ma zakładki o numerze {idx_int}")
        return
    h._audit_detail = f"input idx {idx_int}, {len(payload)} bajtów, enter={bool(enter)}, delay={delay}"
    h._send_json(200, {"idx": idx_int, "written": len(payload), "enter": bool(enter), "enter_delay_ms": delay})


# ─── praca agenta po loginie (ZAD-111) ──────────────────────────────────────
#
# Operator i Architekt zlecają pracę zakładce po loginie hubu, nie po numerze
# (numery przesuwają się przy zamykaniu zakładek). Trasa sama restartuje martwą
# zakładkę, wpisuje polecenie, zatwierdza Enterem i SPRAWDZA na ekranie, czy
# wiersz polecenia został przyjęty — jeśli nie, dosyła Enter raz jeszcze.


def _agent_tab(app, login: str):
    TerminalTab = _terminal_tab_class()
    for idx in range(app.notebook.get_n_pages()):
        tab = app.notebook.get_nth_page(idx)
        if not isinstance(tab, TerminalTab):
            continue
        ident = (getattr(tab, "ai_config", None) or {}).get("agent_identity") or {}
        if isinstance(ident, dict) and ident.get("login") == login:
            return idx, tab
    return None, None


def _restart_tab(app, tab):
    """Zamknięcie i otwarcie tej samej sesji; (status, nowa zakładka)."""
    cfg = getattr(tab, "ai_config", None) or {}
    name = cfg.get("name")
    if not name:
        return "not_session", None
    app.close_tab(tab)
    app.open_claude_tab(dict(cfg))
    return "ok", app.notebook.get_nth_page(app.notebook.get_current_page())


def _wait_for_prompt(tab, timeout_s: float) -> bool:
    """Czeka, aż CLI w zakładce pokaże wiersz polecenia (po restarcie)."""
    koniec = time.monotonic() + timeout_s
    while time.monotonic() < koniec:
        screen = _via_glib_idle(lambda: _screen(tab, 40))
        if rc.prompt_ready(screen):
            return True
        time.sleep(1.0)
    return False


def _submit_and_verify(tab, payload: bytes, text: str, delay: int, verify: bool) -> tuple:
    """Wpis + Enter; gdy `verify`, sprawdza ekran i dosyła Enter raz. Zwraca (delivered, retried)."""
    _via_glib_idle(lambda: _feed(tab, payload, True, delay))
    if not verify:
        return None, False
    time.sleep(max(rc.WORK_VERIFY_WAIT_S, delay / 1000.0 + 1.0))
    screen = _via_glib_idle(lambda: _screen(tab, 40))
    if not rc.prompt_holds(screen, text):
        return True, False
    _via_glib_idle(lambda: tab.terminal.feed_child(b"\r"))
    time.sleep(1.0)
    screen = _via_glib_idle(lambda: _screen(tab, 40))
    return (not rc.prompt_holds(screen, text)), True


def r_agent_work(h, login: str) -> None:
    """Polecenie robocze dla agenta po loginie: restart martwej zakładki, wpis, Enter, weryfikacja."""
    app = h.server.app
    body = h._body()
    if body is None:
        return
    text = str(body.get("text") or "")
    if not text.strip():
        h._send_error(400, "puste polecenie")
        return
    payload = text.encode("utf-8")
    if len(payload) > rc.MAX_INPUT_BYTES:
        h._send_error(413, f"tekst dłuższy niż {rc.MAX_INPUT_BYTES} bajtów")
        return
    restart_if_dead = bool(body.get("restart_if_dead", True))
    verify = bool(body.get("verify", True))
    delay = rc.clamp_enter_delay(body.get("enter_delay_ms"))

    def _locate():
        idx, tab = _agent_tab(app, login)
        if tab is None:
            return None, None, None
        return idx, tab, _state(tab, _screen(tab, 60))

    idx, tab, state = _via_glib_idle(_locate)
    if tab is None:
        h._send_error(404, f"nie ma otwartej zakładki agenta „{login}”")
        return
    restarted = False
    if state == "exited":
        if not restart_if_dead:
            h._send_error(409, f"zakładka agenta „{login}” ma zakończony proces (restart_if_dead=false)")
            return
        status, tab2 = _via_glib_idle(lambda: _restart_tab(app, tab), timeout=45.0)
        if status != "ok" or tab2 is None:
            h._send_error(500, f"restart zakładki „{login}” nie powiódł się ({status})")
            return
        tab = tab2
        restarted = True
        if not _wait_for_prompt(tab, rc.RESTART_PROMPT_TIMEOUT_S):
            h._send_error(504, f"po restarcie zakładka „{login}” nie pokazała wiersza polecenia")
            return
        idx = _via_glib_idle(lambda: _agent_tab(app, login)[0])
    delivered, retried = _submit_and_verify(tab, payload, text, delay, verify)
    h._audit_detail = (f"work {login} idx {idx}, {len(payload)} bajtów, state={state}, restarted={restarted}, "
                       f"delivered={delivered}, retried={retried}")
    h._send_json(200, {"login": login, "idx": idx, "state_before": state, "restarted": restarted,
                       "written": len(payload), "delivered": delivered, "enter_retried": retried})


def r_agent_restart(h, login: str) -> None:
    """Restart zakładki agenta po loginie; czeka na wiersz polecenia."""
    app = h.server.app
    body = h._body()
    if body is None:
        return

    idx, tab = _via_glib_idle(lambda: _agent_tab(app, login))
    if tab is None:
        h._send_error(404, f"nie ma otwartej zakładki agenta „{login}”")
        return
    status, tab2 = _via_glib_idle(lambda: _restart_tab(app, tab), timeout=45.0)
    if status != "ok" or tab2 is None:
        h._send_error(500, f"restart zakładki „{login}” nie powiódł się ({status})")
        return
    ready = _wait_for_prompt(tab2, rc.RESTART_PROMPT_TIMEOUT_S)
    new_idx = _via_glib_idle(lambda: _agent_tab(app, login)[0])
    h._audit_detail = f"restart agent {login}: idx {idx} -> {new_idx}, prompt={ready}"
    h._send_json(200, {"login": login, "idx": new_idx, "restarted_from": idx, "prompt_ready": ready})


ROUTES_GET = [
    (r"/api/tabs", r_tabs),
    (r"/api/sessions", r_sessions),
    (r"/api/tabs/(?P<idx>\d+)/text", r_tab_text),
    (r"/api/tabs/(?P<idx>\d+)/login-url", r_login_url),
]

ROUTES_POST = [
    (r"/api/sessions/(?P<name>[^/]+)/open", r_session_open),
    (r"/api/tabs/(?P<idx>\d+)/close", r_tab_close),
    (r"/api/tabs/(?P<idx>\d+)/restart", r_tab_restart),
    (r"/api/tabs/(?P<idx>\d+)/input", r_tab_input),
    (r"/api/agents/(?P<login>[A-Za-z0-9._-]+)/work", r_agent_work),
    (r"/api/agents/(?P<login>[A-Za-z0-9._-]+)/restart", r_agent_restart),
]
