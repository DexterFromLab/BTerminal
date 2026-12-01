"""bterminal.docker_runtime — uruchamianie sesji agenta w kontenerze Docker (R63).

Sesja AI CLI ma dwa tryby pracy (``provider_options.run_mode``):

``native``
    stan dotychczasowy — CLI startuje wprost na maszynie użytkownika;

``docker``
    to samo polecenie startuje w kontenerze, a BTerminal dokłada tylko
    prefiks ``docker run``. Katalog projektu jest podmontowany pod
    ``/work``, dom agenta (logowanie ``claude``, konfiguracja) żyje w
    ``~/.config/bterminal/docker/<id-sesji>/home``, więc przeżywa
    restart kontenera, a managed settings roli wjeżdżają tylko do
    odczytu pod ``/etc/claude-code/managed-settings.json``.

Funkcje budujące argv i ścieżki są czyste (bez GTK, bez wywołań
``docker``) — testy jednostkowe sprawdzają je bez zainstalowanego
Dockera. Funkcje dotykające systemu (``docker_available``,
``image_available``, ``stop_container``) są wydzielone na końcu.
"""
from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Iterable, Optional

from bterminal.i18n import _

# Katalog stanu sesji kontenerowych: ~/.config/bterminal/docker/<id-sesji>/
DOCKER_STATE_DIRNAME = "docker"

RUN_MODE_NATIVE = "native"
RUN_MODE_DOCKER = "docker"

#: Ustawienia kontenera użyte, gdy sesja nie mówi inaczej.
DEFAULT_DOCKER_OPTIONS: dict[str, Any] = {
    "image": "bterminal/agent:base",
    "memory": "2g",
    "cpus": "2",
    "network": "host",
    "extra_mounts": [],
}

#: Katalog roboczy w kontenerze (montowany project_dir sesji).
WORKDIR = "/work"
#: Dom agenta w kontenerze — obraz tworzy użytkownika `agent`.
CONTAINER_HOME = "/home/agent"
#: Managed settings roli, montowane tylko do odczytu.
MANAGED_SETTINGS_TARGET = "/etc/claude-code/managed-settings.json"

#: Ile sekund czekamy na łagodne zatrzymanie kontenera przy zamykaniu zakładki.
STOP_TIMEOUT_SEC = 10

#: Tryb kontenerowy obsługuje na razie wyłącznie Claude Code (ZAD-036).
DOCKER_CAPABLE_PROVIDERS = frozenset({"claude"})

_NAME_SAFE_RE = re.compile(r"[^A-Za-z0-9_.-]+")


# ─── odczyt konfiguracji sesji ──────────────────────────────────────────────

def _options(session: dict | None) -> dict:
    """`provider_options` sesji; puste, gdy sesja ich nie ma (schemat sprzed R63)."""
    session = session or {}
    opts = session.get("provider_options")
    return opts if isinstance(opts, dict) else {}


def run_mode(session: dict | None) -> str:
    """Tryb uruchomienia sesji. Brak klucza = ``native`` (migracja bezstratna)."""
    mode = str(_options(session).get("run_mode") or RUN_MODE_NATIVE).strip().lower()
    return RUN_MODE_DOCKER if mode == RUN_MODE_DOCKER else RUN_MODE_NATIVE


def is_docker(session: dict | None) -> bool:
    return run_mode(session) == RUN_MODE_DOCKER


def docker_options(session: dict | None) -> dict:
    """Ustawienia kontenera sesji uzupełnione o wartości domyślne.

    Puste napisy w sesji traktujemy jak brak wartości — pole zostawione
    puste w dialogu nie ma kasować sensownej wartości domyślnej.
    """
    merged = dict(DEFAULT_DOCKER_OPTIONS)
    merged["extra_mounts"] = list(DEFAULT_DOCKER_OPTIONS["extra_mounts"])
    raw = _options(session).get("docker")
    if isinstance(raw, dict):
        for key, value in raw.items():
            if key == "extra_mounts":
                merged[key] = [str(m) for m in (value or []) if str(m).strip()]
            elif value is not None and str(value).strip() != "":
                merged[key] = str(value).strip()
    return merged


