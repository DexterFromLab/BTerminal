"""bterminal.usage — liczenie zużycia tokenów i kosztu agentów AI.

    pricing    — cennik modeli Claude (wbudowany + nadpisania użytkownika)
                 i koszt pojedynczej odpowiedzi API.
    claude_log — parser logów sesji Claude Code razem z subagentami
                 (deduplikacja po `message.id`, czytanie przyrostowe).

Moduły nie importują GTK — korzystają z nich pasek statystyk zakładki,
provider Claude i okno „Zużycie agentów”.
"""
