# Wydanie BTerminal 1.4.0 „Wieża Floty” — runbook jednego wdrożenia (2026-09-09)

Decyzja użytkownika 2026-09-08: jedno wdrożenie w komplecie (F1–F7), bez restartów po drodze.

## 1. Co wchodzi (master `4af2987`+)
F5 reguły hubu (#8, #9, #10) · poprawki hubu (#12) · F1 tokeny (#11) · F3 cel/graf/fokus (#13) · kontrakt architektury (#14)
· F2 sterowanie (#15) · F4 budżet (#16) · F6 zmiany/btfleetd (#17) · F7 dyspozytor (#18). Testy: 255 comms/fleet + 17 GUI.

## 2. Kolejność (host operatora = hub? nie — hub jest na bt1)
1. **bt1 (hub, 192.168.0.67)**: `cd ~/workspace/ssh_client && git pull gitea master && ./install.sh` (użytkownik `agent`).
   Baza `context.db` migruje sama (idempotentnie). **Restart BTerminala na bt1 = restart hubu** (zamyka zakładki na bt1).
2. Po starcie hubu, tokenem admina z hosta operatora:
   - kanał `#fleet`: `POST /api/admin/channels {"name":"fleet","read_groups":"*","write_groups":"fleet,architects,operators","require_thread":0}`
   - grupa `fleet`: `POST /api/admin/groups {"name":"fleet"}`
   - konto dyspozytora: `POST /api/register` (Bearer = admin token) `{"login":"dyspozytor","role":"dyspozytor","group":"fleet","description":"Dyspozytor floty"}` → zapisać token
   - ACL (domyślna polityka blokuje DM między grupami — bez tego dyspozytor dostaje 403 przy `DECYZJA:` do architekta):
     `POST /api/admin/acl {"from":"fleet","to":"architects","allow":1}` i to samo `architects → fleet`
   - harmonogram: panel Fleet → „Shift schedule” 07:00–16:00 (albo `btfleet schedule set '{"enabled":true,"start":"07:00","end":"16:00"}'` jako operator)
   - cel: `btfleet plan import zadania/PLAN.md` z repo operaty (architekt) — do czasu PLAN.md: panel Przegląd → „Set goal”.
3. **bt2, bt4, host**: `git pull && ./install.sh`; restart BTerminala. Zespół pracuje WYŁĄCZNIE jako zakładki
   BTerminala na pulpicie maszyny (bt1: Xfce, `DISPLAY=:0`) — bez `btfleetd`/tmux i bez `btsteward` w tle (decyzja
   operatora 2026-09-08). Dyspozytor = wpis w `ai_sessions.json`:
   `{"id":"s-dyspozytor","name":"🛰 Dyspozytor","provider":"claude","project_dir":"~/operaty-dyspozytor","color":"#f9e2af",
     "provider_options":{"skip_permissions":true,"model":"sonnet"},"prompt":"Twoja rola: docs/agenci/dyspozytor.md …",
     "agent_identity":{"login":"dyspozytor","role":"dyspozytor","group":"fleet","token":"…"}}`
   Zakładki otwiera operator (sidebar) albo zdalnie: `POST http://<vm>:7790/api/sessions/<nazwa>/open` (Bearer z
   `~/.config/bterminal/remote_<vm>`). Hub w trybie `server` żyje w BTerminalu tej maszyny (`options.json` → `comms.mode`).
4. Weryfikacja: `btmsg who` (dyspozytor online z zakładki), `btsteward` w zakładce dyspozytora daje kopertę, `btfleet status`,
   `btfleet estimate`, panel Comms → Przegląd/Flota/Tokeny (albo Ctrl+Shift+F: dashboard jako duża zakładka).
   Post z `@architekt` bez `DECYZJA:` musi dostać 409 z instrukcją.

## 3. Cofnięcie
`git checkout v1.3.5-ish` (tag `chore(release): v1.3.5`) + `./install.sh`; tabele `fleet_*` zostają w bazie i nie przeszkadzają.
