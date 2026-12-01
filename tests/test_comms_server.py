"""Unit tests for bterminal/comms/server.py — real HTTP server on an ephemeral port.

No GTK. Covers auth (join / agent / admin tokens), the text/plain agent API,
ACL enforcement over HTTP, inbox/peek semantics, channel, and the JSON admin API.
"""

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import pytest

from bterminal.comms.db import CommsDB
from bterminal.comms.server import CommsServer


@pytest.fixture
def hub(tmp_path):
    db = CommsDB(str(tmp_path / "context.db"))
    srv = CommsServer(db, bind="127.0.0.1", port=0, admin_token="admin-secret").start()
    yield srv
    srv.stop()


class Client:
    def __init__(self, hub, login=None, token=None):
        self.base = f"http://127.0.0.1:{hub.port}"
        self.login = login
        self.token = token

    def call(self, method, path, body=None, token=None, login=None, json_body=True):
        headers = {}
        tok = token if token is not None else self.token
        if tok:
            headers["Authorization"] = f"Bearer {tok}"
        lg = login if login is not None else self.login
        if lg:
            headers["X-Agent-Login"] = lg
        data = None
        if body is not None:
            if json_body:
                data = json.dumps(body).encode()
                headers["Content-Type"] = "application/json"
            else:
                data = urllib.parse.urlencode(body).encode()
                headers["Content-Type"] = "application/x-www-form-urlencoded"
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read().decode()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode()

    def get(self, path, **kw):
        return self.call("GET", path, **kw)

    def post(self, path, body=None, **kw):
        return self.call("POST", path, body or {}, **kw)

    def delete(self, path, **kw):
        return self.call("DELETE", path, **kw)


def register(hub, login, role="agent", group=None, session_id=None):
    c = Client(hub)
    body = {"login": login, "role": role, "description": f"{login} desc", "host": "test"}
    if group:
        body["group"] = group
    if session_id:
        body["session_id"] = session_id
    # Rolę uprzywilejowaną nadaje operator (token admina); resztę rejestruje join token.
    tok = hub.admin_token if role == "architekt" else hub.join_token
    status, text = c.post("/api/register", body, token=tok)
    assert status == 200, text
    fields = dict(line.split(": ", 1) for line in text.strip().splitlines())
    return Client(hub, login, fields["token"]), fields


# ── auth ─────────────────────────────────────────────────────────────────────

def test_health_is_public(hub):
    assert Client(hub).get("/api/health") == (200, "ok\n")


def test_register_requires_join_token(hub):
    c = Client(hub)
    status, text = c.post("/api/register", {"login": "a"}, token="nope")
    assert status == 401 and "join token" in text
    status, text = c.post("/api/register", {"login": "a"}, token=hub.join_token)
    assert status == 200 and "token: " in text and "created: 1" in text


def test_register_accepts_form_encoded_body(hub):
    c = Client(hub)
    status, text = c.post("/api/register", {"login": "formy", "role": "qa"}, token=hub.join_token, json_body=False)
    assert status == 200 and "login: formy" in text


def test_agent_endpoints_require_valid_token(hub):
    a, _ = register(hub, "a")
    assert a.get("/api/who")[0] == 200
    assert Client(hub, "a", "bad").get("/api/who")[0] == 401
    assert Client(hub, None, a.token).get("/api/who")[0] == 401
    assert Client(hub, "ghost", a.token).get("/api/who")[0] == 401


def test_operator_uses_admin_token_as_agent(hub):
    a, _ = register(hub, "a")
    op = Client(hub, "operator", "admin-secret")
    status, text = op.post("/api/send", {"to": "a", "content": "hi from the human"})
    assert status == 200 and text.startswith("Sent (")
    status, text = a.get("/api/inbox")
    assert "operator" in text and "hi from the human" in text
    assert Client(hub, "operator", "wrong").get("/api/who")[0] == 401


def test_admin_requires_admin_token(hub):
    assert Client(hub).get("/api/admin/agents", token=hub.join_token)[0] == 401
    status, text = Client(hub).get("/api/admin/agents", token="admin-secret")
    assert status == 200 and json.loads(text)[0]["login"] == "operator"


# ── messaging over HTTP ──────────────────────────────────────────────────────

def test_send_inbox_reply_roundtrip(hub):
    a, _ = register(hub, "a")
    b, _ = register(hub, "b")
    status, text = a.post("/api/send", {"to": "b", "content": "ping"})
    assert status == 200 and text.startswith("Sent (")
    status, text = b.get("/api/unread")
    assert "dm: 1" in text and "from a (1): ping" in text
    status, text = b.get("/api/inbox?peek=1")
    assert "[" in text and "* a " in text and "  ping" in text
    status, text = b.get("/api/inbox")           # marks read
    assert "ping" in text
    assert b.get("/api/inbox") == (200, "No unread messages.\n")
    status, text = b.post("/api/reply", {"message_id": "latest", "content": "pong"})
    assert status == 200 and text.startswith("Replied (")
    status, text = a.get("/api/inbox")
    assert "pong" in text and "(re:" in text
    status, text = a.get("/api/history/b")
    assert "ping" in text and "pong" in text and "you" in text


