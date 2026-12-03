"""The program running in one consultant's tab (or headless).

Waits for turns in `consultants/<slug>/queue/`, runs the local CLI (first
turn — new session, later turns — the same session resumed), shows the
progress readably in the terminal and in `terminal.log`, and stores the
answer and the turn metrics.

Exits on an `end` turn, on a STOP file, or when the moderator disappears
(its heartbeat is older than ORPHAN_AFTER_S).
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import textwrap
import threading
import time

from .labels import Labels
from .providers import EventReader, build_command
from .store import HEARTBEAT_EVERY_S, Consultation, write_atomic, read_text

POLL_S = 0.5
ORPHAN_AFTER_S = 180.0

_ANSI = re.compile(r"\033\[[0-9;]*m")
_STYLE = {"command": "2", "note": "2;3", "session": "2;3", "info": "2;3", "error": "1;31"}


class _Screen:
    """Prints to the terminal (coloured when it is a TTY) and to terminal.log (plain).

    `log_path=None` (replay) prints to the terminal only.
    """

    def __init__(self, log_path: str | None, L: Labels):
        self.L = L
        self.colours = sys.stdout.isatty()
        self.log = None
        if log_path:
            os.makedirs(os.path.dirname(log_path), exist_ok=True)
            self.log = open(log_path, "a", encoding="utf-8")

    def _line(self, text: str, style: str = "") -> None:
        try:
            print(f"\033[{style}m{text}\033[0m" if style and self.colours else text, flush=True)
        except (OSError, ValueError):
            pass
        if self.log:
            self.log.write(_ANSI.sub("", text) + "\n")
            self.log.flush()

    @staticmethod
    def _width() -> int:
        return max(40, min(120, shutil.get_terminal_size((100, 30)).columns - 2))

    def event(self, kind: str, text: str) -> None:
        if kind == "message":
            self._line("")
            self.prose(text)
            self._line("")
        elif kind == "command":
            self._line(f"$ {text}"[: self._width()], _STYLE[kind])
        elif kind == "session":
            self._line(f"· {self.L('agent_session', id=text)}", _STYLE[kind])
        elif kind == "error":
            self._line(f"✗ {text}", _STYLE[kind])
        elif kind in ("note", "info"):
            self._line(f"· {text}"[: self._width() + 40], _STYLE[kind])
        else:
            self._line(text)

    def prose(self, text: str) -> None:
        for para in text.splitlines():
            if not para.strip():
                self._line("")
                continue
            indent = " " * (len(para) - len(para.lstrip()))
            for chunk in textwrap.wrap(para, self._width(), subsequent_indent=indent,
                                       break_long_words=False, break_on_hyphens=False) or [""]:
                self._line(chunk)

    def header(self, text: str) -> None:
        bar = "═" * min(self._width(), max(20, len(text) + 4))
        self._line("")
        for line in (bar, f"  {text}", bar):
            self._line(line, "1;36")

    def outcome(self, text: str, ok: bool) -> None:
        self._line(text, "1;32" if ok else "1;31")


class _Heartbeat(threading.Thread):
    def __init__(self, cons: Consultation, slug: str):
        super().__init__(daemon=True)
        self.cons, self.slug = cons, slug
        self._stop = threading.Event()

    def run(self) -> None:
        while not self._stop.is_set():
            try:
                self.cons.beat(self.slug)
            except OSError:
                pass
            self._stop.wait(HEARTBEAT_EVERY_S)

    def stop(self) -> None:
        self._stop.set()


def _env(changes: dict) -> dict:
    env = os.environ.copy()
    for key, value in changes.items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = value
    return env


def run_turn(cons: Consultation, slug: str, n: int, order: dict, screen: _Screen) -> dict:
    """One agent turn. Returns the metrics stored next to the answer."""
    L = screen.L
    c = cons.consultant(slug)
    prompt = cons.turn_prompt(slug, n)
    session = read_text(cons.cp(slug, "session.txt")).strip()
    answer_file = cons.cp(slug, "log", f"{n:02d}.last.md")
    os.makedirs(os.path.dirname(answer_file), exist_ok=True)
    if os.path.exists(answer_file):
        os.remove(answer_file)
    argv, env_changes, new_session = build_command(c, cons.path, session, answer_file, order.get("images"),
                                                   cons.state().get("read_dirs"))
    reader = EventReader(c.provider)
    if new_session:
        reader.result.session = new_session
    start = time.monotonic()
    try:
        proc = subprocess.Popen(argv, cwd=cons.path, env=_env(env_changes), stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1)
    except FileNotFoundError:
        error = L("err_not_found", prog=argv[0])
        meta = {"status": "error", "error": error, "seconds": 0, "usage": {}, "exit": None, "session": session}
        screen.event("error", error)
        cons.save_answer(slug, n, L("no_answer", error=error), meta)
        return meta

    def _stderr() -> None:
        for line in proc.stderr:
            line = line.rstrip()
            if line and "Reading additional input from stdin" not in line:
                screen.event("note", line)

    err_thread = threading.Thread(target=_stderr, daemon=True)
    err_thread.start()
    try:
        proc.stdin.write(prompt)
        proc.stdin.close()
    except BrokenPipeError:
        pass

    limit = float(order.get("limit_s") or 2700)
    interrupted: list[str] = []
    finished = threading.Event()

    def _guard() -> None:
        while not finished.wait(1.0):
            if time.monotonic() - start > limit:
                interrupted.append(L("err_timeout", minutes=int(limit // 60)))
            elif cons.stopped():
                interrupted.append(L["agent_stop"])
            if interrupted:
                proc.kill()
                return

    threading.Thread(target=_guard, daemon=True).start()
    code: int | None = None
    with open(cons.cp(slug, "log", f"{n:02d}.jsonl"), "w", encoding="utf-8") as raw:
        try:
            for line in proc.stdout:
                raw.write(line)
                raw.flush()
                for kind, text in reader.feed(line):
                    screen.event(kind, text)
            code = proc.wait()
        finally:
            finished.set()
            err_thread.join(timeout=2)
    result = reader.finish(answer_file)
    if result.session:
        write_atomic(cons.cp(slug, "session.txt"), result.session + "\n")
    error = interrupted[0] if interrupted else result.error
    if code and not error:
        error = L("err_exit", prog=argv[0], code=code)
    if not result.answer and not error:
        error = L["err_no_answer"]
    meta = {
        "status": "ok" if result.answer and not interrupted and not code else "error",
        "error": error, "exit": code, "session": result.session,
        "seconds": round(time.monotonic() - start, 1), "usage": result.usage,
    }
    cons.save_answer(slug, n, result.answer or L("no_answer", error=error), meta)
    return meta


def _moderator_alive(cons: Consultation) -> bool:
    age = cons.beat_age()
    return age is None or age < ORPHAN_AFTER_S   # no stamp at all (tests) is not a reason to exit


def _num(n: int) -> str:
    return f"{int(n):,}".replace(",", " ")


def _outcome_line(meta: dict, L: Labels) -> str:
    ok = meta.get("status") == "ok"
    line = L("agent_done", seconds=f"{float(meta.get('seconds') or 0):.0f}") if ok else f"✗ {meta.get('error')}"
    usage = meta.get("usage") or {}
    if usage:
        line += L("agent_tokens", inp=_num(usage.get("tokens_in", 0)),
                  cache=_num(usage.get("tokens_cached", 0)), out=_num(usage.get("tokens_out", 0)))
    return line


def replay(path: str, slug: str) -> int:
    """Re-render a finished (or running) consultant's tab from the raw CLI events."""
    cons = Consultation(path)
    state = cons.state()
    L = Labels(state.get("lang", ""))
    c = cons.consultant(slug)
    screen = _Screen(None, L)
    head = L("agent_header", name=c.name, provider=c.provider, model=c.model)
    screen.header(head + (f" ({c.effort})" if c.effort else ""))
    screen.event("info", L("replay_note", when=_when(state)))
    screen.event("info", cons.path)
    n = 1
    while True:
        order = cons.turn_order(slug, n)
        if order is None:
            break
        if order.get("end"):
            screen.header(L("agent_end", name=c.name))
            break
        screen.header(f"{c.name} · {order.get('title') or order.get('stage')}")
        reader = EventReader(c.provider)
        raw = cons.cp(slug, "log", f"{n:02d}.jsonl")
        if os.path.isfile(raw):
            with open(raw, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    for kind, text in reader.feed(line):
                        screen.event(kind, text)
        meta, answer = cons.answer(slug, n)
        if meta is None:
            screen.event("info", L("working_line", name=c.name))
            break
        if not os.path.isfile(raw) and answer:
            screen.event("message", answer)
        screen.outcome(_outcome_line(meta, L), meta.get("status") == "ok")
        n += 1
    return 0


def show_report(path: str) -> int:
    """Print the final report (or the draft, or the transcript) of a consultation."""
    cons = Consultation(path)
    state = cons.state()
    L = Labels(state.get("lang", ""))
    screen = _Screen(None, L)
    screen.header(f"{L['tab_report']} · {state.get('title', cons.id)}")
    screen.event("info", L("replay_note", when=_when(state)))
    for name in ("REPORT.md", "REPORT-DRAFT.md", "TRANSCRIPT.md"):
        if os.path.isfile(cons.p(name)):
            screen.event("info", cons.p(name))
            screen.prose(read_text(cons.p(name)))
            return 0
    screen.event("error", L["no_report"])
    return 1


def _when(state: dict) -> str:
    stamp = str(state.get("started") or state.get("created") or "")
    return stamp.replace("T", " ")[:16]


def main(path: str, slug: str) -> int:
    cons = Consultation(path)
    L = Labels(cons.state().get("lang", ""))
    c = cons.consultant(slug)
    screen = _Screen(cons.cp(slug, "terminal.log"), L)
    heartbeat = _Heartbeat(cons, slug)
    heartbeat.start()
    head = L("agent_header", name=c.name, provider=c.provider, model=c.model)
    screen.header(head + (f" ({c.effort})" if c.effort else ""))
    screen.event("info", cons.path)
    if c.role:
        screen.event("info", L("agent_role", role=c.role))
    n = 1
    try:
        while True:
            if cons.stopped():
                screen.event("info", L["agent_stop"])
                return 1
            order = cons.turn_order(slug, n)
            if order is None:
                if not _moderator_alive(cons):
                    screen.event("info", L["agent_orphan"])
                    return 1
                time.sleep(POLL_S)
                continue
            if order.get("end"):
                screen.header(L("agent_end", name=c.name))
                if os.path.isfile(cons.p("REPORT.md")):
                    screen.event("info", L("report_at", path=cons.p("REPORT.md")))
                return 0
            screen.header(f"{c.name} · {order.get('title') or order.get('stage')}")
            meta = run_turn(cons, slug, n, order, screen)
            screen.outcome(_outcome_line(meta, L), meta["status"] == "ok")
            screen.event("info", L["agent_waiting"])
            n += 1
    except KeyboardInterrupt:
        screen.event("info", L["agent_interrupted"])
        return 130
    finally:
        heartbeat.stop()
        try:
            write_atomic(cons.cp(slug, "exited"), f"{time.time():.1f}\n")
        except OSError:
            pass
