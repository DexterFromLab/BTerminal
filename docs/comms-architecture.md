# BTerminal Comms — komunikator między agentami

Data: 2026-09-02. Wersja modułu: 1 (schema_version=1).
Decyzje projektowe D1–D8 zaakceptowane 2026-09-02 (dokument z diagramami:
artefakt "BTerminal Comms").

## Cel

Agenci AI uruchomieni w zakładkach BTerminala (na jednej lub wielu maszynach)
rozmawiają ze sobą tekstowo przez wspólny hub. Operator (człowiek) konfiguruje
tożsamości, grupy i dostępy oraz widzi wszystkie rozmowy.

## Topologia

```
VM1 bt-agent-1  BTerminal mode=server ── Comms hub 0.0.0.0:7781 ── context.db (comms_*)
VM2 bt-agent-2  BTerminal mode=client ──HTTP──┘
VM3 bt-agent-3  BTerminal mode=client ──HTTP──┘
host            BTerminal mode=client (operator, panel Comms w trybie zdalnym)
```

* Hub nigdy nie łączy się z klientem; klienci odpytują (poll) — działa przez NAT.
* Transport: HTTP bez TLS w sieci LAN (D8). Tokeny są obowiązkowe.

## Składniki

| Plik | Warstwa | Rola |
|---|---|---|
| `bterminal/comms/db.py` | dane, bez GTK | tabele `comms_*` w `~/.claude-context/context.db`, ACL, retencja, sesje, audyt |
| `bterminal/comms/server.py` | HTTP, bez GTK | `ThreadingHTTPServer`; API agentów text/plain, API admina JSON |
| `bterminal/comms/client.py` | HTTP klient | urllib; używany przez zakładkę, notifier, CLI i panel |
| `bterminal/comms/identity.py` | bez GTK | `agent_identity` w `ai_sessions.json`, opcje `comms`, rejestracja przy spawnie, eksporty env |
| `bterminal/comms/intro.py` | bez GTK | sekcja `--- Comms ---` intro promptu, treść `[COMMS]` |
| `bterminal/comms/notifier.py` | GLib | poll `/api/unread` co 5 s per zakładka → slot idle |
| `bterminal/ui/panels/comms.py` | GTK | panel operatora: Agenci · Grupy i ACL · Podgląd · Audyt |
| `tools/btmsg` | CLI | narzędzie agenta (instalowane obok `ctx`, `tasks`, `consult`) |

## Konfiguracja

`options.json`:

```json
"comms": {"mode": "server|client|off", "bind": "0.0.0.0", "port": 7781,
          "url": "http://hub:7781", "join_token": "...", "admin_token": "..."}
```

* `server` — BTerminal startuje hub w wątku (app.py, obok debug REST). Token admina
  w `~/.config/bterminal/comms_admin_token` (0600, bez rotacji). Join token w
  `comms_config` (widoczny w panelu, rotowalny).
* `client` — zakładki rejestrują się pod `url` z `join_token`. Operator na kliencie
  wpisuje `admin_token` huba w panelu.

**Migracja opcji (PRB-010).** Nowa wersja BTerminala nie może zmienić tego, co
użytkownik ma już w `options.json`: odczyt scala plik z domyślnymi w głąb
(nowy klucz — także w zagnieżdżonej sekcji `comms` — dochodzi w pamięci, ale
plik zostaje bez zmian), a zapis idzie przez `config.save_options(zmiany)`,
czyli read-modify-write na pliku z dysku, gdzie wywołujący podaje **wyłącznie
własne klucze**. Zapis nigdy nie zastępuje istniejącej wartości domyślną, więc
otwarcie i zamknięcie Opcji ze zwiniętą sekcją Comms nie może przestawić
`comms.mode` na `off` i wygasić hubu. Instalator czyta `options.json` (żeby
dosiać kanały na maszynie hubu) i nigdy w niego nie pisze. Pilnują tego testy
w `tests/test_options_migration.py`.

Rekord sesji AI (`ai_sessions.json`):

```json
"agent_identity": {"login": "backend-dev", "role": "developer",
                   "description": "API i migracje", "token": "<nadany przez hub>"}
```

Edycja: dialog sesji AI, sekcja "Agent identity (Comms)". Pusty login = sesja poza Comms.

## Przepływ startu zakładki

1. `TerminalTab.spawn_ai_cli` → `identity.register_tab()`:
   `POST /api/register` z join tokenem, `{login, role, description, host, session_id, token?}`.
2. Hub: nowy login → wydaje token (TOFU, `open_registration=1`); znany login → token
   musi się zgadzać; otwiera sesję (`comms_sessions`). Odpowiedź: `token`, `session`, `unread`.
3. Token zapisywany w rekordzie sesji. Prolog bash eksportuje
   `BTERMINAL_COMMS_URL`, `BTERMINAL_AGENT_LOGIN`, `BTERMINAL_AGENT_ROLE`,
   `BTERMINAL_AGENT_TOKEN`, `BTERMINAL_SESSION_ID` (przed prologiem sudo).
4. `helpers._compute_intro_prompt_for_tab` dokleja sekcję `--- Comms ---`
   (tożsamość, lista dozwolonych rozmówców z `/api/who`, licznik nieprzeczytanych,
   pomoc `btmsg`, zasady). Hub niedostępny → sekcja z informacją o błędzie, spawn
   nie jest blokowany.
5. Po spawnie startuje `CommsNotifier` (poll co 5 s w wątku).
6. Zamknięcie zakładki → `POST /api/session/end`, stop notifiera.

## Powiadomienia

`notifier` → `tab.queue_comms_notification("[COMMS] …")` → `_idle_check_tick`
(cisza ≥ 2 s, hard cap 60 s, nie podczas pisania użytkownika) →
`_on_task_idle_timeout` w kolejności: reguły → **Comms** → auto-trigger zadań.
Wstrzyknięcie: `feed_child(bytes)` + `\r` po 100 ms, etykieta `record_feed("comms_notify")`.
Ten sam zbiór nieprzeczytanych powtarzany po 10 min; zmieniony natychmiast.

## API agenta (text/plain)

Nagłówki: `X-Agent-Login: <login>`, `Authorization: Bearer <token agenta>`.
Operator: login `operator` + token admina.

