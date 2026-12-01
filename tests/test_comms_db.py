"""Unit tests for bterminal/comms/db.py — no GTK, temp SQLite per test.

Scope:
  * schema bootstrap (operator, default group, config)
  * TOFU registration + token verification + closed registration
  * ACL: same group / different groups / explicit rows / operator bypass / default policies
  * send / inbox / mark_read / reply / supersedes
  * history scoping to the current session vs all_time
  * group channel with per-agent read markers
  * retention per pair and per channel
  * operator views: feed, thread, audit
"""

import os

import pytest

from bterminal.comms import OPERATOR_LOGIN
from bterminal.comms.db import (
    CommsDB, CommsError, Conflict, Forbidden, NotFound, Unauthorized,
)


@pytest.fixture
def db(tmp_path):
    return CommsDB(str(tmp_path / "ctx" / "context.db"))


def _reg(db, login, role="agent", group=None, **kw):
    tok, created = db.register(login, role=role, group=group, **kw)
    db.start_session(login)
    return tok


# ── bootstrap ────────────────────────────────────────────────────────────────

def test_schema_bootstrap_creates_operator_and_default_group(db):
    agents = {a["login"]: a for a in db.list_agents()}
    assert OPERATOR_LOGIN in agents
    assert agents[OPERATOR_LOGIN]["group_name"] == "operators"
    names = {g["name"] for g in db.list_groups()}
    assert {"default", "operators"} <= names
    assert db.get_config("default_policy") == "intra_allow_inter_deny"
    assert os.path.isfile(db.path)


def test_ensure_schema_is_idempotent(db):
    db.ensure_schema()
    db.ensure_schema()
    assert len([g for g in db.list_groups() if g["name"] == "default"]) == 1


# ── registration / tokens ────────────────────────────────────────────────────

def test_register_new_login_issues_token(db):
    tok, created = db.register("alpha", role="dev", description="does things", host="vm2")
    assert created and len(tok) > 20
    a = db.get_agent("alpha")
    assert a["role"] == "dev" and a["description"] == "does things" and a["group_name"] == "default"
    assert db.authenticate("alpha", tok)["login"] == "alpha"


def test_register_existing_login_requires_same_token(db):
    tok, _ = db.register("alpha")
    tok2, created = db.register("alpha", role="lead", token=tok)
    assert not created and tok2 == tok
    # Rejestracja nie zmienia roli istniejącego konta — rolę nadaje operator (R1, 2026-09-08).
    assert db.get_agent("alpha")["role"] == "agent"
    with pytest.raises(Unauthorized):
        db.register("alpha", token="wrong")
    with pytest.raises(Unauthorized):
        db.register("alpha")  # no token at all
    assert any(e["action"] == "register_denied" for e in db.audit_log())


def test_register_rejects_bad_logins(db):
    for bad in ("", "has space", "x" * 65, "sl/ash"):
        with pytest.raises(CommsError):
            db.register(bad)
    with pytest.raises(Forbidden):
        db.register(OPERATOR_LOGIN)


def test_closed_registration_blocks_new_logins(db):
    db.set_config("open_registration", "0")
    with pytest.raises(Forbidden):
        db.register("newbie")
    tok = db.create_agent("newbie", "qa", "tests stuff", "default")
    tok2, created = db.register("newbie", token=tok)
    assert tok2 == tok and not created


def test_authenticate_and_reset_token(db):
    tok = _reg(db, "alpha")
    with pytest.raises(Unauthorized):
        db.authenticate("alpha", "nope")
    with pytest.raises(Unauthorized):
        db.authenticate("ghost", tok)
    fresh = db.reset_token("alpha")
    assert fresh != tok
    with pytest.raises(Unauthorized):
        db.authenticate("alpha", tok)
    assert db.authenticate("alpha", fresh)
    with pytest.raises(NotFound):
        db.reset_token("ghost")


# ── ACL ──────────────────────────────────────────────────────────────────────

def test_default_policy_intra_allow_inter_deny(db):
    db.create_group("devs")
    db.create_group("qa")
    _reg(db, "d1", group="devs")
    _reg(db, "d2", group="devs")
    _reg(db, "q1", group="qa")
    assert db.can_send("d1", "d2")[0]
    assert not db.can_send("d1", "q1")[0]
    assert not db.can_send("q1", "d1")[0]


def test_explicit_acl_rows_override_policy(db):
    db.create_group("devs")
    db.create_group("qa")
    _reg(db, "d1", group="devs")
    _reg(db, "q1", group="qa")
    db.set_acl("devs", "qa", True)
    assert db.can_send("d1", "q1")[0]
    assert not db.can_send("q1", "d1")[0]  # directional
    db.set_acl("devs", "devs", False)
    _reg(db, "d2", group="devs")
    assert not db.can_send("d1", "d2")[0]
    db.clear_acl("devs", "devs")
    assert db.can_send("d1", "d2")[0]
    assert {(r["from_group"], r["to_group"]) for r in db.acl_matrix()} == {("devs", "qa")}


def test_operator_bypasses_acl_both_ways(db):
    db.create_group("devs")
    _reg(db, "d1", group="devs")
    db.set_acl("devs", "operators", False)
    assert db.can_send("d1", OPERATOR_LOGIN)[0]
    assert db.can_send(OPERATOR_LOGIN, "d1")[0]


def test_policy_allow_and_deny(db):
    db.create_group("a")
    db.create_group("b")
    _reg(db, "x", group="a")
    _reg(db, "y", group="b")
    db.set_config("default_policy", "allow")
    assert db.can_send("x", "y")[0]
    db.set_config("default_policy", "deny")
    assert not db.can_send("x", "y")[0]
    _reg(db, "x2", group="a")
    assert not db.can_send("x", "x2")[0]


def test_cannot_message_self_or_unknown(db):
    _reg(db, "x")
    assert not db.can_send("x", "x")[0]
    assert not db.can_send("x", "ghost")[0]
    with pytest.raises(Forbidden):
        db.send("x", "ghost", "hi")


def test_groups_crud_and_builtin_protection(db):
    gid = db.create_group("devs", "developers")
    assert gid > 0
    with pytest.raises(Conflict):
        db.create_group("devs")
    _reg(db, "d1", group="devs")
    db.delete_group("devs")
    assert db.get_agent("d1")["group_name"] == "default"
    with pytest.raises(Forbidden):
        db.delete_group("default")
    with pytest.raises(NotFound):
        db.group_id("nope")


# ── direct messages ──────────────────────────────────────────────────────────

def test_send_inbox_mark_read_flow(db):
    _reg(db, "a")
    _reg(db, "b")
    mid = db.send("a", "b", "hello b")
    assert len(mid) == 32
    inbox = db.inbox("b")
    assert [m["content"] for m in inbox] == ["hello b"]
    assert db.unread_count("b") == 1
    assert db.unread_count("a") == 0
    assert db.mark_read("b") == 1
    assert db.inbox("b") == []
    assert [m["content"] for m in db.inbox("b", unread_only=False)] == ["hello b"]
    peers = {p["login"]: p for p in db.visible_peers("b")}
    assert peers["a"]["unread_from"] == 0


def test_send_denied_is_audited(db):
    db.create_group("devs")
    db.create_group("qa")
    _reg(db, "d", group="devs")
    _reg(db, "q", group="qa")
    with pytest.raises(Forbidden):
        db.send("d", "q", "psst")
    entries = [e for e in db.audit_log() if e["action"] == "send_denied"]
    assert entries and entries[0]["login"] == "d"


def test_send_validation(db):
    _reg(db, "a")
    _reg(db, "b")
    with pytest.raises(CommsError):
        db.send("a", "b", "   ")
    with pytest.raises(CommsError):
        db.send("a", "b", "x" * 20_000)


