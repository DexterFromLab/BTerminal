"""Budżet limitu planu — estymata i rekomendacje (Wieża Floty F4, ZAD-064). Czyste funkcje.

Dwa okna tygodniowe z API planu: `7d` (wszystkie modele) i `7d_model` (Fable). Reguła operatora
(2026-09-08): Fable może być wykorzystany najwyżej o `gap_pp` (10 pkt proc.) więcej niż wszystkie
modele, a przede wszystkim NIE MOŻE wyczerpać się przed pozostałymi — bez Fable nie ma Architekta.
Pasek „wszystkie modele” zawiera Fable, więc dokładanie agentów na tańszych modelach podnosi
All, ale nie obniża Fable; dlatego rekomendacja ma kolejność: (1) zdjąć pracę z Fable (podagenci,
effort, pauza wątku pobocznego), (2) dopiero potem dokładać wąskich agentów, gdy jest dla nich plan.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

WINDOW_ALL = "7d"
WINDOW_FABLE = "7d_model"
DEFAULT_SHARE = 0.55          # udział godzin roboczych z pomiaru AUDYT-002 (do czasu harmonogramu F6)
EFFORT_WEIGHT = {"low": 0.35, "medium": 0.6, "high": 1.0, "xhigh": 1.3, "max": 1.6}


def parse_ts(value) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    s = str(value).strip().replace("Z", "+00:00")
    try:
        d = datetime.fromisoformat(s)
    except ValueError:
        try:
            d = datetime.fromtimestamp(float(s), tz=timezone.utc)
        except (ValueError, OverflowError):
            return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def linear_rate(samples: list[tuple[datetime, float]]) -> float | None:
    """Nachylenie regresji liniowej `utilization(t)` w pkt proc. na GODZINĘ ZEGAROWĄ; None < 2 próbek."""
    pts = [(t.timestamp() / 3600.0, float(u)) for t, u in samples if t is not None]
    if len(pts) < 2:
        return None
    n = len(pts)
    mx = sum(x for x, _ in pts) / n
    my = sum(y for _, y in pts) / n
    sxx = sum((x - mx) ** 2 for x, _ in pts)
    if sxx == 0:
        return None
    return sum((x - mx) * (y - my) for x, y in pts) / sxx


def working_share(active_hours: int, span_hours: int) -> float:
    """Udział godzin z aktywnością; przy krótkiej historii wraca do DEFAULT_SHARE."""
    if span_hours < 24 or active_hours <= 0:
        return DEFAULT_SHARE
    return max(0.05, min(1.0, active_hours / float(span_hours)))


def working_hours(now: datetime, until: datetime, share: float) -> float:
    return max(0.0, (until - now).total_seconds() / 3600.0) * share


def exhaustion(u_now: float, rate_wall: float | None, now: datetime, resets_at: datetime | None) -> datetime | None:
    """Chwila `u >= 100` przy obecnym tempie zegarowym; None, gdy nie wyczerpie się przed resetem."""
    if rate_wall is None or rate_wall <= 0 or u_now >= 100:
        return now if u_now >= 100 else None
    t = now + timedelta(hours=(100.0 - u_now) / rate_wall)
    if resets_at and t >= resets_at:
        return None
    return t


def allowed_rate(u_now: float, target_pct: float, hours: float) -> float | None:
    return None if hours <= 0 else (target_pct - u_now) / hours


def assess(windows: dict, gap_pp: float = 10.0, hi: float = 1.25, lo: float = 0.75) -> dict:
    """Ocena: {'level': obniz|podnies|utrzymaj, 'issues': [...], 'ratio': r/r* dla All} na podstawie okien.

    `windows[w] = {util, rate, exhaust_at, allowed}` (rate/allowed w pkt proc./h, mogą być None).
    """
    a, f = windows.get(WINDOW_ALL) or {}, windows.get(WINDOW_FABLE) or {}
    issues: list[str] = []
    ua, uf = a.get("util"), f.get("util")
    if ua is not None and uf is not None and uf - ua > gap_pp:
        issues.append(f"fable_gap: Fable {uf:.0f}% vs wszystkie modele {ua:.0f}% (różnica {uf - ua:.0f} > {gap_pp:.0f} pkt)")
    ea, ef = a.get("exhaust_at"), f.get("exhaust_at")
    if ef is not None and (ea is None or ef < ea):
        issues.append("fable_first: Fable wyczerpie się przed pozostałymi modelami — bez Fable nie ma Architekta")
    ratio = None
    if a.get("rate") is not None and a.get("allowed"):
        ratio = a["rate"] / a["allowed"] if a["allowed"] > 0 else (float("inf") if a["rate"] > 0 else 0.0)
    level = "utrzymaj"
    if issues or (ratio is not None and ratio > hi):
        level = "obniz"
    elif ratio is not None and ratio < lo and not issues:
        level = "podnies"
    return {"level": level, "issues": issues, "ratio": ratio}


def proposals(level: str, agents: list[dict], focus_rows: list[dict], fable_key: str = "fable") -> list[dict]:
    """Propozycje zmian `fleet_desired` w kolejności: (1) zdjąć pracę z Fable, (2) effort tam, gdzie tok/h największe.

    `agents`: wiersze `fleet_status` z `per_hour` (tok/h z F1) i `model_seen`; `focus_rows`: z `fleet_focus`.
    Zwraca [{login, field, value, why}] — nic nie zmienia; operator/architekt zatwierdza w panelu.
    """
    out: list[dict] = []
    if level == "utrzymaj":
        return out
    poboczne = {}
    for r in focus_rows:
        poboczne.setdefault(r["login"], {"g": 0, "p": 0})
        poboczne[r["login"]]["p" if r.get("thread") == "poboczny" else "g"] += int(r.get("n") or 0)
    def udzial_pob(login):
        d = poboczne.get(login)
        return (d["p"] / (d["g"] + d["p"])) if d and (d["g"] + d["p"]) else 0.0
    ranked = sorted(agents, key=lambda r: float(r.get("per_hour") or 0), reverse=True)
    if level == "obniz":
        for r in ranked:
            d = r.get("desired") or {}
            if r.get("role") == "architekt":
                if fable_key in (r.get("model_seen") or "").lower() and (d.get("effort") or "high") in ("high", "xhigh", "max"):
                    out.append({"login": r["login"], "field": "effort", "value": "medium",
                                "why": "Architekt na Fable: effort medium na przeglądy i briefy; decyzje nie potrzebują max"})
                continue
            if fable_key in (r.get("model_seen") or "").lower():
                out.append({"login": r["login"], "field": "model", "value": "claude-sonnet-5",
                            "why": "praca poza rolą Architekta na Fable — zdjąć z Fable na Sonneta (kolejność 1)"})
            if udzial_pob(r["login"]) > 0.6 and int(d.get("enabled", 1)):
                out.append({"login": r["login"], "field": "enabled", "value": False,
                            "why": f"wątek poboczny {udzial_pob(r['login']) * 100:.0f}% tur — wstrzymać do decyzji o celu"})
            elif (d.get("effort") or "") in ("high", "xhigh", "max"):
                out.append({"login": r["login"], "field": "effort", "value": "medium",
                            "why": "najwyższe tok/h we flocie — effort medium"})
    elif level == "podnies":
        for r in ranked:
            d = r.get("desired") or {}
            if d and not int(d.get("enabled", 1)):
                out.append({"login": r["login"], "field": "enabled", "value": True, "why": "zapas budżetu — wznowić"})
            elif r.get("role") != "architekt" and (d.get("effort") or "") in ("low", "medium") and udzial_pob(r["login"]) < 0.5:
                out.append({"login": r["login"], "field": "effort", "value": "high",
                            "why": "zapas budżetu — effort high na ścieżce głównej"})
    return out