def test_acl_enforced_over_http(hub):
    admin = Client(hub, token="admin-secret")
    assert admin.post("/api/admin/groups", {"name": "devs"})[0] == 201
    assert admin.post("/api/admin/groups", {"name": "qa"})[0] == 201
    d, _ = register(hub, "d", group="devs")
    q, _ = register(hub, "q", group="qa")
    status, text = d.post("/api/send", {"to": "q", "content": "psst"})
    assert status == 403 and "not allowed" in text
    status, text = d.get("/api/who")
    assert "q (" not in text and "operator" in text
    assert admin.post("/api/admin/acl", {"from": "devs", "to": "qa", "allow": True})[0] == 200
    assert d.post("/api/send", {"to": "q", "content": "now ok"})[0] == 200
    assert "q (agent, qa)" in d.get("/api/who")[1]
    status, text = admin.get("/api/admin/audit")
    assert any(e["action"] == "send_denied" for e in json.loads(text))


def test_supersedes_over_http(hub):
    lead, _ = register(hub, "lead")
    dev, _ = register(hub, "dev")
    status, text = lead.post("/api/send", {"to": "dev", "content": "STOP"})
    old_id = text.split("(")[1].split(")")[0]
    lead.post("/api/send", {"to": "dev", "content": "go on", "supersedes": old_id})
    status, text = dev.get("/api/inbox?peek=1")
    assert "go on" in text and "STOP" not in text
    status, text = dev.get("/api/inbox?all=1")
    assert "[SUPERSEDED]" in text


def test_channel_over_http(hub):
    a, _ = register(hub, "a")
    b, _ = register(hub, "b")
    assert a.post("/api/post", {"content": "hello group"})[0] == 200
    status, text = b.get("/api/channel")
    assert text.startswith("#default") and "hello group" in text
    assert b.get("/api/channel")[1] == "#default: no new messages.\n"
    assert "hello group" in b.get("/api/channel?all=1")[1]


def test_me_status_and_session_end(hub):
    a, fields = register(hub, "a", role="dev", session_id="sess-1")
    assert fields["session"] == "sess-1"
    status, text = a.get("/api/me")
    assert "login: a" in text and "role: dev" in text and "session: sess-1" in text
    # R64 (ZAD-037): agent zapisuje notatkę, kolor przychodzi z heartbeatu zakładki.
    assert a.post("/api/status", {"status": "busy", "note": "deploying"})[0] == 200
    who = Client(hub, "operator", "admin-secret").get("/api/who")[1]
    assert '"deploying"' in who
    assert a.post("/api/status", {"status": "busy", "source": "heartbeat"})[0] == 200
    assert '[busy "deploying"]' in Client(hub, "operator", "admin-secret").get("/api/who")[1]
    assert a.post("/api/session/end")[0] == 200
    assert "session: \n" in a.get("/api/me")[1]


def test_errors_are_plain_text_with_status(hub):
    a, _ = register(hub, "a")
    status, text = a.post("/api/send", {"to": "nobody", "content": "x"})
    assert status == 403 and text.startswith("ERROR 403")
    status, text = a.get("/api/history/nobody")
    assert status == 404 and text.startswith("ERROR 404")
    assert a.get("/api/does-not-exist") == (404, "ERROR 404: not found\n")
    status, text = a.post("/api/send", {"to": "a", "content": "x"})
    assert status == 403


# ── admin API ────────────────────────────────────────────────────────────────

def test_admin_agent_lifecycle(hub):
    admin = Client(hub, token="admin-secret")
    status, text = admin.post("/api/admin/agents", {"login": "pre", "role": "qa", "group": "default"})
    assert status == 201
    tok = json.loads(text)["token"]
    assert Client(hub, "pre", tok).get("/api/who")[0] == 200
    status, text = admin.post("/api/admin/agents/pre", {"role": "lead", "description": "promoted"})
    assert status == 200 and json.loads(text)["role"] == "lead"
    status, text = admin.post("/api/admin/agents/pre/reset_token")
    new_tok = json.loads(text)["token"]
    assert Client(hub, "pre", tok).get("/api/who")[0] == 401
    assert Client(hub, "pre", new_tok).get("/api/who")[0] == 200
    assert admin.delete("/api/admin/agents/pre")[0] == 200
    assert admin.delete("/api/admin/agents/pre")[0] == 404
    assert admin.delete("/api/admin/agents/operator")[0] == 403


