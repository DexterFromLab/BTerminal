"""Cennik modeli (Claude i OpenAI/Codex) i koszt jednej odpowiedzi API.

Jedno źródło cen dla paska statystyk zakładki, providera Claude i okna
„Zużycie agentów”. Stawki w USD za 1 mln tokenów, według oficjalnych
cenników Anthropic i OpenAI z dnia `PRICING_UPDATED` (adresy w
`PRICING_SOURCES`).

Koszt to SZACUNEK według cen API. Przy planie abonamentowym (Claude
Pro/Max, ChatGPT z Codexem) nie jest to kwota z rachunku, tylko
równowartość zużycia w cenach API.

Zasady naliczania (strona „Pricing”):
  * zapis do cache 5 min = 1,25 × cena wejścia, zapis 1 h = 2 × cena wejścia;
  * odczyt z cache ma własną stawkę per model (0,1× / 0,05× / 0,025×);
  * fast mode (`usage.speed == "fast"`) mnoży wszystkie stawki tokenów;
  * `inference_geo == "us"` mnoży wszystkie stawki tokenów przez 1,1;
  * Claude Haiku 5.5 ma wyższe stawki, gdy prompt (wejście + odczyt
    i zapis cache) przekracza 100 000 tokenów;
  * wyszukiwanie w sieci: 10 USD za 1000 wyszukiwań.

Modele OpenAI (Codex) — strona „API pricing”, poziom Standard:
  * odczyt z cache („cached input”) i zapis do cache mają własne stawki;
    zapis 30 min = 1,25 × cena wejścia, zapis 12 h = 2,5 × (trzymamy je
    w polach `cache_write_5m` / `cache_write_1h` — krótki / długi zapis);
  * modele GPT-6 i GPT-5.4+ mają droższy długi kontekst (> 272 000 tokenów
    wejścia) z osobnymi stawkami;
  * tryb Fast = 2 × stawki Standard.

Użytkownik może nadpisać dowolną stawkę w `~/.config/bterminal/pricing.json`:

    {"models": {"claude-opus-5-5": {"input": 4.0, "output": 20.0}}}

Gdy nadpisanie zmienia `input`, a nie podaje stawek zapisu do cache,
stawki zapisu liczymy z nowej ceny wejścia (mnożniki są stałe w API).
"""
from __future__ import annotations

import copy
import json
import os
import re
import sys
from dataclasses import dataclass
from typing import Optional

PRICING_UPDATED = "2026-12-01"
PRICING_SOURCES = (
    ("Anthropic — Pricing",
     "https://platform.claude.com/docs/en/about-claude/pricing"),
    ("Claude — plany i ceny", "https://claude.com/pricing"),
    ("OpenAI — API pricing", "https://developers.openai.com/api/docs/pricing"),
    ("Codex — pricing", "https://developers.openai.com/codex/pricing"),
)

ANTHROPIC = "anthropic"
OPENAI = "openai"

#: Klucze stawek jednego modelu (USD / 1 mln tokenów).
RATE_KEYS = ("input", "output", "cache_read", "cache_write_5m",
             "cache_write_1h")

CACHE_WRITE_5M_MULT = 1.25
CACHE_WRITE_1H_MULT = 2.0
#: OpenAI: zapis do cache 30 min / 12 h jako mnożnik ceny wejścia.
OPENAI_CACHE_WRITE_MULT = (1.25, 2.5)
#: OpenAI: próg długiego kontekstu (tokeny wejścia jednego żądania).
OPENAI_LONG_CONTEXT = 272_000
US_GEO_MULT = 1.1
WEB_SEARCH_USD = 10.0 / 1000

#: Stawki dla modelu, którego nie da się dopasować nawet po rodzinie
#: (dawna domyślna stawka BTerminala — Sonnet 4.x).
DEFAULT_RATES = {"input": 3.0, "output": 15.0, "cache_read": 0.30,
                 "cache_write_5m": 3.75, "cache_write_1h": 6.0}