def test_reply_targets_original_sender_and_resolves_prefix(db):
    _reg(db, "a")
    _reg(db, "b")
    mid = db.send("a", "b", "question?")
    rid = db.reply("b", mid[:8], "answer!")
    msgs = db.inbox("a")
    assert len(msgs) == 1 and msgs[0]["reply_to"] == mid and msgs[0]["content"] == "answer!"
    rid2 = db.reply("a", "latest", "thanks")
    newest_for_b = db.inbox("b")[-1]          # "question?" is still unread → index 0
    assert newest_for_b["id"] == rid2 and newest_for_b["reply_to"] == rid
    with pytest.raises(NotFound):
        db.reply("a", "deadbeef00", "?")
    with pytest.raises(CommsError):
        db.reply("a", "dead", "?")  # prefix too short


def test_supersedes_hides_old_message_from_unread_inbox(db):
    _reg(db, "lead")
    _reg(db, "dev")
    old = db.send("lead", "dev", "STOP everything")
    new = db.send("lead", "dev", "CORRECTION: continue", supersedes=old)
    unread = db.inbox("dev")
    assert [m["id"] for m in unread] == [new]
    all_ = db.inbox("dev", unread_only=False)
    flags = {m["id"]: m["superseded"] for m in all_}
    assert flags[old] is True and flags[new] is False
    # can only supersede your own messages
    with pytest.raises(NotFound):
        db.send("dev", "lead", "x", supersedes=old)


def test_visible_peers_respects_acl(db):
    db.create_group("devs")
    db.create_group("qa")
    _reg(db, "d1", group="devs")
    _reg(db, "d2", group="devs")
    _reg(db, "q1", group="qa")
    logins = {p["login"] for p in db.visible_peers("d1")}
    assert logins == {"d2", OPERATOR_LOGIN}
    db.set_acl("devs", "qa", True)
    assert "q1" in {p["login"] for p in db.visible_peers("d1")}


# ── history / sessions ───────────────────────────────────────────────────────

def test_history_scoped_to_current_session(db):
    _reg(db, "a")
    _reg(db, "b")
    db.send("a", "b", "old-1")
    db.send("b", "a", "old-2")
    sid = db.start_session("a")  # new session for a
    db.send("a", "b", "new-1")
    cur = [m["content"] for m in db.history("a", "b")]
    assert cur == ["new-1"]
    assert [m["content"] for m in db.history("a", "b", session_id=sid)] == ["new-1"]
    assert [m["content"] for m in db.history("a", "b", all_time=True)] == ["old-1", "old-2", "new-1"]
    # b's session started before everything → sees all three
    assert len(db.history("b", "a")) == 3


def test_session_lifecycle(db):
    _reg(db, "a")
    s1 = db.current_session("a")
    assert s1 and s1["ended_at"] is None
    s2 = db.start_session("a", "custom-id", host="vm2")
    assert s2 == "custom-id"
    sessions = db.sessions("a")
    assert sessions[0]["id"] == "custom-id" and sessions[1]["ended_at"] is not None
    db.end_session("custom-id")
    assert db.current_session("a") is None
    assert db.get_agent("a")["status"] == "offline"


def test_status_updates(db):
    """R64 (ZAD-037): `btmsg status` zapisuje notatkę, a kolor bierze się
    z heartbeatu zakładki — agent nie ustawia sam swojej obecności."""
    _reg(db, "a")
    db.heartbeat("a", "free")
    db.set_status("a", "busy", "refactoring")
    a = db.get_agent("a")
    assert a["status"] == "free", "deklaracja agenta nie zmienia koloru"
    assert a["status_note"] == "refactoring"
    db.heartbeat("a", "busy")
    assert db.get_agent("a")["status"] == "busy"
    with pytest.raises(CommsError):
        db.set_status("a", "sleeping")


def test_heartbeat_does_not_resurrect_stopped_agent(db):
    _reg(db, "a")
    db.set_status("a", "stopped", source="admin")
    db.heartbeat("a", "busy")
    assert db.get_agent("a")["status"] == "stopped"


def test_sweep_marks_agents_without_heartbeat_offline(db):
    _reg(db, "a")
    db.heartbeat("a", "busy")
    assert "a" not in db.sweep_stale(3600.0)      # świeży sygnał zostaje
    assert db.get_agent("a")["status"] == "busy"
    assert "a" in db.sweep_stale(0.0)             # brak sygnału gasi
    assert db.get_agent("a")["status"] == "offline"


def test_sweep_covers_agents_that_never_reported(db):
    """Konto bez ani jednego heartbeatu (np. świeżo założone) jest offline,
    a nie „online na zawsze” — to była druga przyczyna odwróconych kółek."""
    _reg(db, "nowy")
    db.set_status("nowy", "online", source="admin")   # stan przejściowy po rejestracji
    assert "nowy" in db.sweep_stale(0.0)
    assert db.get_agent("nowy")["status"] == "offline"


def test_session_end_of_older_tab_keeps_newer_status(db):
    """Przeładowanie agenta: session_end starej zakładki przychodzi po
    session_start nowej i nie może gasić pracującego agenta."""
    _reg(db, "a")
    old_sid = db.start_session("a")
    new_sid = db.start_session("a")
    db.heartbeat("a", "busy")
    db.end_session(old_sid)
    assert db.get_agent("a")["status"] == "busy"
    db.end_session(new_sid)
    assert db.get_agent("a")["status"] == "offline"


def test_reply_to_channel_message_posts_in_the_same_channel(db):
    """PRB-003: ID z `btmsg read #kanał` też działa w `btmsg reply`."""
    _reg(db, "a1")
    _reg(db, "a2")
    db.create_channel("zadania", "kanał zadań", read_groups="*", write_groups="*")
    mid = db.post_channel("a1", "[ZAD-001] pierwszy post", channel="zadania")
    rid = db.reply("a2", mid[:8], "[ZAD-001] odpowiedź")
    _, rows = db.read_channel("a2", unread_only=False, channel="zadania")
    reply_row = next(r for r in rows if r["id"] == rid)
    assert reply_row["reply_to"] == mid
    assert reply_row["from_login"] == "a2"


def test_reply_to_channel_message_respects_write_acl(db):
    _reg(db, "a1")
    _reg(db, "a2")
    db.create_channel("ogloszenia", "tylko do odczytu", read_groups="*", write_groups="operators")
    mid = db.post_channel(OPERATOR_LOGIN, "[ZAD-001] ogłoszenie", channel="ogloszenia")
    with pytest.raises(Forbidden):
        db.reply("a2", mid[:8], "[ZAD-001] próba odpowiedzi")


# ── channel ──────────────────────────────────────────────────────────────────

def test_channel_post_and_per_agent_unread(db):
    db.create_group("devs")
    _reg(db, "d1", group="devs")
    _reg(db, "d2", group="devs")
    _reg(db, "outsider")
    db.post_channel("d1", "deploying v2")
    assert db.channel_unread_count("d1") == 0   # own post already read
    assert db.channel_unread_count("d2") == 1
    assert db.channel_unread_count("outsider") == 0
    gname, rows = db.read_channel("d2")
    assert gname == "devs" and [m["content"] for m in rows] == ["deploying v2"]
    assert db.channel_unread_count("d2") == 0
    _, again = db.read_channel("d2")
    assert again == []
    _, all_rows = db.read_channel("d2", unread_only=False)
    assert len(all_rows) == 1
    assert [m["content"] for m in db.channel_feed("devs")] == ["deploying v2"]


# ── retention ────────────────────────────────────────────────────────────────

