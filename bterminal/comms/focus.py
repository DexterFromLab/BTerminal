"""Fokus agenta — hook `[FOKUS: główny|poboczny] [ZAD-nnn]` (Wieża Floty F3, ZAD-063).

Trzy czyste funkcje i jeden zapis na dysk, wszystko bez GTK i bez sieci, żeby dało się
sprawdzić testem:

* `hook_settings(...)` — JSON ustawień Claude Code z dwoma hookami: `UserPromptSubmit`
  (wstrzykuje cel tygodnia i prośbę o linię fokusu) oraz `Stop` (odczytuje linię z transkryptu
  i zgłasza hubowi). Podajemy go jako `--settings '<json>'` przy starcie sesji, więc działa tak
  samo natywnie i w kontenerze — bez pliku, bez montowania. Tożsamość hooki biorą ze środowiska
  sesji (`BTERMINAL_*`), więc w JSON-ie nie ma sekretów.
* `prompt_context(...)` — treść wstrzykiwana co turę: cel, wątek agenta, jego ZAD.
* `parse_focus(...)` — z tekstu ostatniej odpowiedzi wyciąga (wątek, zad); brak linii = `nieznany`.
* `last_assistant_text(...)` — ostatnia odpowiedź asystenta z pliku JSONL transkryptu (format CLI jest
  nieoficjalny, więc czytamy ostrożnie i zwracamy pusty napis przy każdej niespodziance).

Powód (AUDYT-003 §4): bez tagu hub nie odróżni pracy na celu od pracy obok celu; tag jest tani,
a fallback po ścieżkach plików zostaje jako sprawdzenie losowej próbki.
"""
from __future__ import annotations

import json
import re

THREADS = ("glowny", "poboczny", "nieznany")
_FOKUS_RE = re.compile(r"\[FOKUS:\s*(g[łl][oó]wny|poboczny|nieznany)\]\s*(?:\[((?:ZAD|PRB)-\d{3,5})\])?", re.I)
_NORM = {"główny": "glowny", "glowny": "glowny", "glówny": "glowny", "głowny": "glowny",
         "poboczny": "poboczny", "nieznany": "nieznany"}


def hook_settings(btfocus: str = "btfocus", timeout: int = 20) -> dict:
    """Ustawienia z hookami fokusu. `btfocus` musi być na PATH sesji (install.sh, obraz agenta)."""
    return {
        "hooks": {
            "UserPromptSubmit": [{"hooks": [{"type": "command", "command": f"{btfocus} prompt",
                                             "timeout": timeout}]}],
            "Stop": [{"hooks": [{"type": "command", "command": f"{btfocus} stop", "timeout": timeout}]}],
            # F2 (ZAD-062): budżet budzika — piąte narzędzie i każdy zapis w turze [COMMS] są odrzucane.
            "PreToolUse": [{"hooks": [{"type": "command", "command": f"{btfocus} tool", "timeout": timeout}]}],
        }
    }


def hook_settings_json(btfocus: str = "btfocus") -> str:
    return json.dumps(hook_settings(btfocus), ensure_ascii=False, separators=(",", ":"))


def prompt_context(goal: str, thread: str | None, zad: list[str] | None) -> str:
    """Tekst dla modelu na początku każdej tury (krótki — idzie do każdej tury każdego agenta)."""
    linie = ["[WIEŻA FLOTY] Cel tygodnia: " + (goal.strip() or "(nieustawiony)")]
    if thread:
        linie.append(f"Twój wątek wg planu: {thread}" + (f"; Twoje ZAD w toku: {', '.join(zad)}" if zad else ""))
    linie.append("Zacznij odpowiedź od jednej linii: [FOKUS: główny|poboczny] [ZAD-nnn] "
                 "(główny = zadanie z wątku głównego planu; poboczny = wszystko inne; bez ZAD, gdy go nie ma).")
    return "\n".join(linie)


def parse_focus(text: str) -> tuple[str, str | None]:
    """(wątek, zad) z linii `[FOKUS: …] [ZAD-nnn]`; bez linii → ('nieznany', None)."""
    m = _FOKUS_RE.search(text or "")
    if not m:
        return "nieznany", None
    watek = _NORM.get(m.group(1).lower(), "nieznany")
    return watek, (m.group(2).upper() if m.group(2) else None)


def _content_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for blok in content:
            if isinstance(blok, dict) and blok.get("type") == "text":
                out.append(str(blok.get("text") or ""))
        return "\n".join(out)
    return ""