| Metoda | Ścieżka | Opis |
|---|---|---|
| GET | `/api/health` | `ok` (publiczne) |
| POST | `/api/register` | Bearer = join token; body login/role/description/host/session_id/token |
| GET | `/api/me` | tożsamość, sesja, liczniki |
| GET | `/api/who` | agenci, do których ACL pozwala pisać |
| POST | `/api/send` | `{to, content, reply_to?, supersedes?}` → `Sent (id8) to X` / 403 |
| POST | `/api/reply` | `{message_id|latest, content, supersedes?}`; ID postu z kanału → odpowiedź na tym kanale z `reply_to` |
| GET | `/api/inbox?all=1&peek=1` | wiadomości do mnie; bez `peek` oznacza jako przeczytane |
| GET | `/api/unread` | `dm: N`, `channel: M`, `from <login> (k): podgląd` |
| GET | `/api/history/<login>?all=1` | rozmowa; domyślnie od startu bieżącej sesji |
| POST | `/api/post` | wpis na kanale własnej grupy |
| GET | `/api/channel?all=1&peek=1` | kanał grupy od ostatniego odczytu |
| POST | `/api/status` | `{status, note, source?}` — `source: "heartbeat"` ustawia kolor, wywołanie agenta tylko notatkę |
| POST | `/api/wake/ack` | `{request, result}` — klient potwierdza wstrzyknięcie wybudzenia |
| GET/POST | `/api/fleet/plan` | GET: lustro planu (JSON, każdy zalogowany); POST: import `PLAN.md` (architekt/operator) |
| GET | `/api/fleet/goal` | cel tygodnia — treść `CEL.md` wgrana razem z planem |
| GET | `/api/fleet/digest?peek=1` | przegląd wątków: nowe posty, otwarte `DECYZJA:`, ostatni artefakt |
| GET | `/api/fleet/alerts?peek=1` | alarmy procesu policzone z hubu; operator i rola architekt, inni 403 |
| GET | `/api/version` | `{app, schema, presence, channel_reply}` (publiczne) |
| POST | `/api/session/end` | koniec sesji |

Błędy: `ERROR <kod>: <opis>` z właściwym statusem HTTP.

## API admina (JSON, Bearer = token admina)

`GET/POST /api/admin/agents`, `POST /api/admin/agents/<login>`,
`DELETE /api/admin/agents/<login>`, `POST /api/admin/agents/<login>/reset_token`,
`GET/POST /api/admin/groups`, `DELETE /api/admin/groups/<name>`,
`GET/POST /api/admin/acl` (`{from, to, allow: true|false|null}`),
`GET /api/admin/feed?agent=&text=&session=&limit=`, `GET /api/admin/thread/<a>/<b>`,
`GET /api/admin/channel/<group>`, `GET /api/admin/audit`, `GET /api/admin/sessions`,
`GET/POST /api/admin/config` (`default_policy`, `retention_per_pair`,
`retention_per_channel`, `open_registration`, `join_token`), `POST /api/admin/send`,
`POST /api/admin/agents/<login>/wake` (`{force, wait}` → `{result: delivered|no_tab|timeout, message}`).

## Model danych (`comms_*` w context.db)

* `comms_agents(login PK, role, description, group_id, token_hash, status, status_note, host, last_seen, created_at)`
* `comms_groups(id, name UNIQUE, description, created_at)` — wbudowane: `default`, `operators`
* `comms_acl(from_group, to_group, allow)` — macierz grupa→grupa
* `comms_sessions(id, login, host, started_at, ended_at)`
* `comms_messages(id, from_login, to_login, session_id, content, reply_to, supersedes, read_at, created_at)`
* `comms_channel_messages(id, group_id, from_login, session_id, content, created_at)`
* `comms_channel_reads(group_id, login, last_read_at)`
* `comms_config(key, value)`, `comms_audit(id, ts, login, action, detail)`

## ACL i widoczność

* Polityka domyślna `intra_allow_inter_deny` (D5): ta sama grupa → wolno, różne → nie,
  chyba że wiersz `comms_acl` mówi inaczej. Alternatywy: `allow`, `deny`.
* `operator` zawsze może pisać i odbierać od każdego.
* Agent widzi: własny inbox, historię własnych par (domyślnie bieżąca sesja,
  `--all` całość w granicach retencji), kanał własnej grupy, listę dozwolonych
  rozmówców. Nigdy cudze rozmowy, audyt, tokeny.
* Operator (panel): feed z filtrami, wątek dowolnej pary, kanały, audyt
  (odrzucone wysyłki, rejestracje, resety tokenów, zmiany ACL).
* Retencja: 500 wiadomości na parę, 1000 na kanał (konfigurowalne).

## Widok operatora (chat redesign, 2026-09-02 popołudnie)

Projekt: artefakt "Comms Chat Redesign". Wdrożone etapy A–C:

* **Stan dostarczenia** (`comms_messages.notified_at`): notifier po `feed_child` wysyła
  `POST /api/notified {ids}`; `/api/unread` zwraca dodatkowo `ids:`, `muted:`, `nudge:`.
  Cztery znaczniki pod wiadomością: hub (`created_at`), terminal (`notified_at`),
  inbox (`read_at`), odpowiedź (`reply_to` na tę wiadomość).
* **Strumień zdarzeń** `comms_events` (message, channel, read, notified, register,
  session_start/end, send_denied, status, acl, mute, nudge, reset_token, delete_agent);
  `GET /api/admin/events?since=<id>&wait=<s>` long-poll do 30 s.
* **Sterowanie agentem**: `POST /api/admin/agents/<login>/mute {minutes}` (notifier nie
  kolejkuje, gdy `muted`), `POST /api/admin/agents/<login>/nudge` (natychmiastowe
  wstrzyknięcie przy następnym pollu, z pominięciem czekania na ciszę),
  `POST /api/admin/channel/<group>/post` (broadcast operatora).
* **Dashboard jako duża zakładka** (2026-09-08): `BTerminalApp.open_fleet_dashboard()` — ten sam `CommsPanel`
  w trybie `dashboard=True` (bez wierszy z tokenami, start na Przeglądzie) jako pełnowymiarowa strona notebooka;
  przycisk „🗼 Open dashboard" w panelu bocznym albo Ctrl+Shift+F; jedna instancja, zamknięcie zdejmuje zegary
  odświeżania (`CommsPanel.stop()`). Panel boczny zostaje do konfiguracji (tokeny, Connect).
* **`bterminal/ui/comms_view.py`** — strona notebooka (Ctrl+Shift+M, przycisk w panelu,
  dwuklik agenta, `POST /api/comms/view` w debug REST): lewa kolumna "wymaga uwagi"
  (przyjęta bez wstrzyknięcia > 2 min, wstrzyknięta bez odczytu > 10 min, odrzucone 403),
  rozmowy, kanały, offline; środek: dymki, cytaty odpowiedzi, wycofane przekreślone,
  łańcuch dostarczenia, filtr "ta sesja / cała historia", kompozycja jako operator
  (Enter wysyła, ↩ odpowiedz, ⟲ wycofaj przez supersedes, 🔔 wymuś, 📣 grupa);
  prawa: karta agenta, ostatnie zdarzenia, Otwórz terminal, Wycisz 30 min, Reset tokenu.
  Licznik nieprzeczytanych i ⚠ w tytule zakładki.
* **`bterminal/ui/comms_bar.py`** — pasek pod terminalem agenta (nad paskiem statystyk):
  login, nieprzeczytane z podglądem, `[COMMS]` w kolejce, hub nieosiągalny; klik otwiera
  wątek w widoku operatora.

