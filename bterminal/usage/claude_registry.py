"""Rejestr działających sesji Claude Code: `~/.claude/sessions/<pid>.json`.

Każdy interaktywny proces `claude` (2.1.x) zapisuje plik nazwany swoim PID-em,
m.in. z polami `sessionId` i `cwd`. Plik jest przepisywany przy każdej
zmianie sesji (`/clear`, `/resume`) i zmianie katalogu, a usuwany przy
wyjściu. Dzięki niemu zakładka BTerminala wie, KTÓRY plik transkryptu
należy do jej procesu — zamiast zgadywać „najnowszy plik w katalogu
projektu” (co myliło się po `/clear` i przy dwóch zakładkach w jednym
katalogu).

Zakładka zna PID swojego dziecka (`bash -c …`); `claude` jest jego
potomkiem (albo nim samym po `exec`), więc szukamy wpisu, którego PID
leży w poddrzewie procesu zakładki.
"""
from __future__ import annotations

import glob
import json
import os
import re
from dataclasses import dataclass
from typing import Iterable, Optional

_MAX_DEPTH = 64


def default_sessions_dir() -> str:
    base = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
    return os.path.join(base, "sessions")


def project_key(path: str) -> str:
    """Nazwa katalogu projektu w `~/.claude/projects` dla ścieżki."""
    return re.sub(r"[^a-zA-Z0-9-]", "-", (path or "").rstrip("/"))


def parent_pid(pid: int, proc_root: str = "/proc") -> Optional[int]:
    """PPID z `/proc/<pid>/stat` albo None (proces nie istnieje)."""
    try:
        with open(os.path.join(proc_root, str(pid), "stat"), "rb") as fh:
            raw = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return None
    # Nazwa procesu (pole 2) może zawierać spacje i nawiasy — tniemy po
    # OSTATNIM ')'; dalej: stan, ppid, …
    tail = raw[raw.rfind(")") + 1:].split()
    try:
        return int(tail[1])
    except (IndexError, ValueError):
        return None


def depth_below(pid: int, root: int, proc_root: str = "/proc") -> Optional[int]:
    """Ile pokoleń `pid` leży pod `root` (0 = ten sam proces), None = poza poddrzewem."""
    current = pid
    for depth in range(_MAX_DEPTH):
        if current == root:
            return depth
        if current is None or current <= 1:
            return None
        current = parent_pid(current, proc_root)
    return None


@dataclass(frozen=True)
class RegistryEntry:
    pid: int
    session_id: str
    cwd: str
    depth: int


def _entries(sessions_dir: str) -> Iterable[tuple[int, str]]:
    for path in glob.glob(os.path.join(sessions_dir, "*.json")):
        stem = os.path.basename(path)[:-len(".json")]
        if stem.isdigit():
            yield int(stem), path


def find_session_for_process(root_pid: int,
                             sessions_dir: Optional[str] = None,
                             proc_root: str = "/proc") -> Optional[RegistryEntry]:
    """Wpis rejestru procesu `claude` z poddrzewa `root_pid` albo None.

    Gdy pasuje kilka (np. `claude -p` uruchomiony przez agenta), wygrywa
    proces najbliższy korzenia — interaktywna sesja zakładki.
    """
    if not root_pid or root_pid <= 1:
        return None
    sessions_dir = sessions_dir or default_sessions_dir()
    best: Optional[RegistryEntry] = None
    for pid, path in _entries(sessions_dir):
        depth = depth_below(pid, root_pid, proc_root)
        if depth is None:
            continue
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        sid = data.get("sessionId")
        if not isinstance(sid, str) or not sid:
            continue
        cwd = data.get("cwd") if isinstance(data.get("cwd"), str) else ""
        entry = RegistryEntry(pid=pid, session_id=sid, cwd=cwd, depth=depth)
        if best is None or entry.depth < best.depth:
            best = entry
    return best


def find_transcript(session_id: str, projects_dir: str,
                    project_dirs: Iterable[str] = ()) -> Optional[str]:
    """Plik `<projects>/<klucz>/<sessionId>.jsonl` — najpierw pod kluczami
    podanych katalogów, potem w dowolnym projekcie (np. gdy agent zmienił
    katalog roboczy albo ścieżka była skracana)."""
    name = session_id + ".jsonl"
    for directory in project_dirs:
        if not directory:
            continue
        candidate = os.path.join(projects_dir, project_key(directory), name)
        if os.path.isfile(candidate):
            return candidate
    found = glob.glob(os.path.join(projects_dir, "*", name))
    return found[0] if found else None


__all__ = [
    "RegistryEntry",
    "default_sessions_dir",
    "depth_below",
    "find_session_for_process",
    "find_transcript",
    "parent_pid",
    "project_key",
]
