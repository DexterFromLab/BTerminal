> **Uwaga (2026-09-08):** tryb headless (`btfleetd` + tmux) NIE jest używany w zespole operaty — operator wymaga, żeby każdy
> agent działał jawnie jako zakładka BTerminala. Narzędzie zostaje do środowisk bez pulpitu; dokument opisuje stan techniczny.

# btfleetd — odbiornik floty na VM bez GTK (Wieża Floty F6, ZAD-065)

Na bt1/bt2/bt4 BTerminal GTK bywa zamknięty; „Start zmiany” z panelu dociera tylko tam, gdzie działa odbiornik.
`btfleetd` trzyma sesje agentów w `tmux`, melduje heartbeat, stosuje stan pożądany (effort, pauza) i fazy zmiany.

## Hub bez GTK
`bthub` uruchamia ten sam hub co BTerminal GTK (`bterminal.comms.server.main`, bind/port z `options.json`, baza
`~/.claude-context/context.db`, token admina `~/.config/bterminal/comms_admin_token`). Jednostka systemd jak niżej,
`ExecStart=%h/.local/bin/bthub`. `btfleetd` na maszynie hubu bierze token admina z pliku do rejestracji sesji
(inaczej `BTERMINAL_JOIN_TOKEN` w środowisku). Sesje startują z **intro** jak w GTK: prompt roli z `ai_sessions.json`
+ sekcja Comms; koperty `[COMMS]` wstrzykuje btfleetd co 30 s przy nowych wiadomościach (powtórka tej samej po 10 min).

## Instalacja (użytkownik `agent` na VM)
```
mkdir -p ~/.config/bterminal && cat > ~/.config/bterminal/fleetd.json <<'J'
{"url": "http://192.168.0.67:7781", "interval": 30,
 "sessions": [{"login": "programista", "token": "<token z ai_sessions.json>", "role": "programista",
               "project_dir": "/home/agent/operaty-programista", "model": "claude-sonnet-5", "skip_permissions": true}]}
J
mkdir -p ~/.config/systemd/user && cat > ~/.config/systemd/user/btfleetd.service <<'U'
[Unit]
Description=BTerminal fleet receiver (btfleetd)
After=network-online.target
[Service]
ExecStart=%h/.local/bin/btfleetd
Restart=always
RestartSec=10
Environment=PATH=%h/.local/bin:/usr/local/bin:/usr/bin:/bin
[Install]
WantedBy=default.target
U
systemctl --user daemon-reload && systemctl --user enable --now btfleetd && loginctl enable-linger $USER
```
Bez `fleetd.json` usługa bierze sesje z `~/.config/bterminal/ai_sessions.json` (wpisy z `agent_identity`).

## Co robi co 30 s
1. `GET /api/fleet/desired/<login>` — stan pożądany + faza zmiany + karta stanu + `resume_id`.
2. Heartbeat (`POST /api/status`, `source=heartbeat`): `free`, gdy sesja tmux żyje, inaczej `offline`.
3. Faza `work`, agent włączony, sesji brak → `tmux new-session … claude --resume <id> --model … --effort … --settings <hooki>`.
4. Zmiana wersji stanu → `/effort`, `/model` przez `tmux send-keys`; pauza → Esc + `[FLEET] wstrzymany`.
5. Fazy: `warn` → komunikat; `checkpoint` → prośba o `btfleet checkpoint`; `compact` → `/compact …`;
   `off` → zapis karty (id sesji z najnowszego JSONL) i `tmux kill-session`. Potwierdzenie `POST /api/fleet/applied`.

Diagnostyka: `btfleetd --status`, `btfleetd --once`, `journalctl --user -u btfleetd -f`, `tmux attach -t bt-<login>`.
Ograniczenia: `send-keys` wpisuje tekst bez sprawdzania, czy CLI czeka na prompt (zakładka GTK ma sygnał `prompt_idle`);
identyfikator sesji i `--resume` to zachowanie CLI Claude Code, nie API — test kontraktowy przy zmianie obrazu agenta.
