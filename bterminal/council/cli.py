"""`consult council …` (alias `consult konsylium`) — the command line."""
from __future__ import annotations

import argparse
import dataclasses
import datetime as _dt
import json
import os
import stat
import sys

from .bt import BTError, connect
from .labels import Labels, languages, resolve_lang
from .providers import CONSULT_CONFIG, Consultant, parse_consultant
from .runner import Moderator, _tab_env, summary
from .store import ROOT, Consultation, find, list_consultations, new_consultation, write_atomic

DEFAULT_CONSULTANTS = ["Codex=codex:gpt-6.2-astra:medium", "Claude=claude:opus"]

HELP = f"""consult council — multi-agent consultation on local AI CLIs  (alias: consult konsylium)

Every consultant is a separate agent (Codex CLI, Claude Code) in its own BTerminal tab
inside a dedicated tab group, with a session resumed between rounds. Flow: round 1
independent assessment → cross-critique rounds → rapporteur's report → dissenting
opinions. Progress on stderr, summary on stdout, everything kept on disk.

Usage:
  consult council [options] "problem"     run a consultation (until it ends)
  consult council status [ID]             summary, also of a running one (default: latest)
  consult council list                    saved consultations
  consult council show                    switch BTerminal to the consultation tab group
  consult council open [ID] [--show]      reopen a saved consultation in the tab group, replayed
                                          from its files (one tab per consultant + the report)
  consult council stop [ID]               stop a running consultation

Options:
  -c, --consultant "Name=provider:model[:effort]"   repeatable; providers:
        codex      Codex CLI (your ChatGPT account)
        claude     Claude Code CLI
        openrouter Codex CLI with an OpenRouter model (key from consult.json)
        effort: low|medium|high|xhigh|max
        default: consult.json → council.consultants, else {', '.join(DEFAULT_CONSULTANTS)}
  --role "Name=role description"    repeatable
  --rapporteur NAME                 who writes the report (default: the last consultant)
  -f, --file PATH                   material: a file or a directory (repeatable)
  -i, --image FILE                  an image shown to the consultants (repeatable)
  --title TEXT                      short title (default: start of the problem)
  --lang CODE                       language of the answers and the report: {', '.join(languages())}
                                    (default: consult.json → council.lang, else the locale)
  --rounds N                        discussion rounds incl. the assessment (default 2, max 6)
  --turn-limit MIN                  time limit of one agent turn (default 45)
  --no-tabs                         run the agents headless (watch terminal.log)
  --show                            switch BTerminal to the consultation group at start
  --root DIR                        where consultations are kept (default {ROOT})

Example:
  consult council -c "Codex=codex:gpt-6.2-astra:medium" -c "Astra=codex:gpt-6.2-astra:xhigh" \\
      --rapporteur Astra --lang pl -f mockup/ -f NOTES.md -i screen.png "How to improve the view?"
"""


def _config() -> dict:
    try:
        with open(CONSULT_CONFIG, encoding="utf-8") as fh:
            section = json.load(fh).get("council")
        return section if isinstance(section, dict) else {}
    except (OSError, ValueError, AttributeError):
        return {}


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="consult council", add_help=False, allow_abbrev=False)
    p.add_argument("-h", "--help", action="store_true")
    p.add_argument("-c", "--consultant", action="append", default=[])
    p.add_argument("--role", action="append", default=[])
    p.add_argument("--rapporteur", default="")
    p.add_argument("-f", "--file", action="append", default=[])
    p.add_argument("-i", "--image", action="append", default=[])
    p.add_argument("--title", default="")
    p.add_argument("--lang", default="")
    p.add_argument("--rounds", type=int, default=None)
    p.add_argument("--turn-limit", type=int, default=None)
    p.add_argument("--no-tabs", action="store_true")
    p.add_argument("--show", action="store_true")
    p.add_argument("--root", default="")
    p.add_argument("problem", nargs="*")
    return p


def _fail(text: str) -> int:
    print(f"consult council: {text}", file=sys.stderr)
    return 2


def piped_stdin() -> str:
    """stdin only from a pipe or a file (`cat x | consult …`, `< file`).

    A terminal, a socket (AI agent shells) or /dev/null are skipped — reading
    them would block forever or yield nothing.
    """
    try:
        mode = os.fstat(sys.stdin.fileno()).st_mode
    except (OSError, ValueError, AttributeError):
        return ""
    if not (stat.S_ISFIFO(mode) or stat.S_ISREG(mode)):
        return ""
    return sys.stdin.read()


def _short_title(problem: str, limit: int = 70) -> str:
    text = " ".join(problem.split())
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0].rstrip(",.;:") + "…"


