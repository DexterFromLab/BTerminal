"""One consultation directory and the file protocol moderator ↔ agent.

    <dir>/
      state.json                  consultants, rapporteur, rounds, mode, tabs, status, steps
      TASK.md                     problem + list of materials (read by the consultants)
      material/                   links to the files and directories from -f / -i
      consultants/<slug>/
        queue/NN.json, NN.md      turn order (moderator writes, agent reads)
        answers/NN.md, NN.json    answer and turn metrics (agent writes)
        log/NN.jsonl              raw CLI events
        session.txt               agent session id (resume)
        heartbeat                 agent liveness stamp (every few seconds)
        terminal.log              what the tab shows, without colours
        exited                    stamp written when the agent program ends
      moderator-heartbeat         moderator liveness stamp
      TRANSCRIPT.md               the whole discussion
      REPORT.md                   final report
      STOP                        presence = stop now

Files are written atomically (tmp + rename) so the other side never reads half.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import time

from .providers import Consultant, _slugify

ROOT = os.path.expanduser("~/.local/share/bterminal/council")
HEARTBEAT_EVERY_S = 5.0
MODERATOR_HEARTBEAT = "moderator-heartbeat"


def write_atomic(path: str, content: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(content)
    os.replace(tmp, path)


def write_json(path: str, data) -> None:
    write_atomic(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def read_json(path: str, default=None):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def read_text(path: str, default: str = "") -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return default


def stamp_age(path: str) -> float | None:
    try:
        return max(0.0, time.time() - float(read_text(path).strip()))
    except ValueError:
        return None


class Consultation:
    def __init__(self, path: str):
        self.path = os.path.abspath(path)

    @property
    def id(self) -> str:
        return os.path.basename(self.path)

    def p(self, *parts: str) -> str:
        return os.path.join(self.path, *parts)

    def cp(self, slug: str, *parts: str) -> str:
        return self.p("consultants", slug, *parts)

    # ─── state ──────────────────────────────────────────────────────────
    def state(self) -> dict:
        return read_json(self.p("state.json"), {}) or {}

    def save_state(self, state: dict) -> None:
        write_json(self.p("state.json"), state)

    def update_state(self, **changes) -> dict:
        state = self.state()
        state.update(changes)
        self.save_state(state)
        return state

    def consultants(self) -> list[Consultant]:
        return [Consultant.from_dict(d) for d in self.state().get("consultants", [])]

    def consultant(self, slug: str) -> Consultant:
        for c in self.consultants():
            if c.slug == slug:
                return c
        raise KeyError(f"no consultant “{slug}” in {self.path}")

    # ─── turns ──────────────────────────────────────────────────────────
    def order(self, slug: str, n: int, stage: str, title: str, text: str,
              images: list[str] | None = None, limit_s: int = 2700, end: bool = False) -> None:
        nn = f"{n:02d}"
        if not end:
            write_atomic(self.cp(slug, "queue", f"{nn}.md"), text)
        write_json(self.cp(slug, "queue", f"{nn}.json"), {
            "n": n, "stage": stage, "title": title, "images": list(images or []),
            "limit_s": int(limit_s), "end": bool(end),
            "ordered": _dt.datetime.now().isoformat(timespec="seconds"),
        })

    def turn_order(self, slug: str, n: int) -> dict | None:
        return read_json(self.cp(slug, "queue", f"{n:02d}.json"))

    def turn_prompt(self, slug: str, n: int) -> str:
        return read_text(self.cp(slug, "queue", f"{n:02d}.md"))

    def answer(self, slug: str, n: int) -> tuple[dict | None, str]:
        meta = read_json(self.cp(slug, "answers", f"{n:02d}.json"))
        if meta is None:
            return None, ""
        return meta, read_text(self.cp(slug, "answers", f"{n:02d}.md")).strip()

    def save_answer(self, slug: str, n: int, text: str, meta: dict) -> None:
        write_atomic(self.cp(slug, "answers", f"{n:02d}.md"), text.rstrip() + "\n")
        write_json(self.cp(slug, "answers", f"{n:02d}.json"), meta)

    # ─── liveness ───────────────────────────────────────────────────────
    def beat(self, slug: str | None = None) -> None:
        path = self.cp(slug, "heartbeat") if slug else self.p(MODERATOR_HEARTBEAT)
        write_atomic(path, f"{time.time():.1f}\n")

    def beat_age(self, slug: str | None = None) -> float | None:
        return stamp_age(self.cp(slug, "heartbeat") if slug else self.p(MODERATOR_HEARTBEAT))

    def stopped(self) -> bool:
        return os.path.exists(self.p("STOP"))


def new_consultation(root: str, title: str) -> Consultation:
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M")
    base = os.path.join(root, f"{stamp}-{_slugify(title, fallback='consultation')}")
    path, i = base, 2
    while os.path.exists(path):
        path, i = f"{base}-{i}", i + 1
    os.makedirs(os.path.join(path, "material"), exist_ok=True)
    return Consultation(path)


def list_consultations(root: str = ROOT) -> list[Consultation]:
    if not os.path.isdir(root):
        return []
    return [Consultation(os.path.join(root, name)) for name in sorted(os.listdir(root))
            if os.path.isfile(os.path.join(root, name, "state.json"))]


def find(ident: str, root: str = ROOT) -> Consultation:
    """A full path, a directory name or an unambiguous part of the name."""
    if os.path.isfile(os.path.join(ident, "state.json")):
        return Consultation(ident)
    matches = [c for c in list_consultations(root) if ident in c.id]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise KeyError(f"no consultation “{ident}” in {root}")
    raise KeyError(f"“{ident}” matches {len(matches)} consultations: " + ", ".join(c.id for c in matches[:5]))