def with_run_mode(session: dict | None, mode: str) -> dict:
    """Kopia sesji z nadpisanym trybem uruchomienia (ZAD-043).

    Uruchomienie z menu kontekstowego zmienia tryb tylko na ten jeden raz —
    zapis sesji w ``ai_sessions.json`` zostaje nietknięty, więc nadpisanie
    żyje wyłącznie w pamięci zakładki.
    """
    mode = RUN_MODE_DOCKER if str(mode or "").strip().lower() == RUN_MODE_DOCKER \
        else RUN_MODE_NATIVE
    clone = dict(session or {})
    opts = dict(clone.get("provider_options") or {})
    opts["run_mode"] = mode
    if mode == RUN_MODE_DOCKER:
        opts["docker"] = dict(opts.get("docker") or {})
    else:
        opts.pop("docker", None)
    clone["provider_options"] = opts
    return clone


def supports_docker(session: dict | None) -> bool:
    """Czy provider tej sesji umie pracować w kontenerze (ZAD-036: tylko claude)."""
    return (session or {}).get("provider", "claude") in DOCKER_CAPABLE_PROVIDERS


# ─── nazwy i ścieżki ────────────────────────────────────────────────────────

def _slug(text: str, limit: int = 24) -> str:
    slug = _NAME_SAFE_RE.sub("-", str(text or "")).strip("-")
    return slug[:limit] or "sesja"


def container_name(session: dict | None) -> str:
    """Nazwa kontenera: ``bt-<nazwa-sesji>-<skrót-id>`` (unikalna per sesja)."""
    session = session or {}
    short = _slug(str(session.get("id") or ""), 8) or "0"
    return f"bt-{_slug(session.get('name') or 'sesja')}-{short}".lower()


def state_dir(session: dict | None, config_dir: str | os.PathLike) -> Path:
    """Katalog stanu tej sesji kontenerowej pod ``<config_dir>/docker/<id>``."""
    session = session or {}
    sid = _slug(str(session.get("id") or session.get("name") or "sesja"), 40)
    return Path(config_dir) / DOCKER_STATE_DIRNAME / sid


def home_dir(session: dict | None, config_dir: str | os.PathLike) -> Path:
    """Dom agenta w kontenerze — trzyma logowanie ``claude`` między restartami."""
    return state_dir(session, config_dir) / "home"


def managed_settings_path(session: dict | None, config_dir: str | os.PathLike) -> Path:
    return state_dir(session, config_dir) / "managed-settings.json"


def run_log_path(session: dict | None, config_dir: str | os.PathLike) -> Path:
    return state_dir(session, config_dir) / "run.log"


def prepare_state(session: dict | None, config_dir: str | os.PathLike,
                  managed_settings: str | None = None) -> dict[str, Path]:
    """Tworzy katalogi sesji i (gdy podano) zapisuje managed settings roli.

    Zwraca ścieżki, których używa `build_argv`. Nie nadpisuje istniejącego
    pliku managed settings pustą treścią — brak szablonu roli zostawia to,
    co użytkownik już ma.
    """
    home = home_dir(session, config_dir)
    home.mkdir(parents=True, exist_ok=True)
    (home / ".ssh").mkdir(mode=0o700, exist_ok=True)
    settings = managed_settings_path(session, config_dir)
    if managed_settings is not None and str(managed_settings).strip():
        settings.write_text(managed_settings, encoding="utf-8")
    return {"state": state_dir(session, config_dir), "home": home, "settings": settings}


# ─── budowanie argv ─────────────────────────────────────────────────────────

