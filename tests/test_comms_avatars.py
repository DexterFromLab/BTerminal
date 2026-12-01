"""Avatary i identikony agentów (R66 / ZAD-038).

Część licząca siatkę i kolor jest czysta — sprawdzamy ją bez GTK. Rysowanie
i API hubu mają osobne testy niżej.
"""

import base64
import json
import threading
import time
import urllib.error
import urllib.request

import pytest

from bterminal.comms import avatars


# ── identikon: ten sam login, ten sam obrazek ───────────────────────────────

def test_grid_is_deterministic_for_the_same_login():
    assert avatars.identicon_grid("programista") == avatars.identicon_grid("programista")
    assert avatars.identicon_grid("programista") != avatars.identicon_grid("architekt")


def test_login_is_normalised_before_hashing():
    """Wielkość liter i spacje nie mogą dawać dwóch różnych obrazków."""
    assert avatars.identicon_grid("Programista") == avatars.identicon_grid("  programista ")
    assert avatars.identicon_color("PROGRAMISTA") == avatars.identicon_color("programista")


def test_grid_is_five_by_five_and_mirrored():
    grid = avatars.identicon_grid("tester")
    assert len(grid) == 5 and all(len(row) == 5 for row in grid)
    for row in grid:
        assert row[0] == row[4] and row[1] == row[3], "siatka symetryczna względem pionowej osi"


def test_grid_is_not_empty_nor_full_for_typical_logins():
    for login in ("architekt", "programista", "programista2", "tester", "devops"):
        cells = sum(sum(1 for c in row if c) for row in avatars.identicon_grid(login))
        assert 3 <= cells <= 22, f"{login}: {cells} zapalonych pól"


def test_color_stays_in_range_and_is_readable():
    for login in ("architekt", "programista", "tester"):
        r, g, b = avatars.identicon_color(login)
        assert all(0.0 <= c <= 1.0 for c in (r, g, b))
        # jasność w okolicach 0.45 — czytelne i na jasnym, i na ciemnym tle
        luminance = 0.299 * r + 0.587 * g + 0.114 * b
        assert 0.15 <= luminance <= 0.75, f"{login}: jasność {luminance:.2f}"


def test_hsl_conversion_matches_known_points():
    assert avatars.hsl_to_rgb(0.0, 0.0, 0.5) == (0.5, 0.5, 0.5)
    r, g, b = avatars.hsl_to_rgb(0.0, 1.0, 0.5)
    assert (round(r), round(g), round(b)) == (1, 0, 0)


def test_sender_colors_are_stable_and_from_the_palette():
    for login in ("architekt", "programista", "programista2", "tester"):
        color = avatars.sender_color(login)
        assert color in avatars.SENDER_COLORS
        assert color == avatars.sender_color(login)


def test_identicon_png_is_a_real_png():
    png = avatars.render_identicon_png("programista", 64)
    assert png[:4] == b"\x89PNG"
    assert len(png) > 100
    assert png == avatars.render_identicon_png("programista", 64), "ten sam login = ten sam plik"


# ── ścieżki i przechowywanie ────────────────────────────────────────────────

def test_login_is_sanitised_into_a_file_name():
    assert avatars.safe_login("../../etc/passwd") == "....etcpasswd"
    assert avatars.safe_login("programista2") == "programista2"
    assert avatars.safe_login("") == "agent"


def test_store_load_remove_round_trip(tmp_path, monkeypatch):
    monkeypatch.setattr(avatars, "hub_dir", lambda: str(tmp_path / "avatars"))
    assert avatars.load("programista") is None
    avatars.store("programista", b"\x89PNG-udawany")
    assert avatars.load("programista") == b"\x89PNG-udawany"
    assert avatars.remove("programista") is True
    assert avatars.load("programista") is None
    assert avatars.remove("programista") is False


def test_etag_changes_with_content():
    assert avatars.etag_for(b"a") != avatars.etag_for(b"b")
    assert avatars.etag_for(b"a") == avatars.etag_for(b"a")


# ── API hubu ────────────────────────────────────────────────────────────────