def last_assistant_text(path: str, max_bytes: int = 512 * 1024) -> str:
    """Tekst ostatniej wiadomości asystenta z JSONL transkryptu (albo pusty napis)."""
    try:
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - max_bytes))
            ogon = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return ""
    ostatni = ""
    for linia in ogon.splitlines():
        linia = linia.strip()
        if not linia.startswith("{"):
            continue
        try:
            rec = json.loads(linia)
        except ValueError:
            continue
        msg = rec.get("message") if isinstance(rec, dict) else None
        if rec.get("type") == "assistant" or (isinstance(msg, dict) and msg.get("role") == "assistant"):
            tekst = _content_text((msg or {}).get("content") if isinstance(msg, dict) else rec.get("content"))
            if tekst.strip():
                ostatni = tekst
    return ostatni


def share_main(rows: list[dict]) -> float | None:
    """Udział tur `glowny` wśród tur z tagiem (bez `nieznany`); None, gdy nie ma czego liczyć."""
    znane = [r for r in rows if r.get("thread") in ("glowny", "poboczny")]
    if not znane:
        return None
    n = sum(int(r.get("n") or 1) for r in znane)
    g = sum(int(r.get("n") or 1) for r in znane if r.get("thread") == "glowny")
    return round(100.0 * g / n, 1) if n else None


# ── budżety (F2, ZAD-062): tura i budzik ─────────────────────────────────────

#: Wzorce poleceń, których budzik (tura [COMMS]) nie może wykonać — budzik sprawdza, nie pracuje
#: (AUDYT-002 E9: 112 budzików = 39 % tokenów sesji, 9 tur po > 30 tys.).
WAKE_WRITE_PATTERNS = ("git commit", "git push", "git merge", "git rebase", "deploy.sh", "release.sh",
                       "docker compose up", "docker restart", "systemctl restart", "rm -rf", "pkill", "kill ")
WAKE_WRITE_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")


#: Znacznik polecenia roboczego (ZAD-111): wiadomość od Architekta/operatora zaczynająca się od
#: `[PRACA]` budzi agenta do PEŁNEJ tury (bez budżetu budzika). Hub zdejmuje znacznik z wiadomości
#: innych ról (`server._work_marker_policy`), więc w kopercie [COMMS] widać go tylko od uprawnionych.
WORK_MARKER = "[PRACA]"


def is_wake_prompt(prompt: str) -> bool:
    """Tura budzika = polecenie zaczynające się od koperty [COMMS] (albo [Budzik]/[Poczta] z cronu),
    chyba że koperta niesie polecenie robocze `[PRACA]` — wtedy to zwykła tura pracy."""
    p = (prompt or "").lstrip()
    if WORK_MARKER in p:
        return False
    return p.startswith("[COMMS]") or p.startswith("[Budzik]") or p.startswith("[Poczta]")


def wake_tool_allowed(tool_name: str, tool_input: dict | None, used: int, budget: int) -> tuple[bool, str]:
    """(czy wolno, powód) dla narzędzia w turze budzika."""
    if budget > 0 and used >= budget:
        return False, f"budzik: limit {budget} narzędzi na turę wyczerpany — zakończ odpowiedź; praca wyłącznie na polecenie użytkownika"
    if tool_name in WAKE_WRITE_TOOLS:
        return False, f"budzik: {tool_name} to zapis — w turze budzika tylko odczyt (inbox, kanały, status)"
    cmd = str((tool_input or {}).get("command") or "") if tool_name == "Bash" else ""
    for pat in WAKE_WRITE_PATTERNS:
        if pat in cmd:
            return False, f"budzik: polecenie zawiera '{pat}' — w turze budzika zero zapisów, wdrożeń i restartów"
    return True, ""


def budget_decision(out_tokens: int, limit: int) -> str | None:
    """Powód zablokowania tury po przekroczeniu budżetu tokenów wyjścia (albo None)."""
    if limit and out_tokens > limit:
        return (f"przekroczono budżet tury ({out_tokens} > {limit} tokenów wyjścia): zamknij odpowiedź jednym "
                "zdaniem i zgłoś BLOKADA: @architekt z tym, co zostało")
    return None


def last_assistant_usage(path: str, max_bytes: int = 512 * 1024) -> dict:
    """`usage` ostatniej wiadomości asystenta z JSONL (pusty słownik, gdy brak)."""
    try:
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - max_bytes))
            ogon = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return {}
    ostatni: dict = {}
    for linia in ogon.splitlines():
        linia = linia.strip()
        if not linia.startswith("{"):
            continue
        try:
            rec = json.loads(linia)
        except ValueError:
            continue
        msg = rec.get("message") if isinstance(rec, dict) else None
        if isinstance(msg, dict) and msg.get("role") == "assistant" and isinstance(msg.get("usage"), dict):
            ostatni = msg["usage"]
    return ostatni