def _m(label: str, inp: float, out: float, read: float, **extra) -> dict:
    rates = {
        "label": label,
        "provider": ANTHROPIC,
        "input": inp,
        "output": out,
        "cache_read": read,
        "cache_write_5m": round(inp * CACHE_WRITE_5M_MULT, 6),
        "cache_write_1h": round(inp * CACHE_WRITE_1H_MULT, 6),
    }
    rates.update(extra)
    return rates


def _o(label: str, inp: float, read: float, out: float,
       long: Optional[tuple] = None, cache_writes: bool = True) -> dict:
    """Model OpenAI: (wejście, odczyt cache, wyjście) jak w tabeli OpenAI.

    `long` — stawki długiego kontekstu (wejście, odczyt, wyjście).
    `cache_writes=False` — cennik nie podaje osobnej stawki zapisu do
    cache (starsze modele): zapis liczymy jak zwykłe wejście.
    """
    m5, m1 = OPENAI_CACHE_WRITE_MULT if cache_writes else (1.0, 1.0)
    rates = {
        "label": label,
        "provider": OPENAI,
        "input": inp,
        "output": out,
        "cache_read": read,
        "cache_write_5m": round(inp * m5, 6),
        "cache_write_1h": round(inp * m1, 6),
        "cache_write_mult": [m5, m1],
        "fast_multiplier": 2.0,
    }
    if long:
        l_in, l_read, l_out = long
        rates["long_context"] = {
            "threshold": OPENAI_LONG_CONTEXT, "input": l_in,
            "cache_read": l_read, "output": l_out,
            "cache_write_5m": round(l_in * m5, 6),
            "cache_write_1h": round(l_in * m1, 6),
        }
    return rates


_HAIKU_55_LONG = {"threshold": 100_000, "input": 0.50, "output": 2.50,
                  "cache_read": 0.05}

