"""The moderator: starts the agents, drives the rounds, collects the report
and gives the caller a summary of the consultation.

Flow:
  1. round 1 — independent assessment (everyone in parallel),
  2. rounds 2..N — cross-critique (ends early when everyone CONVERGED),
  3. the rapporteur's report (the next consultant steps in if it fails),
  4. dissenting opinions of the others,
  5. REPORT.md + TRANSCRIPT.md, agents told to finish.

Progress goes to stderr (one line per event), the final summary to stdout.
"""
from __future__ import annotations

import datetime as _dt
import os
import subprocess
import sys
import threading
import time

from . import prompts
from .bt import BTClient, BTError, connect
from .labels import Labels
from .providers import Consultant
from .store import Consultation, read_text, write_atomic

DEAD_AGENT_S = 90.0
AGENT_START_S = 45.0
AGENT_EXIT_S = 15.0
PROGRESS_EVERY_S = 60.0


def _now() -> str:
    return _dt.datetime.now().strftime("%H:%M:%S")


def _iso() -> str:
    return _dt.datetime.now().isoformat(timespec="seconds")


def _elapsed(seconds: float) -> str:
    seconds = int(round(seconds))
    if seconds < 60:
        return f"{seconds} s"
    m, s = divmod(seconds, 60)
    if m < 60:
        return f"{m} min {s:02d} s"
    h, m = divmod(m, 60)
    return f"{h} h {m:02d} min"


def _num(n: int) -> str:
    return f"{int(n):,}".replace(",", " ")


# A tab is started by BTerminal and would inherit BTerminal's environment, which
# may differ from the caller's (another PATH → another codex/claude, another
# account). These variables follow the caller into the tab.
_PASSED_ENV = ("PATH", "HOME", "CODEX_HOME", "CLAUDE_CONFIG_DIR", "OPENAI_BASE_URL", "LANG", "LC_ALL")


def _tab_env() -> dict[str, str]:
    names = list(_PASSED_ENV) + [n.strip() for n in os.environ.get("BT_COUNCIL_PASS_ENV", "").split(",")
                                 if n.strip()]
    env = {"PYTHONUNBUFFERED": "1"}
    env.update({n: os.environ[n] for n in names if n in os.environ})
    return env


