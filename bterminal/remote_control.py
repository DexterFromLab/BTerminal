"""bterminal.remote_control — sterowanie zakładkami przez REST w sieci lokalnej (R65 / ZAD-041).

Po co: gdy użytkownik odchodzi od komputera, praca ma nie stawać. Operator
z innej maszyny w LAN widzi zakładki, uruchamia sesję z listy, zamyka
zakładkę, czyta ekran (np. żeby wyciągnąć link logowania Anthropic) i wpisuje
tekst (np. kod logowania oddany przez człowieka).

Ten moduł zawiera dwie warstwy:

``AccessPolicy``
    polityka dostępu bez GTK i bez HTTP: lista dozwolonych sieci, hasło
    z pliku, porównanie stałoczasowe, blokada adresu po serii błędów.
    Testowalna sama z siebie.

``RemoteControlServer`` + ``RemoteHandler``
    serwer HTTP na adresie LAN, wspólny router z ``debug_rest`` (regex →
    funkcja) i dziennik żądań mutujących. Domyślnie **wyłączony**;
    włącza go ``options.json`` albo Opcje → Sterowanie zdalne.

Bezpieczeństwo: to jest HTTP bez TLS, więc wolno je włączać wyłącznie
w sieci lokalnej. Hasło daje pełną kontrolę nad zakładką (``/input``),
więc plik z hasłem ma prawa 0600, a token jest osobny dla każdej maszyny.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import secrets
import threading
import time
import urllib.parse
from typing import Callable, Iterable

DEFAULT_PORT = 7790
DEFAULT_BIND = "0.0.0.0"
#: Sieci prywatne wg RFC 1918 plus loopback — poza nimi serwer nie rozmawia.
DEFAULT_CIDRS = ("192.168.0.0/16", "10.0.0.0/8", "172.16.0.0/12", "127.0.0.0/8", "::1/128")
#: Ile błędnych haseł z jednego adresu wystarczy, żeby go zablokować.
MAX_FAILURES = 5
#: Na jak długo blokujemy adres po serii błędów.
LOCKOUT_SEC = 600.0
#: Limit wpisu do zakładki — token logowania mieści się z zapasem.
MAX_INPUT_BYTES = 4096
#: Enter po wpisie idzie osobno, z opóźnieniem — CLI traktuje natychmiastowe \r jako część wklejki (2026-09-12).
DEFAULT_ENTER_DELAY_MS = 250
MAX_ENTER_DELAY_MS = 3000
#: Ile czekać po Enterze, zanim sprawdzimy na ekranie, czy wiersz polecenia został zatwierdzony.
WORK_VERIFY_WAIT_S = 1.5
#: Ile czekać na wiersz polecenia po restarcie zakładki agenta.
RESTART_PROMPT_TIMEOUT_S = 90.0
#: Domyślna i maksymalna liczba linii ekranu zwracana przez /text.
DEFAULT_TEXT_LINES = 200
MAX_TEXT_LINES = 5000

OPTION_DEFAULTS = {
    "enabled": False,
    "bind": DEFAULT_BIND,
    "port": DEFAULT_PORT,
    "token_file": "",           # puste = <CONFIG_DIR>/remote_token
    "allow_cidrs": list(DEFAULT_CIDRS),
}


# ─── konfiguracja ───────────────────────────────────────────────────────────

def options(raw: dict | None = None) -> dict:
    """Ustawienia sterowania zdalnego: domyślne nadpisane przez `options.json`."""
    if raw is None:
        from bterminal.config import _OPTIONS
        raw = _OPTIONS
    section = raw.get("remote_control") if isinstance(raw.get("remote_control"), dict) else {}
    merged = dict(OPTION_DEFAULTS)
    merged["allow_cidrs"] = list(OPTION_DEFAULTS["allow_cidrs"])
    for key, value in (section or {}).items():
        if key in merged and value is not None:
            merged[key] = value
    try:
        merged["port"] = int(merged["port"])
    except (TypeError, ValueError):
        merged["port"] = DEFAULT_PORT
    merged["enabled"] = bool(merged["enabled"])
    if not isinstance(merged["allow_cidrs"], list) or not merged["allow_cidrs"]:
        merged["allow_cidrs"] = list(DEFAULT_CIDRS)
    return merged


def token_path(opts: dict | None = None) -> str:
    from bterminal.config import CONFIG_DIR

    opts = opts or options()
    path = str(opts.get("token_file") or "").strip()
    return os.path.expanduser(path) if path else os.path.join(CONFIG_DIR, "remote_token")


def load_or_create_token(path: str | None = None) -> str:
    """Trwałe hasło sterowania: 32 losowe bajty w pliku 0600.

    Trwałe, bo operator wpisuje je raz w konfigurację `btctl` — token
    losowany przy każdym starcie (jak w debug_rest) wymuszałby ręczne
    przepisywanie po każdym restarcie BTerminala.
    """
    path = path or token_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.exists(path):
        existing = ""
        try:
            with open(path, encoding="utf-8") as fh:
                existing = fh.read().strip()
        except OSError:
            existing = ""
        if existing:
            os.chmod(path, 0o600)
            return existing
    token = secrets.token_hex(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(token + "\n")
    os.chmod(path, 0o600)
    return token


def regenerate_token(path: str | None = None) -> str:
    """Nowe hasło (przycisk „Wygeneruj” w Opcjach) — stare przestaje działać."""
    path = path or token_path()
    try:
        os.remove(path)
    except OSError:
        pass
    return load_or_create_token(path)


# ─── polityka dostępu ───────────────────────────────────────────────────────

class AccessPolicy:
    """Kto może rozmawiać z serwerem: sieć, hasło, blokada po błędach.

    Kolejność jest ważna: najpierw sieć (403 bez dotykania hasła), potem
    blokada adresu, dopiero na końcu porównanie hasła — i to stałoczasowe.
    """

    def __init__(self, token: str, allow_cidrs: Iterable[str] = DEFAULT_CIDRS,
                 max_failures: int = MAX_FAILURES, lockout_sec: float = LOCKOUT_SEC,
                 clock: Callable[[], float] = time.monotonic):
        self.token = token or ""
        self.networks = []
        for cidr in allow_cidrs or ():
            try:
                self.networks.append(ipaddress.ip_network(str(cidr), strict=False))
            except ValueError:
                continue
        self.max_failures = int(max_failures)
        self.lockout_sec = float(lockout_sec)
        self._clock = clock
        self._failures: dict[str, list[float]] = {}
        self._locked_until: dict[str, float] = {}
        self._lock = threading.Lock()

    def network_allows(self, address: str) -> bool:
        try:
            ip = ipaddress.ip_address(str(address))
        except ValueError:
            return False
        return any(ip in net for net in self.networks)

    def locked(self, address: str) -> float:
        """Ile sekund blokady zostało temu adresowi (0 = wolny)."""
        with self._lock:
            until = self._locked_until.get(str(address), 0.0)
        return max(0.0, until - self._clock())

    def check(self, address: str, header: str) -> tuple[int, str]:
        """(status, komunikat). 200 = wpuszczamy."""
        address = str(address)
        if not self.network_allows(address):
            return 403, "adres spoza sieci lokalnej"
        left = self.locked(address)
        if left > 0:
            return 429, f"adres zablokowany na {int(left)} s po błędnych hasłach"
        # Porównanie na bajtach: nagłówek bywa niepoprawny (znaki spoza ASCII
        # wywracają compare_digest na napisach), a i tak ma być stałoczasowe.
        expected = f"Bearer {self.token}".encode("utf-8")
        given = str(header or "").encode("utf-8", "surrogateescape")
        if not self.token or not secrets.compare_digest(given, expected):
            self._register_failure(address)
            return 401, "błędne hasło"
        self._clear(address)
        return 200, ""

    def _register_failure(self, address: str) -> None:
        now = self._clock()
        with self._lock:
            attempts = [t for t in self._failures.get(address, []) if now - t < self.lockout_sec]
            attempts.append(now)
            self._failures[address] = attempts
            if len(attempts) >= self.max_failures:
                self._locked_until[address] = now + self.lockout_sec
                self._failures[address] = []

    def _clear(self, address: str) -> None:
        with self._lock:
            self._failures.pop(address, None)
            self._locked_until.pop(address, None)


# ─── dziennik ───────────────────────────────────────────────────────────────

def log_path() -> str:
    from bterminal.config import CONFIG_DIR

    return os.path.join(CONFIG_DIR, "remote_control.log")

_log_lock = threading.Lock()


def audit(address: str, method: str, path: str, status: int, detail: str = "") -> None:
    """Wpis o żądaniu mutującym. Nigdy nie wyrzuca wyjątku i nigdy nie zapisuje
    treści wpisu do zakładki — w `/input` może być token logowania."""
    try:
        line = "\t".join([
            time.strftime("%Y-%m-%dT%H:%M:%S"), str(address), method, path,
            str(status), detail.replace("\n", " ")[:200],
        ])
        target = log_path()
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with _log_lock:
            with open(target, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
    except OSError:
        pass


# ─── ekran zakładki: link logowania ─────────────────────────────────────────

#: Adres logowania Anthropic albo dowolny URL z `oauth`, `login` lub `code=`.
LOGIN_URL_RE = re.compile(r"https?://[^\s\"'<>]*(?:oauth|login|code=)[^\s\"'<>]*", re.IGNORECASE)
#: Fragment adresu przeniesiony przez zawinięcie linii — bez spacji i kropek na końcu.
_URL_TAIL_RE = re.compile(r"^[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+$")


def join_wrapped_lines(lines: Iterable[str]) -> list[str]:
    """Skleja adresy połamane szerokością terminala.

    Terminal łamie długi URL bez spacji, więc `https://claude.ai/oauth/` i
    `authorize?code=…` przychodzą w dwóch albo trzech liniach. Sklejamy
    linię z następną, gdy poprzednia kończy się fragmentem adresu, a
    kolejna wygląda na jego dalszy ciąg.
    """
    out: list[str] = []
    for raw in lines:
        line = raw.rstrip("\n")
        if out and _looks_like_url_tail(line) and _ends_with_url(out[-1]):
            out[-1] = out[-1].rstrip() + line.strip()
            continue
        out.append(line)
    return out


def join_wrapped_text(text: str) -> str:
    """Ten sam tekst, ale bez łamań wprowadzonych zawijaniem adresu.

    Używane przy kopiowaniu zaznaczenia (ZAD-047) i przy szukaniu adresu
    logowania, żeby sklejanie miało jedno źródło.
    """
    return "\n".join(join_wrapped_lines((text or "").splitlines()))


def _ends_with_url(line: str) -> bool:
    tail = line.rstrip()
    if not tail:
        return False
    last = tail.split()[-1]
    return last.lower().startswith(("http://", "https://")) and not last.endswith((".", ",", ")"))


def _looks_like_url_tail(line: str) -> bool:
    text = line.strip()
    return bool(text) and " " not in text and bool(_URL_TAIL_RE.fullmatch(text))


def find_login_url(screen: str, max_lines: int = 300) -> str | None:
    """Adres logowania z ostatnich `max_lines` linii ekranu (albo None)."""
    lines = (screen or "").splitlines()[-max_lines:]
    joined = join_wrapped_lines(lines)
    for line in reversed(joined):
        match = LOGIN_URL_RE.search(line)
        if match:
            return match.group(0).rstrip(".,)")
    return None


#: Znaki kończące linię promptu czekającego na polecenie (po `rstrip`).
PROMPT_HINTS = ("$", "#", ">", "❯", "›")


def awaiting_login(screen: str) -> bool:
    """Czy zakładka czeka na zalogowanie: jest link, a nie ma promptu."""
    if not find_login_url(screen, max_lines=60):
        return False
    tail = [l.rstrip() for l in (screen or "").splitlines()[-5:] if l.strip()]
    return not any(l.endswith(PROMPT_HINTS) for l in tail)


def tail_lines(text: str, lines: int) -> str:
    """Ostatnie `lines` linii ekranu, z przycięciem do limitu."""
    count = max(1, min(int(lines or DEFAULT_TEXT_LINES), MAX_TEXT_LINES))
    return "\n".join((text or "").splitlines()[-count:])


# ─── serwer HTTP ────────────────────────────────────────────────────────────

import http.server        # noqa: E402  (import po części czystej, żeby testy
import socketserver       # noqa: E402   polityki nie ciągnęły serwera)


class RemoteHandler(http.server.BaseHTTPRequestHandler):
    """Handler sterowania zdalnego: polityka dostępu + router regex.

    Router ma ten sam kształt co w `debug_rest` (lista `(wzorzec, funkcja)`,
    dopasowanie `re.fullmatch`, mutacje przez `_via_glib_idle`), żeby nie
    utrzymywać dwóch różnych serwerów.
    """

    protocol_version = "HTTP/1.1"
    server_version = "BTerminalRemote/1.0"

    def log_message(self, format, *args):
        return          # własny dziennik, bez hałasu na stderr

    # -- odpowiedzi --

    def _send_json(self, status: int, payload: dict, headers: dict | None = None) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        for key, value in (headers or {}).items():
            self.send_header(key, str(value))
        self.end_headers()
        self.wfile.write(body)

    def _send_error(self, status: int, detail: str) -> None:
        self._send_json(status, {"detail": detail})

    def _client_ip(self) -> str:
        return self.client_address[0] if self.client_address else ""

    def _body(self, max_bytes: int | None = None) -> dict | None:
        """Ciało JSON żądania. `max_bytes` podnosi limit dla tras, które
        niosą więcej niż wpis do terminala (otwarcie zakładki z argv)."""
        limit = int(max_bytes or MAX_INPUT_BYTES * 2)
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        if length > limit:
            self._send_error(413, f"ciało żądania większe niż {limit} bajtów")
            return None
        try:
            return json.loads(self.rfile.read(length) or b"{}")
        except (ValueError, OSError) as exc:
            self._send_error(400, f"niepoprawny JSON: {exc}")
            return None

    def _int_param(self, name: str, default: int) -> int:
        try:
            return int((self._query.get(name) or [default])[0])
        except (TypeError, ValueError):
            return default

    # -- dyspozytor --

    def _dispatch(self, routes: list, mutating: bool) -> None:
        address = self._client_ip()
        status, message = self.server.policy.check(address, self.headers.get("Authorization", ""))
        if status != 200:
            self._send_error(status, message)
            audit(address, self.command, self.path, status, message)
            return
        parsed = urllib.parse.urlparse(self.path)
        self._query = urllib.parse.parse_qs(parsed.query)
        for pattern, handler in routes:
            match = re.fullmatch(pattern, parsed.path)
            if not match:
                continue
            try:
                handler(self, **match.groupdict())
            except Exception as exc:            # noqa: BLE001 — REST nie może wywalić aplikacji
                self._send_error(500, f"{type(exc).__name__}: {exc}")
            if mutating:
                audit(address, self.command, parsed.path, 200, getattr(self, "_audit_detail", ""))
            return
        self._send_error(404, "nie ma takiej ścieżki")

    def do_GET(self):
        self._dispatch(self.server.routes_get, mutating=False)

    def do_POST(self):
        self._dispatch(self.server.routes_post, mutating=True)


class RemoteControlServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    """Serwer sterowania zdalnego. Wątkowy, bo `/input` i `/text` mogą się
    przeplatać z długim `open`; mutacje i tak idą przez pętlę GTK."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, app, token: str, bind: str = DEFAULT_BIND, port: int = DEFAULT_PORT,
                 allow_cidrs: Iterable[str] = DEFAULT_CIDRS, routes=None):
        super().__init__((bind, port), RemoteHandler)
        self.app = app
        self.policy = AccessPolicy(token, allow_cidrs)
        self.routes_get, self.routes_post = routes if routes else build_routes()
        self._thread: threading.Thread | None = None

    @property
    def port(self) -> int:
        return self.server_address[1]

    def start(self) -> "RemoteControlServer":
        self._thread = threading.Thread(target=self.serve_forever, name="remote-control",
                                        daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self.shutdown()
        self.server_close()


# ─── trasy ──────────────────────────────────────────────────────────────────
#
# Warstwa GTK siedzi wyłącznie w `bterminal.remote_routes`, żeby politykę i
# router dało się testować bez okna. Import jest leniwy: `build_routes()`
# woła się dopiero przy starcie serwera.

def build_routes():
    from bterminal import remote_routes

    return remote_routes.ROUTES_GET, remote_routes.ROUTES_POST


def start_if_enabled(app, raw_options: dict | None = None) -> "RemoteControlServer | None":
    """Startuje serwer, gdy `options.json` go włącza. Zwraca serwer albo None."""
    opts = options(raw_options)
    if not opts["enabled"]:
        return None
    token = load_or_create_token(token_path(opts))
    server = RemoteControlServer(app, token, bind=str(opts["bind"]), port=int(opts["port"]),
                                 allow_cidrs=opts["allow_cidrs"]).start()
    audit("-", "START", f"{opts['bind']}:{server.port}", 200, "sterowanie zdalne włączone")
    return server


# ── praca agenta (ZAD-111): czy wpis został zatwierdzony ─────────────────────

PROMPT_MARK = "❯"


def normalize_ws(text: str) -> str:
    return " ".join((text or "").split())


def prompt_holds(screen: str, text: str, probe: int = 24) -> bool:
    """Czy wiersz polecenia (po ostatnim „❯” na ekranie) wciąż zawiera początek `text`.

    Tak wygląda wpis, którego Enter nie zatwierdził: tekst siedzi w wierszu polecenia,
    a CLI czeka. Pusty ekran albo brak znaku wiersza = nie da się stwierdzić → False.
    """
    if not screen or not text:
        return False
    idx = screen.rfind(PROMPT_MARK)
    if idx < 0:
        return False
    tail = normalize_ws(screen[idx + 1:])
    head = normalize_ws(text)[:probe]
    return bool(head) and head in tail


def prompt_ready(screen: str) -> bool:
    """Czy na ekranie jest wiersz polecenia (CLI wstało po restarcie)."""
    return PROMPT_MARK in (screen or "")


def clamp_enter_delay(value, default: int = DEFAULT_ENTER_DELAY_MS) -> int:
    try:
        v = int(value)
    except (TypeError, ValueError):
        return default
    return max(0, min(MAX_ENTER_DELAY_MS, v))
