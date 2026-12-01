# Architektura BTerminal — kontrakt, relacje, zasady zmian (ZAD-070)

Stan: 2026-09-08. Właściciel: Architekt. `api-surface.json` generuje `tools/api_surface.py update`;
`tests/test_api_surface.py` czerwieni zestaw, gdy kod ≠ kontrakt (bramka tego repo). `KONTRAKT.md` = postać czytelna.

## 1. Moduły

| Moduł | Odpowiada za | Granica publiczna |
|---|---|---|
| `bterminal/app.py`, `__main__.py`, `models.py`, `config.py` | aplikacja GTK3, rejestr sesji AI (`ai_sessions.json`, `agent_identity`), opcje (`options.json`, zapis scalający — PRB-010) | `Gtk.Application`, `validate_entry`, `save_options` |
| `bterminal/ui/` | zakładki terminala (VTE), pasek i widok Comms, panele (Comms: Przegląd/Agenci/Grupy/Monitor/Audyt/Tokeny), dialogi | klasy paneli i zakładek |
| `bterminal/comms/` | hub (server.py: trasy `/api/*` tekstowe dla agentów, `/api/admin/*` JSON dla operatora), baza `comms_*`/`fleet_*` w SQLite (db.py), tożsamość i env sesji (identity.py), heartbeat/obecność (presence.py, notifier.py), reguły postów (rules.py), plan (plan.py), fokus (focus.py), zużycie (fleet.py), avatary | trasy hubu, tabele, `CommsClient`, `spawn_env_map` |
| `bterminal/providers/` | uruchamianie CLI modeli (claude/copilot/aider): argv, statystyki JSONL, okna planu | `AIProvider`, `build_argv`, `parse_session_stats`, `fetch_plan_usage` |
| `bterminal/docker_runtime.py`, `sidecar_runtime.py` | sesja agenta w kontenerze (`--env-file` 0600, managed-settings, montaże) | `build_argv`, `run_mode` |
| `bterminal/remote_control.py`, `remote_routes.py` | REST 7790 w LAN (token, CIDR, lockout) | trasy 7790, `AccessPolicy` |
| `tools/` | CLI dla agentów i operatora: `btmsg`, `btfleet`, `btfocus`, `btctl`, `ctx`, `tasks`, `consult`, … (każde z klientem awaryjnym bez pakietu) | nazwy poleceń i podkomend |
| `docker/agent/` | obraz sesji agenta (Claude Code + narzędzia z `tools/`) | zawartość PATH w obrazie |

## 2. Relacje

- Zakładka (ui) → `providers.build_argv(config, intro)` → proces CLI; tożsamość agenta jedzie ENV z `identity.spawn_env_map`
  (natywnie `export`, w kontenerze `--env-file`). Sesja z tożsamością dostaje `--settings` z hookami fokusu (`focus.hook_settings`).
- Zakładka → hub: `register_tab` (`POST /api/register` join tokenem; role uprzywilejowane tylko tokenem admina), heartbeat co 30 s
  (`presence`), zużycie tokenów co 60 s (`fleet`), `[COMMS]` z `notifier` (odpyta `/api/unread`).
- Agent (CLI) → hub: `btmsg`/`btfleet`/`btfocus` przez `CommsClient` z ENV `BTERMINAL_*`. Operator → hub: token admina (`/api/admin/*`, panel Comms).
- Hub → baza: `CommsDB._conn()` = jedna transakcja `BEGIN IMMEDIATE` na wywołanie; schemat `CREATE TABLE IF NOT EXISTS` + `_MIGRATIONS` (ADD COLUMN), idempotentne.
- ACL: DM po grupach (`comms_acl`, polityka domyślna), kanały po `read/write/wake_groups`, flota po ROLI (`_fleet_admin`: operator + architekt).
- Plan floty: źródło prawdy `zadania/PLAN.md` w repo operaty → `btfleet plan import` → lustro `fleet_plan_*` → panel Przegląd.

## 3. Zasady zmian

1. Granica = trasa hubu, tabela, klasa/publiczna metoda, narzędzie CLI, klucz konfiguracji (`CONFIG_KEYS`), klucz ENV sesji.
   Nowa granica: `DECYZJA: @architekt` z sygnaturami → Architekt aktualizuje kontrakt własnym commitem.
2. Trasy dopisujemy na końcach `_ROUTES_*`, tabele na końcu `_SCHEMA`, kolumny przez `_MIGRATIONS` — nigdy edycja istniejącego `CREATE TABLE`.
3. Rola i tożsamość nie są sterowalne przez agenta (rejestracja nie zmienia roli; role uprzywilejowane nadaje operator).
4. Wszystko, co czyta `comms_config`, jest w `CONFIG_KEYS` (inaczej operator nie ma jak tego zmienić).
5. Narzędzie w `tools/` ma klienta awaryjnego bez pakietu i kończy się kodem 0/1/2 zgodnie z `--help`; hooki (`btfocus`) nigdy nie blokują sesji.
6. Testy GUI pod Xvfb (`xvfb-run -a`), reszta bez ekranu; test kontraktu (`tests/test_api_surface.py`) zawsze.
7. Merge do `master` tylko po zatwierdzeniu Architekta w Gitea (required approvals z listy `operaty-architekt`); wydanie = instalacja z commita, nie z kopii roboczej (PRB-009).

## 4. Dług na 2026-09-08 (z przeglądu R1–R21; naprawione w ZAD-069: R1, R6, R9, R10, R16–R21)

- R2 `join_token` jawnym tekstem w `comms_config`; tokeny agentów SHA-256 bez soli. R3 hub bez TLS i bez filtra sieci/lockoutu
  (remote_control je ma). R5 klient może backdatować własne próbki zużycia. R7 `_AuditedDenial` otwiera dwa nowe połączenia po
  rollbacku. R8 `fleet_alerts`/`fleet_digest` liniowe po wszystkich wątkach w jednej transakcji. R12 `SCHEMA_VERSION` nie rośnie.
  R13 brak migracji w dół. R15 kolumna `window` (słowo zarezerwowane). `_dispatch` zwraca treść wyjątku klientowi.
  `test_comms_component::test_tab_registers…` niestabilny przy drugim przebiegu pod rząd.