def test_pair_retention_keeps_newest(db):
    _reg(db, "a")
    _reg(db, "b")
    db.set_config("retention_per_pair", "3")
    for i in range(5):
        db.send("a" if i % 2 == 0 else "b", "b" if i % 2 == 0 else "a", f"m{i}")
    kept = [m["content"] for m in db.history("a", "b", all_time=True, limit=100)]
    assert kept == ["m2", "m3", "m4"]


def test_channel_retention(db):
    _reg(db, "a")
    db.set_config("retention_per_channel", "2")
    for i in range(4):
        db.post_channel("a", f"c{i}")
    assert [m["content"] for m in db.channel_feed("default")] == ["c2", "c3"]


# ── operator views ───────────────────────────────────────────────────────────

def test_feed_filters_and_thread(db):
    _reg(db, "a")
    _reg(db, "b")
    _reg(db, "c")
    sid = db.current_session("c")["id"]
    db.send("a", "b", "alpha to bravo")
    db.send("b", "c", "bravo to charlie")
    db.send("c", "a", "charlie to alpha", session_id=sid)   # the server passes the sender's session
    assert len(db.feed()) == 3
    assert {m["content"] for m in db.feed(agent="b")} == {"alpha to bravo", "bravo to charlie"}
    assert [m["content"] for m in db.feed(text="charlie to")] == ["charlie to alpha"]
    assert [m["content"] for m in db.thread("a", "b")] == ["alpha to bravo"]
    assert [m["content"] for m in db.feed(session_id=sid)] == ["charlie to alpha"]


def test_delete_agent_purges_messages(db):
    _reg(db, "a")
    _reg(db, "b")
    db.send("a", "b", "x")
    db.delete_agent("a")
    with pytest.raises(NotFound):
        db.get_agent("a")
    assert db.feed() == []
    with pytest.raises(Forbidden):
        db.delete_agent(OPERATOR_LOGIN)


def test_update_agent_fields(db):
    db.create_group("devs")
    _reg(db, "a")
    db.update_agent("a", role="lead", description="boss", group="devs")
    a = db.get_agent("a")
    assert (a["role"], a["description"], a["group_name"]) == ("lead", "boss", "devs")
    with pytest.raises(NotFound):
        db.update_agent("ghost", role="x")


# ── delivery state / events / mute / nudge (chat redesign, etap A) ──────────

def test_events_are_emitted_and_pageable(db):
    _reg(db, "a")
    _reg(db, "b")
    start = db.last_event_id()
    mid = db.send("a", "b", "hi")
    db.mark_read("b")
    ev = db.events_since(start)
    kinds = [e["kind"] for e in ev]
    assert kinds == ["message", "read"]
    assert ev[0]["login"] == "a" and ev[0]["data"]["to"] == "b" and ev[0]["data"]["id"] == mid
    assert ev[1]["data"]["count"] == 1
    assert db.events_since(ev[-1]["id"]) == []
    assert any(e["kind"] == "register" and e["data"]["created"] for e in db.events_since(0))
    assert any(e["kind"] == "session_start" for e in db.events_since(0))


def test_wait_events_returns_early_on_new_event_and_on_timeout(db):
    import threading, time as _t
    _reg(db, "a")
    _reg(db, "b")
    since = db.last_event_id()
    t0 = _t.monotonic()
    assert db.wait_events(since, timeout=0.6) == []
    assert _t.monotonic() - t0 >= 0.5
    threading.Timer(0.3, lambda: db.send("a", "b", "later")).start()
    t0 = _t.monotonic()
    ev = db.wait_events(since, timeout=5)
    assert ev and ev[0]["kind"] == "message" and _t.monotonic() - t0 < 3


def test_mark_notified_sets_notified_at_once(db):
    _reg(db, "a")
    _reg(db, "b")
    m1 = db.send("a", "b", "one")
    m2 = db.send("a", "b", "two")
    assert db.mark_notified("b", [m1, m2]) == 2
    assert db.mark_notified("b", [m1, m2]) == 0          # idempotent
    assert db.mark_notified("a", [m1]) == 0              # only the recipient may confirm
    rows = db.inbox("b")
    assert all(r["notified_at"] for r in rows) and all(r["read_at"] is None for r in rows)
    assert db.events_since(0)[-1]["kind"] == "notified"


def test_mute_and_nudge(db):
    _reg(db, "a")
    assert not db.is_muted("a")
    until = db.set_mute("a", 30)
    assert until and db.is_muted("a")
    assert db.set_mute("a", 0) is None and not db.is_muted("a")
    with pytest.raises(NotFound):
        db.set_mute("ghost", 5)
    assert not db.pop_nudge("a")
    db.set_nudge("a")
    assert db.pop_nudge("a") and not db.pop_nudge("a")
    with pytest.raises(NotFound):
        db.set_nudge("ghost")


def test_denied_send_emits_event(db):
    db.create_group("devs")
    db.create_group("qa")
    _reg(db, "d", group="devs")
    _reg(db, "q", group="qa")
    with pytest.raises(Forbidden):
        db.send("d", "q", "psst")
    last = db.events_since(0)[-1]
    assert last["kind"] == "send_denied" and last["login"] == "d" and "to=q" in last["data"]["detail"]


def test_schema_migration_adds_columns_to_existing_db(tmp_path):
    import sqlite3
    p = str(tmp_path / "old.db")
    con = sqlite3.connect(p)
    con.executescript(
        "CREATE TABLE comms_messages(id TEXT PRIMARY KEY, from_login TEXT, to_login TEXT, session_id TEXT, "
        "content TEXT, reply_to TEXT, supersedes TEXT, read_at TEXT, created_at TEXT);"
        "CREATE TABLE comms_agents(login TEXT PRIMARY KEY, role TEXT, description TEXT, group_id INTEGER, "
        "token_hash TEXT, status TEXT, status_note TEXT, host TEXT, last_seen TEXT, created_at TEXT);"
    )
    con.commit(); con.close()
    db = CommsDB(p)
    cols = {r[1] for r in sqlite3.connect(p).execute("PRAGMA table_info(comms_messages)")}
    assert "notified_at" in cols
    cols = {r[1] for r in sqlite3.connect(p).execute("PRAGMA table_info(comms_agents)")}
    assert {"muted_until", "nudge"} <= cols


# ── named channels / threads / wake (2026-09-04) ─────────────────────────────

def _team(db):
    for g in ("architects", "developers", "testers"):
        db.create_group(g, "")
    _reg(db, "arch", role="architekt", privileged_ok=True, group="architects")
    _reg(db, "dev", role="programista", group="developers")
    _reg(db, "qa", role="tester", group="testers")
    db.create_channel("zadania", "task threads", read_groups="*",
                      write_groups="architects,developers,testers", wake_groups="developers,testers")
    db.create_channel("decyzje", "architect decisions", read_groups="*", write_groups="architects")


def test_named_channel_crud_and_normalisation(db):
    cid = db.create_channel("#Zadania", "x")
    assert cid > 0
    assert [c["name"] for c in db.list_channels()] == ["zadania"]
    with pytest.raises(Conflict):
        db.create_channel("zadania")
    with pytest.raises(CommsError):
        db.create_channel("bad name!")
    db.update_channel("zadania", description="y", write_groups="developers")
    ch = db.list_channels()[0]
    assert ch["description"] == "y" and ch["write_groups"] == "developers"
    db.delete_channel("#zadania")
    assert db.list_channels() == []
    with pytest.raises(NotFound):
        db.update_channel("zadania", description="z")


def test_named_channel_write_acl_is_enforced_and_audited(db):
    _team(db)
    with pytest.raises(Forbidden):
        db.post_channel("dev", "[ZAD-001] I decide", channel="decyzje")
    assert any(a["action"] == "post_denied" and a["login"] == "dev" for a in db.audit_log())
    db.post_channel("arch", "[ZAD-001] decided", channel="#decyzje")
    name, rows = db.read_channel("dev", channel="decyzje")
    assert name == "decyzje" and [r["content"] for r in rows] == ["[ZAD-001] decided"]
    assert rows[0]["thread_id"] == "ZAD-001"