#: Cennik wbudowany. `fast_multiplier` — mnożnik fast mode (tam, gdzie
#: model go ma), `long_context` — droższy próg długiego promptu.
_BUILTIN: dict[str, dict] = {
    "claude-fable-5-2":   _m("Claude Fable 5.2", 8.0, 40.0, 0.20, fast_multiplier=2.0),
    "claude-mythos-5-2":  _m("Claude Mythos 5.2", 8.0, 40.0, 0.20, fast_multiplier=2.0),
    "claude-fable-5-1":   _m("Claude Fable 5.1", 10.0, 50.0, 0.25),
    "claude-mythos-5-1":  _m("Claude Mythos 5.1", 10.0, 50.0, 0.25),
    "claude-fable-5":     _m("Claude Fable 5", 10.0, 50.0, 1.00),
    "claude-mythos-5":    _m("Claude Mythos 5", 10.0, 50.0, 1.00),
    "claude-opus-5-5":    _m("Claude Opus 5.5", 4.0, 20.0, 0.20, fast_multiplier=2.0),
    "claude-opus-5":      _m("Claude Opus 5", 5.0, 25.0, 0.50, fast_multiplier=2.0),
    "claude-opus-4-8":    _m("Claude Opus 4.8", 5.0, 25.0, 0.50, fast_multiplier=2.0),
    "claude-opus-4-7":    _m("Claude Opus 4.7", 5.0, 25.0, 0.50),
    "claude-opus-4-6":    _m("Claude Opus 4.6", 5.0, 25.0, 0.50),
    "claude-opus-4-5":    _m("Claude Opus 4.5", 5.0, 25.0, 0.50),
    "claude-opus-4-1":    _m("Claude Opus 4.1", 15.0, 75.0, 1.50),
    "claude-opus-4":      _m("Claude Opus 4", 15.0, 75.0, 1.50),
    "claude-sonnet-5-5":  _m("Claude Sonnet 5.5", 2.0, 10.0, 0.10),
    "claude-sonnet-5":    _m("Claude Sonnet 5", 2.0, 10.0, 0.20),
    "claude-sonnet-4-6":  _m("Claude Sonnet 4.6", 3.0, 15.0, 0.30),
    "claude-sonnet-4-5":  _m("Claude Sonnet 4.5", 3.0, 15.0, 0.30),
    "claude-sonnet-4":    _m("Claude Sonnet 4", 3.0, 15.0, 0.30),
    "claude-haiku-5-5":   _m("Claude Haiku 5.5", 0.10, 0.50, 0.01,
                             long_context=dict(_HAIKU_55_LONG)),
    "claude-haiku-4-5":   _m("Claude Haiku 4.5", 1.0, 5.0, 0.10),
    # Modele wycofane — mogą występować w starszych logach.
    "claude-3-7-sonnet":  _m("Claude Sonnet 3.7", 3.0, 15.0, 0.30),
    "claude-3-5-sonnet":  _m("Claude Sonnet 3.5", 3.0, 15.0, 0.30),
    "claude-3-5-haiku":   _m("Claude Haiku 3.5", 0.80, 4.0, 0.08),
    "claude-3-opus":      _m("Claude Opus 3", 15.0, 75.0, 1.50),
    "claude-3-haiku":     _m("Claude Haiku 3", 0.25, 1.25, 0.03),
    # OpenAI (Codex CLI) — developers.openai.com/api/docs/pricing, Standard.
    "gpt-6.2-astra":  _o("GPT-6.2 Astra", 8.0, 0.40, 40.0, long=(16.0, 0.80, 60.0)),
    "gpt-6.2-sol":    _o("GPT-6.2 Sol", 2.0, 0.10, 10.0, long=(4.0, 0.20, 15.0)),
    "gpt-6.1-sol":    _o("GPT-6.1 Sol", 2.0, 0.10, 10.0, long=(4.0, 0.20, 15.0)),
    "gpt-6.1-terra":  _o("GPT-6.1 Terra", 1.0, 0.05, 5.0, long=(2.0, 0.10, 7.5)),
    "gpt-6-astra":    _o("GPT-6 Astra", 10.0, 1.00, 50.0, long=(20.0, 2.00, 75.0)),
    "gpt-6-sol":      _o("GPT-6 Sol", 2.0, 0.20, 10.0, long=(4.0, 0.40, 15.0)),
    "gpt-6-luna":     _o("GPT-6 Luna", 0.10, 0.01, 0.50, long=(0.20, 0.02, 0.75)),
    "gpt-6-cyber":    _o("GPT-6 Cyber", 20.0, 2.00, 100.0, long=(40.0, 4.00, 150.0)),
    "gpt-5.6-sol":    _o("GPT-5.6 Sol", 5.0, 0.50, 30.0, long=(10.0, 1.00, 45.0)),
    "gpt-5.6-terra":  _o("GPT-5.6 Terra", 2.0, 0.20, 12.0, long=(4.0, 0.40, 18.0)),
    "gpt-5.6-luna":   _o("GPT-5.6 Luna", 0.20, 0.02, 1.20, long=(0.40, 0.04, 1.80)),
    "gpt-5.6-cyber":  _o("GPT-5.6 Cyber", 12.5, 1.25, 75.0),
    "gpt-5.5":        _o("GPT-5.5", 5.0, 0.50, 30.0, long=(10.0, 1.00, 45.0),
                         cache_writes=False),
    "gpt-5.4":        _o("GPT-5.4", 2.5, 0.25, 15.0, long=(5.0, 0.50, 22.5),
                         cache_writes=False),
    "gpt-5.4-mini":   _o("GPT-5.4 mini", 0.75, 0.075, 4.5, cache_writes=False),
    "gpt-5.4-nano":   _o("GPT-5.4 nano", 0.20, 0.02, 1.25, cache_writes=False),
    "gpt-5.3-codex":  _o("GPT-5.3-Codex", 1.75, 0.175, 14.0, cache_writes=False),
    "gpt-5.2":        _o("GPT-5.2", 1.75, 0.175, 14.0, cache_writes=False),
    "gpt-5.1":        _o("GPT-5.1", 1.25, 0.125, 10.0, cache_writes=False),
    "gpt-5":          _o("GPT-5", 1.25, 0.125, 10.0, cache_writes=False),
    "gpt-5-mini":     _o("GPT-5 mini", 0.25, 0.025, 2.0, cache_writes=False),
    "gpt-5-nano":     _o("GPT-5 nano", 0.05, 0.005, 0.40, cache_writes=False),
}

