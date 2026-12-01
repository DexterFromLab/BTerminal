# PRB-001 — „Resume last session” otwiera picker z intro promptem jako frazą wyszukiwania

- **Zgłoszone:** 2026-09-09 (BTerminal 1.4.0, Claude Code 2.1.263)
- **Stan:** otwarte, obejście działa
- **Dotyczy:** `bterminal/providers/claude.py::ClaudeProvider.build_argv`

## Objaw

PPM na sesji AI → „Resume last session” nie wznawia ostatniej rozmowy. Zamiast niej
pojawia się interaktywny wybór sesji Claude Code z listą, która nie zawiera tej
właściwej (albo zawiera jedną przypadkową, starą). Wcześniej ta sama ścieżka działała.

Zaobserwowane na sesji `duzy_projekt`
(`project_dir=~/workspace/duzy_projekt`) po awarii aplikacji.
Plik rozmowy był nienaruszony — problem dotyczy wyłącznie sposobu uruchamiania CLI.

## Przyczyna

Przy `provider_options.resume = True` i bez `resume_id` argv wygląda tak
(`providers/claude.py:105` + `:131-133`):

```
claude --resume --dangerously-skip-permissions '<cały intro prompt BTerminala>'
```

W Claude Code 2.1.263 opcja ma argument **opcjonalny**, a pozycyjny tekst po niej
jest traktowany jako fraza wyszukiwania w wyborze sesji:

```
-r, --resume [value]   Resume a conversation by session ID, or
                       open interactive picker with optional search term
```

Intro prompt (kilka KB) trafia więc do pola wyszukiwania w pickerze i odfiltrowuje
niemal wszystkie rozmowy. Starsze wersje CLI ignorowały ten argument przy `--resume`,
dlatego mechanizm działał do tej pory. To regresja po aktualizacji Claude Code,
nie zmiana w BTerminalu.

### Dowód (odtworzone poza BTerminalem)

```
cd ~/workspace/duzy_projekt
script -qec "claude --resume 'You are working inside BTerminal — an SSH/Claude Code terminal with built-in tools' --dangerously-skip-permissions" out.log
```

Ekran: nagłówek „Resume session”, w polu wyszukiwania wklejony intro prompt,
na liście jedna pozycja „1 week ago · main · 115.8KB”, stopka
„Type to Search · Enter to select · Esc to clear”.

## Obejście

Wznowienie konkretnej rozmowy ze zwykłej zakładki terminala:

```
cd <project_dir> && claude --dangerously-skip-permissions --resume <session-id>
```

gdzie `<session-id>` to nazwa najnowszego pliku
`~/.claude/projects/<cwd-z-myślnikami>/<uuid>.jsonl` bez rozszerzenia.

## Proponowana naprawa

„Resume last session” powinno wskazywać rozmowę wprost, zamiast liczyć na picker:

1. Wyznaczyć `resume_id` = najnowszy `*.jsonl` w katalogu projektu Claude dla
   `project_dir` sesji (mechanizm liczenia identyfikatora rozmowy istnieje już
   w `comms/notifier.py`, F6/ZAD-065 — do wydzielenia jako wspólna funkcja).
2. Spawnować `claude --resume <id>` i **nie** dokładać intro promptu jako argumentu
   pozycyjnego — przy wznowieniu kontekst jest już w historii rozmowy
   (założenie zapisane w `fleet/daemon.py:68`).
3. Gdy dla katalogu nie ma żadnej rozmowy — zachować dzisiejsze zachowanie
   (goły `--resume`, picker), ale również bez intro promptu.

Wariant awaryjny, gdyby wyznaczanie identyfikatora okazało się zawodne: `--continue`
(ostatnia rozmowa w bieżącym katalogu). Ta opcja nie przyjmuje wartości, więc intro
prompt zostaje poprawnie potraktowany jako wiadomość.

## Testy do dopisania

- jednostkowy `build_argv`: `resume=True` + niepusty intro prompt → argv **bez**
  pozycyjnego promptu, z `--resume <id>` gdy `resume_id` jest znane;
- jednostkowy: wybór najnowszego `*.jsonl` przy kilku plikach o różnych mtime;
- komponentowy przez REST (`POST /api/debug/session?action=resume`): sprawdzić
  zbudowane argv, a nie sam fakt otwarcia zakładki.

## Uwagi

Ten sam wzorzec (opcja z argumentem opcjonalnym + pozycyjny prompt) dotyczy
`providers/copilot.py:329`. Warto sprawdzić semantykę `copilot --resume` w
aktualnej wersji, zanim ktoś zgłosi bliźniaczy błąd.
