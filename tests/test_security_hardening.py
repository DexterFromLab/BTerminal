"""Poprawki bezpieczeństwa przed wydaniem 1.5.0 (z audytu 2026-12-01):

* CTX-A9 — import ctx nie zapisuje plików poza katalogiem obrazków projektu;
* COM-A2 — systemowego konta `hub` (pusty token) nie da się przejąć rejestracją;
* SES-A6 — options.json (tokeny Comms i sterowania zdalnego) ma prawa 0600.
"""
from __future__ import annotations

import base64
import json
import os
import sqlite3
import stat

import pytest

from bterminal.ctx.helpers import safe_image_path


# ── CTX-A9: import ctx ────────────────────────────────────────────────────────

@pytest.mark.parametrize("project, filename", [
    ("proj", "../../.bashrc"),
    ("..", "x.png"),
    ("proj/../..", "x.png"),
    ("proj", "/etc/passwd"),
    ("proj", "a\\..\\b.png"),
    ("proj", ""),
    ("", "x.png"),
    (None, "x.png"),
    ("proj", "x\x00.png"),
])
def test_safe_image_path_rejects_escapes(tmp_path, project, filename):
    assert safe_image_path(str(tmp_path), project, filename) is None


def test_safe_image_path_accepts_plain_names_and_blocks_symlink_escape(tmp_path):
    images = tmp_path / "images"
    dest = safe_image_path(str(images), "proj", "shot 1.png")
    assert dest == os.path.join(os.path.realpath(images), "proj", "shot 1.png")

    (images / "proj").mkdir(parents=True)
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    os.symlink(outside, images / "proj" / "link.png")
    assert safe_image_path(str(images), "proj", "link.png") is None


def test_ctx_import_skips_traversal_and_keeps_valid_image(tmp_path, monkeypatch):
    from bterminal import helpers
    from bterminal.ui.panels import ctx_manager

    ctx_db = tmp_path / "context.db"
    sqlite3.connect(ctx_db).close()
    images = tmp_path / "images"
    victim = tmp_path / "victim.txt"
    victim.write_text("oryginał")
    for mod in (helpers, ctx_manager):
        monkeypatch.setattr(mod, "CTX_DB", str(ctx_db), raising=False)
    monkeypatch.setattr(ctx_manager, "CTX_IMAGES_DIR", str(images))
    monkeypatch.setattr(ctx_manager.subprocess, "run", lambda *a, **k: None)

    payload = base64.b64encode(b"PWNED").decode()
    data = {"images": [
        {"project": "proj", "filename": "../../victim.txt", "data": payload},
        {"project": "proj", "filename": "ok.png", "data": payload},
    ]}
    ctx_manager.CtxManagerPanel._do_import(object(), data, overwrite=True)

    assert victim.read_text() == "oryginał"
    assert (images / "proj" / "ok.png").read_bytes() == b"PWNED"
    rows = sqlite3.connect(ctx_db).execute("SELECT project, filename FROM images").fetchall()
    assert rows == [("proj", "ok.png")]


# ── COM-A2: konto systemowe hub ──────────────────────────────────────────────

def test_hub_system_account_cannot_be_claimed(tmp_path):
    from bterminal.comms.db import HUB_LOGIN, CommsDB, Forbidden

    db = CommsDB(str(tmp_path / "ctx" / "context.db"))
    db.set_config("open_registration", "1")
    db.notify_operator("test", "konto hub powstaje przy pierwszym powiadomieniu")
    agents = {a["login"]: a for a in db.list_agents()}
    assert agents[HUB_LOGIN]["role"] == "system"

    with pytest.raises(Forbidden):
        db.register(HUB_LOGIN)
    with pytest.raises(Forbidden):
        db.register(HUB_LOGIN, token="")
    # Zwykła rejestracja działa jak dotąd.
    tok, created = db.register("dev1")
    assert created and tok


# ── SES-A6: prawa options.json ───────────────────────────────────────────────

def test_save_options_writes_owner_only_file(tmp_path, monkeypatch):
    from bterminal import config

    path = tmp_path / "options.json"
    path.write_text("{}")
    os.chmod(path, 0o664)
    monkeypatch.setattr(config, "OPTIONS_FILE", str(path))
    monkeypatch.setattr(config, "CONFIG_DIR", str(tmp_path))
    old_umask = os.umask(0o002)
    try:
        config.save_options({"comms": {"admin_token": "t0k"}})
    finally:
        os.umask(old_umask)
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert json.loads(path.read_text())["comms"]["admin_token"] == "t0k"
