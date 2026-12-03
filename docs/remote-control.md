# Sterowanie zdalne zakładkami (R65)

Po co: gdy nikogo nie ma przy maszynie, a zakładka agenta się wysypała albo
`claude` czeka na zalogowanie, praca nie musi stać. Operator z innej maszyny
w tej samej sieci widzi zakładki, otwiera sesję, czyta ekran, wyciąga link
logowania, wpisuje kod i restartuje zakładkę.

To **nie jest** komunikator: hub Comms przenosi wiadomości między agentami,
a sterowanie zdalne dotyczy procesu BTerminala na konkretnej maszynie.
Wybudzenie agenta idzie przez hub (`btmsg`, panel), wpis do terminala przez
ten interfejs.

## Bezpieczeństwo — przeczytaj przed włączeniem

- Połączenie idzie **po HTTP, bez TLS**. Wolno je włączać wyłącznie w sieci
  lokalnej; serwer i tak odrzuca adresy spoza `allow_cidrs` (domyślnie sieci
  prywatne RFC 1918 i loopback) **zanim** sprawdzi hasło.
- Hasło daje pełną kontrolę nad zakładką: `/input` wpisuje dowolny tekst do
  terminala agenta. Plik z hasłem ma prawa 0600 i **osobne hasło na maszynę**.
- Nigdy nie wystawiaj tego portu przez tunel, Cloudflare ani przekierowanie
  portów na routerze.
- Pięć błędnych haseł z jednego adresu blokuje ten adres na 10 minut.
- Każde żądanie zmieniające stan trafia do `~/.config/bterminal/remote_control.log`
  (czas, adres, ścieżka, wynik). Treść wpisu do terminala **nigdy** nie jest
  logowana — tam może być kod logowania; w dzienniku jest tylko jego długość.

## Włączenie

Opcje → **Sterowanie zdalne (LAN)**: pole wyboru, adres nasłuchu, port,
podgląd hasła i przycisk „Wygeneruj”. Albo wprost w `~/.config/bterminal/options.json`:

```json
{
  "remote_control": {
    "enabled": true,
    "bind": "0.0.0.0",
    "port": 7790,
    "token_file": "~/.config/bterminal/remote_token",
    "allow_cidrs": ["192.168.0.0/16", "10.0.0.0/8", "172.16.0.0/12", "127.0.0.0/8"]
  }
}
```

Zmiana działa po restarcie BTerminala. Hasło (64 znaki) powstaje samo przy
pierwszym starcie i **przeżywa restart** — inaczej trzeba by je przepisywać
do konfiguracji klienta po każdym uruchomieniu.

## Klient: `btctl`

```bash
btctl -H bt1 tabs                     # zakładki ze stanem
btctl -H bt1 sessions                 # sesje z ai_sessions.json
btctl -H bt1 open "Programista"       # otwórz sesję po nazwie
btctl -H bt1 text 3 --lines 80        # ostatnie linie ekranu
btctl -H bt1 send 3 "btmsg who"       # wpisz tekst i zatwierdź enterem
btctl -H bt1 login-url 3              # adres logowania z ekranu
btctl -H bt1 restart 3                # zamknij i otwórz tę samą sesję
btctl -H bt1 close 3 [--kill]         # zamknij zakładkę
```

Hosty w `~/.config/bterminal/btctl.json`:

```json
{
  "bt1": {"url": "http://192.168.0.67:7790", "token_file": "~/.config/bterminal/remote_bt1"},
  "bt2": {"url": "http://192.168.0.68:7790", "token_file": "~/.config/bterminal/remote_bt2"}
}
```

`-H` przyjmuje też pełny adres (`btctl -H http://192.168.0.67:7790 tabs`),
hasło można podać przez `BTCTL_TOKEN`. `--json` daje surową odpowiedź serwera.

## API

Nagłówek `Authorization: Bearer <hasło>`. Odpowiedzi w JSON, błędy jako
`{"detail": "…"}`.