#: Nieznany model danej rodziny wyceniamy jak najnowszy model tej rodziny
#: (i oznaczamy wycenę jako przybliżoną).
_FAMILY_FALLBACK = (
    ("fable", "claude-fable-5-2"),
    ("mythos", "claude-mythos-5-2"),
    ("opus", "claude-opus-5-5"),
    ("sonnet", "claude-sonnet-5-5"),
    ("haiku", "claude-haiku-5-5"),
)
_OPENAI_FAMILY_FALLBACK = (
    ("astra", "gpt-6.2-astra"),
    ("sol", "gpt-6.2-sol"),
    ("terra", "gpt-6.1-terra"),
    ("luna", "gpt-6-luna"),
    ("cyber", "gpt-6-cyber"),
    ("codex", "gpt-5.3-codex"),
)
#: Model OpenAI bez rodziny — wyceniany (w przybliżeniu) jak ten.
OPENAI_DEFAULT_MODEL = "gpt-6.2-sol"

_DATE_SUFFIX = re.compile(r"(?:[-@]\d{8}|-\d{4}-\d{2}-\d{2})$")
_OPENAI_PREFIX = re.compile(r"^(?:gpt-|o\d|codex)")
_BEDROCK_PREFIX = re.compile(r"^(?:[a-z]{2,6}\.)?anthropic\.")
_BEDROCK_VERSION = re.compile(r"-v\d+(?::\d+)?$")


def builtin_table() -> dict[str, dict]:
    """Kopia wbudowanego cennika (bez nadpisań użytkownika)."""
    return copy.deepcopy(_BUILTIN)


def provider_of(model: str) -> str:
    """`openai` dla modeli GPT/o-series/Codex, inaczej `anthropic`."""
    return OPENAI if _OPENAI_PREFIX.match(normalize_model(model)) \
        else ANTHROPIC


def cache_write_mult(rates: dict) -> tuple[float, float]:
    """Mnożniki (krótki, długi) zapisu do cache względem ceny wejścia."""
    mult = rates.get("cache_write_mult")
    if isinstance(mult, (list, tuple)) and len(mult) == 2:
        return float(mult[0]), float(mult[1])
    return CACHE_WRITE_5M_MULT, CACHE_WRITE_1H_MULT


def long_context_threshold(rates: dict) -> Optional[int]:
    """Próg długiego kontekstu modelu (tokeny promptu) albo None."""
    long_ctx = rates.get("long_context")
    if isinstance(long_ctx, dict) and long_ctx.get("threshold"):
        return int(long_ctx["threshold"])
    return None


# ─── Nadpisania użytkownika ─────────────────────────────────────────────────

def overrides_path() -> str:
    """Plik nadpisań — liczony przy każdym wywołaniu (testy podmieniają HOME)."""
    return os.path.join(os.path.expanduser("~"), ".config", "bterminal",
                        "pricing.json")


def _sanitize_override(raw) -> dict:
    out: dict = {}
    if not isinstance(raw, dict):
        return out
    for key in RATE_KEYS:
        val = raw.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool) \
                and val >= 0:
            out[key] = float(val)
    return out