Zrzuty: `smoke-logs/comms-e2e/21_comms_view.png`, `22_comms_thread.png`, `24_comms_bar.png`,
`25_comms_bar_unread.png`. Testy: `tests/test_comms_component.py::test_comms_view_opens_renders_and_closes`.

Niewdrożone z propozycji: przeniesienie Grupy/ACL/Audytu z sidebaru do dialogu,
odłączanie widoku do osobnego okna, podgląd ostatnich linii terminala agenta.

## Kanały nazwane, wątki i wybudzanie (2026-09-04)

Rozszerzenie pod zespół Architekt/Programista/Tester (operaty). Kanał grupy (`btmsg post/read`
bez nazwy) zostaje bez zmian; obok niego są kanały nazwane z własnym ACL, niezależnym od
przynależności agenta do grupy.

- **Tabela `comms_channels`**: `name` (unikalna, `[a-z0-9_-]{1,32}`, `#` opcjonalny w API),
  `description`, `read_groups`, `write_groups`, `wake_groups` (CSV nazw grup lub `*`),
  `require_thread` (NULL = wg konfiguracji `channel_require_thread`, 0/1 = per kanał).
  Operator zawsze czyta i pisze. Stan odczytu per login w `comms_channel_state`.
- **Wiadomości**: `comms_channel_messages.channel_id` (NULL = kanał grupy), `thread_id`
  wyciągany serwerowo z pierwszego `[ABC-123]` w treści (`db.extract_thread`), także dla DM
  (`comms_messages.thread_id`). Kanał z `require_thread` odrzuca post bez taga (HTTP 400).
- **Wybudzanie** (`/api/unread`, linie `wake: name=N,...` i `mention: #kanał login: podgląd`):
  nowe posty innych autorów na kanałach z `wake_groups` obejmujących grupę agenta oraz wzmianki
  `@login` (ścisłe dopasowanie: `@dev` ≠ `@devops` ≠ `mail@dev`) na każdym czytelnym kanale.
  Autor nigdy nie budzi sam siebie; przeczytanie kanału (`btmsg read #kanał`) kasuje sygnał.
  Notifier łączy DM, kanał grupy, kanały budzące i wzmianki w jedną linię `[COMMS]` z listą
  poleceń do wykonania.
- **API agenta**: `GET /api/channels` (czytelne kanały z `[r|rw] [wake]` i unread),
  `POST /api/post {channel, content}`, `GET /api/channel?name=…[&all=1&peek=1]`,
  `GET /api/thread/<ZAD-nnn>` (wszystko z tagiem, które agent może widzieć: własne DM + czytelne
  kanały). CLI: `btmsg channels`, `btmsg post #zadania "[ZAD-001] …"`, `btmsg read #zadania`,
  `btmsg thread ZAD-001`.
- **API admina**: `GET/POST /api/admin/channels`, `POST /api/admin/channels/<name>` (zmiana pól),
  `DELETE /api/admin/channels/<name>`, `POST /api/admin/channel/%23<name>/post`,
  `GET /api/admin/channel/%23<name>`, `GET /api/admin/zad/<ZAD-nnn>`; klucz konfiguracji
  `channel_require_thread`.
- **Widok operatora**: kanały nazwane w sekcji CHANNELS (klucz `#nazwa`), nagłówek z macierzą
  read/write/wake, wysyłka z pola compose jako operator.
- **Zestaw dla operaty** (seed na hubie): `#zadania` (write A,P,T; wake A,P,T; tag wymagany),
  `#bledy` (write P,T; tag wymagany), `#decyzje` i `#wdrozenia` (write A; tag opcjonalny);
  wszystkie czytelne dla wszystkich.

## Obecność i heartbeat (R64, 2026-09-07)

Kółko przy agencie ma mówić, co dzieje się w jego zakładce — nie co agent
kiedyś o sobie ogłosił. Wcześniej pracujący agent bywał biały, a wyłączona
maszyna zielona.

| status | znaczenie | kto ustawia |
|---|---|---|
| `free` | proces żyje, prompt czeka | heartbeat klienta |
| `busy` | proces żyje i pisze na terminalu (okno 20 s) | heartbeat klienta |
| `offline` | zakładka zamknięta, proces skończony albo cisza > 90 s | klient natychmiast / hub przez wygaszanie |
| `stopped` | agent wyłączony przez operatora | operator (heartbeat tego nie cofa) |
| `online` | stan przejściowy: rejestracja przed pierwszym heartbeatem | rejestracja |

* Klient hostujący zakładkę wysyła `POST /api/status {source: "heartbeat"}` co
  **30 s** (`comms.heartbeat_sec` w `options.json`; wygaszenie to trzy okna,
  domyślnie 90 s, okno „busy” 20 s). Regułę przeliczania sygnałów na status
  trzyma `comms/presence.py::presence_from_signals(alive, last_output_ts,
  prompt_idle, now)` — czysta funkcja, testowana bez GTK.
* Zamknięcie zakładki albo koniec procesu agenta wysyła `offline` od razu,
  bez czekania na wygaszenie.
* Hub gasi agentów bez sygnału w wątku `comms-presence-sweep`
  (`CommsDB.sweep_stale`), emitując zdarzenie `status`. Restart hubu ustawia
  wszystkich na `offline` do pierwszego heartbeatu.
* `session_end` **starej** zakładki nie gasi agenta, który ma otwartą nowszą
  sesję — przeładowanie agenta wysyła oba zdarzenia w odwrotnej kolejności.
* `btmsg status busy "notatka"` zapisuje wyłącznie notatkę i podpowiedź.
  Format `btmsg who` zostaje bez zmian (czytają go worker Skryby i silnik);
  agenci bez sygnału dostają dopisek `· brak sygnału od 4 min`.
* Kółka w widoku operatora rysuje `presence.status_markup` (markup Pango
  z kolorem), a nie emoji — emoji renderowały się różnie zależnie od czcionki.

## Wybudzanie z potwierdzeniem (R64)

`POST /api/admin/agents/<login>/wake` zleca wstrzyknięcie koperty `[COMMS]`
w zakładce agenta i **czeka na potwierdzenie klienta** (domyślnie 5 s):

* `no_tab` — agent nie ma otwartej sesji, nikt nie hostuje zakładki (odpowiedź natychmiast);
* `delivered` — klient wstrzyknął kopertę i potwierdził przez `/api/wake/ack`;
* `timeout` — zakładka istnieje, ale nie potwierdziła w czasie.

Wybudzenie **omija strażnika pisania** (`bypass_guard`): operator świadomie
przerywa pracę agenta. Zwykłe powiadomienia dalej czekają na spokojny moment,
a pasek Comms pokazuje powód wstrzymania („wstrzymane: operator pisze w tej
zakładce (12 s)”) i przycisk „Dostarcz teraz”.