def _consultants(args, cfg: dict) -> list[Consultant]:
    consultants = [parse_consultant(s) for s in (args.consultant or cfg.get("consultants") or DEFAULT_CONSULTANTS)]
    if len(consultants) < 2:
        raise ValueError("a council needs at least two consultants")
    roles = dict(cfg.get("roles") or {})
    for r in args.role:
        if "=" not in r:
            raise ValueError(f"--role “{r}”: expected Name=description")
        name, text = r.split("=", 1)
        roles[name.strip()] = text.strip()
    known = {c.name for c in consultants}
    for name in roles:
        if name not in known:
            raise ValueError(f"--role: no consultant “{name}” (have: {', '.join(sorted(known))})")
    consultants = [dataclasses.replace(c, role=roles.get(c.name, c.role)) for c in consultants]
    slugs = [c.slug for c in consultants]
    if len(set(slugs)) != len(slugs):
        raise ValueError("consultant names must differ (also without diacritics)")
    return consultants


def _materials(cons: Consultation, paths: list[str], images: list[str]) -> tuple[list[dict], list[str], list[str]]:
    """Links in material/. Returns (listing, absolute_images, read_dirs)."""
    listing, images_abs, read_dirs = [], [], []
    taken: set[str] = set()

    def _link(target: str, subdir: str = "") -> str:
        name = os.path.basename(target.rstrip("/")) or "material"
        base, i = name, 2
        while os.path.join(subdir, name) in taken:
            name, i = f"{i}-{base}", i + 1
        taken.add(os.path.join(subdir, name))
        where = cons.p("material", subdir, name) if subdir else cons.p("material", name)
        os.makedirs(os.path.dirname(where), exist_ok=True)
        os.symlink(target, where)
        return os.path.relpath(where, cons.path)

    for path in paths:
        target = os.path.realpath(os.path.expanduser(path))
        if not os.path.exists(target):
            raise ValueError(f"material does not exist: {path}")
        kind = "directory" if os.path.isdir(target) else "file"
        listing.append({"where": _link(target), "source": target, "kind": kind,
                        "size": os.path.getsize(target) if kind == "file" else None})
        read_dirs.append(target if kind == "directory" else os.path.dirname(target))
    for path in images:
        target = os.path.realpath(os.path.expanduser(path))
        if not os.path.isfile(target):
            raise ValueError(f"image does not exist: {path}")
        listing.append({"where": _link(target, "images"), "source": target, "kind": "image",
                        "size": os.path.getsize(target)})
        images_abs.append(target)
        read_dirs.append(os.path.dirname(target))
    return listing, images_abs, sorted(set(read_dirs))


def _size(n: int | None) -> str:
    if n is None:
        return ""
    value = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return ""


def _task_md(title: str, problem: str, listing: list[dict], consultants: list[Consultant],
             rapporteur: Consultant, L: Labels) -> str:
    lines = [f"# Council task: {title}", "", f"Language of every answer and of the report: {L['language_name']}.",
             "", "## Problem", "", problem.strip(), "", "## Materials", ""]
    if not listing:
        lines.append("(no files — only the problem statement)")
    for m in listing:
        size = f", {_size(m['size'])}" if m.get("size") is not None else ""
        lines.append(f"- `{m['where']}` — {m['kind']}{size} (source: `{m['source']}`)")
    lines += ["", "## Consultants", ""]
    for c in consultants:
        extra = " — rapporteur" if c.slug == rapporteur.slug else ""
        role = f"; role: {c.role}" if c.role else ""
        lines.append(f"- {c.describe()}{extra}{role}")
    lines += ["", "## Rules", "",
              "- Read-only: do not create or change files (the materials included).",
              "- Every turn ends with an answer in the form given in that turn's instructions; the markers it "
              "asks for (SUMMARY, and in some turns POSITION or VERDICT) start a line and stay in English.",
              "- Base claims on the materials; when something is not in them, say so plainly.", ""]
    return "\n".join(lines)


def run(args, agent_argv: list[str]) -> int:
    cfg = _config()
    problem = " ".join(args.problem).strip()
    stdin_text = piped_stdin()
    if not problem:
        return _fail('no problem statement. Usage: consult council [options] "problem" (help: -h)')
    try:
        consultants = _consultants(args, cfg)
    except ValueError as e:
        return _fail(str(e))
    wanted = args.rapporteur or cfg.get("rapporteur") or consultants[-1].name
    rapporteur = next((c for c in consultants if wanted in (c.name, c.slug)), None)
    if not rapporteur:
        return _fail(f"--rapporteur: no consultant “{wanted}”")
    rounds = args.rounds if args.rounds is not None else int(cfg.get("rounds") or 2)
    if not 1 <= rounds <= 6:
        return _fail("--rounds: 1 to 6")
    turn_limit = args.turn_limit if args.turn_limit is not None else int(cfg.get("turn_limit_min") or 45)
    if not 1 <= turn_limit <= 240:
        return _fail("--turn-limit: 1 to 240 minutes")
    if args.lang and args.lang not in languages():
        return _fail(f"--lang: one of {', '.join(languages())}")
    lang = resolve_lang(args.lang or str(cfg.get("lang") or ""))
    L = Labels(lang)
    title = args.title.strip() or _short_title(problem)
    root = os.path.expanduser(args.root or cfg.get("root") or ROOT)
    cons = new_consultation(root, title)
    try:
        listing, images, read_dirs = _materials(cons, args.file, args.image)
    except (ValueError, OSError) as e:
        return _fail(str(e))
    if stdin_text.strip():
        write_atomic(cons.p("material", "stdin.txt"), stdin_text)
        listing.append({"where": "material/stdin.txt", "source": "standard input", "kind": "file",
                        "size": len(stdin_text.encode())})
    write_atomic(cons.p("TASK.md"), _task_md(title, problem, listing, consultants, rapporteur, L))
    cons.save_state({
        "title": title, "problem": problem, "status": "prepared", "created": _dt.datetime.now().isoformat(
            timespec="seconds"), "lang": lang, "consultants": [c.to_dict() for c in consultants],
        "rapporteur": rapporteur.slug, "rounds": rounds, "turn_limit_min": turn_limit, "images": images,
        "read_dirs": read_dirs, "materials": listing, "steps": [],
    })
    for c in consultants:
        os.makedirs(cons.cp(c.slug, "queue"), exist_ok=True)
        os.makedirs(cons.cp(c.slug, "answers"), exist_ok=True)
    moderator = Moderator(cons, agent_argv)
    moderator.info(L("consultation_dir", path=cons.path))
    if args.show and not args.no_tabs:
        client, _ = connect()
        if client:
            try:
                client.show_group(L["group"])
            except BTError:
                pass
    code = moderator.run(tabs=not args.no_tabs)
    print(summary(cons))
    return code


