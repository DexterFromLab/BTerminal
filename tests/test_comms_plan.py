"""Parser planu floty — bterminal/comms/plan.py (ZAD-063, kryterium 1 i 5).

Testy trzymają się tego, co parser ma gwarantować architektowi przy imporcie: przyjmuje
poprawny plan, a każdy odrzucony opisuje słowem i numerem linii, co poprawić. Bez bazy
i bez serwera — parser jest czystą funkcją nad tekstem.
"""

import pytest

from bterminal.comms.plan import (
    NO_BRIEF, Plan, PlanError, apply_task_status, find_cycle, parse_plan,
)

POPRAWNY = """---
cel: Zamknąć PRB-011 i ZAD-042, wyczyścić błędy ZAD-046
kamienie:
  - K1: Bezpieczeństwo najemcy
  - K2: Operat mówi prawdę
wezly:
  - id: ZAD-058
    kamien: K1
    watek: glowny
  - id: ZAD-063
    kamien: K2
    watek: poboczny
    zalezy_od: ZAD-058
  - id: PRB-019
    kamien: K2
---
"""


def test_przyjmuje_poprawny_plan():
    plan = parse_plan(POPRAWNY)
    assert plan.goal.startswith("Zamknąć PRB-011")
    assert plan.milestones == [("K1", "Bezpieczeństwo najemcy"), ("K2", "Operat mówi prawdę")]
    assert [w.id for w in plan.nodes] == ["ZAD-058", "ZAD-063", "PRB-019"]
    assert plan.node("ZAD-063").depends_on == ["ZAD-058"]
    assert plan.node("ZAD-063").thread == "poboczny"
    assert plan.node("PRB-019").kind == "problem" and plan.node("ZAD-058").kind == "task"
    assert plan.node("PRB-019").thread == "glowny"          # domyślny wątek


def test_lista_zaleznosci_po_przecinku_i_kreska_jako_brak():
    plan = parse_plan(POPRAWNY.replace("    zalezy_od: ZAD-058",
                                       "    zalezy_od: ZAD-058, PRB-019"))
    assert plan.node("ZAD-063").depends_on == ["ZAD-058", "PRB-019"]
    plan = parse_plan(POPRAWNY.replace("    zalezy_od: ZAD-058", "    zalezy_od: -"))
    assert plan.node("ZAD-063").depends_on == []


def test_brak_bloku_planu():
    with pytest.raises(PlanError) as e:
        parse_plan("# PLAN\nbez bloku\n")
    assert "---" in str(e.value)


def test_plan_bez_celu():
    with pytest.raises(PlanError, match="bez celu"):
        parse_plan("---\nkamienie:\n  - K1: cokolwiek\n---\n")


def test_nieznany_klucz_mowi_ktory_i_w_ktorej_linii():
    with pytest.raises(PlanError) as e:
        parse_plan("---\ncel: x\nkamyki:\n  - K1: a\n---\n")
    assert "linia 3" in str(e.value) and "kamyki" in str(e.value)   # kamyki: to trzecia linia pliku


def test_zly_identyfikator_wezla():
    with pytest.raises(PlanError, match="ZAD-nnn"):
        parse_plan("---\ncel: x\nwezly:\n  - id: ZADANIE-1\n---\n")


def test_zly_watek():
    with pytest.raises(PlanError, match="watek"):
        parse_plan("---\ncel: x\nwezly:\n  - id: ZAD-001\n    watek: pilny\n---\n")


def test_nieznane_pole_wezla():
    with pytest.raises(PlanError, match="nieznane pole"):
        parse_plan("---\ncel: x\nwezly:\n  - id: ZAD-001\n    priorytet: 1\n---\n")


def test_kamien_ktorego_nie_ma():
    with pytest.raises(PlanError, match="kamień K9|kamień K9"):
        parse_plan("---\ncel: x\nkamienie:\n  - K1: a\nwezly:\n  - id: ZAD-001\n    kamien: K9\n---\n")


def test_zaleznosc_od_wezla_spoza_planu():
    with pytest.raises(PlanError, match="ZAD-999"):
        parse_plan("---\ncel: x\nwezly:\n  - id: ZAD-001\n    zalezy_od: ZAD-999\n---\n")


def test_wezel_dwa_razy():
    with pytest.raises(PlanError, match="dwa razy"):
        parse_plan("---\ncel: x\nwezly:\n  - id: ZAD-001\n  - id: ZAD-001\n---\n")


def test_zaleznosc_od_siebie():
    with pytest.raises(PlanError, match="od siebie"):
        parse_plan("---\ncel: x\nwezly:\n  - id: ZAD-001\n    zalezy_od: ZAD-001\n---\n")


def test_cykl_jest_bledem_i_wymienia_sciezke():
    tekst = ("---\ncel: x\nwezly:\n"
             "  - id: ZAD-001\n    zalezy_od: ZAD-002\n"
             "  - id: ZAD-002\n    zalezy_od: ZAD-003\n"
             "  - id: ZAD-003\n    zalezy_od: ZAD-001\n---\n")
    with pytest.raises(PlanError) as e:
        parse_plan(tekst)
    komunikat = str(e.value)
    assert "cykl" in komunikat
    for ident in ("ZAD-001", "ZAD-002", "ZAD-003"):
        assert ident in komunikat


def test_find_cycle_na_grafie_bez_cyklu_zwraca_none():
    assert find_cycle(parse_plan(POPRAWNY)) is None


