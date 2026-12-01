"""Avatary agentów: plik z hubu albo identikon liczony z loginu (R66 / ZAD-038).

Rozmowa czyta się lepiej, gdy widać, kto mówi. Avatar bierze się z jednego
z dwóch źródeł:

1. plik wgrany na hub (`~/.config/bterminal/comms/avatars/<login>.png`) —
   źródło prawdy dla całego zespołu;
2. identikon liczony z `sha256(login)`, gdy pliku nie ma — deterministyczny,
   więc ten sam agent wygląda tak samo na każdej maszynie.

Część licząca siatkę i kolor jest czysta (bez GTK i bez cairo), żeby dało się
ją sprawdzić testem. Rysowanie i cache siedzą niżej, za leniwym importem.
"""
from __future__ import annotations

import hashlib
import os

#: Bok siatki identikonu (jak w GitHubie).
GRID = 5
#: Domyślny rozmiar avatara w pikselach.
SIZE = 64
#: Nasycenie i jasność koloru identikonu — stałe, żeby był czytelny na obu motywach.
SATURATION = 0.55
LIGHTNESS = 0.45
#: Tło identikonu (jasne, neutralne dla obu motywów).
BACKGROUND = (0.937, 0.937, 0.937)

#: Paleta nazw nadawców w kanale — osiem kolorów czytelnych na jasnym i ciemnym tle.
SENDER_COLORS = (
    "#c0392b", "#2e86c1", "#1e8449", "#b9770e",
    "#7d3c98", "#117a65", "#a04000", "#2c3e50",
)


def _digest(login: str) -> bytes:
    return hashlib.sha256((login or "").strip().lower().encode("utf-8")).digest()


def identicon_grid(login: str) -> list[list[bool]]:
    """Siatka 5×5 symetryczna względem pionowej osi.

    Bity bierzemy z hasza kolumnami: trzy lewe kolumny (0, 1, 2) decydują,
    a dwie prawe są ich odbiciem — stąd charakterystyczna symetria.
    """
    data = _digest(login)
    grid = [[False] * GRID for _ in range(GRID)]
    half = GRID // 2 + GRID % 2          # 3 kolumny
    for col in range(half):
        for row in range(GRID):
            bit = data[col * GRID + row] & 1
            grid[row][col] = bool(bit)
            grid[row][GRID - 1 - col] = bool(bit)
    return grid


def identicon_color(login: str) -> tuple[float, float, float]:
    """Kolor identikonu jako RGB 0–1; odcień z hasza, reszta stała."""
    hue = _digest(login)[-1] / 255.0
    return hsl_to_rgb(hue, SATURATION, LIGHTNESS)


def hsl_to_rgb(h: float, s: float, l: float) -> tuple[float, float, float]:
    """HSL → RGB w zakresie 0–1 (bez zależności zewnętrznych)."""
    if s <= 0:
        return (l, l, l)

    def hue_to_rgb(p: float, q: float, t: float) -> float:
        t = t % 1.0
        if t < 1 / 6:
            return p + (q - p) * 6 * t
        if t < 1 / 2:
            return q
        if t < 2 / 3:
            return p + (q - p) * (2 / 3 - t) * 6
        return p

    q = l * (1 + s) if l < 0.5 else l + s - l * s
    p = 2 * l - q
    return (hue_to_rgb(p, q, h + 1 / 3), hue_to_rgb(p, q, h), hue_to_rgb(p, q, h - 1 / 3))


def sender_color(login: str) -> str:
    """Stały kolor nazwy nadawcy w kanale — ten sam login, ten sam kolor."""
    return SENDER_COLORS[_digest(login)[0] % len(SENDER_COLORS)]


def etag_for(data: bytes) -> str:
    """ETag pliku avatara: sha256 treści (klient trzyma go i pyta warunkowo)."""
    return hashlib.sha256(data or b"").hexdigest()