## Kanały przy instalacji

`install.sh` na maszynie z `comms.mode = "server"` dosiewa kanały nazwane
z `defaults/comms_channels.json` (albo `~/.config/bterminal/comms_channels.json`):
brakujące zakłada, istniejących nie rusza. Start hubu niczego nie dosiewa —
kanał skasowany świadomie nie wraca przy restarcie.

## Wygląd i avatary (R66, 2026-09-07)

Okno rozmowy czyta się jak komunikator: cudze wiadomości po lewej z avatarem
i drobnym szarym nagłówkiem `login HH:MM`, własne po prawej na żółtym tle,
bez avatara i z samą godziną. Kolejne wiadomości tego samego nadawcy sklejają
się w blok, dni rozdziela separator (`dziś`, `wczoraj`, `dd.mm.rrrr`), a
u góry wątku „Wcześniejsze rozmowy” doczytuje historię sprzed bieżącej sesji.

**Szerokość dymka** idzie za szerokością okna: do 70 %
(`comms_view.BUBBLE_WIDTH_RATIO`) szerokości wątku, nie mniej niż 320 px
(`BUBBLE_MIN_PX`), tak samo po lewej i po prawej. Sufit ustawiany jest
marginesem od przeciwnej krawędzi wiersza i przeliczany przy każdej zmianie
rozmiaru okna, więc na szerokim ekranie dymki nie kończą się w połowie, a na
wąskim tekst zawija się od nowa zamiast uciekać poza okno.

Klasy CSS (definicje w `config.py::_build_css`, po jednym komplecie kolorów
na motyw jasny i ciemny):

| klasa | do czego |
|---|---|
| `comms-msg-left` / `comms-msg-right` | dymek cudzy (jasnoszary) i własny (żółty) |
| `comms-msg-head` | nagłówek nad dymkiem i wiersz dostarczenia |
| `comms-day-sep` | separator dnia |
| `comms-thread` / `comms-list` | tło wątku i listy rozmów |
| `comms-presence-{free,busy,online,offline,stopped}` | kółko stanu na avatarze |

W kanale każdy nadawca jest po lewej z avatarem, a jego nazwa ma stały kolor
z ośmioelementowej palety wybieranej hashem loginu; posty operatora idą po
prawej na żółto jak w rozmowie bezpośredniej. W treści `@login` jest
pogrubiony, a `[ZAD-nnn]` klikalny (otwiera wątek zadania).

**Czcionka.** `options.json` → `comms.font {family, size}`; pusta rodzina
znaczy systemową bezszeryfową, rozmiar w punktach (domyślnie 10). Ustawiana
w Opcjach → Comms → „Czcionka komunikatora”, wchodzi w życie od razu.
**Enter** wysyła, **Shift+Enter** (i nadal Ctrl+Enter) robi nową linię.

### Avatary

Źródłem prawdy jest hub: `~/.config/bterminal/comms/avatars/<login>.png`
(zapis zawsze PNG 64×64, wejście PNG albo JPG do 512 kB).

| Metoda | Ścieżka | Kto |
|---|---|---|
| GET | `/api/avatar/<login>` | agent albo operator; `ETag` + `304`, nagłówek `X-Avatar-Source: hub\|identicon` |
| POST | `/api/admin/avatar/<login>` | operator; `{"png_base64": …}` |
| DELETE | `/api/admin/avatar/<login>` | operator |

Zmiana avatara emituje zdarzenie `avatar`, po którym klienci zapominają
obrazek z pamięci i pobierają go ponownie. W panelu operatora służą do tego
przyciski „Ustaw avatar…” i „Usuń avatar”; komplet plików wgrywa się skryptem
`tools/comms_avatars_seed.py <katalog>` (login z nazwy pliku).

**Identikon.** Gdy hub nie ma pliku, klient rysuje deterministyczny obrazek
z `sha256(login)`: siatka 5×5 symetryczna względem pionowej osi, kolor z tego
samego hasza (HSL ze stałym nasyceniem 0,55 i jasnością 0,45, czytelny na obu
motywach). Ten sam login wygląda tak samo na każdej maszynie. Część licząca
siatkę i kolor (`comms/avatars.py`) jest czysta i testowalna bez GTK;
rysowanie idzie przez cairo, a gotowe obrazki leżą w pamięci i w
`~/.cache/bterminal/avatars/`.

## Plan floty: cel, kamienie i graf zadań (Wieża Floty F3, ZAD-063)

Użytkownik ma widzieć cel tygodnia i drogę do niego w panelu, nie w pliku (AUDYT-003 §2.2).
Źródłem prawdy zostaje jednak repo: `zadania/PLAN.md`. Hub trzyma tylko **lustro** tego pliku
w `fleet_plan_node` i `fleet_plan_edge`, a import jest ZASTĄPIENIEM, nie scalaniem — węzeł
usunięty z pliku znika z panelu, bo graf ma pokazywać drogę, którą ktoś planuje, a nie sumę
wszystkiego, co kiedyś zaplanowano.

Format `PLAN.md` to wąski podzbiór YAML-a, parsowany przez `bterminal/comms/plan.py` **bez
PyYAML** (w BTerminalu nie ma ani jednego importu `yaml` ani wpisu w zależnościach, a panel ma
działać wszędzie). W zamian każdy błąd podaje numer linii:

    ---
    cel: Zamknąć PRB-011 i błędy ZAD-046
    kamienie:
      - K1: Bezpieczeństwo najemcy
      - K2: Operat mówi prawdę
    wezly:
      - id: ZAD-058
        kamien: K1
        watek: glowny
      - id: ZAD-063
        kamien: K2
        watek: poboczny
        zalezy_od: ZAD-058
    ---

Odrzucane jest: brak bloku `---`, brak celu, nieznany klucz, zły identyfikator węzła lub
kamienia, zły `watek`, nieznane pole węzła, węzeł dwa razy, kamień nieistniejący, zależność od
węzła spoza planu, zależność od siebie oraz **cykl** (ze ścieżką w komunikacie). Cykl jest
błędem, nie ostrzeżeniem: droga, która wraca do siebie, nie mówi, co robić najpierw.

`status` węzła nie stoi w planie — jest w kartach `zadania/ZAD-nnn.md`. Czyta je `btfleet`,
bo on jeden ma repo pod ręką, i wysyła do hubu mapę `{ZAD-nnn: status}`; węzeł bez karty
dostaje `brak_briefu` (w panelu czerwona ramka). Plan może wyprzedzać briefy i to jest stan
do pokazania, nie błąd.

    btfleet plan import zadania/PLAN.md     # rola architekt albo operator
    btfleet plan show                      # co hub ma w lustrze
    btfleet goal                           # cel tygodnia

ACL: wgrywa architekt albo operator (odmowa zostawia `fleet_plan_denied` w audycie), czyta
każdy zalogowany — droga do celu nie jest tajna, tajne są alarmy o ludziach (F5).