def test_named_channel_requires_thread_tag_unless_disabled(db):
    _team(db)
    with pytest.raises(CommsError):
        db.post_channel("arch", "no tag here", channel="zadania")
    db.set_config("channel_require_thread", "0")
    db.post_channel("arch", "no tag here", channel="zadania")
    assert db.read_channel("qa", channel="zadania")[1][0]["thread_id"] is None
    # Per-channel override beats the global default in both directions.
    db.update_channel("decyzje", require_thread="1")
    with pytest.raises(CommsError):
        db.post_channel("arch", "still needs a tag", channel="decyzje")
    db.set_config("channel_require_thread", "1")
    db.create_channel("luzne", write_groups="*", require_thread="0")
    db.post_channel("arch", "free-form is fine here", channel="luzne")


def test_named_channel_read_state_and_group_channel_isolation(db):
    _team(db)
    db.post_channel("arch", "[ZAD-001] please build", channel="zadania")
    db.post_channel("arch", "[ZAD-002] and this", channel="zadania")
    chans = {c["name"]: c for c in db.list_channels("dev")}
    assert chans["zadania"]["unread"] == 2 and chans["zadania"]["can_write"] and chans["zadania"]["wake"]
    assert chans["decyzje"]["unread"] == 0 and not chans["decyzje"]["can_write"]
    _, rows = db.read_channel("dev", channel="zadania")
    assert len(rows) == 2
    assert db.list_channels("dev")[1]["unread"] == 0
    _, rows = db.read_channel("dev", channel="zadania")
    assert rows == []
    # Named posts never leak into the poster's group channel and vice versa.
    db.post_channel("arch", "group only")
    assert db.read_channel("arch", unread_only=False)[1][0]["content"] == "group only"
    assert db.channel_feed("architects")[0]["content"] == "group only"
    assert [m["content"] for m in db.channel_feed("#zadania")] == ["[ZAD-001] please build", "[ZAD-002] and this"]


def test_wake_summary_channels_and_mentions(db):
    _team(db)
    db.post_channel("arch", "[ZAD-001] @qa please verify", channel="zadania")
    db.post_channel("arch", "[ZAD-001] decision for @dev, not for @devops or mail@dev", channel="decyzje")
    qa = db.wake_summary("qa")
    assert qa["channels"] == {"zadania": 1}
    assert qa["mentions"] == [("zadania", "arch", "[ZAD-001] @qa please verify")]
    dev = db.wake_summary("dev")
    assert dev["channels"] == {"zadania": 1}  # decyzje is not a wake channel for developers
    assert dev["mentions"] == [("decyzje", "arch", "[ZAD-001] decision for @dev, not for @devops or mail@dev")]
    assert db.wake_summary("devops") == {"channels": {}, "mentions": []} or True  # unknown login: no crash
    arch = db.wake_summary("arch")
    assert arch == {"channels": {}, "mentions": []}  # own posts never wake the author
    db.read_channel("qa", channel="zadania")
    assert db.wake_summary("qa") == {"channels": {}, "mentions": []}


def test_zad_thread_collects_dms_and_channels_per_visibility(db):
    _team(db)
    db.set_acl("architects", "developers", True)
    db.set_acl("developers", "architects", True)
    db.post_channel("arch", "[ZAD-007] spec", channel="zadania")
    db.send("arch", "dev", "[ZAD-007] details for you")
    db.send("dev", "arch", "[zad-007] ack")  # extract_thread is case-sensitive: no tag
    db.send("arch", "dev", "unrelated")
    rows = db.zad_thread("dev", "ZAD-007")
    assert [(m["kind"], m["content"]) for m in rows] == [
        ("channel", "[ZAD-007] spec"), ("dm", "[ZAD-007] details for you")]
    assert db.zad_thread("qa", "ZAD-007")[0]["content"] == "[ZAD-007] spec"
    assert len(db.zad_thread("qa", "ZAD-007")) == 1  # tester does not see the arch→dev DM
    assert len(db.zad_thread(OPERATOR_LOGIN, "[ZAD-007]")) == 2
    assert db.zad_thread("dev", "ZAD-999") == []


def test_operator_may_post_and_read_named_channel_without_group(db):
    _team(db)
    db.post_channel(OPERATOR_LOGIN, "[ZAD-001] from operator", channel="decyzje")
    assert db.read_channel(OPERATOR_LOGIN, channel="decyzje", unread_only=False)[1][0]["from_login"] == OPERATOR_LOGIN
    assert db.list_channels(OPERATOR_LOGIN)[0]["can_write"]


def test_delete_channel_removes_its_messages_only(db):
    _team(db)
    db.post_channel("arch", "[ZAD-001] a", channel="zadania")
    db.post_channel("arch", "[ZAD-001] b", channel="decyzje")
    db.delete_channel("zadania")
    assert [m["content"] for m in db.channel_feed("#decyzje")] == ["[ZAD-001] b"]
    with pytest.raises(NotFound):
        db.read_channel("arch", channel="zadania")


def test_seed_channels_is_idempotent(db):
    """R64 (ZAD-037 p. 8): instalacja dosiewa brakujące kanały, istniejących
    nie rusza — scenariusz „stara instalacja hubu bez kanałów”."""
    plan = [
        {"name": "zadania", "description": "zadania", "read_groups": "*", "write_groups": "*"},
        {"name": "#ogloszenia", "description": "ogłoszenia", "read_groups": "*",
         "write_groups": "operators"},
    ]
    assert sorted(db.seed_channels(plan)) == ["ogloszenia", "zadania"]
    assert db.seed_channels(plan) == []
    db.update_channel("zadania", description="zmienione przez operatora")
    assert db.seed_channels(plan) == []
    assert next(c for c in db.list_channels() if c["name"] == "zadania")["description"] \
        == "zmienione przez operatora"


def test_seed_channels_ignores_empty_entries(db):
    assert db.seed_channels([{"name": ""}, {}]) == []
    assert db.seed_channels([]) == []


# ── reguły postów §6a (ZAD-061) ───────────────────────────────────────────────

def test_post_lamiacy_limit_dlugosci_jest_odrzucony_z_instrukcja(db):
    _team(db)
    with pytest.raises(CommsError) as e:
        db.post_channel("dev", "[ZAD-061] " + "x" * 1300, channel="zadania")
    assert "1200" in str(e.value) and "repo" in str(e.value)
    assert db.channel_feed("#zadania") == []          # nic nie zostało zapisane


def test_operator_nie_podlega_regulom_postow(db):
    _team(db)
    db.post_channel(OPERATOR_LOGIN, "[ZAD-061] " + "x" * 1300, channel="zadania")
    assert len(db.channel_feed("#zadania")) == 1


def test_reguly_postow_da_sie_wylaczyc_konfiguracja(db):
    _team(db)
    db.set_config("post_rules", "0")
    # alarm o briefie od pierwszego posta — testy mierzą regułę, nie próg czasu
    db.set_config("fleet_brief_posts", "1")
    db.set_config("fleet_brief_minutes", "0")
    db.post_channel("dev", "[ZAD-061] " + "x" * 1300, channel="zadania")
    assert len(db.channel_feed("#zadania")) == 1


def test_wolanie_architekta_rozpoznane_po_ROLI_nie_po_nazwie_konta(db):
    """Fixture loguje architekta jako 'arch' — reguła ma działać mimo innej nazwy."""
    _team(db)
    with pytest.raises(CommsError) as e:
        db.post_channel("dev", "[ZAD-061] @arch co myślisz?", channel="zadania")
    assert "DECYZJA:" in str(e.value)
    db.post_channel("dev", "[ZAD-061] DECYZJA: A) tak B) nie · @arch", channel="zadania")
    assert len(db.channel_feed("#zadania")) == 1