def container_command(argv: Iterable[str]) -> list[str]:
    """Polecenie CLI przełożone na kontener.

    To dokładnie argv z providera; jedyna zmiana to pierwszy element:
    na hoście jest nim bezwzględna ścieżka binarki (np.
    ``/home/agent/.npm-global/bin/claude``), której w obrazie nie ma —
    w kontenerze wołamy tę samą nazwę z PATH.
    """
    argv = list(argv)
    if not argv:
        return []
    return [os.path.basename(argv[0])] + argv[1:]


def mount_args(session: dict | None, config_dir: str | os.PathLike,
               project_dir: str | None = None) -> list[str]:
    """Montowania kontenera w stałej kolejności: praca, dom, ustawienia, czas, dodatkowe."""
    opts = docker_options(session)
    work = project_dir or (session or {}).get("project_dir") or os.path.expanduser("~")
    args = [
        "-v", f"{os.path.abspath(os.path.expanduser(str(work)))}:{WORKDIR}:rw",
        "-v", f"{home_dir(session, config_dir)}:{CONTAINER_HOME}:rw",
    ]
    settings = managed_settings_path(session, config_dir)
    if Path(settings).exists():
        args += ["-v", f"{settings}:{MANAGED_SETTINGS_TARGET}:ro"]
    if Path("/etc/localtime").exists():
        args += ["-v", "/etc/localtime:/etc/localtime:ro"]
    for mount in opts.get("extra_mounts") or []:
        args += ["-v", str(mount)]
    return args


SECRET_KEY_PARTS = ("TOKEN", "SECRET", "PASSWORD", "KEY")


def env_file_path(session: dict | None, config_dir: str | os.PathLike) -> Path:
    return state_dir(session, config_dir) / "env"