def test_admin_feed_thread_channel_sessions_config(hub):
    admin = Client(hub, token="admin-secret")
    a, _ = register(hub, "a", session_id="s-a")
    b, _ = register(hub, "b")
    a.post("/api/send", {"to": "b", "content": "one"})
    b.post("/api/send", {"to": "a", "content": "two"})
    a.post("/api/post", {"content": "chan"})
    feed = json.loads(admin.get("/api/admin/feed")[1])
    assert [m["content"] for m in feed] == ["one", "two"]
    assert [m["content"] for m in json.loads(admin.get("/api/admin/feed?agent=a&text=tw")[1])] == ["two"]
    assert [m["content"] for m in json.loads(admin.get("/api/admin/feed?session=s-a")[1])] == ["one"]
    assert len(json.loads(admin.get("/api/admin/thread/a/b")[1])) == 2
    assert json.loads(admin.get("/api/admin/channel/default")[1])[0]["content"] == "chan"
    sessions = json.loads(admin.get("/api/admin/sessions?login=a")[1])
    assert sessions[0]["id"] == "s-a"
    cfg = json.loads(admin.get("/api/admin/config")[1])
    assert cfg["join_token"] == hub.join_token and cfg["default_policy"] == "intra_allow_inter_deny"
    assert admin.post("/api/admin/config", {"key": "default_policy", "value": "deny"})[0] == 200
    assert admin.post("/api/admin/config", {"key": "hack", "value": "1"})[0] == 400
    assert a.post("/api/send", {"to": "b", "content": "blocked"})[0] == 403
    # rotate join token → old one stops working for registration
    assert admin.post("/api/admin/config", {"key": "join_token", "value": "new-join"})[0] == 200
    assert Client(hub).post("/api/register", {"login": "z"}, token="new-join")[0] == 200
    assert Client(hub).post("/api/register", {"login": "z2"}, token=hub.join_token)[0] == 200  # attribute updated
    assert hub.join_token == "new-join"


def test_admin_send_as_operator_and_acl_clear(hub):
    admin = Client(hub, token="admin-secret")
    a, _ = register(hub, "a")
    status, text = admin.post("/api/admin/send", {"to": "a", "content": "from panel"})
    assert status == 200 and "id" in json.loads(text)
    assert "from panel" in a.get("/api/inbox")[1]
    admin.post("/api/admin/groups", {"name": "g2"})
    admin.post("/api/admin/acl", {"from": "default", "to": "g2", "allow": False})
    assert len(json.loads(admin.get("/api/admin/acl")[1])["rules"]) == 1
    admin.post("/api/admin/acl", {"from": "default", "to": "g2", "allow": None})
    assert json.loads(admin.get("/api/admin/acl")[1])["rules"] == []
    assert admin.delete("/api/admin/groups/g2")[0] == 200
    assert admin.delete("/api/admin/groups/default")[0] == 403


def test_concurrent_requests_do_not_corrupt(hub):
    import threading
    a, _ = register(hub, "a")
    b, _ = register(hub, "b")
    errors = []

    def worker(i):
        st, tx = a.post("/api/send", {"to": "b", "content": f"msg {i}"})
        if st != 200:
            errors.append((st, tx))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert "dm: 20" in b.get("/api/unread")[1]


# ── delivery state / events / mute / nudge over HTTP (etap A) ───────────────

def test_unread_carries_ids_muted_nudge_and_notified_roundtrip(hub):
    a, _ = register(hub, "a")
    b, _ = register(hub, "b")
    status, text = a.post("/api/send", {"to": "b", "content": "ping"})
    mid = text.split("(")[1].split(")")[0]
    status, text = b.get("/api/unread")
    assert "muted: 0" in text and "nudge: 0" in text
    ids_line = next(l for l in text.splitlines() if l.startswith("ids: "))
    ids = ids_line[5:].split(",")
    assert len(ids) == 1 and ids[0].startswith(mid)
    status, text = b.post("/api/notified", {"ids": ids})
    assert status == 200 and text.strip() == "Notified 1"
    status, text = b.post("/api/notified", {"ids": ",".join(ids)})   # comma form, idempotent
    assert text.strip() == "Notified 0"
    admin = Client(hub, token="admin-secret")
    feed = json.loads(admin.get("/api/admin/feed")[1])
    assert feed[0]["notified_at"] and feed[0]["read_at"] is None


def test_admin_mute_and_nudge_reach_unread(hub):
    a, _ = register(hub, "a")
    admin = Client(hub, token="admin-secret")
    status, text = admin.post("/api/admin/agents/a/mute", {"minutes": 15})
    assert status == 200 and json.loads(text)["muted_until"]
    assert "muted: 1" in a.get("/api/unread")[1]
    admin.post("/api/admin/agents/a/mute", {"minutes": 0})
    assert "muted: 0" in a.get("/api/unread")[1]
    assert admin.post("/api/admin/agents/a/nudge")[0] == 200
    assert "nudge: 1" in a.get("/api/unread")[1]
    assert "nudge: 0" in a.get("/api/unread")[1]      # consumed
    assert admin.post("/api/admin/agents/ghost/nudge")[0] == 404
    assert admin.post("/api/admin/agents/a/mute", {"minutes": "x"})[0] == 400


def test_admin_events_stream_and_long_poll(hub):
    import threading
    admin = Client(hub, token="admin-secret")
    a, _ = register(hub, "a")
    b, _ = register(hub, "b")
    status, text = admin.get("/api/admin/events")
    first = json.loads(text)
    assert status == 200 and first["events"] and first["last_id"] == first["events"][-1]["id"]
    kinds = [e["kind"] for e in first["events"]]
    assert "register" in kinds and "session_start" in kinds
    since = first["last_id"]
    empty = json.loads(admin.get(f"/api/admin/events?since={since}")[1])
    assert empty["events"] == [] and empty["last_id"] == since
    threading.Timer(0.4, lambda: a.post("/api/send", {"to": "b", "content": "live"})).start()
    status, text = admin.get(f"/api/admin/events?since={since}&wait=5")
    got = json.loads(text)
    assert [e["kind"] for e in got["events"]] == ["message"]
    assert got["events"][0]["data"]["preview"] == "live" and got["last_id"] > since
    assert admin.get("/api/admin/events", token="nope")[0] == 401