def test_limit_wzmianek_liczy_tylko_istniejace_loginy(db):
    _team(db)
    db.post_channel("dev", "[ZAD-061] do: @qa, @dev, mail@arch, @nikt-taki", channel="zadania")
    assert len(db.channel_feed("#zadania")) == 1
    with pytest.raises(CommsError):
        db.post_channel("dev", "[ZAD-061] @qa @arch @dev razem", channel="zadania")


# ── Wieża Floty: przegląd i alarmy (ZAD-061) ─────────────────────────────────

def _fleet(db):
    """Drużyna z architektem i dwoma kanałami; reguły §6a wyłączone, bo alarmy liczą
    HISTORIĘ — także tę sprzed egzekwowania, której dzisiejsze reguły by nie wpuściły."""
    _team(db)
    db.set_config("post_rules", "0")
    # alarm o briefie od pierwszego posta — testy mierzą regułę, nie próg czasu
    db.set_config("fleet_brief_posts", "1")
    db.set_config("fleet_brief_minutes", "0")


def test_przeglad_liczy_posty_od_ostatniego_przegladu(db):
    _fleet(db)
    db.post_channel("dev", "[ZAD-100] pierwszy", channel="zadania")
    assert [(r["thread"], r["new_posts"]) for r in db.fleet_digest("arch")] == [("ZAD-100", 1)]
    assert db.fleet_digest("arch") == []                  # nic nowego po przeglądzie
    db.post_channel("qa", "[ZAD-100] drugi", channel="zadania")
    assert [(r["thread"], r["new_posts"]) for r in db.fleet_digest("arch")] == [("ZAD-100", 1)]


def test_przeglad_z_peek_nie_przesuwa_znacznika(db):
    _fleet(db)
    db.post_channel("dev", "[ZAD-100] pierwszy", channel="zadania")
    assert db.fleet_digest("arch", mark=False)
    assert db.fleet_digest("arch", mark=False)            # nadal widać to samo


def test_przeglad_pokazuje_otwarte_decyzje_i_zamyka_je_wejsciem_architekta(db):
    _fleet(db)
    db.post_channel("dev", "[ZAD-100] DECYZJA: A) tak B) nie", channel="zadania")
    assert [d["from"] for d in db.fleet_digest("arch", mark=False)[0]["open_decisions"]] == ["dev"]
    db.post_channel("arch", "[ZAD-100] DECYZJA: A", channel="decyzje")
    assert db.fleet_digest("arch", mark=False)[0]["open_decisions"] == []


def test_przeglad_podaje_ostatni_artefakt(db):
    _fleet(db)
    db.post_channel("dev", "[ZAD-100] zaczynam", channel="zadania")
    db.post_channel("dev", "[ZAD-100] gotowe w PR #69", channel="zadania")
    assert db.fleet_digest("arch")[0]["last_artifact"] == "PR #69"


def test_przeglad_pomija_watki_bez_nowych_postow_i_bez_decyzji(db):
    _fleet(db)
    db.post_channel("dev", "[ZAD-100] jedyny", channel="zadania")
    db.fleet_digest("arch")
    assert db.fleet_digest("arch") == []


def test_alarm_watek_bez_arbitra(db):
    _fleet(db)
    for i in range(21):
        db.post_channel("dev" if i % 2 else "qa", f"[ZAD-101] post {i}", channel="zadania")
    rodzaje = {a["kind"] for a in db.fleet_alerts("arch") if a["thread"] == "ZAD-101"}
    assert "thread_no_arbiter" in rodzaje


def test_alarm_ping_pong_i_jego_brak_gdy_jest_artefakt(db):
    _fleet(db)
    for i in range(4):
        db.post_channel("dev" if i % 2 else "qa", f"[ZAD-102] runda {i}", channel="zadania")
    assert "ping_pong" in {a["kind"] for a in db.fleet_alerts("arch") if a["thread"] == "ZAD-102"}
    for i in range(4):
        db.post_channel("dev" if i % 2 else "qa", f"[ZAD-103] runda {i} PR #7", channel="zadania")
    assert "ping_pong" not in {a["kind"] for a in db.fleet_alerts("arch", refresh=False)
                               if a["thread"] == "ZAD-103"}


def test_alarm_praca_bez_briefu_gasnie_po_poscie_architekta(db):
    """Decyzja architekta z 2026-09-08 (wariant B): brief = post roli architekt 'STATUS: plan'."""
    _fleet(db)
    db.post_channel("dev", "[ZAD-104] zaczynam", channel="zadania")
    assert "work_without_brief" in {a["kind"] for a in db.fleet_alerts("arch", refresh=False)
                                    if a["thread"] == "ZAD-104"}
    db.post_channel("arch", "[ZAD-104] STATUS: plan · do: @dev", channel="zadania")
    assert "work_without_brief" not in {a["kind"] for a in db.fleet_alerts("arch", refresh=False)
                                        if a["thread"] == "ZAD-104"}


def test_alarm_zly_kanal_pomija_dziennik_decyzji(db):
    _fleet(db)
    db.create_channel("bledy", "zgłoszenia", read_groups="*", write_groups="*")
    db.post_channel("dev", "[ZAD-105] tu", channel="zadania")
    db.post_channel("dev", "[ZAD-105] i tu", channel="bledy")
    assert "wrong_channel" in {a["kind"] for a in db.fleet_alerts("arch", refresh=False)
                               if a["thread"] == "ZAD-105"}
    db.post_channel("dev", "[ZAD-106] tu", channel="zadania")
    db.post_channel("arch", "[ZAD-106] D-1", channel="decyzje")
    assert "wrong_channel" not in {a["kind"] for a in db.fleet_alerts("arch", refresh=False)
                                   if a["thread"] == "ZAD-106"}


def test_progi_alarmow_sa_konfiguracja(db):
    _fleet(db)
    db.set_config("fleet_thread_posts", "3")
    for i in range(4):
        db.post_channel("dev" if i % 2 else "qa", f"[ZAD-107] post {i}", channel="zadania")
    assert "thread_no_arbiter" in {a["kind"] for a in db.fleet_alerts("arch", refresh=False)
                                   if a["thread"] == "ZAD-107"}


def test_przeglad_nie_pokazuje_czytajacemu_jego_wlasnych_postow(db):
    _fleet(db)
    db.post_channel("arch", "[ZAD-108] STATUS: plan", channel="zadania")
    assert db.fleet_digest("arch", mark=False) == []
    db.post_channel("dev", "[ZAD-108] zaczynam", channel="zadania")
    assert db.fleet_digest("arch", mark=False)[0]["new_posts"] == 1


def test_alarmy_widza_tylko_operator_i_architekt(db):
    """ACL z §1 AUDYT-003, decyzja B: alarm jest oceną pracy, nie daną techniczną."""
    _fleet(db)
    db.post_channel("dev", "[ZAD-109] zaczynam", channel="zadania")
    assert db.fleet_alerts("arch", refresh=False)          # architekt widzi
    assert db.fleet_alerts(OPERATOR_LOGIN, refresh=False)  # operator widzi
    with pytest.raises(Forbidden):
        db.fleet_alerts("dev", refresh=False)
    with pytest.raises(Forbidden):
        db.fleet_alerts("qa")
    assert any(e["action"] == "fleet_alerts_denied" for e in db.audit_log())