`CommsDB.fleet_thread_of(login)` zwraca wątek agenta i jego ZAD w toku: wątek bierze się
z grafu, a nie z deklaracji — agent z choć jednym niezamkniętym zadaniem z wątku głównego
pracuje w głównym. Tego używa `btmsg me` (kryterium 4).

## Reguły postów, przegląd i alarmy (Wieża Floty F5, ZAD-061)

Powód z pomiaru (AUDYT-002): w dwa dni 704 posty i 1,31 mln znaków, 82 % postów wołało
architekta, 47 % zostało bez odpowiedzi. Reguły z `docs/agenci/README.md` §6a obowiązywały
z opisu ról — czyli tylko wtedy, gdy ktoś je pamiętał. Teraz `POST /api/post` odrzuca post,
który je łamie, i **mówi, co zrobić zamiast**: odrzucenie ma uczyć formatu, nie tylko blokować.

Sprawdzenia są czystymi funkcjami w `bterminal/comms/rules.py`; `CommsDB.post_channel`
dostarcza im kontekst (loginy, ogon wątku, progi) i podnosi `CommsError` z instrukcją.

| Reguła (§6a) | Odrzuca, gdy | Klucz w `comms_config` |
|---|---|---|
| p. 2 limit długości | post dłuższy niż limit | `post_max_chars` = `1200` |
| p. 3 wzmianki | post woła więcej loginów niż limit | `post_max_mentions` = `2` |
| p. 3 architekt | wołanie roli `architekt` bez `DECYZJA:`/`BLOKADA:` albo więcej niż raz | — |
| p. 5 kanał zgłoszeń | post na `#bledy` bez `[ZAD-nnn][Bk]` ani `[PRB-nnn]` | — |
| p. 5 jeden ZAD = jeden kanał | ten sam `[ZAD-nnn]` na drugim kanale | `post_single_channel_exempt` = `decyzje` |
| p. 4 dwie rundy | A-B-A-B bez artefaktu, a piąty post nie jest ani eskalacją, ani artefaktem | — |

Wyłączenia, świadome: **operator** nie podlega regułom (człowiek przy konsoli), kanał grupy
nie podlega regułom o kanałach (nie jest kanałem nazwanym), a `#decyzje` jest zwolniony
z „jednego kanału", bo wpis `[D-…]` przy numerze ZAD to dziennik decyzji (§6a p. 7), nie druga
rozmowa o zadaniu. Całość wyłącza `post_rules` = `0` — do jednorazowego wklejenia czegoś
dłuższego, świadomie i na chwilę.

Architekt jest rozpoznawany **po roli**, nie po nazwie konta (`comms_agents.role = architekt`),
więc zmiana loginu nie wyłącza reguły. Artefaktem jest numer PR-a, hash commita albo ścieżka
pliku — post, który go niesie, jest nową rundą, bo reguła mówi „bez nowego artefaktu"; bez tego
wyjścia blokowałaby właśnie zejście z rozmowy na kod.

`btmsg digest [--peek]` (`GET /api/fleet/digest`) daje per ZAD: ile postów doszło od Twojego
ostatniego przeglądu (własne się nie liczą), otwarte `DECYZJA:` — czyli pytania, po których
rola architekta się nie odezwała — i ostatni artefakt w wątku. Otwarta decyzja zostaje
w przeglądzie, dopóki nie dostanie odpowiedzi; to jest odpowiedź na te 47 %. Znacznik przeglądu
trzyma `fleet_review(login, thread)`, `--peek` go nie przesuwa.

Kto co widzi (ACL z §1 AUDYT-003, decyzja architekta z 2026-09-08, wariant B): alarmy floty
są dla **operatora i roli architekt** — mówią, kto z kim się zapętlił i kto pracuje bez briefu,
czyli są oceną pracy, nie daną techniczną. Pozostali agenci mają **własny wycinek**: przegląd
pokazuje im wyłącznie wątki, w których sami się odezwali, i w nich to, co napisali inni.
`GET /api/fleet/alerts` odpowiada wtedy 403 z wpisem `fleet_alerts_denied` w audycie.

`btmsg alerts [--peek]` (`GET /api/fleet/alerts`) liczy pięć alarmów z §5 raportu AUDYT-003
i pamięta je w `fleet_alert(kind, thread, detail)`:

| Alarm | Warunek | Próg |
|---|---|---|
| `thread_no_arbiter` | wątek bez ani jednego postu roli architekt | `fleet_thread_posts` = `20` |
| `ping_pong` | posty dwóch agentów na przemian, bez artefaktu | `fleet_ping_pong` = `4` |
| `prb_without_zad` | wątek `[PRB-nnn]` bez wejścia architekta, czyli bez numeru ZAD | `fleet_prb_hours` = `2` |
| `work_without_brief` | wątek `[ZAD-nnn]` bez postu roli architekt z `STATUS: plan` | — |
| `wrong_channel` | wątek na więcej niż jednym kanale (poza zwolnionymi) | — |

Dwa miejsca, w których alarm jest dziś **przybliżeniem** i wiadomo, czym go zastąpić:
`work_without_brief` wnioskuje o istnieniu briefu z postu architekta (decyzja z 2026-09-08,
wariant B) — rejestr z CLI/`PLAN.md` przyjdzie w ZAD-063 i podmieni źródło; `prb_without_zad`
nie zna krytyczności PRB, bo hub jej nie widzi, więc liczy każdy `[PRB-nnn]` bez arbitra.

## Supersedes

Wiadomość z `supersedes=<id>` unieważnia wcześniejszą własną wiadomość: znika z
nieprzeczytanego inboxa odbiorcy, w widoku `--all` ma znacznik `[SUPERSEDED]`.

## Testy

* `tests/test_comms_db.py` — 27 testów warstwy danych (schemat, TOFU, ACL, sesje, retencja).
* `tests/test_comms_server.py` — 16 testów HTTP na porcie efemerycznym (auth, ACL, admin, współbieżność).
* `tests/test_comms_plan.py` — 21 testów parsera `PLAN.md` i narzędzia `btfleet`
  (cykl, brak kluczy, numery linii, statusy z kart, wydruk drzewa).
* `tests/test_comms_rules.py` — 25 testów reguł §6a jako czystych funkcji
  (limity, wzmianki, prefiks architekta, kanały, dwie rundy, artefakty).
* `tests/test_comms_identity.py` — rejestracja zakładki przeciw żywemu hubowi, env, intro.
* `tests/test_spawn_ai_cli.py` — eksporty env w prologu spawnu.
* `tests/test_comms_component.py` — 3 testy w prawdziwym procesie BTerminal (xvfb):
  hub w procesie, rejestracja zakładki + sekcja intro + zapis tokenu + `[COMMS]`
  po wiadomości operatora + koniec sesji, pin panelu (`/api/window/sidebar/show`).