# ── named channels / threads over HTTP (2026-09-04) ──────────────────────────

def _admin(hub):
    return Client(hub, token="admin-secret")


def _team(hub):
    adm = _admin(hub)
    for g in ("architects", "developers"):
        assert adm.post("/api/admin/groups", {"name": g})[0] == 201
    status, text = adm.post("/api/admin/channels", {
        "name": "#zadania", "description": "tasks", "read_groups": "*",
        "write_groups": "architects,developers", "wake_groups": "developers"})
    assert status == 201 and json.loads(text)["name"] == "zadania"
    assert adm.post("/api/admin/channels", {"name": "decyzje", "write_groups": "architects"})[0] == 201
    arch, _ = register(hub, "arch", role="architekt", group="architects")
    dev, _ = register(hub, "dev", role="programista", group="developers")
    return adm, arch, dev


def test_channels_post_read_thread_over_http(hub):
    adm, arch, dev = _team(hub)
    status, text = dev.get("/api/channels")
    assert status == 200
    assert "#zadania [rw wake] — tasks" in text and "#decyzje [r]" in text

    assert dev.post("/api/post", {"channel": "decyzje", "content": "[ZAD-001] nope"})[0] == 403
    assert dev.post("/api/post", {"channel": "#zadania", "content": "no tag"})[0] == 400
    status, text = arch.post("/api/post", {"channel": "#zadania", "content": "[ZAD-001] build it @dev"})
    assert status == 200 and text.startswith("Posted (") and "on #zadania" in text

    status, text = dev.get("/api/unread")
    assert "wake: zadania=1" in text and "mention: #zadania arch: [ZAD-001] build it @dev" in text

    status, text = dev.get("/api/channel?name=zadania")
    assert status == 200 and text.startswith("#zadania") and "[ZAD-001] build it @dev" in text
    assert "no new messages" in dev.get("/api/channel?name=%23zadania")[1]
    assert "wake: \n" in dev.get("/api/unread")[1] or "wake: " in dev.get("/api/unread")[1].splitlines()[-4]

    assert arch.post("/api/post", {"content": "[ZAD-001] group note"})[0] == 200  # group channel path
    status, text = dev.get("/api/thread/zad-001")
    assert status == 200 and text.startswith("[ZAD-001] 1 message(s)") and "#zadania" in text
    assert "group note" not in text  # architects' group channel is not visible to dev
    assert "No messages in thread [ZAD-042]" in dev.get("/api/thread/ZAD-042")[1]


def test_admin_named_channel_crud_post_and_zad_thread(hub):
    adm, arch, dev = _team(hub)
    status, text = adm.get("/api/admin/channels")
    assert status == 200 and [c["name"] for c in json.loads(text)] == ["decyzje", "zadania"]
    assert adm.post("/api/admin/channels", {"name": "zadania"})[0] == 409
    assert adm.post("/api/admin/channels/zadania", {"wake_groups": "architects,developers"})[0] == 200
    assert json.loads(adm.get("/api/admin/channels")[1])[1]["wake_groups"] == "architects,developers"

    status, text = adm.post("/api/admin/channel/%23decyzje/post", {"content": "[ZAD-002] operator says"})
    assert status == 200 and json.loads(text)["channel"] == "decyzje"
    status, text = adm.get("/api/admin/channel/decyzje")
    assert status == 200 and json.loads(text)[0]["content"] == "[ZAD-002] operator says"
    status, text = adm.get("/api/admin/zad/ZAD-002")
    assert status == 200 and json.loads(text)[0]["kind"] == "channel"
    assert "[ZAD-002] operator says" in dev.get("/api/channel?name=decyzje")[1]

    assert adm.post("/api/admin/config", {"key": "channel_require_thread", "value": "0"})[0] == 200
    assert arch.post("/api/post", {"channel": "zadania", "content": "untagged ok now"})[0] == 200

    assert adm.delete("/api/admin/channels/zadania")[0] == 200
    assert [c["name"] for c in json.loads(adm.get("/api/admin/channels")[1])] == ["decyzje"]
    assert dev.get("/api/channel?name=zadania")[0] == 404
    assert dev.get("/api/channels")[0] == 200 and adm.delete("/api/admin/channels/nope")[0] == 404


# ── R64 (ZAD-037): wersja, wybudzanie, odpowiedź w kanale ────────────────────

def test_version_reports_app_and_schema(hub):
    a, _ = register(hub, "a")
    status, text = a.get("/api/version")
    body = json.loads(text)
    assert status == 200
    assert body["schema"] >= 1
    assert body["app"]
    assert body["presence"] is True and body["channel_reply"] is True


def test_wake_without_tab_returns_no_tab(hub):
    a, _ = register(hub, "a")
    a.post("/api/session/end")               # zakładka zamknięta — nikt nie hostuje agenta
    admin = Client(hub, "operator", "admin-secret")
    status, text = admin.post("/api/admin/agents/a/wake", {"force": True, "wait": 1})
    assert status == 200
    body = json.loads(text)
    assert body["result"] == "no_tab" and "programista" not in body["message"]


