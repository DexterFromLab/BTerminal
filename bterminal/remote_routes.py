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

    terminal = tab.terminal
    try:
        if getattr(terminal, "get_allocated_height", lambda: 2)() > 1:
            text = terminal.get_text_format(Vte.Format.TEXT)
        else:
            # Karta ukrytej grupy, której nikt jeszcze nie oglądał: VTE liczy
            # „widoczne” wiersze z rozmiaru widgetu (1 px), więc
            # get_text_format oddałby pustkę. Ekran czytamy wprost z bufora.
            end = int(terminal.get_vadjustment().get_upper())
            rows = terminal.get_row_count()
            text = terminal.get_text_range_format(
                Vte.Format.TEXT, max(0, end - rows), 0, max(0, end - 1),
                terminal.get_column_count())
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
    from bterminal.ui.tab_groups import group_of, tab_id_of

    cfg = getattr(tab, "ai_config", None) or {}
    ident = cfg.get("agent_identity") or {}
    screen = _screen(tab, 60) if with_screen else ""
    last_output = getattr(tab, "_last_content_change", 0.0) or 0.0
    return {
        "idx": idx,
        "tab_id": tab_id_of(tab),
        "group": group_of(tab),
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


# ─── grupy zakładek (konsylium, 2026-12) ────────────────────────────────────
#
# `consult konsylium` otwiera zakładki agentów-konsultantów w osobnej grupie
# („Konsultacje”) i adresuje je stałym `tab_id` — indeksy notebooka
# przesuwają się przy zamykaniu kart. Grupy tworzy wyłącznie to API;
# „Praca” to zakładki użytkownika i API nic do niej nie otwiera.

_GROUP_TAB_ID = r"(?P<tab_id>[A-Za-z0-9_-]{1,64})"
_GROUP_NAME = r"(?P<group>[^/]+)"


def _group_name(h, raw: str) -> str | None:
    """Nazwa grupy ze ścieżki (po odkodowaniu %XX) albo None po odesłaniu 400."""
    import urllib.parse

    from bterminal.tab_groups import group_name_error

    name = urllib.parse.unquote(raw)
    error = group_name_error(name)
    if error:
        h._send_error(400, error)
        return None
    return name


def _object_body(h, max_bytes: int | None = None) -> dict | None:
    """Ciało żądania jako obiekt JSON albo None po odesłaniu błędu."""
    body = h._body(max_bytes=max_bytes) if max_bytes else h._body()
    if body is None:
        return None
    if not isinstance(body, dict):
        h._send_error(400, "ciało żądania musi być obiektem JSON")
        return None
    return body


def _group_tab_info(app, idx: int, tab) -> dict:
    from bterminal.tab_groups import exit_code
    from bterminal.ui.tab_groups import tab_id_of

    screen = _screen(tab, 60)
    alive = bool(getattr(tab, "is_child_alive", lambda: True)())
    return {
        "tab_id": tab_id_of(tab),
        "idx": idx,
        "title": tab.get_label() if hasattr(tab, "get_label") else "",
        "child_alive": alive,
        "state": _state(tab, screen),
        "exit_status": None if alive else exit_code(getattr(tab, "_exit_status", None)),
    }


def r_groups(h) -> None:
    app = h.server.app
    h._send_json(200, _via_glib_idle(app.tab_groups.summary))


def r_group_tabs(h, group: str) -> None:
    app = h.server.app
    name = _group_name(h, group)
    if name is None:
        return
    TerminalTab = _terminal_tab_class()

    def _gather():
        groups = app.tab_groups
        if name not in groups.groups:
            return None
        nb = app.notebook
        return [_group_tab_info(app, nb.page_num(tab), tab)
                for tab in groups.pages(name) if isinstance(tab, TerminalTab)]

    data = _via_glib_idle(_gather)
    if data is None:
        h._send_error(404, f"nie ma grupy „{name}”")
        return
    h._send_json(200, data)


def r_group_open(h, group: str) -> None:
    """Nowa zakładka z procesem `argv` (bez powłoki) w grupie; widok zostaje."""
    from bterminal.tab_groups import (
        DEFAULT_GROUP, MAX_OPEN_BODY_BYTES, is_default_group, parse_open_request,
    )

    app = h.server.app
    name = _group_name(h, group)
    if name is None:
        return
    if is_default_group(name):
        h._send_error(409, f"do grupy „{DEFAULT_GROUP}” API nie otwiera zakładek"
                           " — to zakładki użytkownika")
        return
    body = _object_body(h, max_bytes=MAX_OPEN_BODY_BYTES)
    if body is None:
        return
    request, error = parse_open_request(body)
    if error:
        h._send_error(400, error)
        return

    def _open():
        tab = app.tab_groups.open_tab(name, request)
        return tab._tab_id, app.notebook.page_num(tab)

    tab_id, idx = _via_glib_idle(_open, timeout=30.0)
    # Bez treści argv w dzienniku — może nieść polecenie dla agenta.
    h._audit_detail = (f"open group {name}: {request.argv[0]} (+{len(request.argv) - 1} arg.)"
                       f" -> {tab_id} idx {idx}, focus={request.focus}")
    h._send_json(200, {"tab_id": tab_id, "idx": idx, "group": name})


def r_group_show(h, group: str) -> None:
    app = h.server.app
    name = _group_name(h, group)
    if name is None:
        return
    if _object_body(h) is None:
        return
    if not _via_glib_idle(lambda: app.tab_groups.show(name)):
        h._send_error(404, f"nie ma grupy „{name}”")
        return
    h._audit_detail = f"show group {name}"
    h._send_json(200, {"group": name, "active": True})


def _by_id(app, tab_id: str):
    idx, tab = app.tab_groups.find(tab_id)
    if tab is None or not isinstance(tab, _terminal_tab_class()):
        return None, None
    return idx, tab


def r_tab_text_by_id(h, tab_id: str) -> None:
    app = h.server.app
    lines = h._int_param("lines", rc.DEFAULT_TEXT_LINES)

    def _read():
        idx, tab = _by_id(app, tab_id)
        if tab is None:
            return None
        screen = _screen(tab, rc.MAX_TEXT_LINES)
        # Jak /api/tabs/<idx>/text, tylko bez pustych wierszy pod ostatnim
        # wyjściem — świeża karta konsultanta ma ich pełen ekran.
        text = rc.tail_lines("\n".join(screen.rstrip().splitlines()), lines)
        return {"idx": idx, "text": text, "state": _state(tab, screen)}

    data = _via_glib_idle(_read)
    if data is None:
        h._send_error(404, f"nie ma zakładki {tab_id}")
        return
    h._send_json(200, {"tab_id": tab_id, "idx": data["idx"], "text": data["text"],
                       "state": data["state"]}, headers={"X-Tab-State": data["state"]})


def r_tab_title_by_id(h, tab_id: str) -> None:
    from bterminal.tab_groups import clean_title

    app = h.server.app
    body = _object_body(h)
    if body is None:
        return
    title = clean_title(body.get("title"))
    if title is None:
        h._send_error(400, "title musi być niepustym napisem")
        return

    def _set():
        idx, tab = _by_id(app, tab_id)
        if tab is None:
            return None
        app.tab_groups.set_title(tab, title)
        return idx

    idx = _via_glib_idle(_set)
    if idx is None:
        h._send_error(404, f"nie ma zakładki {tab_id}")
        return
    h._audit_detail = f"title {tab_id} idx {idx}"
    h._send_json(200, {"tab_id": tab_id, "idx": idx, "title": title})


def r_tab_close_by_id(h, tab_id: str) -> None:
    app = h.server.app
    body = _object_body(h)
    if body is None:
        return
    kill = bool(body.get("kill"))

    def _close():
        idx, tab = _by_id(app, tab_id)
        if tab is None:
            return None
        if kill:
            _kill_child(tab)
        app.close_tab(tab)
        return idx

    idx = _via_glib_idle(_close, timeout=30.0)
    if idx is None:
        h._send_error(404, f"nie ma zakładki {tab_id}")
        return
    h._audit_detail = f"close {tab_id} idx {idx}" + (" (kill)" if kill else "")
    h._send_json(200, {"tab_id": tab_id, "idx": idx, "closed": True, "kill": kill})


ROUTES_GET = [
    (r"/api/tabs", r_tabs),
    (r"/api/sessions", r_sessions),
    (r"/api/tabs/(?P<idx>\d+)/text", r_tab_text),
    (r"/api/tabs/(?P<idx>\d+)/login-url", r_login_url),
    (r"/api/groups", r_groups),
    (rf"/api/groups/{_GROUP_NAME}/tabs", r_group_tabs),
    (rf"/api/tabs/id/{_GROUP_TAB_ID}/text", r_tab_text_by_id),
]

ROUTES_POST = [
    (r"/api/sessions/(?P<name>[^/]+)/open", r_session_open),
    (r"/api/tabs/(?P<idx>\d+)/close", r_tab_close),
    (r"/api/tabs/(?P<idx>\d+)/restart", r_tab_restart),
    (r"/api/tabs/(?P<idx>\d+)/input", r_tab_input),
    (r"/api/agents/(?P<login>[A-Za-z0-9._-]+)/work", r_agent_work),
    (r"/api/agents/(?P<login>[A-Za-z0-9._-]+)/restart", r_agent_restart),
    (rf"/api/groups/{_GROUP_NAME}/tabs", r_group_open),
    (rf"/api/groups/{_GROUP_NAME}/show", r_group_show),
    (rf"/api/tabs/id/{_GROUP_TAB_ID}/title", r_tab_title_by_id),
    (rf"/api/tabs/id/{_GROUP_TAB_ID}/close", r_tab_close_by_id),
]