def load_overrides(path: Optional[str] = None) -> dict[str, dict]:
    """Nadpisania z pliku użytkownika: {model: {stawka: wartość}}.

    Brak pliku → {}. Uszkodzony plik → {} i ostrzeżenie na stderr
    (cennik wbudowany działa dalej).
    """
    path = path or overrides_path()
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        print(f"[bterminal] WARN: pomijam nadpisania cen {path}: {exc}",
              file=sys.stderr)
        return {}
    models = data.get("models") if isinstance(data, dict) else None
    if not isinstance(models, dict):
        return {}
    result = {}
    for model, raw in models.items():
        clean = _sanitize_override(raw)
        if isinstance(model, str) and model and clean:
            result[model.lower()] = clean
    return result


def merge_overrides(table: dict[str, dict],
                    overrides: dict[str, dict]) -> dict[str, dict]:
    """Nałóż nadpisania na cennik (nowy słownik; wejście bez zmian)."""
    merged = copy.deepcopy(table)
    for model, over in overrides.items():
        base = merged.get(model)
        if base is None:
            base = {"label": model, "provider": provider_of(model),
                    "custom": True}
            base.update(DEFAULT_RATES)
            if base["provider"] == OPENAI:
                base["cache_write_mult"] = list(OPENAI_CACHE_WRITE_MULT)
            merged[model] = base
        base.update(over)
        if "input" in over:
            m5, m1 = cache_write_mult(base)
            if "cache_write_5m" not in over:
                base["cache_write_5m"] = round(over["input"] * m5, 6)
            if "cache_write_1h" not in over:
                base["cache_write_1h"] = round(over["input"] * m1, 6)
        base["overridden"] = sorted(over)
    return merged


_effective_cache: dict = {"key": None, "table": None}


def save_overrides(models: dict[str, dict], path: Optional[str] = None) -> str:
    """Zapisz nadpisania {model: {stawka: wartość}} (puste → usuń plik).

    Zapis atomowy (plik tymczasowy + rename), żeby przerwany zapis nie
    zostawił uszkodzonego JSON-a. Zwraca ścieżkę pliku.
    """
    import datetime as _dt
    import tempfile

    path = path or overrides_path()
    clean = {}
    for model, raw in (models or {}).items():
        rates = _sanitize_override(raw)
        if isinstance(model, str) and model.strip() and rates:
            clean[model.strip().lower()] = rates
    if not clean:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        _effective_cache["key"] = None
        return path
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data = {"updated": _dt.date.today().isoformat(), "models": clean}
    fd, tmp = tempfile.mkstemp(prefix=".pricing-", suffix=".json",
                               dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, sort_keys=True)
            fh.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    _effective_cache["key"] = None
    return path


def overrides_from_table(table: dict[str, dict]) -> dict[str, dict]:
    """Różnice edytowanego cennika względem wbudowanego (do zapisu).

    Model spoza cennika wbudowanego zapisujemy w całości.
    """
    out: dict[str, dict] = {}
    for model, rates in table.items():
        base = _BUILTIN.get(model)
        diff = {}
        for key in RATE_KEYS:
            val = rates.get(key)
            if not isinstance(val, (int, float)):
                continue
            if base is None or abs(float(val) - float(base[key])) > 1e-9:
                diff[key] = float(val)
        if diff:
            out[model] = diff
    return out


def effective_table() -> dict[str, dict]:
    """Cennik wbudowany + nadpisania; przeładowany, gdy plik się zmieni."""
    path = overrides_path()
    try:
        st = os.stat(path)
        key = (path, st.st_mtime_ns, st.st_size)
    except OSError:
        key = (path, None, None)
    if _effective_cache["key"] != key or _effective_cache["table"] is None:
        _effective_cache["table"] = merge_overrides(_BUILTIN,
                                                    load_overrides(path))
        _effective_cache["key"] = key
    return _effective_cache["table"]


# ─── Dopasowanie modelu ─────────────────────────────────────────────────────