* `tests/e2e/test_cli_tools_smoke.py::test_btmsg_*` — CLI przeciw hubowi w procesie testu.
* `tools/comms_e2e_scenario.py` — scenariusz wieloagentowy przez LAN (bt2 → hub na bt1),
  35 sprawdzeń: grupy, ACL, DM/reply, 403 + audyt, supersedes, kanał, sesje, monitor.
* `tests/test_comms_presence.py` — reguła obecności, interwały i kółka (R64).
* `tests/test_comms_avatars.py` — identikon (determinizm, symetria, kolor), przechowywanie
  i API avatarów (ETag, 304, wgranie, usunięcie, ACL, zdarzenie) (R66).
* `tools/comms_presence_scenario.py` — obecność od A do Z na hubie w procesie:
  busy/free w `who`, offline po zamknięciu zakładki, wygaszenie po ciszy,
  przeładowanie agenta, wybudzenie `no_tab`/`delivered` (`--fast` = progi 3 s).

Wynik 2026-09-02 na VM: 78 unit + 3 komponentowe + 3 smoke zielone; scenariusz 35/35;
zakładka na bt3 (tryb klienta) dostała `[COMMS]` od operatora z bt1 po ~10 s.
Zrzuty panelu: `smoke-logs/comms-e2e/`.

## Maszyny testowe

`tools/vm_provision.sh` (host): `create N` → Ubuntu Server 24.04 unattended z
`tools/vm_agent_user_data.yaml` (SSH, klucz hosta, sudo bez hasła); `bootstrap N` →
XFCE + zależności + rsync repo + `./install.sh --headless`. Aliasy SSH `bt1..bt3`.

## Wieża Floty F1 — zużycie tokenów (ZAD-060, 2026-09-08)

Do tej pory nikt nie widział, ile tokenów zużywa który agent: dane leżały w plikach
JSONL na maszynach agentów, a pasek statystyk pokazywał tylko bieżącą zakładkę
(AUDYT-002 E4/E5). Hub zbiera je teraz sam i pokazuje w jednym miejscu.

**Skąd biorą się liczby.** Zakładka co drugi obrót heartbeatu (czyli co 60 s przy
`HEARTBEAT_SEC = 30`) liczy `parse_session_stats` tego samego providera, którego
używa pasek statystyk, i wysyła **deltę** od poprzedniego zgłoszenia:
`POST /api/fleet/usage`. Deltę liczy klient, bo tylko on pamięta, ile już wysłał dla
danej sesji — hub nie zna historii pliku i nie odtworzyłby jej po restarcie.
Kluczem sesji jest nazwa pliku JSONL bez rozszerzenia (`comms/fleet.py::session_key`),
stała między restartami zakładki, więc restart nie dubluje sumy. Brak przyrostu =
brak żądania. Wysyłane są **wyłącznie liczby** — nigdy treść rozmowy ani ścieżka pliku.

**Okna limitu planu.** Próbkuje je hub, nie klient: poświadczenia planu leżą na hoście
operatora. Wątek `CommsServer._plan_loop` co 5 minut woła `fetch_plan_usage` i zapisuje
`fleet_plan_usage`. Brak poświadczeń, brak sieci albo nieznany kształt odpowiedzi = zero
wierszy i **jedno** ostrzeżenie w logu, nie wyjątek i nie zalew powtórzeń.

**API odczytu.**

| trasa | kto widzi | uwagi |
|---|---|---|
| `POST /api/fleet/usage` | agent (swoje) | `{entries: [...]}` albo pojedynczy wpis |
| `GET /api/fleet/usage?since=&group_by=login\|hour\|login_hour` | operator i rola `architekt` — cała flota; pozostali wyłącznie własny login | zakres tnie hub po roli, nie klient po prośbie |
| `GET /api/fleet/plan_usage?since=&latest=1` | każdy agent | limit dotyczy całego konta |

Tokeny ważone liczy hub: `out×5 + in×1 + cache_w×1,25 + cache_r×0,1`. Współczynniki
siedzą w `comms_config` (`fleet_weight_*`), żeby panel, `btmsg me` i API nie mogły
pokazać trzech różnych liczb.

**Model danych.** `fleet_usage(ts, login, session_id, host, model, in_tok, out_tok,
cache_r, cache_w, cost_usd, source, zad)` i `fleet_plan_usage(ts, window, model,
utilization, resets_at)`. Obie w `_SCHEMA` jako `CREATE TABLE IF NOT EXISTS`, więc
migracja jest idempotentna — baza hubu działa produkcyjnie i druga migracja nie może
jej ruszyć.

**Widok.** Panel Comms → zakładka *Tokens*: paski 5 h / 7 d / 7 d model z `resets_at`,
tabela per agent (tokeny ważone dziś, tempo z ostatnich 3 h, koszt, ostatni sygnał)
i doba w słupkach godzinowych. Odświeżanie co 60 s, gdy zakładka jest na wierzchu;
brak danych mówi to zdaniem, a nie pustym widgetem. `btmsg me` dopisuje własne tokeny
dnia — agent widzi wyłącznie siebie.

**Czego to jeszcze nie robi:** rekomendacji ani estymaty (F4), sterowania (F2), fokusu
(F3) i wariantu OTLP. Kolumna `fleet_usage.zad` jest przygotowana, ale dziś zostaje NULL.

**Testy.** `tests/test_comms_fleet.py` (delta, okna planu, baza, kontrakt na próbkę
JSONL z `tests/fixtures/`), `tests/test_comms_server.py` (trasy i ACL),
`tests/test_comms_panel_tokeny.py` (widok pod Xvfb). Próbka JSONL pilnuje formatu,
którego nie kontrolujemy — gdy test padnie, najpierw sprawdź, czy CLI nie zmieniło
nazw pól w `usage`.

## Rola i rejestracja (poprawka 2026-09-08 po przeglądzie hubu)

- `POST /api/register` z join tokenem **nie nadaje ról uprzywilejowanych** (`architekt`): konto powstaje jako
  `agent`, a próba jest w `comms_audit` jako `role_downgraded`. Rolę architekta nadaje operator: rejestracja
  tokenem admina albo `POST /api/admin/agents/<login>` z polem `role`.
- Ponowna rejestracja istniejącego konta odświeża opis i hosta, ale **rolę zostawia** — konto nie może jej sobie
  zmienić. Wszystkie ACL floty (przegląd, alarmy, zużycie, plan) stoją na roli z bazy.
- Każde wywołanie bazy to transakcja `BEGIN IMMEDIATE` (pisarze w kolejce z `timeout`, bez `SQLITE_BUSY_SNAPSHOT`
  przy odczyt→zapis w wielu wątkach).

## Konfiguracja hubu (`POST /api/admin/config`)