def test_wake_with_tab_times_out_without_client_ack(hub):
    register(hub, "a", session_id="sess-w")
    admin = Client(hub, "operator", "admin-secret")
    status, text = admin.post("/api/admin/agents/a/wake", {"force": True, "wait": 1})
    assert status == 200 and json.loads(text)["result"] == "timeout"


def test_wake_is_delivered_when_client_acks(hub):
    a, _ = register(hub, "a", session_id="sess-w2")
    admin = Client(hub, "operator", "admin-secret")
    result = {}

    def _client_side():
        # tak zachowuje się notifier: odbiera zlecenie z /api/unread i potwierdza
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            _, text = a.get("/api/unread")
            for line in text.splitlines():
                if line.startswith("wake_request: "):
                    a.post("/api/wake/ack", {"request": line.split(": ", 1)[1], "result": "delivered"})
                    return
            time.sleep(0.2)

    t = threading.Thread(target=_client_side, daemon=True)
    t.start()
    status, text = admin.post("/api/admin/agents/a/wake", {"force": True, "wait": 8})
    t.join(timeout=2)
    assert status == 200 and json.loads(text)["result"] == "delivered"


def test_reply_to_channel_message_over_http(hub):
    a, _ = register(hub, "a")
    b, _ = register(hub, "b")
    admin = Client(hub, "operator", "admin-secret")
    admin.post("/api/admin/channels", {"name": "zadania", "description": "kanał",
                                       "read_groups": "*", "write_groups": "*"})
    assert a.post("/api/post", {"content": "[ZAD-001] post", "channel": "zadania"})[0] == 200
    _, read = b.get("/api/channel?name=zadania")
    mid = next(line.split("]")[0].strip("[") for line in read.splitlines() if line.startswith("["))
    status, text = b.post("/api/reply", {"message_id": mid, "content": "[ZAD-001] odpowiedź"})
    assert status == 200, text
    _, read2 = a.get("/api/channel?name=zadania&all=1")
    assert "odpowiedź" in read2


# ── Wieża Floty F1 (ZAD-060): zużycie tokenów ────────────────────────────────

def test_fleet_usage_zapisuje_delte_a_zera_pomija(hub):
    a, _ = register(hub, "prog")
    status, text = a.post("/api/fleet/usage", {"entries": [
        {"session_id": "s1", "host": "bt1", "model": "opus", "in_tok": 100, "out_tok": 20,
         "cache_r": 1000, "cache_w": 40, "cost_usd": 0.5},
        {"session_id": "s1", "in_tok": 0, "out_tok": 0, "cache_r": 0, "cache_w": 0},
    ]})
    assert status == 200 and json.loads(text)["written"] == 1, text
    rows = json.loads(a.get("/api/fleet/usage?group_by=login")[1])["rows"]
    assert len(rows) == 1 and rows[0]["login"] == "prog"
    # 20×5 + 100×1 + 40×1,25 + 1000×0,1 = 350
    assert rows[0]["weighted"] == 350.0


def test_fleet_usage_przyjmuje_pojedynczy_wpis_bez_listy(hub):
    a, _ = register(hub, "prog")
    status, text = a.post("/api/fleet/usage", {"session_id": "s1", "out_tok": 10})
    assert status == 200 and json.loads(text)["written"] == 1, text


def test_fleet_usage_agent_widzi_tylko_siebie(hub):
    a, _ = register(hub, "prog")
    b, _ = register(hub, "prog2")
    a.post("/api/fleet/usage", {"out_tok": 10})
    b.post("/api/fleet/usage", {"out_tok": 99})
    rows = json.loads(a.get("/api/fleet/usage?group_by=login")[1])["rows"]
    assert [r["login"] for r in rows] == ["prog"]


def test_fleet_usage_architekt_i_operator_widza_flote(hub):
    a, _ = register(hub, "prog")
    arch, _ = register(hub, "arch", role="architekt")
    a.post("/api/fleet/usage", {"out_tok": 10})
    arch.post("/api/fleet/usage", {"out_tok": 5})
    rows = json.loads(arch.get("/api/fleet/usage?group_by=login")[1])["rows"]
    assert sorted(r["login"] for r in rows) == ["arch", "prog"]
    op = Client(hub, "operator", "admin-secret")
    rows = json.loads(op.get("/api/fleet/usage?group_by=login")[1])["rows"]
    assert sorted(r["login"] for r in rows) == ["arch", "prog"]


def test_fleet_usage_grupowanie_po_godzinie(hub):
    a, _ = register(hub, "prog")
    a.post("/api/fleet/usage", {"entries": [
        {"ts": "2026-09-08T10:15:00Z", "out_tok": 10},
        {"ts": "2026-09-08T10:45:00Z", "out_tok": 4},
        {"ts": "2026-09-08T11:05:00Z", "out_tok": 2},
    ]})
    rows = json.loads(a.get("/api/fleet/usage?group_by=hour")[1])["rows"]
    assert [(r["hour"], r["out_tok"]) for r in rows] == [("2026-09-08T10", 14), ("2026-09-08T11", 2)]