def test_status_z_plikow_a_wezel_bez_pliku_dostaje_brak_briefu():
    plan = apply_task_status(parse_plan(POPRAWNY),
                             {"ZAD-058": "wdrozone", "ZAD-063": "do_realizacji"})
    assert plan.node("ZAD-058").status == "wdrozone"
    assert plan.node("PRB-019").status == NO_BRIEF and plan.node("PRB-019").missing_brief
    assert not plan.node("ZAD-058").missing_brief


def test_komentarze_i_puste_linie_sa_pomijane():
    plan = parse_plan("---\n# to jest plan\ncel: x\n\nwezly:\n  - id: ZAD-001\n---\n")
    assert plan.goal == "x" and len(plan.nodes) == 1


def test_pole_wezla_przed_pierwszym_id():
    with pytest.raises(PlanError, match="przed pierwszym"):
        parse_plan("---\ncel: x\nwezly:\n    kamien: K1\n---\n")


def test_kamienie_z_wartoscia_w_tej_samej_linii():
    with pytest.raises(PlanError, match="samo w linii"):
        parse_plan("---\ncel: x\nkamienie: K1\n---\n")


def test_plan_bez_wezlow_jest_poprawny():
    """Pierwszy PLAN.md architekta może mieć sam cel i kamienie — to nie błąd."""
    plan = parse_plan("---\ncel: tydzień bez zadań\nkamienie:\n  - K1: a\n---\n")
    assert isinstance(plan, Plan) and plan.nodes == []


# ── btfleet: statusy z kart i wydruk planu (ZAD-063, kryterium 1) ─────────────

def _btfleet():
    """Ładuje `tools/btfleet` jako moduł — to skrypt bez rozszerzenia .py."""
    import importlib.util
    from pathlib import Path
    sciezka = Path(__file__).resolve().parent.parent / "tools" / "btfleet"
    spec = importlib.util.spec_from_loader("btfleet", loader=None)
    mod = importlib.util.module_from_spec(spec)
    mod.__file__ = str(sciezka)            # skrypt liczy z niego swoją ścieżkę (sys.path)
    exec(compile(sciezka.read_text(encoding="utf-8"), str(sciezka), "exec"), mod.__dict__)
    return mod


def test_statusy_czytane_z_kart_obok_planu(tmp_path):
    bt = _btfleet()
    (tmp_path / "PLAN.md").write_text(POPRAWNY, encoding="utf-8")
    (tmp_path / "ZAD-058.md").write_text("---\nid: ZAD-058\nstatus: wdrozone\n---\n", encoding="utf-8")
    (tmp_path / "ZAD-063.md").write_text("---\nid: ZAD-063\nstatus: do_realizacji\n---\n", encoding="utf-8")
    (tmp_path / "ZAD-099.md").write_text("---\nid: ZAD-099\n---\n", encoding="utf-8")  # bez statusu
    (tmp_path / "notatki.md").write_text("status: nieistotny\n", encoding="utf-8")     # nie karta
    assert bt.card_statuses(tmp_path) == {"ZAD-058": "wdrozone", "ZAD-063": "do_realizacji"}


def test_wydruk_planu_pokazuje_kamienie_statusy_i_zaleznosci():
    bt = _btfleet()
    surowy = ('{"goal": "Cel", "nodes": ['
              '{"id": "CEL", "kind": "goal", "title": "Cel", "status": "", "thread": "", "milestone": ""},'
              '{"id": "K1", "kind": "milestone", "title": "Kamień", "status": "", "thread": "", "milestone": ""},'
              '{"id": "ZAD-058", "kind": "task", "title": "", "status": "wdrozone", "thread": "glowny", "milestone": "K1"},'
              '{"id": "ZAD-063", "kind": "task", "title": "", "status": "brak_briefu", "thread": "poboczny", "milestone": "K1"},'
              '{"id": "PRB-019", "kind": "problem", "title": "", "status": "", "thread": "glowny", "milestone": ""}'
              '], "edges": ['
              '{"src": "CEL", "dst": "K1", "kind": "kamien"},'
              '{"src": "K1", "dst": "ZAD-058", "kind": "kamien"},'
              '{"src": "K1", "dst": "ZAD-063", "kind": "kamien"},'
              '{"src": "ZAD-058", "dst": "ZAD-063", "kind": "zalezy_od"}]}')
    tekst = bt.format_plan(surowy)
    assert "CEL: Cel" in tekst
    assert "K1: Kamień" in tekst
    assert "ZAD-058 [wdrozone] (glowny)" in tekst
    assert "ZAD-063 [brak_briefu] (poboczny) ← ZAD-058" in tekst
    assert "bez kamienia: PRB-019" in tekst


def test_blok_planu_moze_stac_po_naglowku_markdown():
    tekst = "# Plan tygodnia\n\nakapit\n\n---\ncel: X\nkamienie:\n  - K1: a\nwezly:\n  - id: ZAD-001\n    kamien: K1\n    watek: glowny\n---\n"
    p = parse_plan(tekst)
    assert p.goal == "X" and [w.id for w in p.nodes] == ["ZAD-001"]


def test_dlugi_lancuch_zaleznosci_nie_konczy_sie_rekursja():
    n = 3000
    wezly = "\n".join(f"  - id: ZAD-{i:04d}\n    kamien: K1\n    watek: glowny" + (f"\n    zalezy_od: ZAD-{i-1:04d}" if i else "")
                      for i in range(n))
    p = parse_plan(f"---\ncel: c\nkamienie:\n  - K1: k\nwezly:\n{wezly}\n---\n")
    assert len(p.nodes) == n and find_cycle(p) is None
