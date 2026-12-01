# Sesja agenta w kontenerze Docker (R63)

Jedna maszyna, wiele zakładek — każda w swoim kontenerze. Sesja Claude Code
ma przełącznik trybu uruchomienia: **natywnie** (jak dotąd, CLI startuje na
maszynie użytkownika) albo **w kontenerze**. Zakładka kontenerowa ma zieloną
ramkę i dopisek `docker`, poza tym pracuje identycznie: to samo polecenie,
te same narzędzia, ten sam messenger.

## 1. Zbuduj obraz

```bash
docker/agent/build.sh                 # bterminal/agent:base
docker/agent/build.sh --tools java    # bterminal/agent:java (JDK 21 + Maven)
docker/agent/build.sh --tag moj:tag   # własna nazwa
```

Obraz stoi na Ubuntu 24.04 i niesie: git, curl, jq, ripgrep, Python 3.12 z
`venv`, Node 22 z `@anthropic-ai/claude-code` (wersja przypięta w `Dockerfile`,
zmiana przez `--claude-version`) oraz narzędzia BTerminala
(`ctx`, `tasks`, `consult`, `claude_log`, `btmsg`). Użytkownik w kontenerze nazywa się
`agent`, a jego UID i GID biorą się z użytkownika, który buduje obraz — dom
sesji jest montowany z hosta, więc prawa muszą się zgadzać.

## 2. Dodaj sesję kontenerową

Sesje → dodaj / edytuj sesję Claude Code → **Uruchom w kontenerze Docker**.
Trzy pola obok: obraz, pamięć i CPU. Puste pole znaczy „wartość domyślna”:

| pole    | domyślnie              |
|---------|------------------------|
| obraz   | `bterminal/agent:base` |
| pamięć  | `2g`                   |
| CPU     | `2`                    |
| sieć    | `host`                 |

Zapis sesji sprawdza, czy `docker` jest w PATH, czy demon odpowiada i czy
obraz jest lokalnie dostępny. Gdy któregoś warunku brak, BTerminal mówi,
czego brakuje, i **zostawia sesję natywną** — zamiast dawać zakładkę, która
wywali się przy starcie.

## 3. Z menu kontekstowego

Kontener jest też pod ręką, bez zaglądania w ustawienia sesji:

| gdzie | pozycja | co robi |
|---|---|---|
| PPM na sesji w pasku | **Uruchom w kontenerze Docker** | uruchamia tę sesję w kontenerze **tylko ten raz** |
| PPM na sesji w pasku | **Uruchom natywnie** | to samo w drugą stronę — jedno uruchomienie poza kontenerem |
| PPM na pustym miejscu paska, **Add ▾** | **Nowa sesja w Dockerze…** | dialog nowej sesji z zaznaczonym trybem kontenerowym i domyślnym obrazem |
| PPM na pustym miejscu paska, **Add ▾** | **Ostatnia sesja w Dockerze** | ostatnio otwierana sesja AI, w kontenerze |
| klawiatura | **Ctrl+Shift+D** | sesja zaznaczona w pasku, w kontenerze |

Jednorazowe uruchomienie żyje wyłącznie w pamięci zakładki:
`open_claude_tab(config, run_mode_override="docker"|"native")` pracuje na
kopii wpisu, więc `ai_sessions.json` zostaje nietknięty, a sesja w pasku ma
dalej swój zapisany tryb. Zakładka wygląda jak każda kontenerowa — ta sama
zielona ramka i „docker” w etykiecie — a podpowiedź dopisuje „(jednorazowo)”.

Gdy kontenera nie da się użyć (brak `docker` w PATH, demon nie odpowiada,
brak obrazu, provider bez trybu kontenerowego), pozycja jest **nieaktywna**,
a jej podpowiedzią jest komunikat walidacji — widać wprost, czego brakuje,
zamiast martwej pozycji bez wyjaśnienia. Wynik sondy systemowej pamiętany
jest przez 30 s (`docker_runtime.PROBE_TTL_SEC`), żeby otwarcie menu nie
czekało na `docker info`; po zbudowaniu obrazu odświeża go
`docker_runtime.reset_probe_cache()`.