class Moderator:
    def __init__(self, cons: Consultation, agent_argv: list[str], log=None):
        self.cons = cons
        self.agent_argv = list(agent_argv)
        self.log = log or sys.stderr
        self.L = Labels(cons.state().get("lang", ""))
        self.bt: BTClient | None = None
        self.tabs: dict[str, str] = {}          # slug → tab_id
        self.procs: dict[str, subprocess.Popen] = {}
        self.turns: dict[str, int] = {}         # slug → last turn number
        self._beat_stop = threading.Event()

    def info(self, text: str) -> None:
        print(f"[council {_now()}] {text}", file=self.log, flush=True)

    def _heartbeat(self) -> None:
        while not self._beat_stop.is_set():
            try:
                self.cons.beat()
            except OSError:
                pass
            self._beat_stop.wait(5.0)

    # ─── agents ─────────────────────────────────────────────────────────
    def start_agents(self, tabs: bool) -> None:
        L = self.L
        state = self.cons.state()
        consultants = self.cons.consultants()
        reason = L["no_tabs_flag"]
        if tabs:
            self.bt, reason = connect()
        if self.bt:
            for c in consultants:
                try:
                    reply = self.bt.open_tab(L["group"], self._title(c, L["tab_start"]),
                                             self.agent_argv + [self.cons.path, c.slug], self.cons.path,
                                             env=_tab_env())
                    self.tabs[c.slug] = str(reply.get("tab_id") or "")
                except BTError as e:
                    self.info(L("tab_failed_open", name=c.name, error=e))
                    self._headless(c)
            state["mode"] = "tabs"
            self.info(L("tabs_mode", group=L["group"]))
        else:
            for c in consultants:
                self._headless(c)
            state["mode"] = "headless"
            state["mode_reason"] = reason
            self.info(L("headless_mode", reason=reason))
            self.info(L("headless_watch", path=self.cons.cp("<slug>", "terminal.log")))
        state["tabs"] = dict(self.tabs)
        self.cons.save_state(state)
        self._await_start(consultants)

    def _headless(self, c: Consultant) -> None:
        env = dict(os.environ, PYTHONUNBUFFERED="1")
        os.makedirs(self.cons.cp(c.slug), exist_ok=True)
        with open(self.cons.cp(c.slug, "agent-errors.log"), "a", encoding="utf-8") as errors:
            self.procs[c.slug] = subprocess.Popen(
                self.agent_argv + [self.cons.path, c.slug], cwd=self.cons.path, env=env,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=errors, start_new_session=True)

    def _await_start(self, consultants: list[Consultant]) -> None:
        deadline = time.monotonic() + AGENT_START_S
        missing = list(consultants)
        while missing and time.monotonic() < deadline:
            missing = [c for c in missing if self.cons.beat_age(c.slug) is None]
            if missing:
                time.sleep(0.5)
        retry = []
        for c in missing:
            if c.slug in self.procs:
                raise RuntimeError(f"agent “{c.name}” did not start — see {self.cons.cp(c.slug, 'agent-errors.log')}")
            self.info(self.L("tab_silent", name=c.name))
            self.tabs.pop(c.slug, None)
            self._headless(c)
            retry.append(c)
        if retry:
            self._await_start(retry)

    def _title(self, c: Consultant, state: str) -> str:
        return f"{c.name} · {state}"

    def set_title(self, c: Consultant, state: str) -> None:
        tab = self.tabs.get(c.slug)
        if self.bt and tab:
            try:
                self.bt.set_title(tab, self._title(c, state))
            except BTError:
                pass

    # ─── one step: a turn of the chosen consultants, in parallel ───────
    def step(self, stage: str, title: str, short: str, prompts_by_slug: dict[str, str],
             images: list[str] | None = None) -> dict[str, tuple[dict, str]]:
        L = self.L
        limit_s = int(self.cons.state().get("turn_limit_min", 45)) * 60
        everyone = {c.slug: c for c in self.cons.consultants()}
        turns: dict[str, int] = {}
        for slug, text in prompts_by_slug.items():
            n = self.turns.get(slug, 0) + 1
            self.turns[slug] = turns[slug] = n
            self.cons.order(slug, n, stage, title, text, images=images if n == 1 else None, limit_s=limit_s)
            self.set_title(everyone[slug], L("tab_working", step=short))
        state = self.cons.state()
        state.setdefault("steps", []).append({"stage": stage, "title": title, "turns": turns, "start": _iso()})
        self.cons.save_state(state)
        names = ", ".join(everyone[s].name for s in turns)
        self.info(f"{title}: " + L("is_working" if len(turns) == 1 else "are_working", names=names))
        results: dict[str, tuple[dict, str]] = {}
        start = last_progress = time.monotonic()
        while len(results) < len(turns):
            if self.cons.stopped():
                raise KeyboardInterrupt("STOP")
            for slug, n in turns.items():
                if slug in results:
                    continue
                c = everyone[slug]
                meta, text = self.cons.answer(slug, n)
                if meta is not None:
                    results[slug] = (meta, text)
                    if meta.get("status") == "ok":
                        usage = meta.get("usage") or {}
                        self.info(f"{title}: " + L("done_line", name=c.name, elapsed=_elapsed(meta.get("seconds", 0)),
                                                   tokens=_num(usage.get("tokens_out", 0)), tag="",
                                                   summary=prompts.summary(text, 160)))
                        self.set_title(c, L("tab_done", step=short))
                    else:
                        self.info(f"{title}: " + L("failed_line", name=c.name, error=meta.get("error")))
                        self.set_title(c, L("tab_failed", step=short))
                    continue
                age = self.cons.beat_age(slug)
                if age is not None and age > DEAD_AGENT_S:
                    error = L("err_dead", seconds=int(age))
                    self.cons.save_answer(slug, n, L("no_answer", error=error), {
                        "status": "error", "error": error, "usage": {},
                        "seconds": round(time.monotonic() - start, 1)})
            now = time.monotonic()
            if now - last_progress >= PROGRESS_EVERY_S and len(results) < len(turns):
                last_progress = now
                waiting = ", ".join(everyone[s].name for s in turns if s not in results)
                self.info(f"{title}: " + L("still_working", names=waiting, elapsed=_elapsed(now - start)))
            time.sleep(1.0)
        self._append_transcript(title, [(everyone[s], results[s]) for s in turns])
        return results

    def _append_transcript(self, title: str, entries: list[tuple[Consultant, tuple[dict, str]]]) -> None:
        L = self.L
        path = self.cons.p("TRANSCRIPT.md")
        old = read_text(path).rstrip()
        parts = [old] if old else [f"# {L('tr_header', title=self.cons.state().get('title', ''))}"]
        parts += ["", f"## {title}", ""]
        for c, (meta, text) in entries:
            usage = meta.get("usage") or {}
            info = f"{_elapsed(meta.get('seconds', 0))}, out {_num(usage.get('tokens_out', 0))} tok."
            if meta.get("status") != "ok":
                info += " — " + L("tr_error", error=meta.get("error"))
            effort = f", {c.effort}" if c.effort else ""
            parts += [f"### {c.name} ({c.provider}: {c.model}{effort}) — {info}", "", text.strip(), ""]
        write_atomic(path, "\n".join(parts).rstrip() + "\n")

    # ─── the whole consultation ─────────────────────────────────────────
    def run(self, tabs: bool = True) -> int:
        threading.Thread(target=self._heartbeat, daemon=True).start()
        self.cons.update_state(status="running", started=_iso())
        try:
            self.start_agents(tabs)
            code = self._rounds()
        except KeyboardInterrupt:
            self.info(self.L["stopped"])
            self.cons.update_state(status="stopped")
            code = 130
        except Exception as e:  # noqa: BLE001 — record it and give a readable error
            self.info(self.L("moderator_error", error=e))
            self.cons.update_state(status="failed", error=str(e))
            code = 1
        finally:
            self.finish_agents()
            self._beat_stop.set()
            self.cons.update_state(finished=_iso())
        return code

    def _rounds(self) -> int:
        L = self.L
        state = self.cons.state()
        everyone = self.cons.consultants()
        rounds = max(1, int(state.get("rounds", 2)))
        # 1. independent assessment
        results = self.step("assess", L["step_assess"], "R1",
                            {c.slug: prompts.assess(c, everyone, self.cons.path, L) for c in everyone},
                            images=list(state.get("images") or []))
        latest = {s: t for s, (m, t) in results.items() if m.get("status") == "ok"}
        if not latest:
            raise RuntimeError("no consultant delivered an assessment in round 1")
        # 2. cross-critique
        for n in range(2, rounds + 1):
            active = [c for c in everyone if c.slug in latest]
            if len(active) < 2:
                self.info(L["too_few"])
                break
            positions = [(c, latest[c.slug]) for c in active]
            results = self.step("critique", L("step_critique", n=n), f"R{n}",
                                {c.slug: prompts.critique(c, n, positions, L) for c in active})
            for s, (m, t) in results.items():
                if m.get("status") == "ok":
                    latest[s] = t
            votes = [prompts.position(t) for s, (m, t) in results.items() if m.get("status") == "ok"]
            if votes and all(v == "CONVERGED" for v in votes) and n < rounds:
                self.info(L("converged_early", n=n))
                break
        # 3. the rapporteur's report
        queue = sorted([c for c in everyone if c.slug in latest],
                       key=lambda c: 0 if c.slug == state.get("rapporteur") else 1)
        draft, rapporteur = "", None
        for c in queue:
            positions = [(x, latest[x.slug]) for x in everyone if x.slug in latest]
            results = self.step("report", L("step_report", name=c.name), L["short_report"],
                                {c.slug: prompts.report(c, state.get("title", ""), positions, L)})
            meta, text = results[c.slug]
            if meta.get("status") == "ok" and text.strip():
                draft, rapporteur = text.strip(), c
                break
            self.info(L("rapporteur_failed", name=c.name))
        if not rapporteur:
            raise RuntimeError("nobody wrote the report — the positions are in TRANSCRIPT.md")
        write_atomic(self.cons.p("REPORT-DRAFT.md"), draft + "\n")
        # 4. dissenting opinions
        others = [c for c in everyone if c.slug in latest and c.slug != rapporteur.slug]
        dissent: dict[str, tuple[dict, str]] = {}
        if others:
            dissent = self.step("dissent", L["step_dissent"], L["short_dissent"],
                                {c.slug: prompts.dissent(c, rapporteur, draft, L) for c in others})
        # 5. final report
        write_atomic(self.cons.p("REPORT.md"), self._final_report(draft, rapporteur, dissent))
        self.cons.update_state(status="finished", rapporteur_actual=rapporteur.slug)
        self.info(L("report_at", path=self.cons.p("REPORT.md")))
        return 0

    def _final_report(self, draft: str, rapporteur: Consultant, dissent: dict[str, tuple[dict, str]]) -> str:
        L = self.L
        everyone = {c.slug: c for c in self.cons.consultants()}
        parts = [draft.rstrip(), "", f"## {L['rep_dissent']}", ""]
        if not dissent:
            parts += [L["rep_no_dissent"], ""]
        for slug, (meta, text) in dissent.items():
            c = everyone[slug]
            if meta.get("status") != "ok":
                parts += [f"### {c.name}", "", L("rep_no_remarks", error=meta.get("error")), ""]
                continue
            v = prompts.verdict(text)
            if v == "AGREE":
                parts += [f"### {c.name} — {L['rep_agree']}", "", prompts.summary(text, 600), ""]
            else:
                label = L["rep_objections"] if v == "OBJECTIONS" else L["rep_no_verdict"]
                parts += [f"### {c.name} — {label}", "", text.strip(), ""]
        parts += [f"## {L['rep_participants']}", "", participants_table(self.cons, L), "",
                  L("rep_footer", name=rapporteur.name, path=self.cons.path), ""]
        return "\n".join(parts)

    def finish_agents(self) -> None:
        for c in self.cons.consultants():
            try:
                self.cons.order(c.slug, self.turns.get(c.slug, 0) + 1, "end", "end", "", end=True)
            except OSError:
                pass
            self.set_title(c, self.L["tab_end"])
        for proc in self.procs.values():
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.terminate()
        # tab agents are not our children: wait for their exit stamps
        deadline = time.monotonic() + AGENT_EXIT_S
        pending = [slug for slug in self.tabs if self.cons.beat_age(slug) is not None]
        while pending and time.monotonic() < deadline:
            pending = [slug for slug in pending if not os.path.exists(self.cons.cp(slug, "exited"))]
            if pending:
                time.sleep(0.2)


