"""Kontrakt architektury BTerminala (ZAD-070): kod ≠ kontrakt → czerwony zestaw.

Zmiana granic (klasa, publiczna metoda, trasa hubu, tabela, narzędzie) wymaga zgody Architekta
i jego commita `tools/api_surface.py update`. Ten test jest bramką tego repo.
"""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import api_surface  # noqa: E402


def test_kod_zgodny_z_kontraktem_architektury():
    kontrakt = json.loads((ROOT / api_surface.CONTRACT).read_text(encoding="utf-8"))
    added, removed = api_surface.diff(kontrakt, api_surface.scan(ROOT))
    assert not added and not removed, (
        "powierzchnia publiczna ≠ docs/architektura/api-surface.json\n  + " + "\n  + ".join(added)
        + "\n  - " + "\n  - ".join(removed)
        + "\nNowy symbol publiczny = DECYZJA: @architekt; kontrakt aktualizuje Architekt (tools/api_surface.py update).")


def test_skaner_widzi_trasy_tabele_i_narzedzia():
    s = api_surface.scan(ROOT)
    assert any("/api/register" in r for r in s["hub_routes"]["POST"])
    assert "comms_agents" in s["hub_tables"] and "fleet_alert" in s["hub_tables"]
    assert {"btmsg", "btfleet", "btfocus"} <= set(s["tools"])


def test_check_jest_deterministyczny_i_wykrywa_nowy_symbol(tmp_path):
    a = json.dumps(api_surface.scan(ROOT), sort_keys=True)
    assert a == json.dumps(api_surface.scan(ROOT), sort_keys=True)
    kontrakt = json.loads(a)
    zmien = json.loads(a)
    zmien["modules"]["bterminal/comms/rules.py"]["functions"].append("nowa_publiczna(x)")
    added, _ = api_surface.diff(kontrakt, zmien)
    assert added == ["modules › bterminal/comms/rules.py › functions › nowa_publiczna(x)"]