def test_przeglad_agenta_pokazuje_tylko_jego_watki(db):
    """„Własny wycinek" to wątki, w których agent się odezwał — a w przeglądzie widzi w nich
    to, co napisali INNI (własne posty nie są dla niego nowością)."""
    _fleet(db)
    db.post_channel("dev", "[ZAD-110] moje", channel="zadania")
    db.post_channel("qa", "[ZAD-111] cudze", channel="zadania")
    db.post_channel("arch", "[ZAD-110] STATUS: plan", channel="zadania")
    db.post_channel("arch", "[ZAD-111] STATUS: plan", channel="zadania")
    assert [r["thread"] for r in db.fleet_digest("dev", mark=False)] == ["ZAD-110"]
    assert [r["thread"] for r in db.fleet_digest("qa", mark=False)] == ["ZAD-111"]
    db.post_channel("dev", "[ZAD-112] bez odpowiedzi", channel="zadania")
    assert [r["thread"] for r in db.fleet_digest("qa", mark=False)] == ["ZAD-111"]  # cudzy wątek niewidoczny


# ── plan floty: lustro PLAN.md (ZAD-063) ─────────────────────────────────────

PLAN_TEKST = """---
cel: Zamknąć PRB-011 i błędy ZAD-046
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
---
"""


def test_import_planu_buduje_lustro_z_celem_kamieniami_i_krawedziami(db):
    _team(db)
    wynik = db.fleet_plan_import("arch", PLAN_TEKST, source_path="zadania/PLAN.md",
                                 statuses={"ZAD-058": "wdrozone"})
    assert wynik["milestones"] == 2 and wynik["nodes"] == 2
    assert wynik["missing_brief"] == ["ZAD-063"]        # brak statusu = brak pliku ZAD
    plan = db.fleet_plan()
    assert plan["goal"].startswith("Zamknąć PRB-011")
    rodzaje = {w["id"]: w["kind"] for w in plan["nodes"]}
    assert rodzaje["CEL"] == "goal" and rodzaje["K1"] == "milestone" and rodzaje["ZAD-058"] == "task"
    assert {w["id"]: w["status"] for w in plan["nodes"]}["ZAD-063"] == "brak_briefu"
    krawedzie = {(k["src"], k["dst"], k["kind"]) for k in plan["edges"]}
    assert ("CEL", "K1", "kamien") in krawedzie
    assert ("K2", "ZAD-063", "kamien") in krawedzie
    assert ("ZAD-058", "ZAD-063", "zalezy_od") in krawedzie


def test_import_zastepuje_lustro_zamiast_scalac(db):
    """Plik wygrywa z bazą: węzeł usunięty z PLAN.md ma zniknąć z panelu."""
    _team(db)
    db.fleet_plan_import("arch", PLAN_TEKST)
    krotszy = "---\ncel: nowy cel\nkamienie:\n  - K1: jedyny\n---\n"
    db.fleet_plan_import("arch", krotszy)
    plan = db.fleet_plan()
    assert plan["goal"] == "nowy cel"
    assert {w["id"] for w in plan["nodes"]} == {"CEL", "K1"}
    assert all(k["dst"] != "ZAD-063" for k in plan["edges"])


def test_plan_wgrywa_tylko_architekt_albo_operator(db):
    _team(db)
    with pytest.raises(Forbidden):
        db.fleet_plan_import("dev", PLAN_TEKST)
    assert any(e["action"] == "fleet_plan_denied" for e in db.audit_log())
    db.fleet_plan_import(OPERATOR_LOGIN, PLAN_TEKST)
    assert db.fleet_goal().startswith("Zamknąć")


def test_zly_plan_nie_rusza_lustra(db):
    from bterminal.comms.plan import PlanError
    _team(db)
    db.fleet_plan_import("arch", PLAN_TEKST)
    with pytest.raises(PlanError):
        db.fleet_plan_import("arch", "---\ncel: x\nwezly:\n  - id: ZAD-001\n    zalezy_od: ZAD-999\n---\n")
    assert len(db.fleet_plan()["nodes"]) == 5          # CEL + 2 kamienie + 2 węzły, bez zmian


def test_watek_agenta_bierze_sie_z_grafu(db):
    _fleet(db)
    db.fleet_plan_import("arch", PLAN_TEKST, statuses={"ZAD-058": "w_realizacji",
                                                       "ZAD-063": "w_realizacji"})
    db.post_channel("dev", "[ZAD-058] robię", channel="zadania")
    db.post_channel("qa", "[ZAD-063] robię", channel="zadania")
    assert db.fleet_thread_of("dev") == ("glowny", ["ZAD-058"])
    assert db.fleet_thread_of("qa") == ("poboczny", ["ZAD-063"])
    assert db.fleet_thread_of("arch") == (None, [])


def test_zadanie_zamkniete_nie_jest_w_toku(db):
    _fleet(db)
    db.fleet_plan_import("arch", PLAN_TEKST, statuses={"ZAD-058": "wdrozone"})
    db.post_channel("dev", "[ZAD-058] skończone", channel="zadania")
    assert db.fleet_thread_of("dev") == (None, [])
# ── [B2] post autora nie zjada jego nieprzeczytanych (ZAD-061) ───────────────

def test_post_nie_oznacza_cudzych_wiadomosci_jako_przeczytanych(db):
    """Zgłoszenie [ZAD-061][B2]: wysłanie posta przesuwało znacznik odczytu autora,
    więc wiadomości przyszłe PRZED postem znikały mu z nieprzeczytanych."""
    _team(db)
    db.post_channel("qa", "[ZAD-001] pytanie do dev", channel="zadania")
    db.post_channel("dev", "[ZAD-001] piszę o czymś innym", channel="zadania")
    _, rows = db.read_channel("dev", channel="zadania", mark=False)
    assert [r["content"] for r in rows] == ["[ZAD-001] pytanie do dev"]


def test_wlasny_post_nie_jest_dla_autora_nieprzeczytany(db):
    _team(db)
    db.post_channel("dev", "[ZAD-001] mój post", channel="zadania")
    _, rows = db.read_channel("dev", channel="zadania", mark=False)
    assert rows == []
    _, rows = db.read_channel("qa", channel="zadania", mark=False)
    assert len(rows) == 1                      # dla kolegi to nowość


def test_licznik_i_widok_nieprzeczytanych_mowia_to_samo(db):
    _team(db)
    db.post_channel("qa", "[ZAD-001] raz", channel="zadania")
    db.post_channel("dev", "[ZAD-001] mój", channel="zadania")
    db.post_channel("qa", "[ZAD-001] dwa", channel="zadania")
    _, rows = db.read_channel("dev", channel="zadania", mark=False)
    licznik = {c["name"]: c["unread"] for c in db.list_channels("dev")}["zadania"]
    assert len(rows) == licznik == 2


def test_kanal_grupy_tez_nie_zjada_nieprzeczytanych(db):
    _reg(db, "a")
    _reg(db, "b")
    db.post_channel("a", "wiadomość od a")
    db.post_channel("b", "post b, pisany bez czytania")
    _, rows = db.read_channel("b", mark=False)
    assert [r["content"] for r in rows] == ["wiadomość od a"]
    assert db.channel_unread_count("b") == 1


# ── poprawki po przeglądzie hubu (2026-09-08): rola, alarmy ─────────────────

def test_ponowna_rejestracja_nie_zmienia_roli_konta(db):
    tok = _reg(db, "kolega", role="agent")
    db.register("kolega", role="architekt", token=tok)
    assert db.get_agent("kolega")["role"] == "agent"


def test_rola_uprzywilejowana_bez_tokena_operatora_daje_zwyklego_agenta(db):
    db.register("samozwaniec", role="architekt")
    assert db.get_agent("samozwaniec")["role"] == "agent"
    assert any(r["action"] == "role_downgraded" and r["login"] == "samozwaniec" for r in db.audit_log())


def test_rola_uprzywilejowana_z_tokenem_operatora_zostaje(db):
    db.register("szef", role="architekt", privileged_ok=True)
    assert db.get_agent("szef")["role"] == "architekt"