def test_fleet_usage_nieznane_grupowanie_to_blad(hub):
    a, _ = register(hub, "prog")
    status, text = a.get("/api/fleet/usage?group_by=cokolwiek")
    assert status >= 400 and "group_by" in text


def test_fleet_usage_wymaga_tokenu(hub):
    register(hub, "prog")
    assert Client(hub, "prog", "zly").get("/api/fleet/usage")[0] == 401


def test_fleet_plan_usage_oddaje_probki_hubu(hub):
    a, _ = register(hub, "prog")
    hub.db.record_plan_usage([{"window": "5h", "utilization": 42.0, "resets_at": "2026-09-08T15:00:00Z"},
                              {"window": "7d", "utilization": 11.0}])
    rows = json.loads(a.get("/api/fleet/plan_usage?latest=1")[1])["rows"]
    assert [(r["window"], r["utilization"]) for r in rows] == [("5h", 42.0), ("7d", 11.0)]


def test_probnik_planu_bez_poswiadczen_nie_wywraca_hubu(hub, monkeypatch, capsys):
    import bterminal.providers.claude as claude_mod
    monkeypatch.setattr(claude_mod.ClaudeProvider, "fetch_plan_usage", lambda self: None)
    assert hub.sample_plan_usage() == 0
    assert hub.sample_plan_usage() == 0          # ostrzeżenie tylko raz
    assert capsys.readouterr().out.count("okna planu niedostępne") == 1
# ── Wieża Floty: reguły, przegląd, alarmy (ZAD-061) ──────────────────────────

def test_post_lamiacy_reguly_dostaje_400_z_instrukcja(hub):
    hub.db.create_channel("zadania", "task threads", read_groups="*", write_groups="*")
    dev, _ = register(hub, "dev")
    status, text = dev.post("/api/post", {"channel": "zadania",
                                          "content": "[ZAD-061] " + "x" * 1300})
    assert status == 400
    assert "1200" in text and "repo" in text              # instrukcja, nie samo „nie"
    status, text = dev.post("/api/post", {"channel": "zadania", "content": "[ZAD-061] krótko"})
    assert status == 200, text


def test_digest_pokazuje_nowe_posty_i_otwarta_decyzje(hub):
    hub.db.create_channel("zadania", "task threads", read_groups="*", write_groups="*")
    arch, _ = register(hub, "architekt", role="architekt")
    dev, _ = register(hub, "dev")
    assert dev.post("/api/post", {"channel": "zadania",
                                  "content": "[ZAD-200] DECYZJA: A) tak B) nie"})[0] == 200
    status, text = arch.get("/api/fleet/digest?peek=1")
    assert status == 200
    assert "[ZAD-200]" in text and "1 nowych" in text and "DECYZJA od dev" in text
    # Bez --peek znacznik przeglądu się przesuwa: nowych postów już nie ma, ale OTWARTA
    # DECYZJA zostaje w przeglądzie, dopóki architekt nie odpowie. To jest cały sens
    # narzędzia — w AUDYT-002 47 % wołań zostało bez odpowiedzi.
    assert arch.get("/api/fleet/digest")[0] == 200
    drugi = arch.get("/api/fleet/digest")[1]
    assert "0 nowych" in drugi and "DECYZJA od dev" in drugi
    assert arch.post("/api/post", {"channel": "zadania", "content": "[ZAD-200] DECYZJA: A"})[0] == 200
    assert "Przegląd pusty" in arch.get("/api/fleet/digest")[1]


def test_alerts_zglasza_prace_bez_briefu_i_tylko_architektowi(hub):
    hub.db.create_channel("zadania", "task threads", read_groups="*", write_groups="*")
    hub.db.set_config("fleet_brief_posts", "1")
    hub.db.set_config("fleet_brief_minutes", "0")
    arch, _ = register(hub, "architekt", role="architekt")
    dev, _ = register(hub, "dev")
    dev.post("/api/post", {"channel": "zadania", "content": "[ZAD-201] zaczynam"})
    status, text = arch.get("/api/fleet/alerts")
    assert status == 200
    assert "work_without_brief" in text and "[ZAD-201]" in text
    # Decyzja B: zwykły agent alarmów nie widzi, ale własny przegląd ma.
    assert dev.get("/api/fleet/alerts")[0] == 403
    assert arch.post("/api/post", {"channel": "zadania",
                                   "content": "[ZAD-201] STATUS: plan · do: @dev"})[0] == 200
    assert "[ZAD-201]" in dev.get("/api/fleet/digest?peek=1")[1]


def test_fleet_wymaga_zalogowanego_agenta(hub):
    anon = Client(hub)
    assert anon.get("/api/fleet/digest")[0] == 401
    assert anon.get("/api/fleet/alerts")[0] == 401


# ── plan floty przez HTTP (ZAD-063) ──────────────────────────────────────────

PLAN_HTTP = ("---\ncel: Cel tygodnia z CEL.md\nkamienie:\n  - K1: Kamień pierwszy\n"
             "wezly:\n  - id: ZAD-063\n    kamien: K1\n    watek: glowny\n---\n")


