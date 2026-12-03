"""Grupy zakładek — część bez GTK: nazwy, walidacja żądań API, kod wyjścia.

Po co: polecenie `consult konsylium` otwiera zakładki agentów-konsultantów
w osobnej grupie („Konsultacje”), żeby nie mieszały się ze zwykłymi
zakładkami użytkownika („Praca”). Warstwa okna (przełącznik grup, ukrywanie
kart) siedzi w `bterminal.ui.tab_groups`; tu jest wyłącznie to, co da się
sprawdzić bez ekranu i co trasy REST walidują, zanim dotkną pętli GTK.
"""
from __future__ import annotations

import os
import re
import shutil
from typing import NamedTuple

#: Grupa domyślna: wszystko, co użytkownik otwiera z interfejsu, trafia tutaj.
DEFAULT_GROUP = "Praca"
MAX_GROUP_NAME = 40
MAX_TITLE = 200
#: Ciało `POST /api/groups/<grupa>/tabs` może nieść długie argv (polecenie
#: dla agenta) — limit jak dla pojedynczego argumentu execve z zapasem.
MAX_OPEN_BODY_BYTES = 256 * 1024

# `\w` w wyrażeniu na napisach = litery Unicode (także polskie), cyfry i `_`.
_GROUP_RE = re.compile(r"[\w .\-]+")
_ENV_KEY_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]+")


class OpenRequest(NamedTuple):
    """Zwalidowane żądanie otwarcia zakładki w grupie."""

    title: str
    argv: list
    cwd: str
    env: dict
    focus: bool


def group_name_error(name) -> str | None:
    """Powód odrzucenia nazwy grupy albo None, gdy nazwa jest poprawna."""
    if not isinstance(name, str) or not name:
        return "pusta nazwa grupy"
    if len(name) > MAX_GROUP_NAME:
        return f"nazwa grupy dłuższa niż {MAX_GROUP_NAME} znaków"
    if name != name.strip():
        return "nazwa grupy zaczyna się albo kończy spacją"
    if not _GROUP_RE.fullmatch(name):
        return "nazwa grupy może mieć tylko litery, cyfry, spację i znaki - _ ."
    return None


def is_default_group(name: str) -> bool:
    """Czy to grupa „Praca” (bez względu na wielkość liter)."""
    return isinstance(name, str) and name.casefold() == DEFAULT_GROUP.casefold()


def clean_title(value) -> str | None:
    """Tytuł karty: jedna linia, bez znaków sterujących, przycięty do limitu."""
    if not isinstance(value, str):
        return None
    text = " ".join(_CONTROL_RE.sub(" ", value).split())
    if not text:
        return None
    return text[:MAX_TITLE]


def _merged_path(env: dict, environ: dict) -> str:
    return env.get("PATH") or environ.get("PATH") or os.defpath


def parse_open_request(body, environ=None, which=shutil.which):
    """(OpenRequest, None) albo (None, powód) dla ciała żądania otwarcia zakładki.

    Proces z `argv` startuje bezpośrednio (execve, bez powłoki), więc
    sprawdzamy tu wszystko, co inaczej skończyłoby się pustą zakładką:
    niepustą listę napisów bez NUL, istniejący katalog roboczy, nazwy
    i wartości zmiennych środowiska oraz to, czy program da się znaleźć.
    `argv[0]` w odpowiedzi jest już ścieżką bezwzględną.
    """
    environ = os.environ if environ is None else environ
    if not isinstance(body, dict):
        return None, "ciało żądania musi być obiektem JSON"

    argv = body.get("argv")
    if not isinstance(argv, list) or not argv:
        return None, "argv musi być niepustą listą napisów"
    if not all(isinstance(a, str) for a in argv):
        return None, "argv musi być listą napisów"
    if any("\x00" in a for a in argv):
        return None, "argv nie może zawierać znaku NUL"
    if not argv[0]:
        return None, "argv[0] (program) nie może być pusty"

    raw_env = body.get("env", {})
    if raw_env is None:
        raw_env = {}
    if not isinstance(raw_env, dict):
        return None, "env musi być obiektem {nazwa: wartość}"
    env = {}
    for key, value in raw_env.items():
        if not isinstance(key, str) or not _ENV_KEY_RE.fullmatch(key):
            return None, f"niepoprawna nazwa zmiennej środowiska: {key!r}"
        if not isinstance(value, str) or "\x00" in value:
            return None, f"wartość zmiennej {key} musi być napisem bez znaku NUL"
        env[key] = value

    cwd = body.get("cwd")
    if cwd is None or cwd == "":
        cwd = environ.get("HOME") or "/"
    if not isinstance(cwd, str):
        return None, "cwd musi być napisem"
    cwd = os.path.expanduser(cwd)
    if not os.path.isabs(cwd):
        return None, f"cwd musi być ścieżką bezwzględną: {cwd}"
    if not os.path.isdir(cwd):
        return None, f"katalog roboczy nie istnieje: {cwd}"

    focus = body.get("focus", False)
    if not isinstance(focus, bool):
        return None, "focus musi być wartością true/false"

    program = argv[0]
    if os.sep in program:
        resolved = os.path.normpath(program if os.path.isabs(program) else os.path.join(cwd, program))
        if not (os.path.isfile(resolved) and os.access(resolved, os.X_OK)):
            return None, f"nie ma programu albo nie jest wykonywalny: {program}"
    else:
        resolved = which(program, path=_merged_path(env, environ))
        if not resolved:
            return None, f"nie znaleziono programu w PATH: {program}"

    title = body.get("title")
    if title is not None and not isinstance(title, str):
        return None, "title musi być napisem"
    title = clean_title(title) or os.path.basename(program)

    return OpenRequest(title, [resolved] + list(argv[1:]), cwd, env, focus), None


def child_env(extra: dict, environ=None) -> list:
    """Środowisko procesu zakładki jako lista "K=V": BTerminala + `extra`."""
    base = dict(os.environ if environ is None else environ)
    base.update(extra or {})
    return [f"{k}={v}" for k, v in base.items()]


def exit_code(status) -> int | None:
    """Kod wyjścia z surowego statusu `waitpid` (tak go podaje VTE).

    Śmierć od sygnału daje 128 + numer sygnału, jak w powłoce.
    """
    if status is None:
        return None
    try:
        status = int(status)
        if os.WIFEXITED(status):
            return os.WEXITSTATUS(status)
        if os.WIFSIGNALED(status):
            return 128 + os.WTERMSIG(status)
    except (TypeError, ValueError):
        return None
    return status