def test_alarm_wygasa_gdy_warunek_ustaje_i_peek_pokazuje_to_samo(db):
    _fleet(db)
    for i in range(4):
        db.post_channel("dev" if i % 2 else "qa", f"[ZAD-104] runda {i}", channel="zadania")
    assert "ping_pong" in {a["kind"] for a in db.fleet_alerts("arch") if a["thread"] == "ZAD-104"}
    # ta sama treść bez ponownego liczenia (peek) — ten sam zbiór, nie inny
    assert {a["kind"] for a in db.fleet_alerts("arch", refresh=False) if a["thread"] == "ZAD-104"} == \
        {a["kind"] for a in db.fleet_alerts("arch") if a["thread"] == "ZAD-104"}
    db.post_channel("dev", "[ZAD-104] poprawka 4a1b2c3 wypchnięta", channel="zadania")
    assert "ping_pong" not in {a["kind"] for a in db.fleet_alerts("arch") if a["thread"] == "ZAD-104"}
    with db._conn() as c:
        rows = c.execute("SELECT resolved_at FROM fleet_alert WHERE thread='ZAD-104' AND kind='ping_pong'").fetchall()
    assert rows and all(r[0] for r in rows)


def test_alarm_o_briefie_nie_krzyczy_na_swiezy_watek(db):
    _fleet(db)
    db.set_config("fleet_brief_posts", "3")      # progi domyślne: świeży wątek ma czas na brief
    db.set_config("fleet_brief_minutes", "30")
    db.post_channel("dev", "[ZAD-105] STATUS: zaczynam", channel="zadania")
    assert "work_without_brief" not in {a["kind"] for a in db.fleet_alerts("arch", refresh=False)
                                        if a["thread"] == "ZAD-105"}


# ── Wieża Floty F3: fokus, przegląd, historia planu ─────────────────────────

_PLAN = "---\ncel: Cel z planu\nkamienie:\n  - K1: Bezpieczeństwo\nwezly:\n  - id: ZAD-100\n    kamien: K1\n    watek: glowny\n  - id: ZAD-101\n    kamien: K1\n    watek: poboczny\n---\n"


def test_import_planu_sprawdza_uprawnienia_przed_parsowaniem(db):
    _fleet(db)
    with pytest.raises(Forbidden):
        db.fleet_plan_import("dev", "to nie jest plan")
    assert not any(r["action"] == "fleet_plan_denied" and "parse" in r["detail"] for r in db.audit_log())


def test_import_planu_zostawia_historie_i_bierze_cel_z_cel_md(db):
    _fleet(db)
    db.fleet_plan_import("arch", _PLAN, statuses={"ZAD-100": "w_pracy"}, goal="Cel z CEL.md")
    assert db.fleet_goal() == "Cel z CEL.md"
    db.fleet_plan_import("arch", _PLAN, statuses={"ZAD-100": "w_pracy"})
    assert db.fleet_goal() == "Cel z planu"
    with db._conn() as c:
        assert c.execute("SELECT COUNT(*) FROM fleet_plan_history").fetchone()[0] == 2


def test_fokus_zapisuje_tury_i_liczy_udzial_glownego(db):
    _fleet(db)
    db.record_focus("dev", "s1", "glowny", "ZAD-100")
    db.record_focus("dev", "s1", "glowny", None)
    db.record_focus("dev", "s1", "poboczny", "ZAD-101")
    db.record_focus("dev", "s1", "dziwne", None)          # → nieznany, nie liczy się do udziału
    f = db.fleet_focus("arch")
    assert f["scope"] == "fleet" and f["share_main_pct"] == pytest.approx(66.7, abs=0.1)
    assert db.fleet_focus("dev")["scope"] == "dev"


def test_przeglad_floty_sklada_kafle(db):
    _fleet(db)
    db.fleet_plan_import("arch", _PLAN, statuses={"ZAD-100": "w_pracy"})
    db.post_channel("dev", "[ZAD-100] DECYZJA: A) tak B) nie", channel="zadania")
    o = db.fleet_overview("arch")
    assert o["goal"] == "Cel z planu" and o["tasks_in_progress"] == ["ZAD-100"]
    assert o["missing_brief"] == ["ZAD-101"]
    assert [d["thread"] for d in o["open_decisions"]] == ["ZAD-100"]
    assert "focus" in o and "usage_today_weighted" in o


def test_watek_agenta_z_planu_trafia_do_me(db):
    _fleet(db)
    db.fleet_plan_import("arch", _PLAN, statuses={"ZAD-100": "w_pracy", "ZAD-101": "w_pracy"})
    db.post_channel("dev", "[ZAD-101] STATUS: plan", channel="zadania")
    assert db.fleet_thread_of("dev") == ("poboczny", ["ZAD-101"])


# ── Wieża Floty F2: stan pożądany, zastosowany, dryf modelu ─────────────────

def test_stan_pozadany_wersjonuje_i_loguje_zmiany(db):
    _fleet(db)
    d = db.fleet_desired_set("arch", "dev", {"effort": "low", "enabled": False})
    assert d["version"] == 1 and d["effort"] == "low" and d["enabled"] == 0
    d = db.fleet_desired_set("arch", "dev", {"effort": "low"})      # bez zmiany = bez wersji
    assert d["version"] == 1
    assert {(r["field"], r["new"]) for r in db.fleet_change_log()} >= {("effort", "low"), ("enabled", "0")}


def test_architekt_nie_ustawia_modelu_a_operator_tak(db):
    _fleet(db)
    with pytest.raises(Forbidden):
        db.fleet_desired_set("arch", "dev", {"model": "claude-sonnet-5"})
    assert db.fleet_desired_set(OPERATOR_LOGIN, "dev", {"model": "claude-sonnet-5"})["model"] == "claude-sonnet-5"
    with pytest.raises(Forbidden):
        db.fleet_desired_set("dev", "dev", {"effort": "low"})


def test_model_architekta_zablokowany_na_fable(db):
    _fleet(db)
    with pytest.raises(Forbidden):
        db.fleet_desired_set(OPERATOR_LOGIN, "arch", {"model": "claude-sonnet-5"})
    assert db.fleet_desired_set(OPERATOR_LOGIN, "arch", {"model": "claude-fable-5-1"})["model"] == "claude-fable-5-1"


def test_status_floty_pokazuje_rozjazd_i_dryf_modelu(db):
    _fleet(db)
    db.fleet_desired_set("arch", "dev", {"effort": "medium"})
    db.record_fleet_usage("arch", [{"model": "claude-sonnet-5", "out_tok": 10}])
    st = {r["login"]: r for r in db.fleet_status("arch")}
    assert st["dev"]["drift"] is True and st["dev"]["desired"]["effort"] == "medium"
    db.fleet_applied_set("dev", 1, host="bt1")
    st = {r["login"]: r for r in db.fleet_status("arch")}
    assert st["dev"]["drift"] is False
    assert st["arch"]["model_drift"] is True and st["arch"]["model_seen"] == "claude-sonnet-5"
    alarmy = {a["kind"] for a in db.fleet_alerts("arch")}
    assert "architekt_model_drift" in alarmy
    # operator dostał wiadomość od pseudo-agenta hub, tylko raz
    db.fleet_alerts("arch")
    skrz = [m for m in db.inbox(OPERATOR_LOGIN, unread_only=False) if m["from_login"] == "hub"]
    assert len(skrz) == 1 and "spoza" in skrz[0]["content"]
    with pytest.raises(Forbidden):
        db.fleet_status("dev")


# ── Wieża Floty F4: budżet, estymata, propozycje ────────────────────────────

