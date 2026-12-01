#!/usr/bin/env python3
"""Wgranie avatarów agentów na hub Comms (R66 / ZAD-038).

Login bierze się z nazwy pliku: `programista.png` → agent `programista`.
Istniejące avatary są nadpisywane, agenci nieznani hubowi pomijani.

    tools/comms_avatars_seed.py ~/operaty/docs/ux/avatary
    tools/comms_avatars_seed.py <katalog> --url http://192.168.0.67:7781 \\
        --admin-token-file ~/.config/bterminal/comms_admin_token
    tools/comms_avatars_seed.py <katalog> --dry-run
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SUFFIXES = (".png", ".jpg", ".jpeg")
MAX_BYTES = 512 * 1024


def load_admin_token(path: str | None) -> str:
    candidates = [path] if path else []
    candidates.append(os.path.expanduser("~/.config/bterminal/comms_admin_token"))
    for candidate in candidates:
        if not candidate:
            continue
        try:
            with open(os.path.expanduser(candidate), encoding="utf-8") as fh:
                token = fh.read().strip()
            if token:
                return token
        except OSError:
            continue
    return os.environ.get("COMMS_ADMIN_TOKEN", "")


def call(url: str, token: str, method: str, path: str, body: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url.rstrip("/") + path, data=data, method=method,
                                 headers={"Authorization": f"Bearer {token}",
                                          "X-Agent-Login": "operator",
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, {"error": raw.decode(errors="replace")}
    except (urllib.error.URLError, OSError) as exc:
        return 0, {"error": str(exc)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("directory", help="katalog z plikami <login>.png")
    ap.add_argument("--url", default="http://127.0.0.1:7781", help="adres hubu")
    ap.add_argument("--admin-token-file", default=None)
    ap.add_argument("--dry-run", action="store_true", help="pokaż, co poszłoby na hub")
    args = ap.parse_args(argv)

    token = load_admin_token(args.admin_token_file)
    if not token and not args.dry_run:
        print("brak tokenu administratora (plik albo COMMS_ADMIN_TOKEN)", file=sys.stderr)
        return 2

    files = sorted(p for p in Path(os.path.expanduser(args.directory)).iterdir()
                   if p.suffix.lower() in SUFFIXES)
    if not files:
        print(f"brak plików {'/'.join(SUFFIXES)} w {args.directory}", file=sys.stderr)
        return 2

    ok = failed = 0
    for path in files:
        login = path.stem
        data = path.read_bytes()
        if len(data) > MAX_BYTES:
            print(f"  ✗ {login}: plik {len(data) // 1024} kB > {MAX_BYTES // 1024} kB")
            failed += 1
            continue
        if args.dry_run:
            print(f"  · {login}: {len(data) // 1024} kB → {args.url}")
            continue
        status, body = call(args.url, token, "POST",
                            f"/api/admin/avatar/{urllib.parse.quote(login)}",
                            {"png_base64": base64.b64encode(data).decode()})
        if status == 200:
            print(f"  ✓ {login}: zapisane {body.get('bytes')} B (etag {str(body.get('etag'))[:12]}…)")
            ok += 1
        else:
            print(f"  ✗ {login}: {status} {body.get('error') or body.get('detail') or body}")
            failed += 1

    print(f"\nwgrane: {ok}, pominięte/błędne: {failed}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
