#!/usr/bin/env python3
"""Powierzchnia publiczna BTerminala ↔ kontrakt architektury (ZAD-070, repo BTerminal).

Kontrakt: `docs/architektura/api-surface.json` — klasy i publiczne metody pakietu `bterminal`,
publiczne funkcje modułów, trasy hubu Comms (`_ROUTES_GET/POST/DELETE` w `comms/server.py`),
narzędzia CLI w `tools/` i tabele bazy hubu (`CREATE TABLE` w `comms/db.py`). Symbole prywatne
(`_x`) i ciała metod są swobodą programisty. Zmiana kontraktu = osobny commit Architekta.

  tools/api_surface.py scan | update | check [--root .]
Test `tests/test_api_surface.py` czerwieni zestaw, gdy kod ≠ kontrakt (to jest bramka tego repo).
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path

CONTRACT = "docs/architektura/api-surface.json"
DOC = "docs/architektura/KONTRAKT.md"
_ROUTE = re.compile(r"\(\s*r\"([^\"]+)\"\s*,\s*(\w+)\s*\)")
_TABLE = re.compile(r"CREATE TABLE IF NOT EXISTS\s+(\w+)")


def _sig(fn) -> str:
    a = fn.args
    names = [x.arg for x in a.posonlyargs] + [x.arg for x in a.args]
    if a.vararg:
        names.append("*" + a.vararg.arg)
    names += [x.arg for x in a.kwonlyargs]
    if a.kwarg:
        names.append("**" + a.kwarg.arg)
    return f"{fn.name}({', '.join(names)})"


def scan(root: Path) -> dict:
    mods: dict = {}
    for p in sorted((root / "bterminal").rglob("*.py")):
        if "__pycache__" in p.parts:
            continue
        rel = p.relative_to(root).as_posix()
        try:
            tree = ast.parse(p.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError as exc:
            mods[rel] = {"error": f"SyntaxError: {exc}"}
            continue
        m: dict = {"classes": {}, "functions": []}
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and not node.name.startswith("_"):
                m["classes"][node.name] = {"bases": [ast.unparse(b) for b in node.bases],
                                           "methods": sorted(_sig(x) for x in node.body
                                                             if isinstance(x, (ast.FunctionDef, ast.AsyncFunctionDef))
                                                             and not x.name.startswith("_"))}
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("_"):
                m["functions"].append(_sig(node))
        m["functions"].sort()
        if m["classes"] or m["functions"]:
            mods[rel] = m
    routes: dict = {}
    srv = root / "bterminal/comms/server.py"
    if srv.is_file():
        text = srv.read_text(encoding="utf-8", errors="replace")
        for verb in ("GET", "POST", "DELETE"):
            i = text.find(f"_ROUTES_{verb} = [")
            if i < 0:
                continue
            j = text.find("\n]", i)
            routes[verb] = sorted(f"{path} → {fn}" for path, fn in _ROUTE.findall(text[i:j]))
    tables = []
    dbp = root / "bterminal/comms/db.py"
    if dbp.is_file():
        tables = sorted(set(_TABLE.findall(dbp.read_text(encoding="utf-8", errors="replace"))))
    tools = sorted(p.name for p in (root / "tools").iterdir() if p.is_file() and not p.name.startswith(".")
                   and not p.name.endswith((".pyc", ".json")) and "__pycache__" not in p.parts)
    return {"_format": 1, "modules": mods, "hub_routes": routes, "hub_tables": tables, "tools": tools}


def _flatten(x, prefix="") -> dict:
    flat = {}
    for k, v in x.items():
        if k.startswith("_"):
            continue
        key = f"{prefix} › {k}" if prefix else k
        if isinstance(v, dict):
            flat.update(_flatten(v, key))
        elif isinstance(v, list):
            for item in v:
                flat[f"{key} › {item}"] = ""
        else:
            flat[key] = str(v)
    return flat


def diff(contract: dict, current: dict):
    a, b = _flatten(contract), _flatten(current)
    return sorted(k for k in b if k not in a), sorted(k for k in a if k not in b)


def render(s: dict) -> str:
    out = ["# Kontrakt architektury BTerminal — powierzchnia publiczna (generowany)", "",
           "Generuje `tools/api_surface.py update`; źródło prawdy: `api-surface.json`. Zasady: `README.md` obok.", ""]
    out.append("## Hub Comms — trasy")
    for verb, lst in s["hub_routes"].items():
        for r in lst:
            out.append(f"- `{verb} {r}`")
    out += ["", "## Hub Comms — tabele", ""] + [f"- `{t}`" for t in s["hub_tables"]]
    out += ["", "## Narzędzia CLI (tools/)", ""] + [f"- `{t}`" for t in s["tools"]]
    out += ["", "## Moduły pakietu bterminal", ""]
    for path, m in s["modules"].items():
        out.append(f"### `{path}`")
        for cls, info in m.get("classes", {}).items():
            bases = f" ({', '.join(info['bases'])})" if info.get("bases") else ""
            out.append(f"- klasa `{cls}`{bases}")
            out += [f"  - `{x}`" for x in info["methods"]]
        out += [f"- funkcja `{f}`" for f in m.get("functions", [])]
        out.append("")
    return "\n".join(out)


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("scan", "update", "check"))
    ap.add_argument("--root", default=str(Path(__file__).resolve().parent.parent))
    a = ap.parse_args(argv)
    root = Path(a.root).resolve()
    cur = scan(root)
    if a.cmd == "scan":
        json.dump(cur, sys.stdout, ensure_ascii=False, indent=1, sort_keys=True); print(); return 0
    cp = root / CONTRACT
    if a.cmd == "update":
        cp.parent.mkdir(parents=True, exist_ok=True)
        cp.write_text(json.dumps(cur, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        (root / DOC).write_text(render(cur), encoding="utf-8")
        print(f"kontrakt zapisany: {CONTRACT}, {DOC}"); return 0
    if not cp.is_file():
        print(f"brak kontraktu {CONTRACT} — Architekt: tools/api_surface.py update"); return 1
    added, removed = diff(json.loads(cp.read_text(encoding="utf-8")), cur)
    if not added and not removed:
        print("powierzchnia publiczna zgodna z kontraktem architektury"); return 0
    print(f"powierzchnia publiczna RÓŻNI SIĘ od kontraktu: +{len(added)} -{len(removed)}")
    for k in added[:40]:
        print("  +", k)
    for k in removed[:40]:
        print("  -", k)
    print("Nowy symbol publiczny wymaga zgody Architekta (DECYZJA: @architekt); kontrakt aktualizuje Architekt: tools/api_surface.py update")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