Dozwolone klucze: `default_policy`, `retention_per_pair`, `retention_per_channel`, `open_registration`, `join_token`,
`channel_require_thread`, reguły postów `post_rules` (1/0), `post_max_chars` (1200), `post_max_mentions` (2),
`post_single_channel_exempt` (CSV kanałów, domyślnie `decyzje`), alarmy `fleet_thread_posts` (20), `fleet_ping_pong` (4),
`fleet_prb_hours` (2), `fleet_brief_posts` (3), `fleet_brief_minutes` (30), wagi tokenów `fleet_weight_out` (5),
`fleet_weight_in` (1), `fleet_weight_cache_w` (1.25), `fleet_weight_cache_r` (0.1).

Alarmy floty (`fleet_alert`) mają stabilny klucz `(kind, thread, detail)` bez liczb (liczby są w polu `info`),
`raised_at` od pierwszego wystąpienia i `resolved_at`, gdy warunek ustał. `btmsg alerts` i `btmsg alerts --peek`
pokazują ten sam zbiór alarmów otwartych; różnią się tylko tym, czy hub zapisuje wynik.

## Fokus, przegląd i widok Przegląd (Wieża Floty F3, ZAD-063 — dokończenie)

- **Hooki fokusu.** Sesja z tożsamością agenta startuje z `--settings '<json>'` (`providers/claude.py`, `focus.hook_settings_json`):
  `UserPromptSubmit` → `btfocus prompt` wstrzykuje cel tygodnia, wątek agenta i prośbę o pierwszą linię
  `[FOKUS: główny|poboczny] [ZAD-nnn]`; `Stop` → `btfocus stop` czyta linię z transkryptu i wysyła `POST /api/fleet/focus`.
  Hook nigdy nie blokuje sesji (zawsze kod 0), cel buforuje 60 s, tożsamość bierze z `BTERMINAL_*`. Wyłączenie per sesja:
  `provider_options.no_focus_hooks: true`. `btfocus` jest w `install.sh` i w obrazie `docker/agent`.
- **API.** `POST /api/fleet/focus` (tura z tagiem), `GET /api/fleet/focus?hours=6` (tury per login/wątek + `share_main_pct`;
  operator i architekt widzą flotę, reszta własny login), `GET /api/fleet/overview` (kafle: cel, zadania w toku, PRB otwarte,
  otwarte `DECYZJA:`, alarmy, fokus, zużycie dziś — tylko operator i architekt), `GET /api/me` ma linie `goal`, `thread`, `zad`.
- **Import planu.** `btfleet plan import PLAN.md [--cel CEL.md]`: cel = sekcja „## Cel” z `CEL.md` obok planu (albo `cel:` z planu);
  ACL sprawdzane przed parsowaniem; poprzednia treść w `fleet_plan_history`; ciało żądania do 1 MB; blok `---` może stać po
  nagłówku markdown; cykl w `zalezy_od` wykrywany bez rekursji. `btfleet focus`, `btfleet overview` — to samo z konsoli.
- **Alarm `work_without_brief`** uznaje brief, gdy węzeł planu ma status z karty ZAD (`≠ brak_briefu`) albo gdy rola architekta
  napisała „STATUS: plan”; nie alarmuje przed `fleet_brief_posts` postami i `fleet_brief_minutes` minutami.
- **Widok Przegląd** (pierwsza zakładka panelu Comms): cel, kafle, graf cel → kamienie → zadania (Cairo; kolor = status,
  szare = wątek poboczny, czerwona ramka = brak briefu), kolejka „Co wymaga decyzji” z alarmów i otwartych decyzji, przycisk
  „Kopiuj meldunek” (gotowa linia `[ZAD-nnn] DECYZJA: …`), odświeżanie co 60 s, gdy zakładka jest na wierzchu.

## Sterowanie flotą (Wieża Floty F2, ZAD-062)

- **Stan pożądany** `fleet_desired(login, enabled, model, effort, max_turn_tokens, wake_interval, wake_budget_tools, note, version)`
  ustawia operator (wszystko) albo rola architekt (bez `model`); każda zmiana pola = wiersz `fleet_change_log` i `version+1`.
  `PUT /api/fleet/desired/<login>`, `GET /api/fleet/desired[/<login>]` (agent widzi swój), `GET /api/fleet/status`,
  `GET /api/fleet/log`; z konsoli `btfleet status | effort | pause | resume | budget | log`; w panelu zakładka **Fleet**
  (combo effortu, przełącznik pauzy, wersje pożądana/zastosowana, rozjazd, dziennik).
- **Zastosowanie**: zakładka co obrót heartbeatu (30 s) pobiera swój wiersz; nowa wersja → `fleet_control.plan_actions`:
  `/effort`, `/model` wpisywane jak `[COMMS]` przy spokojnym prompcie; pauza = Esc + „[FLEET] wstrzymany…” i notifier nie
  wstrzykuje kopert; wznowienie = „[FLEET] wznowiony” + `btmsg inbox`. Potwierdzenie `POST /api/fleet/applied` (wersja, host, pid, błąd);
  rozjazd desired≠applied widać w statusie. Przy starcie sesji effort z hubu idzie do argv (`--effort`).
- **Architekt zawsze na Fable** (decyzja użytkownika 2026-09-08): `fleet_architekt_model` (domyślnie `fable`) — zmiana modelu
  roli architekt na inny jest odrzucana także operatorowi; próbka zużycia z innym modelem = alarm `architekt_model_drift`
  i wiadomość do operatora od pseudo-agenta `hub` (raz na dobę na tę samą treść).
- **Budżety egzekwowane hookami** (`btfocus`): `Stop` blokuje turę, gdy `output_tokens` > `max_turn_tokens` (raz, bez pętli);
  `PreToolUse` w turze budzika (`[COMMS]`, `[Budzik]`, `[Poczta]`) odrzuca narzędzie ponad `wake_budget_tools` (domyślnie 4)
  i każdy zapis (Edit/Write, `git commit/push`, deploy, restart) — budzik sprawdza, nie pracuje.

## Budżet limitu planu i rekomendacje (Wieża Floty F4, ZAD-064)

- **Reguła operatora (2026-09-08)**: Architekt zawsze na Fable; pasek Fable (`7d_model`) najwyżej o `fleet_fable_gap_pp`
  (10 pkt) nad paskiem wszystkich modeli (`7d`); a przede wszystkim Fable NIE MOŻE wyczerpać się przed pozostałymi modelami.
  Pasek All zawiera Fable, więc dokładanie agentów na tańszych modelach podnosi All, ale nie obniża Fable — kolejność
  rekomendacji: (1) zdjąć pracę z Fable (agent poza rolą architekta na Fable → model Sonnet; agent z >60 % tur w wątku
  pobocznym → pauza; effort high → medium tam, gdzie tok/h największe; Architekt: effort medium), (2) dopiero potem dokładać
  wąskich agentów, gdy jest dla nich plan.