def normalize_model(model: str) -> str:
    """`claude-sonnet-4-5-20250929` → `claude-sonnet-4-5`, bez sufiksu `[1m]`,
    bez prefiksu i wersji Bedrocka (`us.anthropic.…-v1:0`)."""
    m = (model or "").strip().lower()
    m = re.sub(r"\[[^\]]*\]$", "", m)
    m = _BEDROCK_PREFIX.sub("", m)
    m = _BEDROCK_VERSION.sub("", m)
    m = _DATE_SUFFIX.sub("", m)
    return m


@dataclass(frozen=True)
class ResolvedRates:
    key: Optional[str]      # klucz cennika albo None (stawka domyślna)
    rates: dict
    exact: bool             # False = przybliżenie po rodzinie / domyślne


def resolve(model: str, table: Optional[dict] = None) -> ResolvedRates:
    """Stawki dla modelu: dokładnie → po prefiksie → po rodzinie → domyślne.

    Model OpenAI bez dopasowania wyceniamy jak model OpenAI (nie jak
    Claude) — rodzinę rozpoznajemy po nazwie (astra/sol/terra/luna).
    """
    table = effective_table() if table is None else table
    norm = normalize_model(model)
    if norm in table:
        return ResolvedRates(norm, table[norm], True)
    best = None
    for key in table:
        if not norm.startswith(key + "-"):
            continue
        # `claude-opus-4-9` to INNA wersja niż `claude-opus-4` — cyfra po
        # prefiksie oznacza numer wersji, więc takie dopasowanie odrzucamy.
        if norm[len(key) + 1:len(key) + 2].isdigit():
            continue
        if best is None or len(key) > len(best):
            best = key
    if best is not None:
        return ResolvedRates(best, table[best], True)
    if provider_of(norm) == OPENAI:
        for family, key in _OPENAI_FAMILY_FALLBACK:
            if family in norm and key in table:
                return ResolvedRates(key, table[key], False)
        if OPENAI_DEFAULT_MODEL in table:
            return ResolvedRates(OPENAI_DEFAULT_MODEL,
                                 table[OPENAI_DEFAULT_MODEL], False)
        return ResolvedRates(None, DEFAULT_RATES, False)
    for family, key in _FAMILY_FALLBACK:
        if family in norm and key in table:
            return ResolvedRates(key, table[key], False)
    return ResolvedRates(None, DEFAULT_RATES, False)


# ─── Zużycie jednej odpowiedzi ──────────────────────────────────────────────

@dataclass
class Usage:
    """Znormalizowane `usage` jednej odpowiedzi API."""

    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write_5m: int = 0
    cache_write_1h: int = 0
    web_search: int = 0
    speed: str = ""
    geo: str = ""

    @property
    def cache_write(self) -> int:
        return self.cache_write_5m + self.cache_write_1h

    @property
    def prompt_tokens(self) -> int:
        return self.input + self.cache_read + self.cache_write


def _int(value) -> int:
    try:
        return max(int(value or 0), 0)
    except (TypeError, ValueError):
        return 0


def usage_from_api(raw) -> Usage:
    """`message.usage` z logu Claude Code / odpowiedzi API → Usage."""
    if not isinstance(raw, dict):
        return Usage()
    total_write = _int(raw.get("cache_creation_input_tokens"))
    split = raw.get("cache_creation")
    w5 = w1 = 0
    if isinstance(split, dict):
        w5 = _int(split.get("ephemeral_5m_input_tokens"))
        w1 = _int(split.get("ephemeral_1h_input_tokens"))
    # Brak podziału (starsze logi) albo niespójny → reszta jako zapis 5 min.
    if w5 + w1 < total_write:
        w5 += total_write - (w5 + w1)
    tools = raw.get("server_tool_use")
    searches = _int(tools.get("web_search_requests")) \
        if isinstance(tools, dict) else 0
    speed = raw.get("speed")
    geo = raw.get("inference_geo")
    return Usage(
        input=_int(raw.get("input_tokens")),
        output=_int(raw.get("output_tokens")),
        cache_read=_int(raw.get("cache_read_input_tokens")),
        cache_write_5m=w5,
        cache_write_1h=w1,
        web_search=searches,
        speed=speed if isinstance(speed, str) else "",
        geo=geo if isinstance(geo, str) else "",
    )