| Metoda | Ścieżka | Opis |
|---|---|---|
| GET | `/api/tabs` | zakładki: `idx`, `title`, `session`, `provider`, `run_mode`, `agent_login`, `child_alive`, `state`, `last_output_at`, `docker_container` |
| GET | `/api/sessions` | sesje z `ai_sessions.json` z `open_idx` |
| POST | `/api/sessions/{nazwa}/open` | otwiera sesję (409, gdy już otwarta; `{"force":true}` mimo to) |
| POST | `/api/tabs/{idx}/close` | zamyka zakładkę (`{"kill":true}` = SIGKILL procesu) |
| POST | `/api/tabs/{idx}/restart` | zamknięcie i otwarcie tej samej sesji |
| GET | `/api/tabs/{idx}/text?lines=200` | ostatnie linie ekranu; nagłówek `X-Tab-State` |
| POST | `/api/tabs/{idx}/input` | `{"text":"…","enter":true,"enter_delay_ms":250}` — wpis do PTY, limit 4 kB; Enter idzie **osobno, po opóźnieniu** (CLI traktuje natychmiastowe `\r` jako część wklejki) |
| POST | `/api/agents/{login}/work` | `{"text":"…","restart_if_dead":true,"verify":true,"enter_delay_ms":250}` — **polecenie robocze po loginie hubu**: restart martwej zakładki (czeka na wiersz polecenia), wpis, Enter, sprawdzenie na ekranie, czy wiersz został zatwierdzony, ponowny Enter; odpowiedź `delivered`, `restarted`, `enter_retried` |
| POST | `/api/agents/{login}/restart` | restart zakładki agenta po loginie; czeka do 90 s na wiersz polecenia (`prompt_ready`) |
| GET | `/api/tabs/{idx}/login-url` | adres logowania z ekranu albo 404 |

Stany zakładki: `working` (świeże wyjście na terminalu), `idle`, `exited`
(proces się skończył), `awaiting_login` (na ekranie jest link logowania i nie
ma promptu). `working`/`idle` liczy ta sama funkcja, co obecność agenta
w Comms (`presence_from_signals`), więc oba widoki się zgadzają.

## Grupy zakładek (konsylium, 2026-12)

Polecenie `consult konsylium` otwiera zakładki agentów-konsultantów w osobnej
grupie („Konsultacje”), oddzielnie od zwykłych zakładek użytkownika („Praca”).
Nad paskiem kart pojawia się wtedy przełącznik „Praca (5) | Konsultacje (3)”;
grupa w tle z nowym wyjściem dostaje znacznik ●. Zasady:

- grupy inne niż „Praca” tworzy **wyłącznie** to API; wszystko, co użytkownik
  otwiera z interfejsu, trafia do „Praca” (i przełącza na nią widok);
- otwarcie zakładki przez API nie przełącza widoku i nie zabiera fokusu
  (chyba że `"focus": true`);
- zakładka grupy po zakończeniu procesu **zostaje** z wyjściem do wglądu,
  z dopiskiem „· zakończono” w tytule; zamyka ją użytkownik (menu prawego
  przycisku na przycisku grupy: „Zamknij wszystkie zakładki tej grupy”)
  albo API; pusta grupa znika z przełącznika;
- zakładki grup nie są odtwarzane po restarcie BTerminala;
- zakładki adresujemy stałym `tab_id` (indeksy przesuwają się przy zamykaniu);
  `GET /api/tabs` ma teraz pola `group` i `tab_id` dla każdej zakładki.

| Metoda | Ścieżka | Opis |
|---|---|---|
| GET | `/api/groups` | `[{"name","tabs","active"}]` — „Praca” zawsze pierwsza |
| GET | `/api/groups/{grupa}/tabs` | `[{"tab_id","idx","title","child_alive","state","exit_status"}]`; 404 dla nieznanej grupy |
| POST | `/api/groups/{grupa}/tabs` | `{"title","argv":[…],"cwd","env":{…},"focus":false}` → `{"tab_id","idx","group"}`; proces startuje **bez powłoki**; 409 dla „Praca”, 400 dla złej nazwy albo ciała |
| POST | `/api/groups/{grupa}/show` | przełącza widok na grupę; 404 dla nieznanej |
| GET | `/api/tabs/id/{tab_id}/text?lines=N` | jak `/api/tabs/{idx}/text`, bez pustych wierszy pod ostatnim wyjściem |
| POST | `/api/tabs/id/{tab_id}/title` | `{"title":"Codex · runda 2 · pracuje"}` — tytuł karty |
| POST | `/api/tabs/id/{tab_id}/close` | zamyka zakładkę (proces dostaje SIGHUP; `{"kill":true}` = SIGKILL) |

Nazwa grupy: litery (także polskie), cyfry, spacja i `-_.`, do 40 znaków,
w ścieżce zakodowana procentowo. Proces zakładki dostaje środowisko
BTerminala plus `env` z żądania oraz `BTERMINAL_TAB_ID` i `BTERMINAL_TAB_GROUP`.