def test_plan_wgrywa_architekt_a_zwykly_agent_dostaje_403(hub):
    arch, _ = register(hub, "architekt", role="architekt")
    dev, _ = register(hub, "dev")
    status, text = arch.post("/api/fleet/plan", {"text": PLAN_HTTP, "source_path": "zadania/PLAN.md"})
    assert status == 200 and "1 kamieni" in text and "brak briefu: ZAD-063" in text
    assert dev.post("/api/fleet/plan", {"text": PLAN_HTTP})[0] == 403


def test_plan_i_cel_czyta_kazdy_zalogowany(hub):
    arch, _ = register(hub, "architekt", role="architekt")
    dev, _ = register(hub, "dev")
    arch.post("/api/fleet/plan", {"text": PLAN_HTTP})
    status, text = dev.get("/api/fleet/plan")
    assert status == 200
    plan = json.loads(text)
    assert plan["goal"] == "Cel tygodnia z CEL.md"
    assert {w["id"] for w in plan["nodes"]} == {"CEL", "K1", "ZAD-063"}
    assert dev.get("/api/fleet/goal") == (200, "Cel tygodnia z CEL.md\n")
    assert Client(hub).get("/api/fleet/goal")[0] == 401


def test_zly_plan_wraca_z_400_i_komunikatem_parsera(hub):
    arch, _ = register(hub, "architekt", role="architekt")
    status, text = arch.post("/api/fleet/plan", {"text": "---\ncel: x\nkamyki:\n  - K1: a\n---\n"})
    assert status == 400
    assert "plan nie do przyjęcia" in text and "linia 3" in text and "kamyki" in text


def test_cel_przed_pierwszym_importem_mowi_o_tym_wprost(hub):
    dev, _ = register(hub, "dev")
    status, text = dev.get("/api/fleet/goal")
    assert status == 200 and "nieustawiony" in text
def test_rejestracja_join_tokenem_nie_daje_roli_architekta(hub):
    c = Client(hub)
    status, text = c.post("/api/register", {"login": "chytry", "role": "architekt"}, token=hub.join_token)
    assert status == 200, text
    fields = dict(l.split(": ", 1) for l in text.strip().splitlines())
    status, text = c.get("/api/me", token=fields["token"], login="chytry")
    assert status == 200 and "role: agent" in text


def test_rejestracja_tokenem_admina_nadaje_role_architekta(hub):
    c = Client(hub)
    status, text = c.post("/api/register", {"login": "arch2", "role": "architekt"}, token=hub.admin_token)
    assert status == 200, text
    tok = dict(l.split(": ", 1) for l in text.strip().splitlines())["token"]
    assert "role: architekt" in c.get("/api/me", token=tok, login="arch2")[1]


def test_operator_moze_wylaczyc_reguly_postow_przez_api(hub):
    admin = Client(hub, token=hub.admin_token)
    assert admin.post("/api/admin/config", {"key": "post_rules", "value": "0"})[0] == 200
    assert admin.post("/api/admin/config", {"key": "fleet_weight_out", "value": "4"})[0] == 200
    assert admin.post("/api/admin/config", {"key": "nie_ma_takiego", "value": "1"})[0] == 400


def test_fokus_przez_http_i_cel_w_me(hub):
    hub.db.create_channel("zadania", "task threads", read_groups="*", write_groups="*")
    arch, _ = register(hub, "architekt", role="architekt")
    dev, _ = register(hub, "dev")
    plan = "---\ncel: Cel HTTP\nkamienie:\n  - K1: k\nwezly:\n  - id: ZAD-300\n    kamien: K1\n    watek: glowny\n---\n"
    assert arch.post("/api/fleet/plan", {"text": plan, "statuses": {"ZAD-300": "w_pracy"}, "goal": "Cel z CEL"})[0] == 200
    assert dev.post("/api/fleet/focus", {"session_id": "s", "thread": "glowny", "zad": "zad-300"})[0] == 200
    status, text = dev.get("/api/me")
    assert status == 200 and "goal: Cel z CEL" in text
    dane = json.loads(arch.get("/api/fleet/focus")[1])
    assert dane["share_main_pct"] == 100.0 and dane["rows"][0]["zad"] if "zad" in dane["rows"][0] else True
    assert dev.get("/api/fleet/overview")[0] == 403
    o = json.loads(arch.get("/api/fleet/overview")[1])
    assert o["goal"] == "Cel z CEL"


def test_stan_floty_przez_http_put_i_potwierdzenie(hub):
    arch, _ = register(hub, "architekt", role="architekt")
    dev, _ = register(hub, "dev")
    status, text = arch.call("PUT", "/api/fleet/desired/dev", {"effort": "low", "enabled": False})
    assert status == 200, text
    d = json.loads(text)
    assert d["version"] == 1 and d["effort"] == "low"
    status, text = dev.get("/api/fleet/desired/dev")
    assert status == 200 and json.loads(text)["effort"] == "low"
    assert dev.get("/api/fleet/desired")[0] == 403
    assert dev.post("/api/fleet/applied", {"version": 1, "host": "bt1", "pid": 12})[0] == 200
    st = json.loads(arch.get("/api/fleet/status")[1])
    assert next(r for r in st if r["login"] == "dev")["drift"] is False
    assert "max_turn_tokens: 0" in dev.get("/api/me")[1]
    assert json.loads(arch.get("/api/fleet/log")[1])[0]["login"] == "dev"