def is_long_context(rates: dict, usage: Usage) -> bool:
    """Czy odpowiedź wpada w droższy próg długiego kontekstu."""
    threshold = long_context_threshold(rates)
    return threshold is not None and usage.prompt_tokens > threshold


def _tier_rates(rates: dict, usage: Usage,
                long_context: Optional[bool] = None) -> dict:
    long_ctx = rates.get("long_context")
    if not isinstance(long_ctx, dict):
        return rates
    if long_context is None:
        long_context = is_long_context(rates, usage)
    if not long_context:
        return rates
    inp = long_ctx.get("input", rates["input"])
    m5, m1 = cache_write_mult(rates)
    return {
        "input": inp,
        "output": long_ctx.get("output", rates["output"]),
        "cache_read": long_ctx.get("cache_read", rates["cache_read"]),
        "cache_write_5m": long_ctx.get("cache_write_5m", inp * m5),
        "cache_write_1h": long_ctx.get("cache_write_1h", inp * m1),
    }


def usage_cost(rates: dict, usage: Usage,
               long_context: Optional[bool] = None) -> float:
    """Koszt (USD) odpowiedzi przy danych stawkach.

    `long_context` — wymuszenie progu długiego kontekstu (dla sum wielu
    odpowiedzi, gdzie `usage.prompt_tokens` nie mówi nic o pojedynczym
    żądaniu); None = rozstrzygnij z `usage`.
    """
    r = _tier_rates(rates, usage, long_context)
    tokens_usd = (
        usage.input * r["input"]
        + usage.output * r["output"]
        + usage.cache_read * r["cache_read"]
        + usage.cache_write_5m * r["cache_write_5m"]
        + usage.cache_write_1h * r["cache_write_1h"]
    ) / 1_000_000
    mult = 1.0
    if usage.speed == "fast":
        mult *= float(rates.get("fast_multiplier", 1.0))
    if usage.geo == "us":
        mult *= US_GEO_MULT
    return tokens_usd * mult + usage.web_search * WEB_SEARCH_USD


def message_cost(model: str, usage, table: Optional[dict] = None) -> float:
    """Koszt (USD) jednej odpowiedzi modelu `model`.

    `usage` — `Usage` albo surowy słownik `usage` z API/logu.
    """
    if not isinstance(usage, Usage):
        usage = usage_from_api(usage)
    return usage_cost(resolve(model, table).rates, usage)


def legacy_flat_table(table: Optional[dict] = None) -> dict[str, dict]:
    """Widok w dawnym formacie {model: {input, output, cache_read, cache_write}}
    (cache_write = zapis 5 min) — dla starszych wywołań i testów."""
    table = _BUILTIN if table is None else table
    return {
        model: {"input": r["input"], "output": r["output"],
                "cache_read": r["cache_read"],
                "cache_write": r["cache_write_5m"]}
        for model, r in table.items()
    }


__all__ = [
    "ANTHROPIC",
    "CACHE_WRITE_1H_MULT",
    "CACHE_WRITE_5M_MULT",
    "DEFAULT_RATES",
    "OPENAI",
    "OPENAI_CACHE_WRITE_MULT",
    "OPENAI_LONG_CONTEXT",
    "PRICING_SOURCES",
    "PRICING_UPDATED",
    "RATE_KEYS",
    "ResolvedRates",
    "Usage",
    "builtin_table",
    "cache_write_mult",
    "effective_table",
    "is_long_context",
    "legacy_flat_table",
    "load_overrides",
    "long_context_threshold",
    "merge_overrides",
    "message_cost",
    "normalize_model",
    "overrides_from_table",
    "overrides_path",
    "provider_of",
    "resolve",
    "save_overrides",
    "usage_cost",
    "usage_from_api",
]
