# BTerminal — Manual VM Test Runbooks

Tests in this directory are **not run by the default `pytest`** invocation
because they need a real VM, a real GTK display, or both. They're
meant for release verification and for catching regressions that live
between unit-tested layers.

## Pre-requisites

- A Linux VM reachable over SSH. Default alias: `vm-test` (configure
  in `~/.ssh/config`). Override with `VM_HOST` env var.
- VM has installed: `xvfb-run`, `python3 ≥ 3.10`, `npm ≥ 10`, `sudo`
  (unless you pass `--no-sudo` to scripts), `git`, `gir1.2-gtk-3.0`,
  `gir1.2-vte-2.91`.
- Run all scripts from the BTerminal repo root on the host.

---

## Inventory

| Script | What it covers | Runtime |
|---|---|---|
| `tools/test_install_vm.sh` | install.sh in 2 modes + rollback (#85) | ~3 min |
| `tools/test_update_vm.sh` | BT updater flow — license / errata / pull / rollback (#86) | ~5 min |
| `tools/test_installer_wizard_vm.sh` | GTK wizard via xdotool key sequences (#87) | ~10 min |

---

## Slow / e2e markers — full audit (task #88)

This section is the canonical answer to "where did my slow tests go?"
The short answer: they are still collected by default. `pytest.ini`
registers the `slow` marker but does NOT add a global `addopts =
-m "not slow"`, so a bare `pytest tests/` runs every test file —
including the three slow ones below.

### Pytest run modes

| Command | Collects | When to use |
|---|---|---|
| `pytest tests/` | everything (~1362 tests, 3 slow + 68 e2e) | local pre-commit, CI nightly |
| `pytest -m slow` | only @pytest.mark.slow (3 tests) | when wall-clock-bound logic changes |
| `pytest -m "not slow"` | skip slow (1359 collected) | local fast loop, CI on every push |
| `pytest tests/e2e/` | full e2e layer (68 tests) | after cross-cutting refactor |
| `pytest tests/e2e/ -m "not slow"` | e2e minus slow | quick e2e smoke (~30 s) |
| `./tools/test_all.sh --slow-only` | the 3 slow tests, verbose | manual sanity-check |
| `./tools/test_all.sh --e2e` | tests/e2e/ minus slow, verbose | targeted e2e re-run |

### `@pytest.mark.slow` inventory (exactly 3 tests)

| Test | What it does | Why slow |
|---|---|---|
| `tests/test_exploration.py::test_exploration` | random-walk explorer issues 1000 REST commands against a live BT subprocess | full `bterminal_process` fixture spin-up + 1000 round-trips → ~10 s |
| `tests/test_manifests.py::test_btmsg_starts_and_health` | spawns `btmsg` plugin daemon (Flask, real free port), polls `/api/health` until live | bind to free port + plugin daemon import cost → ~3 s |
| `tests/test_idle_timeout.py::test_idle_watchdog_stops_server` | wall-clock idle timer — 2-second sleep, watchdog must reap | unavoidable real-time wait → ~2 s |

Source-pinned by `tests/test_test_inventory.py` so a 4th @slow somewhere
without updating this table fails CI on the host.

### `tests/e2e/` inventory (25 test files + README + `__init__.py`)

All e2e files use the `bterminal_process` fixture from `tests/conftest.py`
(spawns BT subprocess under `xvfb-run`, with debug-REST + mock CLI
binaries on PATH). They aren't `slow`-marked, but they are heavy
(seconds-per-test, not milliseconds).

| File | What it covers |
|---|---|
| `test_cli_tools_smoke.py` | ctx / tasks / consult / memory_wizard launchable in BT subshell |
| `test_concurrent_codex_claude_spawn.py` | race: concurrent Codex + Claude tab spawns in one project |
| `test_dual_provider_workflow.py` | claude + copilot tab parity flow |
| `test_feed_capture_foundation.py` | feed_log debug surface — provider events captured |
| `test_file_menu_generic_ai_session.py` | BUG#13 — File menu item is provider-generic, not Claude-specific |
| `test_installer_wizard_update_action.py` | BUG#16 — installer wizard offers the Update action for an existing install |
| `test_intro_prompt_structure.py` | per-provider intro prompt body shape (CLAUDE.md / AGENTS.md) |
| `test_memory_apply_affects_current_tab.py` | BUG#30 — Memory panel Apply propagates to the current tab |
| `test_options_dialog_pl_no_overflow.py` | BUG#5 — Options dialog labels don't overflow in Polish |
| `test_options_image_hint_pl_translation.py` | BUG#6 — 'Auto-add vision hint' option translated to Polish |
| `test_options_scrollbar_when_expanded.py` | BUG#7 — Options dialog scrolls when sections are expanded |
| `test_per_tab_plugin_gating.py` | manifests gating per provider tab |
| `test_provider_switch_mid_session.py` | provider switching mid-session (cross-feature) |
| `test_provider_switching.py` | switching providers mid-session via REST `/api/tabs/ai/{provider}` |
| `test_rest_per_provider.py` | REST surface dispatch matrix per provider |
| `test_sidebar_context_menu_rest.py` | sidebar right-click → action dispatch via REST |
| `test_simultaneous_force_idle_race.py` | race: simultaneous force_idle on 2 tabs claiming tasks |
| `test_smoke_battery.py` | combined smoke battery — all REST endpoints respond |
| `test_sudo_dialog_rest.py` | BUG#31g — sudo password dialog driven over REST |
| `test_theme_toggle_light_to_dark.py` | BUG#14 — theme toggle Light→Dark |
| `test_tier1_acceptance.py` | tier 1 (must-pass) acceptance for new tab open + intro |
| `test_tier2_acceptance.py` | tier 2 (parity) acceptance — provider switching, session log |
| `test_tier3_acceptance.py` | tier 3 (stretch) — image paste + auto-trigger flow |
| `test_tools_menu_pl_translation.py` | BUG#1 — Tools menu items translated with language=pl |
| `test_updater_restart_path.py` | BUG#15 — updater restart spawns a working new process |

### CI matrix recommendation

| Branch | Mode | Why |
|---|---|---|
| `feature/*`, PR | `pytest -m "not slow"` (~25 s) | fast feedback, slow tests run nightly |
| `master` push | `pytest tests/` (full ~1 min) | catch slow regressions before release |
| `release/*` | `pytest tests/` + `tools/test_all.sh --e2e` + manual VM scripts | full pre-release gate |
| nightly cron | `tools/test_all.sh --slow-only` + e2e | long-tail regression net |

The current GitHub Actions workflow (if/when added) should pin to the
`pytest -m "not slow"` mode for PR-time + add a separate scheduled job
for the slow + manual VM scripts. VM-bound tests (#85/#86/#87) require
a self-hosted runner with the `vm-test` SSH alias configured.

### `bterminal_process` fixture quick reference

The fixture in `tests/conftest.py` does roughly:
1. Spawns `xvfb-run python3 -m bterminal --debug-rest` with isolated
   `~/.config/bterminal` + `~/.local/share/bterminal` tmp dirs.
2. Reads the rest token from BT's stdout, exposes it on the fixture.
3. Polls `/api/health` until 200 (or 401 — auth-wall acceptable).
4. Yields a `Process` namedtuple `(rest_url, token, pid, log_path)`.
5. Teardown: SIGTERM, drain stdout, assert exit code in {0, -SIGTERM}.

Fixture scope is `function` — every test gets a fresh BT subprocess.
That's why e2e is heavy. Don't add session-scoped state: parallel
e2e via `pytest -n` would race on debug-REST tokens.

---

## When to run

- **Before each release** (after `chore(release): vX.Y.0` commit): full
  smoke pass on a freshly-snapshotted VM. Catches packaging-level
  regressions invisible to unit tests.
- **After install.sh changes**: re-run with `--no-wipe` to verify
  upgrade path works on top of an existing install.
- **After `bterminal/updater.py` changes**: `pytest tests/test_update_vm.py`
  on host catches helper rename / hash drift; then
  `./tools/test_update_vm.sh --skip-rollback` on the VM exercises
  the live git pull path.
- **After `bterminal/ui/installer_wizard.py` changes**:
  `pytest tests/test_installer_wizard_vm.py` on host catches title /
  header / button-order drift; then
  `./tools/test_installer_wizard_vm.sh` on the VM clicks
  through the GUI under xvfb-run + xdotool.

---

## `tools/test_installer_wizard_vm.sh` — runbook

### Run

```bash
./tools/test_installer_wizard_vm.sh                  # full E2E (~10 min)
./tools/test_installer_wizard_vm.sh --no-postflight  # skip layout / AI CLI checks
```

### Phases

| # | Step | Pass criteria |
|---|---|---|
| 1 | Spawn wizard under `xvfb-run -a -s '-screen 0 1024x768x24'` on `:99` | Subprocess PID stays alive ≥ 2 s |
| 2 | Wait for page 1 | Wizard log contains `Step 1 of 5: Welcome` OR `xdotool search` finds `BTerminal Installer` window |
| 3 | Page 1 → 2 | Tab×2 + Space (license checkbox) + Tab×2 + Return → page 2 header observed |
| 4 | Page 2 → 3 | Tab×3 + Return → `Step 3 of 5: Pick what to install` observed |
| 5 | Page 3 → 4 | Tab + Space (meld) + Tab×3 + Return → page 4 header observed |
| 6 | Page 4 polling | install.sh emits `"phase": "done"` + `"progress": 100` in wizard log within 5 min |
| 7 | Page 5 → close | Return on summary page → wizard PID exits |
| 8 | Post-flight | `~/.local/share/bterminal/bterminal/__init__.py` + `~/.local/bin/bterminal` symlink exist; `codex` in `~/.local/bin`, `~/.npm-global/bin` or PATH |

### Common failure modes

- **Phase 2 never reaches page 1**: VM lacks `xvfb-run` / `xdotool` — install via `sudo apt install xvfb xdotool`. Or the wizard imports failed — check `/tmp/bt-installer-wizard.log`.
- **Phase 3 doesn't advance**: button-order assumption broke (someone added a 5th action button); pytest's `test_wizard_action_buttons_layout_unchanged` catches that on the host.
- **Phase 6 timeout**: install.sh hung — usually network (apt/npm). Tail `/tmp/bt-installer-wizard.log` on the VM.
- **Phase 8 codex missing**: the npm phase of install.sh failed (network / npm prefix). Check the `[2.6/7]` block in the wizard log; manual fix: `npm install -g @openai/codex`.

### Customizing

`VM_HOST` / `VM_PATH` / `BTERMINAL_VM_TESTS=1` env vars override defaults — same as the other VM scripts.
