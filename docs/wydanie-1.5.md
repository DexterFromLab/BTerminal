# Wydanie BTerminal 1.5.0 (2026-12-01)

Pierwsze wydanie publiczne (GitHub) od 1.3.x; zawiera też całą linię 1.4.

## Co wchodzi

- **Codex zamiast Aidera.** OpenAI Codex CLI jako trzeci provider obok Claude Code i Copilota.
  Aider i stos Ollama usunięte; stara sesja aidera otwiera się z komunikatem, jak ją przenieść.
- **Liczenie tokenów i kosztu.** Subagenci doliczani, każda odpowiedź API liczona raz, koszt per
  odpowiedź i model; pasek zakładki śledzi proces CLI tej zakładki (także po `/clear`).
- **Narzędzia → Zużycie agentów.** Wszystkie sesje Claude Code, Codexa i Copilota na komputerze:
  tokeny, cache, koszt, tok/h, historia limitów 5 h / 7 dni, projekty / modele / subagenci.
  Indeks w `~/.local/share/bterminal/usage.db`; próbki limitu Claude zapisuje BT co 5 min.
- **Opcje → Ceny modeli.** Cennik Anthropic i OpenAI (z długim kontekstem) do edycji; zmiany
  w `~/.config/bterminal/pricing.json`. Przy abonamencie kwota to równowartość w cenach API.
- **Tłumaczenia.** Okna dialogowe, przyciski Anuluj/OK i komunikaty Dockera w języku BTerminala.
- **Poprawki.** Kółko myszy nie przestawia list w oknach; brak ostrzeżeń kolorów z panelu
  Konsultacje; instalator pokazuje CLI AI w podsumowaniu i sprawdza obsługę ikon SVG.
- **Bezpieczeństwo.** Import ctx nie zapisze pliku poza katalogiem obrazków projektu; systemowego
  konta `hub` w Comms nie da się przejąć rejestracją; `options.json` powstaje z prawami 0600.

## Aktualizacja

```bash
cd <katalog repozytorium BTerminala>
git pull
./install.sh        # instaluje też Codex CLI
```

Potem restart BTerminala. Pierwsze otwarcie „Zużycia agentów” indeksuje logi wstecz (u nas ok.
40 s na 4 GB logów), kolejne odświeżenia trwają poniżej sekundy.

Uwaga: `options.json` dostaje prawa 0600 przy pierwszym zapisie ustawień — starsze kopie pliku
(np. `options.json.corrupt`) warto sprawdzić ręcznie.

## Cofnięcie

`git checkout <poprzednie wydanie> && ./install.sh`. Baza `usage.db` i `pricing.json` zostają
i nie przeszkadzają starszej wersji.
