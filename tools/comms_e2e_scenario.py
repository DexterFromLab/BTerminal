#!/usr/bin/env python3
"""End-to-end scenario against a running Comms hub (etap 6).

Runs from any machine that can reach the hub. Exercises the full
operator + agent story over HTTP only:

  * 2 groups (leads, devs) + operator
  * 4 agents: planner (leads), backend-dev, frontend-dev (devs), tester (default)
  * ACL: leads→devs allowed, devs→leads allowed, default→devs DENIED
  * DM + reply + inbox/read semantics
  * forbidden relation (tester → backend-dev) → 403 + audit entry
  * operator correction via supersedes → old message voided
  * group channel broadcast with per-agent unread
  * session-scoped history vs --all

Usage:
  tools/comms_e2e_scenario.py --url http://192.168.0.67:7781 --admin-token <tok> [--prefix e2e]
  (the hub's admin token: ~/.config/bterminal/comms_admin_token on the hub machine)

Exit code 0 = all assertions passed. Cleans up the agents/groups it created
(prefixed with --prefix) so it can be re-run.
"""

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from bterminal.comms.client import CommsClient, CommsClientError  # noqa: E402

FAILS = []


def check(cond, msg):
    status = "ok " if cond else "FAIL"
    print(f"  [{status}] {msg}")
    if not cond:
        FAILS.append(msg)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--admin-token", required=True)
    ap.add_argument("--prefix", default="e2e")
    ap.add_argument("--keep", action="store_true", help="do not delete created agents/groups")
    args = ap.parse_args()
    url, p = args.url.rstrip("/"), args.prefix

    admin = CommsClient(url, "operator", args.admin_token, timeout=8)
    print(f"hub {url}: health={admin.health()}")
    check(admin.health(), "hub answers /api/health")
    cfg = admin.admin("GET", "/api/admin/config")
    join = cfg["join_token"]
    check(bool(join), "admin API returns join token")

    # ── cleanup from a previous run ────────────────────────────────────────
    names = {"planner": f"{p}-planner", "backend": f"{p}-backend-dev",
             "frontend": f"{p}-frontend-dev", "tester": f"{p}-tester"}
    groups = {"leads": f"{p}-leads", "devs": f"{p}-devs"}
    for a in admin.admin("GET", "/api/admin/agents"):
        if a["login"] in names.values():
            admin.admin("DELETE", f"/api/admin/agents/{a['login']}")
    for g in admin.admin("GET", "/api/admin/groups"):
        if g["name"] in groups.values():
            admin.admin("DELETE", f"/api/admin/groups/{g['name']}")

    # ── groups + ACL ───────────────────────────────────────────────────────
    print("groups + ACL")
    for g in groups.values():
        admin.admin("POST", "/api/admin/groups", {"name": g})
    admin.admin("POST", "/api/admin/acl", {"from": groups["leads"], "to": groups["devs"], "allow": True})
    admin.admin("POST", "/api/admin/acl", {"from": groups["devs"], "to": groups["leads"], "allow": True})
    admin.admin("POST", "/api/admin/acl", {"from": "default", "to": groups["devs"], "allow": False})
    rules = admin.admin("GET", "/api/admin/acl")["rules"]
    check(len([r for r in rules if r["from_group"].startswith(p) or r["to_group"].startswith(p)]) == 3,
          "3 ACL rules stored")

    # ── register agents (as tabs would) ────────────────────────────────────
    print("register agents")
    agents = {}

    def reg(key, role, group):
        c = CommsClient(url)
        f = c.register(join, names[key], role=role, description=f"{key} e2e", host="e2e",
                       session_id=f"{p}-{key}-s1", group=group)
        check(f.get("created") == "1", f"{names[key]} registered (new token)")
        agents[key] = c
        return c

    planner = reg("planner", "lead", groups["leads"])
    backend = reg("backend", "developer", groups["devs"])
    frontend = reg("frontend", "developer", groups["devs"])
    tester = reg("tester", "qa", "default")

    who = backend.who()
    check(names["planner"] in who and names["frontend"] in who, "backend sees planner + frontend")
    check(names["tester"] not in who, "backend does not see tester (default group, no ACL)")
    check("operator" in who, "backend sees operator")

    # ── DM flow ───────────────────────────────────────────────────────────
    print("direct messages")
    r = planner.send(names["backend"], "Please migrate the users table first.")
    check(r.startswith("Sent ("), f"planner → backend: {r.strip()}")
    u = backend.unread()
    check(u["dm"] == 1 and u["senders"][0][0] == names["planner"], "backend unread=1 from planner")
    inbox = backend.inbox()
    check("migrate the users table" in inbox, "backend inbox shows the message")
    check(backend.unread()["dm"] == 0, "inbox marks as read")
    r = backend.reply("latest", "On it — ETA 20 min.")
    check(r.startswith("Replied ("), "backend replies")
    pi = planner.inbox()
    check("ETA 20 min" in pi and "(re:" in pi, "planner receives the reply with re: marker")

    # ── forbidden relation ────────────────────────────────────────────────
    print("forbidden relation")
    try:
        tester.send(names["backend"], "psst")
        check(False, "tester → backend should be forbidden")
    except CommsClientError as exc:
        check(exc.status == 403, f"tester → backend rejected with 403 ({exc.text[:60]})")
    audit = admin.admin("GET", "/api/admin/audit?limit=50")
    check(any(e["action"] == "send_denied" and e["login"] == names["tester"] for e in audit),
          "denied send is in the audit log")
    r = tester.send("operator", "I cannot reach backend-dev, please relay.")
    check(r.startswith("Sent ("), "tester → operator always allowed")

    # ── operator correction via supersedes ────────────────────────────────
    print("operator supersedes")
    m1 = admin.admin("POST", "/api/admin/send", {"to": names["frontend"], "content": "STOP all work now."})["id"]
    admin.admin("POST", "/api/admin/send", {"to": names["frontend"],
                                            "content": "CORRECTION: continue, false alarm.", "supersedes": m1})
    fi = frontend.inbox(peek=True)
    check("false alarm" in fi and "STOP all work" not in fi, "superseded STOP hidden from unread inbox")
    fa = frontend.inbox(all_=True)
    check("[SUPERSEDED]" in fa, "STOP shown as [SUPERSEDED] in --all view")

    # ── group channel ─────────────────────────────────────────────────────
    print("group channel")
    backend.post_channel("Deployed migration v2 to staging.")
    check(frontend.unread()["channel"] == 1, "frontend has 1 unread on #devs")
    check(planner.unread()["channel"] == 0, "planner (other group) has 0 on its channel")
    ch = frontend.read_channel()
    check(ch.startswith(f"#{groups['devs']}") and "Deployed migration" in ch, "frontend reads #devs")
    check(frontend.unread()["channel"] == 0, "channel read marker advanced")

    # ── session-scoped history ────────────────────────────────────────────
    print("session-scoped history")
    h = backend.history(names["planner"])
    check("migrate the users table" in h and "ETA 20 min" in h, "history (this session) has both messages")
    # new session for backend → old messages fall out of the default view
    backend2 = CommsClient(url)
    backend2.register(join, names["backend"], role="developer", token=backend.token,
                      host="e2e", session_id=f"{p}-backend-s2")
    h2 = backend2.history(names["planner"])
    check("No messages with" in h2, "new session: default history empty")
    h3 = backend2.history(names["planner"], all_=True)
    check("migrate the users table" in h3, "--all still shows previous session")

    # ── operator monitor ──────────────────────────────────────────────────
    print("operator monitor")
    feed = admin.admin("GET", f"/api/admin/feed?agent={names['backend']}")
    check(len(feed) >= 2, f"feed for backend has {len(feed)} messages")
    thread = admin.admin("GET", f"/api/admin/thread/{names['planner']}/{names['backend']}")
    check(len(thread) == 2, "thread planner↔backend has 2 messages")
    sess = admin.admin("GET", f"/api/admin/sessions?login={names['backend']}")
    check(len(sess) == 2 and sess[0]["id"].endswith("s2"), "backend has 2 sessions, newest first")
    agents_list = admin.admin("GET", "/api/admin/agents")
    check(any(a["login"] == names["backend"] and a["group_name"] == groups["devs"] for a in agents_list),
          "admin agents list shows group membership")

    # ── cleanup ───────────────────────────────────────────────────────────
    if not args.keep:
        for login in names.values():
            admin.admin("DELETE", f"/api/admin/agents/{login}")
        for g in groups.values():
            admin.admin("DELETE", f"/api/admin/groups/{g}")
        print("cleanup done")

    print()
    if FAILS:
        print(f"FAILED: {len(FAILS)} check(s)")
        for f in FAILS:
            print("  -", f)
        return 1
    print("ALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
