"""Turn prompts (English, answers in the consultation language) and the
machine-readable markers read back from the answers.

Markers stay English in every language so the moderator can parse them:
  SUMMARY: <one sentence>
  POSITION: CONVERGED | DIVERGENT      (critique rounds)
  VERDICT: AGREE | OBJECTIONS          (dissent turn)
"""
from __future__ import annotations

import re

from .labels import Labels
from .providers import Consultant


def _intro(c: Consultant, everyone: list[Consultant], workdir: str, L: Labels) -> str:
    others = ", ".join(x.describe() for x in everyone if x.slug != c.slug) or "none"
    role = f"\nYour role: {c.role}" if c.role else ""
    return (
        f"You are the consultant “{c.name}” in a council — a consultation between several independent "
        f"AI agents. The other consultants: {others}.{role}\n"
        "You work READ-ONLY: read files and run only commands that change nothing. Do not create or "
        "modify files. The result of a turn is your last message — it goes to the consultation record "
        "and to the other consultants.\n"
        f"The task and the list of materials: TASK.md in the consultation directory {workdir} "
        "(your current directory).\n"
        f"Write everything in {L['language_name']}. Be concrete and back claims with evidence from the "
        "materials (file, screen, element, number). Keep the marker words (SUMMARY, POSITION, VERDICT) "
        "in English exactly as shown."
    )


def assess(c: Consultant, everyone: list[Consultant], workdir: str, L: Labels) -> str:
    return _intro(c, everyone, workdir, L) + f"""

ROUND 1 — INDEPENDENT ASSESSMENT.
Read TASK.md and the materials. Assess on your own — you do not know the others' views yet.
Answer in Markdown, exactly in this form:

SUMMARY: <one sentence — your main thesis>

## {L['h_assessment']}
<what works, what does not, and why>

## {L['h_proposals']}
<numbered list; for each: priority P1/P2/P3, the change, the rationale, where in the materials>

## {L['h_risks']}
<what the materials cannot settle, what to ask the owner>
"""


def critique(c: Consultant, round_no: int, positions: list[tuple[Consultant, str]], L: Labels) -> str:
    others = "\n\n".join(f"--- position of “{x.name}” (round {round_no - 1}) ---\n{text}"
                         for x, text in positions if x.slug != c.slug)
    return f"""ROUND {round_no} — CROSS-CRITIQUE.
Below are the latest positions of the other consultants. Respond to them on the merits: what you agree
with, what you do not and why (with evidence from the materials), what you missed and what they missed.
Change your mind where their arguments are better. Update your proposals.
Write in {L['language_name']}. Answer in Markdown, exactly in this form:

SUMMARY: <one sentence — your position after this round>
POSITION: CONVERGED or DIVERGENT
(CONVERGED = you see no significant dispute left that is worth further discussion)

## {L['h_agree']}
## {L['h_dispute']}
## {L['h_updated']}
<the full numbered list with priorities P1/P2/P3>

{others}
"""


def report(c: Consultant, title: str, positions: list[tuple[Consultant, str]], L: Labels) -> str:
    others = "\n\n".join(f"--- latest position of “{x.name}” ---\n{text}"
                         for x, text in positions if x.slug != c.slug)
    return f"""REPORT — YOU ARE THE RAPPORTEUR.
Write the joint report of the consultation from the whole discussion: you know your own positions from
this session, the latest positions of the others are below. The report must represent every consultant
fairly, not only you — for each recommendation state who supports it. Do not write files: return the
whole report as your answer. Write in {L['language_name']}, using exactly these headings.

# {L('r_title', title=title)}

SUMMARY: <two or three sentences for the owner>

## {L['r_findings']}
<3–6 points>

## {L['r_recommendations']}
{L['r_table']}
|---|---|---|---|---|

## {L['r_agreement']}
## {L['r_disputes']}
<for each: the positions of the sides, your assessment, what would settle it>

## {L['r_questions']}
## {L['r_order']}

{others}
"""


def dissent(c: Consultant, rapporteur: Consultant, draft: str, L: Labels) -> str:
    return f"""DISSENTING OPINION.
The rapporteur “{rapporteur.name}” drafted the joint report (below). Check whether it represents the
discussion and your position faithfully, whether it omits anything important and whether the
recommendations are right. Write in {L['language_name']}. Answer in Markdown, exactly in this form:

SUMMARY: <one sentence>
VERDICT: AGREE or OBJECTIONS

## {L['h_objections']}
<only with OBJECTIONS: what is inaccurate, what is missing, what you disagree with — concretely,
with recommendation numbers>

--- draft report ---
{draft}
"""


# ─── markers ────────────────────────────────────────────────────────────────

def _marker(text: str, name: str) -> str:
    m = re.search(rf"^[\s>*_#-]*{name}[\s*_]*:[\s*_]*(.+?)\s*$", text or "", re.M | re.I)
    return m.group(1).strip(" *_") if m else ""


def summary(text: str, limit: int = 240) -> str:
    s = _marker(text, "SUMMARY")
    if not s:
        for line in (text or "").splitlines():
            line = line.strip()
            if line and not line.startswith(("#", "|")):
                s = line
                break
    s = " ".join(s.split())
    return s if len(s) <= limit else s[: limit - 1] + "…"


def position(text: str) -> str:
    """CONVERGED / DIVERGENT / "" (no marker)."""
    s = _marker(text, "POSITION").upper()
    for value in ("DIVERGENT", "CONVERGED"):
        if s.startswith(value):
            return value
    return ""


def verdict(text: str) -> str:
    """AGREE / OBJECTIONS / "" (no marker)."""
    s = _marker(text, "VERDICT").upper()
    for value in ("OBJECTIONS", "AGREE"):
        if s.startswith(value):
            return value
    return ""