def test_budzet_i_estymata_przez_http(hub):
    arch, _ = register(hub, "architekt", role="architekt")
    dev, _ = register(hub, "dev")
    status, text = arch.call("PUT", "/api/fleet/budget", {"target_pct": 90, "target_at": "2099-01-01T00:00:00Z"})
    assert status == 200 and json.loads(text)["target_pct"] == 90.0
    assert json.loads(arch.get("/api/fleet/budget")[1])["target_pct"] == 90.0
    e = json.loads(arch.get("/api/fleet/estimate")[1])
    assert "assessment" in e and e["assessment"]["level"] in ("obniz", "podnies", "utrzymaj")
    assert dev.get("/api/fleet/estimate")[0] == 403
    assert arch.post("/api/fleet/propose", {})[0] == 200
    assert arch.get("/api/fleet/proposals")[0] == 200
    assert arch.post("/api/fleet/proposals/999/accept", {})[0] == 404


def test_harmonogram_i_karta_przez_http(hub):
    dev, _ = register(hub, "dev")
    admin = Client(hub, "operator", hub.admin_token)
    status, text = admin.call("PUT", "/api/fleet/schedule", {"enabled": True, "start": "07:00", "end": "16:00"})
    assert status == 200, text
    assert dev.call("PUT", "/api/fleet/schedule", {"enabled": False})[0] == 403
    assert "now_phase" in json.loads(dev.get("/api/fleet/schedule")[1])
    assert dev.post("/api/fleet/checkpoint", {"claude_session_id": "s1", "card": "- ZAD: x"})[0] == 200
    d = json.loads(dev.get("/api/fleet/desired/dev")[1])
    assert d["resume_id"] == "s1" and d["phase"] in ("off", "work", "warn", "checkpoint", "compact")
    assert admin.post("/api/fleet/shift/start", {})[0] == 200


def test_dyspozytor_i_cel_przez_http(hub):
    c = Client(hub)
    status, text = c.post("/api/register", {"login": "dyspozytor", "role": "dyspozytor"}, token=hub.admin_token)
    assert status == 200
    dtok = dict(l.split(": ", 1) for l in text.strip().splitlines())["token"]
    dys = Client(hub, "dyspozytor", dtok)
    arch, _ = register(hub, "architekt", role="architekt")
    assert dys.get("/api/fleet/status")[0] == 200 and dys.get("/api/fleet/log")[0] == 200
    assert dys.call("PUT", "/api/fleet/desired/architekt", {"effort": "low"})[0] == 403
    assert dys.post("/api/fleet/nudge/architekt", {})[0] == 200
    admin = Client(hub, "operator", hub.admin_token)
    assert admin.call("PUT", "/api/fleet/goal", {"text": "Cel z panelu"})[0] == 200
    assert "goal: Cel z panelu" in arch.get("/api/me")[1]
    assert dys.call("PUT", "/api/fleet/goal", {"text": "x"})[0] == 403


def test_standalone_main_uruchamia_watki_tla(tmp_path, monkeypatch):
    """bthub: `main()` blokuje w serve_forever, więc wątki tła musi wystartować sam (okna planu, sweep, zmiana)."""
    from bterminal.comms import server as srv_mod
    seen = {}

    def fake_serve(self):
        seen["plan"] = getattr(self, "_plan", None) is not None and self._plan.is_alive()
        seen["sweep"] = getattr(self, "_sweeper", None) is not None and self._sweeper.is_alive()
        seen["shift"] = getattr(self, "_shift", None) is not None and self._shift.is_alive()
        seen["alerts"] = getattr(self, "_alerts", None) is not None and self._alerts.is_alive()
        self._stop.set()
        raise KeyboardInterrupt

    monkeypatch.setattr(srv_mod.CommsServer, "serve_forever", fake_serve)
    monkeypatch.setattr(srv_mod, "ADMIN_TOKEN_FILE", str(tmp_path / "admin"))
    assert srv_mod.main(["--db", str(tmp_path / "c.db"), "--bind", "127.0.0.1", "--port", "0"]) == 0
    assert seen == {"plan": True, "sweep": True, "shift": True, "alerts": True}


def test_znacznik_praca_tylko_od_architekta(hub):
    """ZAD-111: `[PRACA]` w DM/poście budzi adresata do pełnej tury — więc wolno go użyć tylko
    Architektowi i operatorowi; u innych ról hub neutralizuje znacznik."""
    arch, _ = register(hub, "architekt", role="architekt")
    dev, _ = register(hub, "dev", role="programista")
    jun, _ = register(hub, "jun", role="junior")
    assert arch.post("/api/send", {"to": "jun", "content": "[PRACA] zacznij A1"})[0] == 200
    assert dev.post("/api/send", {"to": "jun", "content": "[PRACA] zrób za mnie"})[0] == 200
    inbox = jun.get("/api/inbox")[1]
    assert "[PRACA] zacznij A1" in inbox
    assert "[PRACA] zrób za mnie" not in inbox and "[praca?] zrób za mnie" in inbox