# ─── summary (also for a consultation in progress) ──────────────────────────

def usage_totals(cons: Consultation) -> dict[str, dict]:
    totals = {}
    for c in cons.consultants():
        t = {"turns": 0, "seconds": 0.0, "in": 0, "cached": 0, "out": 0}
        n = 1
        while cons.turn_order(c.slug, n) is not None:
            meta, _ = cons.answer(c.slug, n)
            if meta is not None:
                usage = meta.get("usage") or {}
                t["turns"] += 1
                t["seconds"] += float(meta.get("seconds") or 0)
                t["in"] += int(usage.get("tokens_in") or 0)
                t["cached"] += int(usage.get("tokens_cached") or 0)
                t["out"] += int(usage.get("tokens_out") or 0)
            n += 1
        totals[c.slug] = t
    return totals


def participants_table(cons: Consultation, L: Labels) -> str:
    rows = [L["rep_table_head"], "|---|---|---:|---:|---:|---:|"]
    totals = usage_totals(cons)
    for c in cons.consultants():
        t = totals[c.slug]
        effort = f" ({c.effort})" if c.effort else ""
        rows.append(f"| {c.name} | {c.provider}: {c.model}{effort} | {t['turns']} | {_elapsed(t['seconds'])} "
                    f"| {_num(t['in'])} ({_num(t['cached'])}) | {_num(t['out'])} |")
    return "\n".join(rows)