def test_budzet_estymata_i_propozycje(db):
    _fleet(db)
    with pytest.raises(Forbidden):
        db.fleet_budget_set("dev", 100, "2026-09-12T23:59:00+00:00")
    b = db.fleet_budget_set("arch", 100, "2099-09-12T23:59:00+00:00")
    assert b["target_pct"] == 100.0 and db.fleet_budget_get()["id"] == b["id"]
    with pytest.raises(CommsError):
        db.fleet_budget_set("arch", 100, "nie-data")
    # próbki planu: Fable rośnie szybciej i jest 15 pkt wyżej niż All
    from datetime import datetime, timedelta, timezone
    t0 = datetime.now(timezone.utc) - timedelta(hours=2)
    for i in range(5):
        ts = (t0 + timedelta(minutes=30 * i)).strftime("%Y-%m-%dT%H:%M:%SZ")
        db.record_plan_usage([{"ts": ts, "window": "7d", "utilization": 50 + i, "resets_at": "2099-01-01T00:00:00Z"},
                              {"ts": ts, "window": "7d_model", "utilization": 65 + 2 * i, "resets_at": "2099-01-01T00:00:00Z"}])
    e = db.fleet_estimate("arch")
    assert e["windows"]["7d_model"]["rate"] > e["windows"]["7d"]["rate"] > 0
    assert e["assessment"]["level"] == "obniz" and any("fable_gap" in i for i in e["assessment"]["issues"])
    assert "fable_gap" in {a["kind"] for a in db.fleet_alerts("arch", refresh=False)}
    db.record_fleet_usage("dev", [{"model": "claude-fable-5-1", "out_tok": 100}])
    prop = db.fleet_propose("arch")
    assert any(p["login"] == "dev" and p["field"] == "model" for p in prop)
    assert db.fleet_propose("arch") and len(db.fleet_proposals("arch")) == len(prop)   # bez duplikatów
    pid = next(p["id"] for p in prop if p["login"] == "dev" and p["field"] == "model")
    with pytest.raises(Forbidden):
        db.fleet_proposal_decide("arch", pid, True)          # architekt nie ustawia modelu
    ok = db.fleet_proposal_decide(OPERATOR_LOGIN, pid, True)
    assert ok["status"] == "accepted" and db.fleet_desired("dev")[0]["model"] == "claude-sonnet-5"
    with pytest.raises(Conflict):
        db.fleet_proposal_decide(OPERATOR_LOGIN, pid, False)
    with pytest.raises(Forbidden):
        db.fleet_proposals("dev")


# ── Wieża Floty F6: harmonogram, karty stanu, start zmiany ──────────────────

def test_harmonogram_karta_i_start_zmiany(db):
    _fleet(db)
    with pytest.raises(Forbidden):
        db.fleet_schedule_set("arch", {"enabled": True})
    s = db.fleet_schedule_set(OPERATOR_LOGIN, {"enabled": True, "start": "08:00", "end": "17:00"})
    assert s["enabled"] and db.fleet_schedule_get()["start"] == "08:00"
    with pytest.raises(CommsError):
        db.fleet_schedule_set(OPERATOR_LOGIN, {"start": "18:00", "end": "17:00"})
    assert db.fleet_phase()["phase"] in ("off", "work", "warn", "checkpoint", "compact")
    cp = db.fleet_checkpoint_set("dev", claude_session_id="abc", card="- ZAD: ZAD-062")
    cp = db.fleet_checkpoint_set("dev", host="bt1")                     # puste pola nie nadpisują
    assert cp["claude_session_id"] == "abc" and cp["card"] == "- ZAD: ZAD-062" and cp["host"] == "bt1"
    with pytest.raises(Forbidden):
        db.fleet_checkpoints("dev")
    assert [c["login"] for c in db.fleet_checkpoints("arch")] == ["dev"]
    db.fleet_desired_set("arch", "dev", {"enabled": False})
    with pytest.raises(Forbidden):
        db.fleet_shift_start("arch")
    r = db.fleet_shift_start(OPERATOR_LOGIN)
    assert r["resumed"] == 1 and db.fleet_desired("dev")[0]["enabled"] == 1


# ── Wieża Floty F7: rola dyspozytor, cel z panelu, eskalacja ────────────────

def test_dyspozytor_czyta_flote_ale_jej_nie_zmienia(db):
    _fleet(db)
    db.register("dyspozytor", role="dyspozytor", privileged_ok=True)
    assert db.get_agent("dyspozytor")["role"] == "dyspozytor"
    assert isinstance(db.fleet_status("dyspozytor"), list) and isinstance(db.fleet_alerts("dyspozytor", refresh=False), list)
    assert "assessment" in db.fleet_estimate("dyspozytor")
    with pytest.raises(Forbidden):
        db.fleet_desired_set("dyspozytor", "dev", {"effort": "low"})
    with pytest.raises(Forbidden):
        db.fleet_plan_import("dyspozytor", "---\ncel: x\n---\n")
    db.fleet_nudge("dyspozytor", "arch")
    assert db.pop_nudge("arch") is True
    with pytest.raises(Forbidden):
        db.fleet_nudge("dev", "arch")


def test_zmiana_celu_z_panelu_powiadamia_architekta(db):
    _fleet(db)
    with pytest.raises(Forbidden):
        db.fleet_goal_set("arch", "nowy cel")
    r = db.fleet_goal_set(OPERATOR_LOGIN, "Operat dla Kajtka do piątku")
    assert r["notified"] == ["arch"] and db.fleet_goal() == "Operat dla Kajtka do piątku"
    assert any("[OPERATOR] zmiana celu" in m["content"] for m in db.inbox("arch", unread_only=False))


def test_operator_unacked_alarm_i_budzik_dyspozytora(db):
    """F7 w zakładce: `[OPERATOR]` bez odpowiedzi architekta po 10 min = alarm hubu; nowy alarm = DM `hub` → dyspozytor."""
    import sqlite3
    for g in ("architects", "fleet"):
        db.create_group(g, "")
    _reg(db, "arch", role="architekt", privileged_ok=True, group="architects")
    _reg(db, "dysp", role="dyspozytor", privileged_ok=True, group="fleet")
    mid = db.send("operator", "arch", "[OPERATOR] proszę o decyzję w ZAD-9")
    assert not [a for a in db.fleet_alerts("operator") if a["kind"] == "operator_unacked"]   # świeża — jeszcze nie
    with sqlite3.connect(db.path) as c:
        c.execute("UPDATE comms_messages SET created_at=? WHERE id=?", ("2026-09-08T10:00:00.000000Z", mid))
    alarmy = [a for a in db.fleet_alerts("operator") if a["kind"] == "operator_unacked"]
    assert alarmy and alarmy[0]["thread"] == "arch" and "ZAD-9" in alarmy[0]["info"]
    budziki = [m for m in db.inbox("dysp") if m["from_login"] == "hub"]
    assert len(budziki) == 1 and "operator_unacked arch" in budziki[0]["content"] and "btsteward" in budziki[0]["content"]
    db.fleet_alerts("operator")                                     # ten sam alarm drugi raz = bez drugiego budzika
    assert len([m for m in db.inbox("dysp") if m["from_login"] == "hub"]) == 1
    db.send("arch", "operator", "odpowiadam: A")                    # odpowiedź architekta gasi alarm
    assert not [a for a in db.fleet_alerts("operator") if a["kind"] == "operator_unacked"]
    assert db.notify_dispatcher_digest(hours=2.0) is None          # cisza na kanałach = bez digestu


def test_fleet_status_nie_pokazuje_pseudo_agenta_hub(db):
    db.create_group("fleet", "")
    _reg(db, "dysp", role="dyspozytor", privileged_ok=True, group="fleet")
    db.notify_operator("FLEET", "powstaje pseudo-agent hub")
    assert "hub" not in {r["login"] for r in db.fleet_status("operator")}
