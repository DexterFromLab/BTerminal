# Wydanie BTerminal 1.6.0 (2026-12-03)

## Co wchodzi

- **Konsylium (`consult council`).** Konsultacja niezależnych agentów na lokalnych CLI — Codex CLI
  i Claude Code; model z OpenRoutera może dołączyć przez Codex CLI. Przebieg: niezależna ocena →
  wzajemna krytyka (koniec wcześniej, gdy wszyscy zbieżni) → raport sprawozdawcy → zdania odrębne.
  Każdy konsultant pracuje tylko do odczytu we własnej zakładce grupy „Konsultacje”; wywołujący
  dostaje zestawienie na stdout, postęp idzie na stderr. Wszystko zostaje na dysku
  w `~/.local/share/bterminal/council/<data>-<tytuł>/` (TASK.md, TRANSCRIPT.md, REPORT.md, surowe
  zdarzenia CLI). `consult council open [ID]` otwiera zapisaną konsultację z powrotem w zakładkach,
  odtworzoną z plików, bez uruchamiania modeli. Pozostałe: `status`, `list`, `show`, `stop`.
- **Grupy zakładek.** Przełącznik `Praca (3) | Konsultacje (2) ●` nad paskiem kart, widoczny tylko
  przy drugiej grupie; ● = nowe wyjście w grupie w tle. Zakładka grupy nie zamyka się po końcu
  procesu („· zakończono”). Prawy przycisk na grupie: „Zamknij wszystkie zakładki tej grupy”.
  Grupy tworzy tylko API sterowania zdalnego (`POST /api/groups/<grupa>/tabs` i trasy po `tab_id`)
  oraz `btctl` (`groups`, `group-tabs`, `group-open`, `group-show`, `tab-text-id`).
- **Poprawki `consult`.** `consult debate --help` pokazuje pomoc zamiast uruchamiać debatę; stdin
  czytany tylko z potoku albo pliku (w powłoce agenta `consult` wisiał); `consult models --check`
  wskazuje modele, których OpenRouter już nie ma; domyślne modele, które istnieją.
- **Testy.** Testy GUI rysują na Xvfb także w sesji Wayland; usunięty wyścig w teście dziennika
  `btctl`.

## Aktualizacja

```bash
cd <katalog repozytorium BTerminala>
git pull
./install.sh
```

Potem restart BTerminala. Zakładki konsylium wymagają sterowania zdalnego na pętli zwrotnej
w `~/.config/bterminal/options.json`:

```json
"remote_control": {"enabled": true, "bind": "127.0.0.1", "port": 7790,
                   "allow_cidrs": ["127.0.0.0/8", "::1/128"]}
```

Bez niego konsylium działa w tle (bez zakładek), a zapis i raport powstają tak samo.

Uwaga: grupa „Konsultacje” istnieje do restartu BTerminala — zakładki nie są przywracane przy
starcie. Dawne konsultacje otwiera `consult council open` (bez ID — ostatnia).

## Cofnięcie

`git checkout v1.5.0 && ./install.sh`. Katalog `~/.local/share/bterminal/council/` zostaje
i nie przeszkadza starszej wersji.