def describe(c: Consultant, L: Labels) -> str:
    effort = f", {L('effort', effort=c.effort)}" if c.effort else ""
    return f"{c.name} ({c.provider}: {c.model}{effort})"


def summary(cons: Consultation) -> str:
    state = cons.state()
    L = Labels(state.get("lang", ""))
    everyone = {c.slug: c for c in cons.consultants()}
    rapporteur = everyone.get(state.get("rapporteur_actual") or state.get("rapporteur") or "")
    lines = [L("sum_header", title=state.get("title", cons.id)),
             L("sum_dir", path=cons.path),
             L("sum_participants", list="; ".join(describe(c, L) for c in everyone.values()))]
    if rapporteur:
        lines.append(L("sum_rapporteur", name=rapporteur.name))
    if state.get("mode") == "tabs":
        lines.append(L("sum_mode_tabs", group=L["group"]))
    elif state.get("mode") == "headless":
        lines.append(L("sum_mode_headless", reason=state.get("mode_reason", "")))
    try:
        status = L[f"status_{state.get('status', 'prepared')}"]
    except KeyError:
        status = str(state.get("status", "?"))
    lines.append(L("sum_status", status=status) + (f" — {state['error']}" if state.get("error") else ""))
    for step in state.get("steps", []):
        lines += ["", step.get("title", step.get("stage", ""))]
        for slug, n in (step.get("turns") or {}).items():
            c = everyone.get(slug)
            name = c.name if c else slug
            meta, text = cons.answer(slug, int(n))
            if meta is None:
                lines.append("  " + L("working_line", name=name))
            elif meta.get("status") != "ok":
                lines.append("  " + L("failed_line", name=name, error=meta.get("error")))
            else:
                usage = meta.get("usage") or {}
                markers = [m for m in (prompts.position(text), prompts.verdict(text)) if m]
                tag = f" [{', '.join(markers)}]" if markers else ""
                lines.append("  " + L("done_line", name=name, elapsed=_elapsed(meta.get("seconds", 0)),
                                      tokens=_num(usage.get("tokens_out", 0)), tag=tag,
                                      summary=prompts.summary(text)))
    report_path = cons.p("REPORT.md")
    if os.path.isfile(report_path):
        lines += ["", L("sum_report", path=report_path),
                  L("sum_report_summary", summary=prompts.summary(read_text(report_path), 600))]
    lines += ["", L("sum_transcript", path=cons.p("TRANSCRIPT.md"))]
    totals = usage_totals(cons)
    if totals:
        lines.append(L("sum_tokens", inp=_num(sum(t["in"] for t in totals.values())),
                       cache=_num(sum(t["cached"] for t in totals.values())),
                       out=_num(sum(t["out"] for t in totals.values())),
                       elapsed=_elapsed(sum(t["seconds"] for t in totals.values()))))
    return "\n".join(lines)
