"""Plan floty — parser `zadania/PLAN.md` (ZAD-063, AUDYT-003 §2.2).

Plik w repo jest źródłem prawdy, hub trzyma jego lustro. Parser jest czystą funkcją nad
tekstem: nie czyta dysku, nie woła bazy i nie wie, co to hub — dzięki temu testy widzą
dokładnie te same błędy, co architekt przy imporcie.

Świadomie NIE używamy PyYAML: w BTerminalu nie ma ani jednego importu `yaml` i nie ma go
w zależnościach, a panel ma działać wszędzie. Format jest więc wąskim podzbiorem YAML-a,
opisanym niżej i pilnowanym wprost — z komunikatami mówiącymi, która linia jest zła.

Kształt pliku (cały plan w jednym bloku `---`):

    ---
    cel: Zamknąć PRB-011 i ZAD-042, wyczyścić błędy ZAD-046
    kamienie:
      - K1: Bezpieczeństwo najemcy
      - K2: Operat mówi prawdę
    wezly:
      - id: ZAD-058
        kamien: K1
        watek: glowny
        zalezy_od: ZAD-055, ZAD-061
      - id: PRB-019
        kamien: K2
        watek: poboczny
    ---

`status` węzła NIE jest w planie — pochodzi z pliku `zadania/ZAD-nnn.md`, więc wstawia go
ten, kto ma dostęp do repo (CLI importu), a parser zostawia `None`. Węzeł bez takiego pliku
dostaje `brak_briefu`: plan może wyprzedzać briefy i to jest stan do pokazania, nie błąd.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

#: Dozwolone wątki (§6a p. 1: zadanie spoza wątku głównego jest poboczne).
THREADS = ("glowny", "poboczny")
#: Brak pliku ZAD-nnn.md dla węzła planu — stan węzła, nie błąd parsera.
NO_BRIEF = "brak_briefu"

NODE_ID_RE = re.compile(r"^(?:ZAD|PRB)-\d{3,5}$")
MILESTONE_ID_RE = re.compile(r"^[A-Z][A-Z0-9_-]{0,15}$")
_FRONT_RE = re.compile(r"^---[ \t]*\n(.*?)\n---[ \t]*$", re.S | re.M)


class PlanError(ValueError):
    """Plan nie do przyjęcia. Komunikat mówi, co poprawić i w której linii."""


@dataclass
class PlanNode:
    id: str
    kind: str                      # "task" | "problem"
    milestone: str | None = None
    thread: str = "glowny"
    depends_on: list[str] = field(default_factory=list)
    status: str | None = None      # dopisuje importer; None = nie wiadomo

    @property
    def missing_brief(self) -> bool:
        return self.status == NO_BRIEF


@dataclass
class Plan:
    goal: str
    milestones: list[tuple[str, str]] = field(default_factory=list)
    nodes: list[PlanNode] = field(default_factory=list)

    def node(self, node_id: str) -> PlanNode | None:
        return next((n for n in self.nodes if n.id == node_id), None)


def _blad(linia: int | None, tekst: str) -> PlanError:
    gdzie = f"linia {linia}: " if linia else ""
    return PlanError(gdzie + tekst)


def _rozdziel(wartosc: str) -> list[str]:
    """„ZAD-1, ZAD-2" → lista; „-" i puste → []."""
    wartosc = (wartosc or "").strip()
    if not wartosc or wartosc == "-":
        return []
    return [c.strip() for c in wartosc.split(",") if c.strip()]


def parse_plan(text: str) -> Plan:
    """`PLAN.md` → `Plan`; `PlanError`, gdy plik nie nadaje się do importu."""
    # Blok może stać po nagłówku markdown (tytuł, akapit) — liczy się pierwszy blok '---'…'---'.
    m = _FRONT_RE.search(text or "")
    if not m:
        raise _blad(None, "brak bloku planu — plik musi zawierać blok od linii '---' do drugiej '---'")

    cel = ""
    kamienie: list[tuple[str, str]] = []
    wezly: list[PlanNode] = []
    sekcja: str | None = None
    biezacy: PlanNode | None = None

    for nr, surowa in enumerate(m.group(1).splitlines(), start=2):
        linia = surowa.rstrip()
        if not linia.strip() or linia.lstrip().startswith("#"):
            continue
        wciecie = len(linia) - len(linia.lstrip())

        if wciecie == 0:
            klucz, _, wartosc = linia.partition(":")
            klucz = klucz.strip()
            if klucz == "cel":
                cel, sekcja, biezacy = wartosc.strip(), None, None
            elif klucz in ("kamienie", "wezly"):
                if wartosc.strip():
                    raise _blad(nr, f"'{klucz}:' ma być samo w linii, a pozycje pod nim z '- '")
                sekcja, biezacy = klucz, None
            else:
                raise _blad(nr, f"nieznany klucz '{klucz}' — plan zna tylko cel, kamienie i wezly")
            continue

        tresc = linia.lstrip()
        if sekcja == "kamienie":
            if not tresc.startswith("- "):
                raise _blad(nr, "pozycja kamienia musi zaczynać się od '- '")
            ident, _, tytul = tresc[2:].partition(":")
            ident, tytul = ident.strip(), tytul.strip()
            if not MILESTONE_ID_RE.match(ident):
                raise _blad(nr, f"zły identyfikator kamienia '{ident}' — oczekuję np. K1")
            if not tytul:
                raise _blad(nr, f"kamień {ident} bez tytułu")
            if any(k == ident for k, _ in kamienie):
                raise _blad(nr, f"kamień {ident} podany dwa razy")
            kamienie.append((ident, tytul))
            continue

        if sekcja == "wezly":
            if tresc.startswith("- "):
                ident = tresc[2:].partition(":")[2].strip() if tresc[2:].startswith("id:") else ""
                if not ident:
                    raise _blad(nr, "pozycja węzła musi zaczynać się od '- id: ZAD-nnn'")
                if not NODE_ID_RE.match(ident):
                    raise _blad(nr, f"zły identyfikator węzła '{ident}' — oczekuję ZAD-nnn albo PRB-nnn")
                if any(w.id == ident for w in wezly):
                    raise _blad(nr, f"węzeł {ident} podany dwa razy")
                biezacy = PlanNode(id=ident, kind="task" if ident.startswith("ZAD-") else "problem")
                wezly.append(biezacy)
                continue
            if biezacy is None:
                raise _blad(nr, "pole węzła przed pierwszym '- id:'")
            klucz, _, wartosc = tresc.partition(":")
            klucz, wartosc = klucz.strip(), wartosc.strip()
            if klucz == "kamien":
                biezacy.milestone = wartosc or None
            elif klucz == "watek":
                if wartosc not in THREADS:
                    raise _blad(nr, f"watek '{wartosc}' — dozwolone: {', '.join(THREADS)}")
                biezacy.thread = wartosc
            elif klucz == "zalezy_od":
                biezacy.depends_on = _rozdziel(wartosc)
            else:
                raise _blad(nr, f"nieznane pole węzła '{klucz}' — znam kamien, watek, zalezy_od")
            continue

        raise _blad(nr, "linia poza sekcją — pozycje muszą stać pod 'kamienie:' albo 'wezly:'")

    if not cel:
        raise _blad(None, "plan bez celu — pierwsza linia bloku to 'cel: …'")
    plan = Plan(goal=cel, milestones=kamienie, nodes=wezly)
    _sprawdz_spojnosc(plan)
    return plan


def _sprawdz_spojnosc(plan: Plan) -> None:
    """Kamienie muszą istnieć, zależności wskazywać na węzły planu, graf być acykliczny."""
    znane_kamienie = {k for k, _ in plan.milestones}
    znane_wezly = {w.id for w in plan.nodes}
    for w in plan.nodes:
        if w.milestone and w.milestone not in znane_kamienie:
            raise PlanError(f"węzeł {w.id} wskazuje kamień {w.milestone}, którego nie ma w 'kamienie'")
        for z in w.depends_on:
            if z not in znane_wezly:
                raise PlanError(f"węzeł {w.id} zależy od {z}, którego nie ma w planie")
            if z == w.id:
                raise PlanError(f"węzeł {w.id} zależy od siebie")
    cykl = find_cycle(plan)
    if cykl:
        raise PlanError("cykl zależności: " + " → ".join(cykl))


def find_cycle(plan: Plan) -> list[str] | None:
    """Pierwszy znaleziony cykl w `zalezy_od` jako ścieżka, albo None.

    Cykl w planie jest błędem, a nie ostrzeżeniem: graf ma pokazywać DROGĘ do celu,
    a droga, która wraca do siebie, nie mówi, co robić najpierw. DFS jest iteracyjny —
    długi łańcuch zależności nie może skończyć się RecursionError zamiast PlanError.
    """
    nastepcy = {w.id: list(w.depends_on) for w in plan.nodes}
    stan: dict[str, int] = {}                      # 0 = w trakcie, 1 = zamknięty
    for start in [w.id for w in plan.nodes]:
        if start in stan:
            continue
        sciezka = [start]
        stos = [iter(nastepcy.get(start, ()))]
        stan[start] = 0
        while stos:
            try:
                n = next(stos[-1])
            except StopIteration:
                stan[sciezka.pop()] = 1
                stos.pop()
                continue
            if stan.get(n) == 0:
                return sciezka[sciezka.index(n):] + [n]
            if n not in stan:
                stan[n] = 0
                sciezka.append(n)
                stos.append(iter(nastepcy.get(n, ())))
    return None


def apply_task_status(plan: Plan, statusy: dict[str, str | None]) -> Plan:
    """Wstawia statusy z plików ZAD/PRB; węzeł bez pliku dostaje `brak_briefu`.

    Osobna funkcja, bo dysk czyta importer (CLI ma repo), a nie parser ani hub.
    """
    for w in plan.nodes:
        w.status = statusy.get(w.id) or NO_BRIEF
    return plan