Użycie lokalne (sam loopback — tak włącza je konsylium):

```json
{"remote_control": {"enabled": true, "bind": "127.0.0.1", "port": 7790,
                    "allow_cidrs": ["127.0.0.0/8", "::1/128"]}}
```

```bash
export BTCTL_TOKEN=$(cat ~/.config/bterminal/remote_token)
H=http://127.0.0.1:7790
id=$(btctl -H $H group-open Konsultacje --title "Codex · runda 1" --cwd ~/projekt -- codex exec "pytanie")
btctl -H $H group-tabs Konsultacje
btctl -H $H tab-text-id "$id" --lines 40
btctl -H $H tab-title "$id" "Codex · runda 1 · gotowe"
btctl -H $H group-show Konsultacje
btctl -H $H tab-close-id "$id"
```

## Scenariusz: użytkownik nieobecny, agent czeka na logowanie

1. Operator widzi stan: `btctl -H bt1 tabs` → zakładka 2 w stanie
   `CZEKA NA LOGOWANIE`.
2. Wyciąga adres: `btctl -H bt1 login-url 2` → pełny link, sklejony z linii
   połamanych szerokością terminala.
3. Przekazuje link człowiekowi (czatem, telefonicznie). Logowanie w przeglądarce
   robi **zawsze człowiek** — tego kroku nie automatyzujemy.
4. Człowiek oddaje kod, operator wpisuje go do zakładki:
   `btctl -H bt1 send 2 "<kod>"`.
5. Sprawdzenie: `btctl -H bt1 text 2 --lines 30` pokazuje ekran po zalogowaniu.
6. Gdy sesja nie wstała: `btctl -H bt1 restart 2`, a gdy proces wisi —
   `btctl -H bt1 close 2 --kill` i `btctl -H bt1 open "<nazwa sesji>"`.

## Przykłady `curl`

```bash
TOKEN=$(cat ~/.config/bterminal/remote_bt1)
curl -s -H "Authorization: Bearer $TOKEN" http://192.168.0.67:7790/api/tabs | jq
curl -s -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
     -d '{"text":"echo hej","enter":true}' \
     -X POST http://192.168.0.67:7790/api/tabs/2/input
```

## Co się nie zmienia

`debug_rest` (flaga `--debug-rest`) działa jak dotąd: tylko loopback, token
losowany przy starcie, własne trasy używane przez testy. Sterowanie zdalne to
osobny serwer z własną polityką — wspólny jest kształt routera i mostek do
pętli GTK.


## Praca agenta po loginie i znacznik `[PRACA]` (ZAD-111, 2026-09-12)

Dwa problemy z 12 września: (1) `/input` z `enter:true` wpisywał `\r` natychmiast po tekście — Claude Code
brał go za nową linię wklejki i polecenie wisiało w wierszu polecenia; (2) koperta `[COMMS]` budzi agenta
tylko do tury read-only (hook `btfocus`, 4 narzędzia, zero zapisów), więc meldunek na kanale nie uruchamia pracy.

Rozwiązanie:
- `/api/tabs/{idx}/input` wysyła Enter osobno po `enter_delay_ms` (domyślnie 250 ms);
- `/api/agents/{login}/work` + `btctl -H bt1 work <login> "tekst"` — adresowanie po loginie (numery zakładek
  się przesuwają), restart martwej zakładki, weryfikacja na ekranie (`remote_control.prompt_holds`) i ponowny Enter;
  `btctl` na starszym serwerze (bez trasy) robi to samo po stronie klienta dwoma wywołaniami `/input`;
- wiadomość na hubie zaczynająca się od **`[PRACA]`** (DM albo post) budzi adresata do **pełnej** tury — hook
  `btfocus` nie włącza budżetu budzika, gdy koperta niesie ten znacznik. Hub neutralizuje `[PRACA]` w wiadomościach
  od ról innych niż `architekt` i `operator` (`[praca?]`), żeby agenci nie budzili się nawzajem do pracy.

Przykłady:
```
btctl -H bt1 agents
btctl -H bt1 work koordynator "[ZAD-108] zacznij od kopii rejestru i podziału A1–A3"
btctl -H bt1 restart-agent tester
btmsg send junior1 "[PRACA] [ZAD-108] podzadanie A1 — patrz DM koordynatora"
```
