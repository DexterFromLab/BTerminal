"""Powiązanie zakładki z jej sesją Claude Code przez rejestr
`~/.claude/sessions/<pid>.json` (bterminal/usage/claude_registry.py).

Zgłoszenie: po `/clear` pasek statystyk zostawał na starym pliku sesji
(Claude Code zaczyna wtedy nowy plik), a dwie zakładki w jednym katalogu
projektu pokazywały ten sam — najnowszy — plik.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from bterminal.ui.stats import ClaudeStatsReader
from bterminal.usage import claude_registry as reg


@pytest.fixture
def child():
    """Proces potomny testu (dla sprawdzania poddrzewa procesów)."""
    procs = []

    def _spawn():
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        procs.append(p)
        return p

    yield _spawn
    for p in procs:
        p.kill()
        p.wait()


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    sessions = tmp_path / "sessions"
    projects = tmp_path / "projects"
    sessions.mkdir()
    projects.mkdir()
    monkeypatch.setattr("bterminal.ui.stats.claude._CLAUDE_SESSIONS_DIR",
                        str(sessions))
    monkeypatch.setattr("bterminal.ui.stats.claude._CLAUDE_PROJECTS_DIR",
                        str(projects))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    return sessions, projects


def _register(sessions, pid, session_id, cwd="/work/proj"):
    (sessions / f"{pid}.json").write_text(json.dumps({
        "pid": pid, "sessionId": session_id, "cwd": cwd, "kind": "interactive"}))


def _transcript(projects, session_id, output, project="/work/proj",
                model="claude-opus-5-5"):
    d = projects / reg.project_key(project)
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{session_id}.jsonl"
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({
            "timestamp": "2026-12-01T10:00:00Z",
            "message": {"id": f"m-{session_id}-{output}", "role": "assistant",
                        "model": model,
                        "usage": {"input_tokens": 1, "output_tokens": output}}})
            + "\n")
    return path


# ─── /proc i rejestr ────────────────────────────────────────────────────────

def test_parent_pid_and_depth(child):
    p = child()
    assert reg.parent_pid(p.pid) == os.getpid()
    assert reg.depth_below(p.pid, os.getpid()) == 1
    assert reg.depth_below(p.pid, p.pid) == 0
    assert reg.depth_below(os.getpid(), p.pid) is None


def test_find_session_only_in_tab_subtree(tmp_path, child):
    sessions = tmp_path / "s"
    sessions.mkdir()
    mine, other = child(), child()
    _register(sessions, mine.pid, "SID-MINE")
    _register(sessions, 1, "SID-INIT")              # poza poddrzewem
    _register(sessions, 999_999_999, "SID-DEAD")    # nie ma takiego procesu
    (sessions / "zly.json").write_text("{}")        # nazwa nie jest PID-em
    entry = reg.find_session_for_process(mine.pid, str(sessions))
    assert entry.session_id == "SID-MINE" and entry.depth == 0
    assert reg.find_session_for_process(other.pid, str(sessions)) is None
    # Z korzenia testu widać tylko sesję z jego poddrzewa.
    assert reg.find_session_for_process(os.getpid(), str(sessions)).session_id \
        == "SID-MINE"


def test_find_transcript_prefers_project_key_then_any(tmp_path):
    projects = tmp_path / "p"
    a = _transcript(projects, "S1", 5, project="/work/proj")
    assert reg.find_transcript("S1", str(projects), ["/work/proj"]) == str(a)
    # Agent zmienił katalog — plik i tak znajdziemy w innym projekcie.
    assert reg.find_transcript("S1", str(projects), ["/inny"]) == str(a)
    assert reg.find_transcript("BRAK", str(projects), ["/work/proj"]) is None


# ─── Czytnik paska ──────────────────────────────────────────────────────────

def test_reader_follows_clear_and_sums_tab_sessions(dirs, child):
    sessions, projects = dirs
    proc = child()
    _register(sessions, proc.pid, "S1")
    _transcript(projects, "S1", 100)
    reader = ClaudeStatsReader("/work/proj")
    reader.set_process_getter(lambda: proc.pid)
    assert reader.read_session_tokens().output == 100

    # /clear: rejestr wskazuje nową sesję, której plik jeszcze nie istnieje.
    _register(sessions, proc.pid, "S2")
    assert reader.read_session_tokens().output == 100
    # Pierwsza odpowiedź w nowej sesji — doliczona do zakładki.
    _transcript(projects, "S2", 7, model="claude-sonnet-5-5")
    s = reader.read_session_tokens()
    assert s.output == 107
    assert s.responses == 2
    assert s.model == "claude-sonnet-5-5"


def test_two_tabs_in_one_project_do_not_share_session(dirs, child):
    sessions, projects = dirs
    a, b = child(), child()
    _register(sessions, a.pid, "SA")
    _register(sessions, b.pid, "SB")
    _transcript(projects, "SA", 10)
    _transcript(projects, "SB", 2000)   # nowszy plik w tym samym katalogu
    ra, rb = ClaudeStatsReader("/work/proj"), ClaudeStatsReader("/work/proj")
    ra.set_process_getter(lambda: a.pid)
    rb.set_process_getter(lambda: b.pid)
    assert ra.read_session_tokens().output == 10
    assert rb.read_session_tokens().output == 2000


def test_fresh_session_without_file_shows_zero_not_foreign_file(dirs, child):
    sessions, projects = dirs
    proc = child()
    _transcript(projects, "STARA", 500)   # sesja sprzed startu zakładki
    _register(sessions, proc.pid, "NOWA")
    reader = ClaudeStatsReader("/work/proj")
    reader.set_process_getter(lambda: proc.pid)
    assert reader.read_session_tokens().output == 0


def test_after_process_exit_last_state_stays(dirs, child):
    sessions, projects = dirs
    proc = child()
    _register(sessions, proc.pid, "S1")
    _transcript(projects, "S1", 42)
    reader = ClaudeStatsReader("/work/proj")
    reader.set_process_getter(lambda: proc.pid)
    assert reader.read_session_tokens().output == 42
    (sessions / f"{proc.pid}.json").unlink()   # Claude Code sprząta przy wyjściu
    assert reader.read_session_tokens().output == 42


def test_without_registry_falls_back_to_newest_file(dirs):
    _sessions, projects = dirs
    _transcript(projects, "S1", 9)
    reader = ClaudeStatsReader("/work/proj")
    reader.set_process_getter(lambda: None)
    assert reader.read_session_tokens().output == 9