# ─── ścieżki ────────────────────────────────────────────────────────────────

def hub_dir() -> str:
    """Katalog avatarów na maszynie hubu."""
    from bterminal.config import CONFIG_DIR

    return os.path.join(CONFIG_DIR, "comms", "avatars")


def hub_path(login: str) -> str:
    return os.path.join(hub_dir(), f"{safe_login(login)}.png")


def cache_dir() -> str:
    """Podręczny katalog klienta na pobrane avatary i identikony."""
    return os.path.expanduser("~/.cache/bterminal/avatars")


def safe_login(login: str) -> str:
    """Login jako nazwa pliku — bez ścieżek i niespodzianek."""
    cleaned = "".join(c for c in (login or "") if c.isalnum() or c in "._-")
    return cleaned or "agent"


def store(login: str, data: bytes) -> str:
    """Zapisuje avatar agenta na hubie (już przeskalowany PNG). Zwraca ścieżkę."""
    path = hub_path(login)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)
    return path


def load(login: str) -> bytes | None:
    """Avatar agenta z hubu albo None, gdy nikt go nie wgrał."""
    try:
        with open(hub_path(login), "rb") as fh:
            return fh.read()
    except OSError:
        return None


def remove(login: str) -> bool:
    try:
        os.remove(hub_path(login))
        return True
    except OSError:
        return False


# ─── rysowanie (cairo/GdkPixbuf) ────────────────────────────────────────────

def render_identicon_png(login: str, size: int = SIZE) -> bytes:
    """Identikon jako PNG. Wołane, gdy hub nie ma pliku dla tego loginu."""
    import cairo

    grid = identicon_grid(login)
    r, g, b = identicon_color(login)
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, size, size)
    ctx = cairo.Context(surface)
    ctx.set_source_rgb(*BACKGROUND)
    ctx.paint()
    cell = size / GRID
    ctx.set_source_rgb(r, g, b)
    for row in range(GRID):
        for col in range(GRID):
            if grid[row][col]:
                ctx.rectangle(col * cell, row * cell, cell, cell)
    ctx.fill()
    import io

    buf = io.BytesIO()
    surface.write_to_png(buf)
    return buf.getvalue()


def identicon_file(login: str, size: int = SIZE) -> str:
    """Ścieżka do identikonu w podręcznym katalogu (tworzy plik przy pierwszym użyciu)."""
    path = os.path.join(cache_dir(), f"{safe_login(login)}-{size}.png")
    if not os.path.exists(path):
        os.makedirs(cache_dir(), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(render_identicon_png(login, size))
    return path


_pixbuf_cache: dict = {}


def pixbuf(login: str, size: int = 32, data: bytes | None = None):
    """`GdkPixbuf` avatara: z podanych bajtów, z hubu albo identikon.

    Cache trzyma gotowe obrazki per (login, rozmiar, ETag) — lista rozmów
    rysuje się kilkanaście razy na sekundę przy przewijaniu.
    """
    import gi

    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf

    key = (safe_login(login), size, etag_for(data) if data else None)
    cached = _pixbuf_cache.get(key)
    if cached is not None:
        return cached
    try:
        if data:
            loader = GdkPixbuf.PixbufLoader.new()
            loader.write(data)
            loader.close()
            pb = loader.get_pixbuf()
        else:
            pb = GdkPixbuf.Pixbuf.new_from_file(identicon_file(login))
        pb = pb.scale_simple(size, size, GdkPixbuf.InterpType.BILINEAR)
    except Exception:
        return None
    _pixbuf_cache[key] = pb
    return pb


def clear_cache(login: str | None = None) -> None:
    """Czyści cache po zdarzeniu `avatar` z hubu (albo w całości)."""
    if login is None:
        _pixbuf_cache.clear()
        return
    safe = safe_login(login)
    for key in [k for k in _pixbuf_cache if k[0] == safe]:
        _pixbuf_cache.pop(key, None)