@pytest.fixture
def hub(tmp_path, monkeypatch):
    from bterminal.comms.db import CommsDB
    from bterminal.comms.server import CommsServer

    monkeypatch.setattr(avatars, "hub_dir", lambda: str(tmp_path / "avatars"))
    db = CommsDB(str(tmp_path / "comms.db"))
    db.ensure_schema()
    token = db.create_agent("programista", "dev", "", "default")
    srv = CommsServer(db, bind="127.0.0.1", port=0, admin_token="admin-secret").start()
    try:
        yield {"url": f"http://127.0.0.1:{srv.port}", "token": token, "db": db}
    finally:
        srv.stop()


def _get(url, token, path, login="programista", headers=None):
    req = urllib.request.Request(url + path, headers={
        "Authorization": f"Bearer {token}", "X-Agent-Login": login, **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


def _send(url, token, method, path, body=None, login="operator"):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url + path, data=data, method=method, headers={
        "Authorization": f"Bearer {token}", "X-Agent-Login": login,
        "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, {"error": raw.decode(errors="replace")}


def test_agent_without_uploaded_avatar_gets_an_identicon(hub):
    status, headers, body = _get(hub["url"], hub["token"], "/api/avatar/programista")
    assert status == 200
    assert headers["Content-Type"] == "image/png"
    assert headers["X-Avatar-Source"] == "identicon"
    assert body[:4] == b"\x89PNG"
    assert headers["ETag"].strip('"') == avatars.etag_for(body)


def test_conditional_request_returns_304(hub):
    _, headers, _ = _get(hub["url"], hub["token"], "/api/avatar/programista")
    status, _, body = _get(hub["url"], hub["token"], "/api/avatar/programista",
                           headers={"If-None-Match": headers["ETag"]})
    assert status == 304 and body == b""


def test_operator_uploads_and_deletes_an_avatar(hub):
    png = avatars.render_identicon_png("cokolwiek", 128)
    status, body = _send(hub["url"], "admin-secret", "POST", "/api/admin/avatar/programista",
                         {"png_base64": base64.b64encode(png).decode()})
    assert status == 200 and body["bytes"] > 0
    status, headers, data = _get(hub["url"], hub["token"], "/api/avatar/programista")
    assert status == 200 and headers["X-Avatar-Source"] == "hub"
    assert data[:4] == b"\x89PNG"

    status, body = _send(hub["url"], "admin-secret", "DELETE", "/api/admin/avatar/programista")
    assert status == 200 and body["removed"] is True
    _, headers, _ = _get(hub["url"], hub["token"], "/api/avatar/programista")
    assert headers["X-Avatar-Source"] == "identicon", "po usunięciu wraca identikon"


def test_agent_cannot_upload_an_avatar(hub):
    png = base64.b64encode(avatars.render_identicon_png("x", 32)).decode()
    status, _ = _send(hub["url"], hub["token"], "POST", "/api/admin/avatar/programista",
                      {"png_base64": png}, login="programista")
    assert status in (401, 403)


def test_upload_rejects_garbage_and_oversize(hub):
    status, body = _send(hub["url"], "admin-secret", "POST", "/api/admin/avatar/programista",
                         {"png_base64": "to-nie-jest-base64!!"})
    assert status == 400 and "base64" in json.dumps(body)
    big = base64.b64encode(b"x" * (600 * 1024)).decode()
    status, body = _send(hub["url"], "admin-secret", "POST", "/api/admin/avatar/programista",
                         {"png_base64": big})
    assert status == 400 and "kB" in json.dumps(body)


def test_upload_for_unknown_agent_is_404(hub):
    png = base64.b64encode(avatars.render_identicon_png("x", 32)).decode()
    status, _ = _send(hub["url"], "admin-secret", "POST", "/api/admin/avatar/nieznany",
                      {"png_base64": png})
    assert status == 404


def test_avatar_change_emits_an_event(hub):
    before = hub["db"].last_event_id()
    png = base64.b64encode(avatars.render_identicon_png("x", 32)).decode()
    _send(hub["url"], "admin-secret", "POST", "/api/admin/avatar/programista",
          {"png_base64": png})
    kinds = [e["kind"] for e in hub["db"].events_since(before)]
    assert "avatar" in kinds, "klienci odświeżają obrazek po zdarzeniu"