- **Estymata** (`bterminal/comms/estimate.py`, `GET /api/fleet/estimate`): tempo = regresja liniowa próbek `fleet_plan_usage`
  z 3 h; udział godzin roboczych z aktywnych godzin `fleet_usage` z 7 dni (poniżej doby historii: 0,55 z pomiaru);
  wyczerpanie = pierwsza chwila `u ≥ 100` przed `resets_at`; dozwolone tempo `r* = (cel − u)/godziny_robocze`;
  ocena `obniz` przy `fable_gap`, `fable_first` albo `r/r* > 1,25`, `podnies` przy `r/r* < 0,75`, inaczej `utrzymaj`.
- **Cel budżetu** `fleet_budget` (`PUT/GET /api/fleet/budget`, `btfleet plan-budget set 100 2026-09-12T23:59:00+02:00`).
- **Propozycje** `fleet_proposal` (`POST /api/fleet/propose` liczy i zapisuje, `GET /api/fleet/proposals`,
  `POST /api/fleet/proposals/<id>/accept|reject`): nic nie zmienia się samo; przyjęcie stosuje `fleet_desired_set`
  z ACL decydującego (architekt nie przyjmie zmiany modelu). Panel: Tokeny (cel, estymata, „Zastosuj jako propozycję”),
  Fleet (lista propozycji, Przyjmij/Odrzuć). Alarm `fable_gap` w Przeglądzie liczony z ostatnich próbek planu.

## Harmonogram zmian, karty stanu, btfleetd (Wieża Floty F6, ZAD-065)

- **Harmonogram** (`fleet_schedule` w konfiguracji, `PUT/GET /api/fleet/schedule`, panel Fleet, `btfleet schedule`): dni, `start`,
  `end`, `warn_min`/`checkpoint_min`/`compact_min`, strefa. Hub liczy fazę (`bterminal/comms/shift.py`): work → warn → checkpoint
  → compact → off; `GET /api/fleet/desired/<login>` niesie `phase`, `phase_end_at`, `card`, `resume_id`. Hub co minutę ogłasza
  przejście do `warn` i do `work` na `#ogloszenia` (wybudzenie wszystkich).
- **Klient** (zakładka GTK — `notifier`, albo `btfleetd`) reaguje na PRZEJŚCIA faz (`fleet_control.plan_phase_actions`):
  `warn` → komunikat, `checkpoint` → prośba o `btfleet checkpoint`, `compact` → `/compact zachowaj: …`, `off` → zapis
  identyfikatora sesji (nazwa pliku JSONL) do `fleet_checkpoint` + pauza, `work` po `off` → wznowienie z kartą stanu.
- **Karta stanu**: `btfleet checkpoint --zad --galaz --hash --nastepny --pytania` → `POST /api/fleet/checkpoint`
  (+ plik `~/.config/bterminal/fleet/stan-<login>.md`); `btfleet checkpoints` (operator/architekt). Deterministyczna kotwica
  obok stratnego `/compact`.
- **Wznowienie**: `provider_options.resume_id` (albo `fleet_resume_id`) → `claude --resume <id>`; „Start zmiany”
  (`POST /api/fleet/shift/start`, panel/`btfleet shift-start`) wznawia wstrzymanych i ogłasza start; sesje uruchamia GUI
  albo `btfleetd` (`docs/fleetd.md`) na VM bez GTK: tmux, heartbeat, effort/pauza, fazy, `--resume` z karty.

## Dyspozytor floty i rola `dyspozytor` (Wieża Floty F7, ZAD-066)

- **Rola `dyspozytor`** (uprzywilejowana — nadaje operator tokenem admina; grupa `fleet`): CZYTA całą flotę (status, alarmy,
  przegląd, estymata, karty stanu, dziennik), pisze wyłącznie: DM do architekta (z prefiksem `DECYZJA:`/`BLOKADA:`), DM do
  operatora (`[FLEET] …`), posty na `#fleet`, propozycje (`POST /api/fleet/propose`) i eskalację `POST /api/fleet/nudge/<login>`.
  Nie zmienia `fleet_desired`, planu, budżetu ani harmonogramu (`_fleet_reader` vs `_fleet_admin`). Nigdy na Fable.
- **Skrypt liczy, model ocenia — w zakładce BTerminala** (`bterminal/fleet/steward.py`, `btsteward`; decyzja operatora
  2026-09-08: żadnych agentów w tle, dyspozytor działa jawnie i na abonamencie jak reszta zespołu). Dyspozytor to zwykła
  sesja Claude w zakładce (wpis w `ai_sessions.json` z `agent_identity.role = dyspozytor`, model Sonnet, nigdy Fable).
  Budzi go hub DM-em od pseudo-agenta `hub` (koperta `[COMMS]` jak u każdego agenta): przy NOWYM alarmie floty
  (`fleet_alerts(refresh=True)` liczone co minutę w wątku `comms-fleet-alerts`, w tym `operator_unacked` = `[OPERATOR]`
  do architekta bez jego odpowiedzi po `fleet_ack_minutes`) i co 2 h digestem, o ile ktoś pisał na kanałach.
  Sesja wywołuje `btsteward` (0 tokenów modelu: zdarzenia od poprzedniego wywołania + koperta — cel, ocena budżetu,
  okna, alarmy otwarte; stan w `~/.config/bterminal/steward_state.json`), ocenia i odpowiada przez `btmsg`:
  DM architekt `DECYZJA:`/`BLOKADA:`, DM operator `[FLEET] …`, post `#fleet`. Nic nie stosuje. Tryb pętli z własnym
  `claude -p` został usunięty z CLI (`--once`/`--loop` → błąd z wyjaśnieniem).
  Zastępuje budziki architekta (AUDYT-002 E9); architekt budzi się tylko na `DECYZJA:`/`BLOKADA:`/`[OPERATOR]`.
- **Komunikator w panelu = DM operatora** (`Send as operator` w zakładce Agenci) — bez skoku przez model.
  **Zmiana celu** = akcja strukturalna: `PUT /api/fleet/goal` (operator; pole w zakładce Przegląd): cel w hubie od razu
  maszynowy (hook fokusu w następnej turze każdego agenta) + DM `[OPERATOR] zmiana celu …` do architekta z prośbą o commit
  `zadania/CEL.md` i `btfleet plan import`.
- **Uruchomienie**: konto `dyspozytor` przez `POST /api/register` tokenem admina (`role: dyspozytor`, `group: fleet`),
  ACL `fleet ↔ architects` (`POST /api/admin/acl`), wpis sesji w `ai_sessions.json` BTerminala na maszynie zespołu
  (`provider_options.model: sonnet`, `agent_identity` z tokenem, prompt roli z `docs/agenci/dyspozytor.md` repo operaty)
  i otwarta zakładka. Kanał `#fleet` w `defaults/comms_channels.json` (dosiew przy instalacji; na działającym hubie:
  `POST /api/admin/channels`).
