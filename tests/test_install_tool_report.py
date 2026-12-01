"""Podsumowanie [SUMMARY] instalatora zawiera Claude / Copilot / Codex.

Błąd: TOOL_REPORT była zerowana (`TOOL_REPORT=()`) dopiero w fazie [3/7],
już PO dopisaniu wpisów o CLI AI w fazach [2/7]–[2.6/7] — podsumowanie
nigdy nie pokazywało, czy Claude Code / Copilot / Codex są zainstalowane.
Testy nie uruchamiają install.sh — sprawdzają kolejność w skrypcie i
wywołują samą funkcję emit_tool_summary w bashu.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

INSTALL_SH = Path(__file__).resolve().parent.parent / "install.sh"


def _text() -> str:
    return INSTALL_SH.read_text(encoding="utf-8")


def _code_lines(text: str) -> list[tuple[int, str]]:
    return [(i, line) for i, line in enumerate(text.splitlines(), 1)
            if not line.lstrip().startswith("#")]


def test_tool_report_initialised_once_before_first_entry():
    lines = _code_lines(_text())
    resets = [i for i, l in lines if re.match(r"^\s*TOOL_REPORT=\(\)\s*$", l)]
    appends = [i for i, l in lines if "TOOL_REPORT+=" in l]
    assert len(resets) == 1, f"TOOL_REPORT=() w liniach {resets}"
    assert appends and resets[0] < min(appends)


def test_ai_clis_reported_in_ai_tier():
    text = _text()
    for name, label in (("claude", "Claude Code CLI"),
                        ("copilot", "GitHub Copilot CLI"),
                        ("codex", "OpenAI Codex CLI")):
        for status in ("ok", "missing"):
            assert f'TOOL_REPORT+=("{status}|{name}|ai|{label}")' in text


def test_emit_tool_summary_prints_ai_providers_section():
    m = re.search(r"^emit_tool_summary\(\) \{.*?^\}", _text(), re.S | re.M)
    assert m, "brak emit_tool_summary"
    script = m.group(0) + '''
TOOL_REPORT=("ok|git|required|git" "missing|claude|ai|Claude Code CLI"
             "ok|copilot|ai|GitHub Copilot CLI" "ok|meld|auto|meld")
emit_tool_summary
'''
    out = subprocess.run(["bash", "-c", script], capture_output=True,
                         text=True, timeout=10, check=True).stdout
    out = re.sub(r"\x1b\[[0-9;]*m", "", out)
    assert out.index("Required:") < out.index("Auto-install (apt):") \
        < out.index("AI Providers:")
    ai = out[out.index("AI Providers:"):]
    assert "✗ Claude Code CLI" in ai
    assert "✓ GitHub Copilot CLI" in ai


def test_svg_loader_checked_as_optional():
    """Loga providerów to SVG — bez librsvg2-common GdkPixbuf ich nie
    wczyta (BT pokazuje wtedy emoji). Instalator sprawdza loader i przy
    braku ostrzega (warn), nie przerywa instalacji (fail)."""
    import json
    text = _text()
    block = text[text.index("_SVG_CHECK="):]
    block = block[:block.index("\nfi\n") + 4]
    assert "apt_install librsvg2-common" in block
    assert "warn " in block and "fail " not in block
    deps = json.loads((INSTALL_SH.parent / "defaults" / "dependencies.json")
                      .read_text(encoding="utf-8"))
    entry = deps["gtk_bindings"]["librsvg"]
    assert entry["apt_package"] == "librsvg2-common"
    assert entry["required"] is False