def _short_when(state: dict) -> str:
    stamp = str(state.get("started") or state.get("created") or "")
    if len(stamp) >= 16:
        return f"{stamp[8:10]}.{stamp[5:7]} {stamp[11:16]}"
    return stamp


def open_saved(cons: Consultation, agent_argv: list[str], show: bool) -> int:
    """Reopen a saved consultation in the tab group (replay from files, no model runs)."""
    state = cons.state()
    L = Labels(state.get("lang", ""))
    client, reason = connect()
    if not client:
        return _fail(f"cannot open tabs: {reason}")
    base = list(agent_argv[:-1])          # [python, consult, council]
    when = _short_when(state)
    tabs = [(f"{c.name} · {when}", base + ["_replay", cons.path, c.slug]) for c in cons.consultants()]
    tabs.append((f"{L['tab_report']} · {when}", base + ["_report", cons.path]))
    try:
        for title, argv in tabs:
            client.open_tab(L["group"], title, argv, cons.path, env=_tab_env())
        if show:
            client.show_group(L["group"])
    except BTError as e:
        return _fail(str(e))
    print(f"opened {len(tabs)} tabs in the group “{L['group']}”: {state.get('title', cons.id)}"
          + ("" if show else " (switch to it: consult council show)"))
    return 0


def _pick(root: str, ident: str | None) -> Consultation:
    if ident:
        return find(ident, root)
    everything = list_consultations(root)
    if not everything:
        raise KeyError(f"no consultations in {root}")
    return everything[-1]


def main(argv: list[str], agent_argv: list[str]) -> int:
    """argv without `consult council`; agent_argv — the command that starts an agent."""
    if argv[:1] == ["_agent"]:
        if len(argv) != 3:
            return _fail("_agent DIR SLUG")
        from .agent import main as agent_main
        return agent_main(argv[1], argv[2])
    if argv[:1] == ["_replay"]:
        if len(argv) != 3:
            return _fail("_replay DIR SLUG")
        from .agent import replay
        return replay(argv[1], argv[2])
    if argv[:1] == ["_report"]:
        if len(argv) != 2:
            return _fail("_report DIR")
        from .agent import show_report
        return show_report(argv[1])
    cfg = _config()
    root = os.path.expanduser(cfg.get("root") or ROOT)
    if argv[:1] in (["status"], ["stop"]):
        try:
            cons = _pick(root, argv[1] if len(argv) > 1 else None)
        except KeyError as e:
            return _fail(str(e))
        if argv[0] == "stop":
            write_atomic(cons.p("STOP"), _dt.datetime.now().isoformat(timespec="seconds") + "\n")
            print(f"STOP written: {cons.path} — the agents and the moderator finish within seconds")
            return 0
        print(summary(cons))
        return 0
    if argv[:1] == ["open"]:
        rest = [a for a in argv[1:] if a != "--show"]
        if len(rest) > 1 or any(a.startswith("-") for a in rest):
            return _fail("usage: consult council open [ID] [--show]")
        try:
            cons = _pick(root, rest[0] if rest else None)
        except KeyError as e:
            return _fail(str(e))
        return open_saved(cons, agent_argv, "--show" in argv[1:])
    if argv[:1] == ["list"]:
        for cons in list_consultations(root):
            state = cons.state()
            print(f"{cons.id}  [{state.get('status', '?')}]  {state.get('title', '')}")
        return 0
    if argv[:1] == ["show"]:
        client, reason = connect()
        if not client:
            return _fail(f"cannot switch the view: {reason}")
        try:
            client.show_group(Labels(resolve_lang(str(cfg.get("lang") or "")))["group"])
        except BTError as e:
            return _fail(str(e))
        return 0
    try:
        args = _parser().parse_intermixed_args(argv)
    except SystemExit as e:
        return int(e.code or 2)
    if args.help or not argv:
        print(HELP)
        return 0
    return run(args, agent_argv)