def write_env_file(session: dict | None, config_dir: str | os.PathLike,
                   env: dict[str, str] | None) -> Path | None:
    """Zmienne sesji do pliku 0600 czytanego przez ``--env-file``.

    Token agenta nie może iść przez ``-e``: wylądowałby w ``docker inspect``,
    w ``ps`` i w logu uruchomienia. Plik ma prawa tylko dla właściciela i
    jest przepisywany przy każdym starcie zakładki.
    """
    if not env:
        return None
    path = env_file_path(session, config_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Najpierw pusty plik z właściwymi prawami, dopiero potem treść.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        for key in sorted(env):
            fh.write(f"{key}={env[key]}\n")
    os.chmod(path, 0o600)
    return path


def mask_argv(argv: Iterable[str]) -> list[str]:
    """argv z zamaskowaną wartością zmiennych wyglądających na sekret — do logu."""
    out = []
    for item in argv:
        text = str(item)
        if "=" in text:
            key, _, value = text.partition("=")
            if value and any(part in key.upper() for part in SECRET_KEY_PARTS):
                text = f"{key}=***"
        out.append(text)
    return out


def build_argv(session: dict | None, command: Iterable[str], *,
               config_dir: str | os.PathLike,
               env: Optional[dict[str, str]] = None,
               uid: Optional[int] = None, gid: Optional[int] = None,
               project_dir: Optional[str] = None,
               agent_login: Optional[str] = None,
               env_file: Optional[str | os.PathLike] = None) -> list[str]:
    """Pełne ``docker run`` dla sesji kontenerowej.

    `command` to argv z providera (patrz `container_command`). Zmienne
    środowiskowe podajemy plikiem (``--env-file``, prawa 0600), żeby token
    agenta nie trafił do wiersza poleceń — jest widoczny w ``ps`` i w
    ``docker inspect``. Gdy `env_file` nie podano, a `env` jest, plik
    powstaje sam w katalogu sesji. Sesja natywna tu nie zagląda.
    """
    opts = docker_options(session)
    uid = os.getuid() if uid is None else uid
    gid = os.getgid() if gid is None else gid
    hostname = _slug(agent_login or (session or {}).get("agent_login") or
                     (session or {}).get("name") or "agent", 40).lower()

    argv = [
        "docker", "run", "-it", "--rm",
        "--name", container_name(session),
        "--hostname", hostname,
        "--memory", str(opts["memory"]),
        "--cpus", str(opts["cpus"]),
        "--network", str(opts["network"]),
        "--user", f"{uid}:{gid}",
        "-w", WORKDIR,
    ]
    argv += mount_args(session, config_dir, project_dir)
    if env_file is None and env:
        env_file = write_env_file(session, config_dir, env)
    if env_file is not None:
        argv += ["--env-file", str(env_file)]
    argv.append(str(opts["image"]))
    # `docker.command` zastępuje polecenie providera — sesja narzędziowa
    # albo test na obrazie bez Claude Code (np. alpine).
    override = opts.get("command")
    argv += shlex.split(str(override)) if override else container_command(command)
    return argv


# ─── system: dostępność dockera i cykl życia kontenera ──────────────────────

#: Jak długo pamiętamy wynik sondy systemowej. Menu kontekstowe pyta o stan
#: Dockera przy każdym otwarciu, a `docker info` potrafi mielić sekundy —
#: bez tego prawy przycisk zamrażałby okno (ZAD-043).
PROBE_TTL_SEC = 30.0

_probe_cache: dict[str, tuple[float, bool]] = {}


def reset_probe_cache() -> None:
    """Zapomnij wyniki sond (test albo świeżo zbudowany obraz)."""
    _probe_cache.clear()


def _probe(key: str, check, ttl: float = PROBE_TTL_SEC) -> bool:
    now = time.monotonic()
    cached = _probe_cache.get(key)
    if cached is not None and now - cached[0] < ttl:
        return cached[1]
    value = bool(check())
    _probe_cache[key] = (now, value)
    return value


def docker_available() -> bool:
    """Czy w PATH jest klient dockera i czy demon odpowiada."""
    def check() -> bool:
        if not shutil.which("docker"):
            return False
        try:
            return subprocess.run(["docker", "info"], capture_output=True,
                                  timeout=10).returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    return _probe("daemon", check)


def image_available(image: str) -> bool:
    """Czy obraz jest lokalnie dostępny (``docker image inspect``)."""
    def check() -> bool:
        if not image or not shutil.which("docker"):
            return False
        try:
            return subprocess.run(["docker", "image", "inspect", str(image)],
                                  capture_output=True, timeout=20).returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    return _probe(f"image:{image}", check)


def validate(session: dict | None) -> tuple[bool, str]:
    """Czy sesję da się uruchomić w kontenerze. Zwraca (ok, komunikat dla
    użytkownika w języku interfejsu)."""
    if not supports_docker(session):
        provider = (session or {}).get("provider", "claude")
        return False, _("Container mode is currently available only for Claude Code "
                        "(session: {provider}).").format(provider=provider)
    if not shutil.which("docker"):
        return False, _("The docker command was not found. Install Docker or keep "
                        "the session native.")
    if not docker_available():
        return False, _("Docker is installed, but the daemon is not responding "
                        "(check: docker info).")
    image = docker_options(session)["image"]
    if not image_available(image):
        return False, _("Image {image} not found. Build it with docker/agent/build.sh "
                        "or choose another image in the session settings."
                        ).format(image=image)
    return True, ""


def stop_container(name: str, timeout: int = STOP_TIMEOUT_SEC) -> bool:
    """Łagodne zatrzymanie kontenera przy zamykaniu zakładki (``--rm`` sprząta)."""
    if not name or not shutil.which("docker"):
        return False
    try:
        return subprocess.run(["docker", "stop", "-t", str(timeout), str(name)],
                              capture_output=True, timeout=timeout + 15).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def is_running(name: str) -> bool:
    """Czy kontener o tej nazwie jest na liście działających (dla testów i diagnostyki)."""
    if not name or not shutil.which("docker"):
        return False
    try:
        out = subprocess.run(["docker", "ps", "--format", "{{.Names}}"],
                             capture_output=True, timeout=15, text=True)
    except (OSError, subprocess.SubprocessError):
        return False
    return str(name) in (out.stdout or "").split()
