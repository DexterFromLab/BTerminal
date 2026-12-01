"""Updater post-update CLI validation pin (regression for
2026-05-08 stub-binary bug).

The bug: updater calls `install.sh --no-sudo`. Pre-fix, install.sh
in --no-sudo mode silently skipped Claude/Copilot when not yet
present, AND when present, used `[[ -x ]]` to detect "existing"
binaries — both of which left a stub claude.exe undetected.

The fix:
  1. install.sh now uses `find_claude_bin_loose` to also pick up
     stubs without +x bit, then runs validate_npm_cli on them.
  2. install.sh's structured install.log records [VALIDATE]
     entries that tools/test_update_vm.sh phase 6 grep-asserts.

These tests pin: (a) updater still calls `install.sh --no-sudo`,
(b) install.sh in `--no-sudo` runs the validator on existing
binaries (so updater inherits the stub-detection fix),
(c) tools/test_update_vm.sh has a phase 6 covering this.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parent.parent
UPDATER = REPO_ROOT / "bterminal" / "updater.py"
INSTALL_SH = REPO_ROOT / "install.sh"
UPDATE_VM_RUNNER = REPO_ROOT / "tools" / "test_update_vm.sh"


# ─── Updater calls install.sh --no-sudo ────────────────────────────


def test_updater_invokes_install_sh_with_no_sudo():
    """Pin: updater's _run() spawns `install.sh --no-sudo`. If
    this changes, the validation chain assumed by phase 6 below
    needs re-evaluation."""
    src = UPDATER.read_text()
    assert '"install.sh"' in src or "'install.sh'" in src
    assert "--no-sudo" in src


def test_updater_pipes_install_sh_output_to_dialog():
    """Pin: updater streams install.sh stdout into the GTK
    dialog so the user sees [VALIDATE] entries live, not just
    after the fact."""
    src = UPDATER.read_text()
    assert "subprocess.Popen" in src
    assert "stdout=subprocess.PIPE" in src
    assert "_append_line" in src


def test_updater_handles_install_sh_nonzero_exit():
    """Pin: updater treats install.sh exit != 0 as failure
    surface, with rollback marker recognition."""
    src = UPDATER.read_text()
    assert "proc.returncode" in src
    assert "BTERMINAL_ROLLBACK_OK" in src


# ─── install.sh --no-sudo path validates existing binaries ────────


def _claude_phase_code() -> str:
    """Kod fazy [2/7] (Claude Code) bez linii komentarzy."""
    src = INSTALL_SH.read_text()
    start = src.index('echo "[2/7] Checking Claude Code..."')
    end = src.index("# ─── [2.5/7]", start)
    return "\n".join(line for line in src[start:end].splitlines()
                     if not line.lstrip().startswith("#"))


def test_install_sh_no_sudo_still_runs_validate_for_existing():
    """Pin: even with --no-sudo, when an EXISTING_CLAUDE binary
    is found (loose or strict), validate_npm_cli runs. This is
    the path the updater hits.

    Dawny bramkowy `elif [[ "$NO_SUDO" == true ]]` zniknął z fazy Claude
    (npm instaluje do ~/.npm-global, sudo niepotrzebne) — walidacja nie
    może więc zależeć od NO_SUDO w ogóle."""
    phase = _claude_phase_code()
    assert 'validate_npm_cli "$EXISTING_CLAUDE"' in phase
    assert "NO_SUDO" not in phase, (
        "Claude phase must not branch on --no-sudo — the updater's "
        "--no-sudo run would skip validation/installation again."
    )


def test_install_sh_no_sudo_never_blocks_npm_cli_install():
    """Pin: a missing Claude binary is installed via npm (user prefix)
    regardless of --no-sudo — `--no-sudo` only means "no apt"."""
    phase = _claude_phase_code()
    assert 'if [[ -n "$EXISTING_CLAUDE" ]]; then' in phase
    assert 'if [[ "$CLAUDE_NEEDS_INSTALL" == true ]]; then' in phase
    install_block = phase[phase.index('if [[ "$CLAUDE_NEEDS_INSTALL" == true ]]'):]
    assert "npm install -g @anthropic-ai/claude-code" in install_block


# ─── tools/test_update_vm.sh phase 6 ───────────────────────────────


def test_update_vm_runner_has_phase_6():
    """Pin: tools/test_update_vm.sh has a phase 6 that runs
    install.sh --no-sudo against a pre-seeded existing binary
    and asserts [VALIDATE] in install.log."""
    text = UPDATE_VM_RUNNER.read_text()
    assert "Phase 6" in text or "phase 6" in text
    # Phase 6 must include the [VALIDATE] grep assertion
    assert "VALIDATE\\] Claude Code: OK" in text or \
        "[VALIDATE] Claude Code: OK" in text


def test_update_vm_runner_phase_6_pre_seeds_working_binary():
    """Pin: phase 6 pre-seeds a known-working claude binary so
    we can prove update doesn't degrade it."""
    text = UPDATE_VM_RUNNER.read_text()
    # The pre-seed step creates a +x mock claude with known version
    phase6_idx = text.find("phase6_setup")
    assert phase6_idx > 0
    phase6_block = text[phase6_idx:phase6_idx + 2000]
    assert "chmod +x" in phase6_block
    assert "9.9.9-pre-update" in phase6_block


def test_update_vm_runner_phase_6_asserts_binary_preserved():
    """Pin: phase 6 explicitly checks claude --version still
    works AFTER update. Without this, a regression that breaks
    the updater could pass phase 6 just because [VALIDATE]
    happened (but binary was downgraded)."""
    text = UPDATE_VM_RUNNER.read_text()
    phase6_idx = text.find("phase6_preserved")
    assert phase6_idx > 0
    phase6_block = text[phase6_idx:phase6_idx + 1000]
    assert "claude --version" in phase6_block


def test_update_vm_runner_phase_6_in_default_modes():
    """Pin: phase 6 runs by default (not opt-in). Must be in
    the default MODES list."""
    text = UPDATE_VM_RUNNER.read_text()
    assert 'MODES="1,2,3,4,5,6"' in text


def test_update_vm_runner_bash_syntax_valid():
    """Catch syntax errors before they hit a real run."""
    result = subprocess.run(
        ["bash", "-n", str(UPDATE_VM_RUNNER)],
        capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 0, result.stderr
