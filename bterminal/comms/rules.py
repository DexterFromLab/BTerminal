"""Reguły postów na hubie — docs/agenci/README.md §6a, egzekwowane przy POST /api/post.

Odrzucony post ma uczyć formatu, a nie tylko mówić „nie”: każda reguła zwraca gotową
instrukcję, co zrobić zamiast. Sprawdzenia są czystymi funkcjami nad treścią i krótkim
ogonem wątku, więc dają się testować bez bazy i bez serwera — baza dostarcza tylko
kontekst (`PostContext`), a decyzję podejmuje `check_post`.

Powód istnienia (AUDYT-002): w dwa dni 704 posty i 1,31 mln znaków, 82 % wołało
architekta, 47 % bez odpowiedzi. Do ZAD-061 reguły obowiązywały z opisu ról i nikt ich
nie liczył w chwili pisania.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

#: Prefiksy, które budzą architekta (§6a p. 3). Inne wołania są zabronione.
ARCHITEKT_PREFIXES = ("DECYZJA:", "BLOKADA:")
#: Regułą jest ROLA, nie osoba — login bierzemy z bazy, a to jest tylko wartość domyślna
#: dla wywołań bez kontekstu (i jedyna dzisiejsza w tej flocie).
ARCHITEKT_ROLE = "architekt"
DEFAULT_ARCHITEKT_LOGINS = frozenset({"architekt"})
#: Kanał zgłoszeń; na nim wolno wyłącznie [ZAD-nnn][Bk] i [PRB-nnn] (§6a p. 5).
REPORTS_CHANNEL = "bledy"

_MENTION_RE = re.compile(r"(?<![\w@])@([A-Za-z0-9][\w.-]*)")
#: Artefakt zeruje regułę dwóch rund: numer PR-a, hash commita albo ścieżka w repo.
_ARTIFACT_RE = re.compile(
    r"(?:\bPR\s*#\d+\b)"                                   # PR #69
    r"|(?:\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b)"  # hash: cyfra I litera, nie „deadbeef”
    r"|(?:(?<![\w:/.@])(?:[\w.-]+/)+[\w.-]+\."               # ścieżka/w/repo.ext (nie URL, nie e-mail)
    r"(?:py|md|sh|java|js|mjs|ts|json|ya?ml|tex|sql|toml|txt|html|css|cfg|ini|xml|po)\b(?![/\w]))"
)
#: Zgłoszenie na #bledy: [ZAD-nnn][Bk] albo [PRB-nnn].
_REPORT_TAG_RE = re.compile(r"\[ZAD-\d+\]\s*\[B\d+\]|\[PRB-\d+\]")


@dataclass
class PostContext:
    """Co baza wie o poście, zanim go zapisze."""

    login: str
    channel: str | None = None
    thread: str | None = None
    #: Loginy, które w ogóle istnieją — tylko one liczą się jako wzmianka.
    known_logins: frozenset[str] = frozenset()
    #: Ogon wątku, od najstarszego: (login, treść, kanał). Wystarczą cztery ostatnie.
    tail: list[tuple[str, str, str | None]] = field(default_factory=list)
    max_chars: int = 1200
    max_mentions: int = 2
    #: Kanały, których reguła „jeden ZAD = jeden kanał" nie dotyczy. `#decyzje` jest
    #: dziennikiem decyzji (§6a p. 7), a nie drugim miejscem na ten sam wątek — wpis
    #: `[D-…]` przy numerze ZAD nie jest rozmową i nie może blokować wątku na #zadania.
    single_channel_exempt: frozenset[str] = frozenset({"decyzje"})
    #: Loginy w roli architekta (§6a p. 3 mówi o roli, nie o nazwie konta).
    architekt_logins: frozenset[str] = DEFAULT_ARCHITEKT_LOGINS


def mentioned_logins(content: str, known: frozenset[str] | set[str]) -> list[str]:
    """Loginy wołane w treści, w kolejności pierwszego wystąpienia, bez powtórzeń.

    Liczą się tylko istniejące loginy — inaczej adres pocztowy albo `@media` w CSS
    podbijałby licznik wzmianek.
    """
    out: list[str] = []
    for m in _MENTION_RE.finditer(content or ""):
        login = m.group(1)
        if login in known and login not in out:
            out.append(login)
    return out


def mention_count(content: str, login: str) -> int:
    """Ile razy treść woła ten login (§6a p. 3 pozwala wołać architekta raz)."""
    return len(re.findall(r"(?<![\w@])@" + re.escape(login) + r"(?![\w-])", content or ""))


def architekt_mentions(content: str, logins: frozenset[str] | set[str]) -> int:
    """Ile razy treść woła kogokolwiek w roli architekta."""
    return sum(mention_count(content, login) for login in logins)


def has_artifact(content: str) -> bool:
    """Czy post niesie artefakt: numer PR-a, hash albo ścieżkę pliku (§6a p. 4)."""
    return _ARTIFACT_RE.search(content or "") is not None


def artifact_token(content: str) -> str | None:
    """Pierwszy artefakt z treści — do pokazania w przeglądzie, żeby „ostatni artefakt"
    był konkretem (PR #69, 40efbf8, bterminal/comms/rules.py), a nie samym „tak"."""
    m = _ARTIFACT_RE.search(content or "")
    return m.group(0) if m else None


def has_architekt_prefix(content: str) -> bool:
    return any(p in (content or "") for p in ARCHITEKT_PREFIXES)


def _rounds_exhausted(content: str, ctx: PostContext) -> str | None:
    """Reguła dwóch rund: A-B-A-B bez artefaktu zamyka wymianę (§6a p. 4).

    Liczymy tylko wtedy, gdy ogon to dokładnie dwaj agenci na przemian i żaden z tych
    czterech postów nie przyniósł artefaktu.

    Dwa wyjścia z zamkniętej wymiany. Pierwsze jest literalnie w regule: „DECYZJA:
    @architekt". Drugie to post, który sam niesie artefakt — reguła mówi „bez nowego
    artefaktu", więc post z numerem PR-a, hashem albo ścieżką jest nową rundą, a nie
    trzecią wiadomością tej samej. Bez tego wyjścia reguła blokowałaby właśnie to, po co
    istnieje: zejście z rozmowy na kod.
    """
    tail = [t for t in ctx.tail if t[0] not in ctx.architekt_logins][-4:]
    if len(tail) < 4:
        return None
    autorzy = [t[0] for t in tail]
    para = set(autorzy)
    if len(para) != 2 or ctx.login not in para:
        return None
    if autorzy[0] == autorzy[1] or autorzy[1] == autorzy[2] or autorzy[2] == autorzy[3]:
        return None                                   # nie na przemian, więc nie dwie wymiany
    if any(has_artifact(t[1]) for t in tail):
        return None
    if has_artifact(content):
        return None
    if has_architekt_prefix(content) and architekt_mentions(content, ctx.architekt_logins) == 1:
        return None
    return ("Dwie wymiany w tym wątku bez nowego artefaktu (" + " → ".join(autorzy) + "). "
            "Trzecia wiadomość może być wyłącznie „DECYZJA: @architekt” z opcjami A/B "
            "(§6a p. 4) albo postem, który niesie artefakt: numer PR-a, hash commita, ścieżkę pliku.")


def check_post(content: str, ctx: PostContext) -> str | None:
    """Instrukcja dla odrzuconego postu albo None, gdy post spełnia §6a.

    Kolejność reguł jest kolejnością naprawy: najpierw to, co autor poprawi skracając
    tekst, potem wzmianki, na końcu reguły o przebiegu wątku.
    """
    content = content or ""
    dlugosc = len(content)
    if dlugosc > ctx.max_chars:
        return (f"Post ma {dlugosc} znaków, limit to {ctx.max_chars} (§6a p. 2). "
                "Dłuższa treść idzie do repo — opis PR, docs/, problemy/ — a na hub tylko "
                "ścieżka albo link. Meldunek: [ZAD-nnn] STATUS: … · do: @login · pytanie tak/nie.")

    wolani = mentioned_logins(content, ctx.known_logins)
    if len(wolani) > ctx.max_mentions:
        return (f"Post woła {len(wolani)} loginów ({', '.join('@' + w for w in wolani)}), "
                f"limit to {ctx.max_mentions} (§6a p. 3). Zostaw tych, od których czegoś "
                "potrzebujesz, i pisz „do: @login”; reszta przeczyta wątek sama.")

    ile_architekta = architekt_mentions(content, ctx.architekt_logins)
    if ile_architekta and not has_architekt_prefix(content):
        return ("Wołanie @architekt wymaga prefiksu DECYZJA: (opcje A/B, ≤ 300 zn.) albo "
                "BLOKADA: (§6a p. 3) — architekt budzi się tylko na nie. Bez decyzji do podjęcia "
                "napisz meldunek bez tej wzmianki.")
    if ile_architekta > 1:
        return (f"Post woła @architekt {ile_architekta} razy; §6a p. 3 pozwala raz. "
                "Zostaw jedno wołanie przy DECYZJA: albo BLOKADA:.")

    if ctx.channel == REPORTS_CHANNEL and not _REPORT_TAG_RE.search(content):
        return (f"Na #{REPORTS_CHANNEL} trafiają tylko zgłoszenia [ZAD-nnn][Bk] i [PRB-nnn] "
                "(§6a p. 5). Wątek zadania prowadź na #zadania.")

    if ctx.thread and ctx.channel and ctx.channel not in ctx.single_channel_exempt:
        inne = [k for _, _, k in ctx.tail
                if k and k != ctx.channel and k not in ctx.single_channel_exempt]
        if inne:
            return (f"Wątek {ctx.thread} toczy się na #{inne[-1]}, a to jest #{ctx.channel}: "
                    "jeden ZAD = jeden kanał (§6a p. 5). Dopisz się tam, gdzie wątek już jest.")

    return _rounds_exhausted(content, ctx)
