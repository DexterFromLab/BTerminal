# PRB-002 — alarmy floty wracają dla wątków zamkniętych i historycznych

- **Zgłoszone:** 2026-09-12 (dyspozytor, DM 61653c43; BTerminal 1.4.0 na bt1)
- **Stan:** otwarte, obejście działa (dyspozytor pomija wątki sprzed 12.09 07:00Z i ze statusem końcowym)
- **Dotyczy:** `bterminal/comms/db.py::CommsDB.fleet_alerts` (pętla po `thread_id`)

## Objaw

`btsteward` zgłosił `thread_no_arbiter` dla ZAD-054 — zadanie wdrożone 2026-09-08 (PR 58–62),
93 wpisy na trzech kanałach, ostatni post kilka dni temu. Dyspozytor dostał alarm o wątku, który
nie żyje, i musiał zapytać Architekta, czy go zamknąć (BLOKADA 46addfde, odpowiedź 62f5f81d).

## Przyczyna

`fleet_alerts` iteruje po **wszystkich** `thread_id` w `comms_channel_messages` bez filtra
po wieku ostatniego posta ani po statusie węzła planu. Tabela `fleet_plan_node` (ZAD-063)
ma status z karty ZAD (`wdrozone`, `zamkniete`, …) i jest już wczytywana w tej samej funkcji
(`plan_nodes`), ale służy tylko alarmowi `work_without_brief`. Cztery alarmy wątkowe
(`thread_no_arbiter`, `ping_pong`, `prb_without_zad`, `work_without_brief`) liczą się więc
dla całej historii huba — każdy `--reset` stanu stewarda lub nowy hub przynosi je z powrotem.

## Naprawa (do wykonania PO restarcie huba na bt1 — kod działa w procesie serwera)

1. Przed pętlą alarmów wątkowych pominąć wątek, gdy węzeł planu ma status końcowy
   (`wdrozone`, `zamkniete`, `odrzucone`) **lub** ostatni post jest starszy niż
   `fleet_thread_stale_hours` (nowy klucz konfiguracji, domyślnie 48 h, w `FLEET_DEFAULTS`).
2. Alarmy budżetowe i modelowe (`fable_gap`, `architekt_model_drift`, `operator_unacked`) bez zmian.
3. Test w `tests/test_comms_db.py`: wątek z 25 postami bez architekta, status węzła `wdrozone`
   → brak `thread_no_arbiter`; ten sam wątek ze statusem `w_toku` → alarm jest. Drugi test na próg wieku.

Do czasu naprawy dyspozytor stosuje filtr po dacie i statusie sam (zapisane w jego procedurze
z 2026-09-12: liczy tylko wątki od 12.09 07:00Z). Zmiana nie wymaga wersji — jedna funkcja.