„Ostatnia sesja” to ostatnia sesja AI otwarta w tym procesie, a po restarcie
aplikacji — `last_session_id` zapamiętane w `options.json`. Zanim otwarto
jakąkolwiek, pozycja jest nieaktywna.

## 4. Co widzi kontener

| host                                                   | kontener                                | prawa |
|--------------------------------------------------------|------------------------------------------|-------|
| `project_dir` sesji                                     | `/work` (katalog roboczy)                | rw    |
| `~/.config/bterminal/docker/<id-sesji>/home`            | `/home/agent`                            | rw    |
| `~/.config/bterminal/docker/<id-sesji>/managed-settings.json` | `/etc/claude-code/managed-settings.json` | ro    |
| `/etc/localtime`                                        | `/etc/localtime`                         | ro    |
| `extra_mounts` sesji (`host:kontener:ro\|rw`)           | wg wpisu                                 | wg wpisu |

Poza tą listą kontener nie widzi nic z hosta. Klucz SSH do repozytoriów
**nie** jest montowany automatycznie — własny `~/.ssh` żyje w domu sesji
(`…/docker/<id-sesji>/home/.ssh`), a gdy naprawdę chcesz podać klucz z hosta,
dopisz go jawnie w `extra_mounts`.

## 5. Logowanie do Claude

Przy pierwszym starcie `claude` w kontenerze poprosi o zalogowanie — robisz
to raz. Sesja zapisuje się w `~/.claude.json` i `~/.claude/` **w domu sesji
na hoście**, więc przeżywa restart kontenera i aktualizację obrazu.

## 6. Cykl życia kontenera

Kontener nazywa się `bt-<nazwa-sesji>-<skrót-id>` i startuje z `--rm`.
Zamknięcie zakładki wysyła `docker stop` z 10-sekundową karencją, po czym
`--rm` sprząta. **Zamknięcie całego BTerminala nie zatrzymuje kontenerów**:
proces `docker run` ginie razem z terminalem, ale kontener zostaje i trzeba
go zatrzymać ręcznie (`docker stop bt-<nazwa>-<id>`, lista: `docker ps --filter name=bt-`).
Zamykaj zakładki, gdy chcesz zwolnić zasoby. Każde uruchomienie dopisuje polecenie i kod wyjścia do
`~/.config/bterminal/docker/<id-sesji>/run.log` — tam zaglądasz, gdy
kontener nie wstanie.

## 7. Czym się różni od sesji natywnej

- Katalogiem roboczym: w kontenerze zawsze `/work`, cokolwiek jest w
  `project_dir`. Ścieżki bezwzględne z hosta w kontenerze nie istnieją.
- Zasobami: pamięć i CPU są ograniczone (`--memory`, `--cpus`).
- Zakresem: kontener widzi tylko to, co podmontowane (punkt 4).
- Środowiskiem: kontener nie dziedziczy zmiennych procesu BTerminala.
  Tożsamość agenta jedzie plikiem `~/.config/bterminal/docker/<id-sesji>/env`
  (prawa 0600) podanym jako `--env-file`, a nie przez `-e` — token w wierszu
  poleceń byłby widoczny w `ps` i w `docker inspect`. W `run.log` wartości
  wyglądające na sekret są maskowane.
- Sieć jest domyślnie `host`, żeby messenger i tunele działały bez
  dodatkowej konfiguracji; `bridge` odcina kontener od sieci hosta.
- Tryb kontenerowy obsługuje na razie wyłącznie Claude Code. Sesje Copilot
  i Codex zostają natywne i mówią o tym wprost.

## 8. Schemat sesji

```json
{
  "provider": "claude",
  "provider_options": {
    "run_mode": "docker",
    "docker": {
      "image": "bterminal/agent:base",
      "memory": "2g",
      "cpus": "2",
      "network": "host",
      "extra_mounts": ["/home/agent/archiwum:/archiwum:ro"]
    }
  }
}
```

Sesje sprzed R63 nie mają `run_mode` i startują natywnie — migracja jest
bezstratna, a plik `ai_sessions.json` nie jest przepisywany.
