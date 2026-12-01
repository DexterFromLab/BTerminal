"""Minimal urllib client for the Comms hub.

GTK-free. Used by:
  * TerminalTab at spawn (register + fetch onboarding data)
  * comms/notifier.py (poll /api/unread)
  * tools/btmsg CLI (imports this module when the bterminal package is importable,
    otherwise falls back to its inline copy — keep both in sync)
"""

from __future__ import annotations

import json
import socket
import urllib.error
import urllib.parse
import urllib.request


class CommsClientError(Exception):
    def __init__(self, status: int, text: str):
        super().__init__(text)
        self.status = status
        self.text = text


class CommsClient:
    def __init__(self, base_url: str, login: str | None = None, token: str | None = None,
                 timeout: float = 5.0):
        self.base_url = (base_url or "").rstrip("/")
        self.login = login
        self.token = token
        self.timeout = timeout

    # -- transport --
    def _request(self, method: str, path: str, body: dict | None = None, token: str | None = None,
                 login: str | None = None) -> str:
        headers = {"Accept": "text/plain"}
        tok = token if token is not None else self.token
        if tok:
            headers["Authorization"] = f"Bearer {tok}"
        lg = login if login is not None else self.login
        if lg:
            headers["X-Agent-Login"] = lg
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base_url + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            raise CommsClientError(exc.code, exc.read().decode("utf-8", "replace").strip()) from exc
        except (urllib.error.URLError, socket.timeout, OSError) as exc:
            raise CommsClientError(0, f"cannot reach comms server at {self.base_url}: {exc}") from exc

    def get(self, path: str, **params) -> str:
        q = {k: v for k, v in params.items() if v not in (None, False, "")}
        if q:
            path += ("&" if "?" in path else "?") + urllib.parse.urlencode(
                {k: (1 if v is True else v) for k, v in q.items()})
        return self._request("GET", path)

    def put(self, path: str, **body) -> str:
        return self._request("PUT", path, {k: v for k, v in body.items() if v is not None})

    def post(self, path: str, **body) -> str:
        return self._request("POST", path, {k: v for k, v in body.items() if v is not None})

    # -- agent API --
    def health(self) -> bool:
        try:
            return self._request("GET", "/api/health").strip() == "ok"
        except CommsClientError:
            return False

    def register(self, join_token: str, login: str, role: str = "agent", description: str = "",
                 token: str | None = None, host: str = "", session_id: str | None = None,
                 group: str | None = None) -> dict:
        """Returns dict(login, token, created, session, unread, channel_unread)."""
        text = self._request(
            "POST", "/api/register",
            {"login": login, "role": role, "description": description, "token": token,
             "host": host, "session_id": session_id, "group": group},
            token=join_token, login="",
        )
        fields = {}
        for line in text.strip().splitlines():
            if ": " in line:
                k, v = line.split(": ", 1)
                fields[k] = v
        self.login = fields.get("login", login)
        self.token = fields.get("token", token)
        return fields

    def me(self) -> dict:
        out = {}
        for line in self.get("/api/me").strip().splitlines():
            if ": " in line:
                k, v = line.split(": ", 1)
                out[k] = v
            elif line.endswith(":"):
                out[line[:-1]] = ""
        return out

    def who(self) -> str:
        return self.get("/api/who")

    def unread(self) -> dict:
        """{'dm': int, 'channel': int, 'senders': [(login, count, preview), ...],
            'ids': [...], 'muted': bool, 'nudge': bool}"""
        out = {"dm": 0, "channel": 0, "senders": [], "ids": [], "muted": False, "nudge": False,
               "wake": {}, "mentions": [], "wake_request": None, "wake_force": False}
        for line in self.get("/api/unread").strip().splitlines():
            if line.startswith("dm: "):
                out["dm"] = int(line[4:])
            elif line.startswith("wake: "):
                for item in line[6:].split(","):
                    name, _, cnt = item.partition("=")
                    if name.strip():
                        out["wake"][name.strip()] = int(cnt or 0)
            elif line.startswith("mention: #"):
                head, _, preview = line[10:].partition(": ")
                ch, _, who = head.partition(" ")
                out["mentions"].append((ch, who, preview))
            elif line.startswith("channel: "):
                out["channel"] = int(line[9:])
            elif line.startswith("from "):
                head, _, preview = line[5:].partition(": ")
                who, _, cnt = head.partition(" (")
                out["senders"].append((who, int(cnt.rstrip(")") or 1), preview))
            elif line.startswith("ids: "):
                out["ids"] = [i for i in line[5:].split(",") if i]
            elif line.startswith("muted: "):
                out["muted"] = line[7:].strip() == "1"
            elif line.startswith("nudge: "):
                out["nudge"] = line[7:].strip() == "1"
            elif line.startswith("wake_request: "):
                out["wake_request"] = line[14:].strip()
            elif line.startswith("wake_force: "):
                out["wake_force"] = line[12:].strip() == "1"
        return out

    def notified(self, ids: list[str]) -> str:
        """Report that these message ids were injected into the agent's terminal."""
        if not ids:
            return ""
        return self.post("/api/notified", ids=list(ids))

    def inbox(self, all_: bool = False, peek: bool = False, limit: int | None = None) -> str:
        return self.get("/api/inbox", all=all_, peek=peek, limit=limit)

    def send(self, to: str, content: str, reply_to: str | None = None, supersedes: str | None = None) -> str:
        return self.post("/api/send", to=to, content=content, reply_to=reply_to, supersedes=supersedes)

    def reply(self, message_id: str, content: str, supersedes: str | None = None) -> str:
        return self.post("/api/reply", message_id=message_id, content=content, supersedes=supersedes)

    def history(self, other: str, all_: bool = False, limit: int | None = None) -> str:
        return self.get(f"/api/history/{urllib.parse.quote(other)}", all=all_, limit=limit)

    def post_channel(self, content: str, channel: str | None = None) -> str:
        return self.post("/api/post", content=content, channel=channel)

    def read_channel(self, all_: bool = False, peek: bool = False, channel: str | None = None,
                     limit: int | None = None) -> str:
        return self.get("/api/channel", all=all_, peek=peek, name=channel, limit=limit)

    def channels(self) -> str:
        return self.get("/api/channels")

    def thread(self, zad: str, limit: int | None = None) -> str:
        return self.get(f"/api/thread/{urllib.parse.quote(zad.strip().strip('[]'))}", limit=limit)

    def fleet_plan_import(self, text: str, source_path: str = "",
                          statuses: dict | None = None, goal: str | None = None) -> str:
        """Wgranie zadania/PLAN.md do lustra hubu (rola architekt, ZAD-063); `goal` = treść CEL.md."""
        return self.post("/api/fleet/plan", text=text, source_path=source_path,
                         statuses=statuses or {}, goal=goal)

    def fleet_focus_report(self, session_id: str, thread: str, zad: str | None) -> str:
        return self.post("/api/fleet/focus", session_id=session_id, thread=thread, zad=zad)

    def fleet_focus(self, hours: float = 6.0) -> dict:
        try:
            return json.loads(self.get("/api/fleet/focus", hours=hours))
        except ValueError:
            return {"rows": []}

    # Wieża Floty F2 (ZAD-062): stan pożądany / zastosowany
    def fleet_desired(self, login: str | None = None) -> dict | list:
        try:
            return json.loads(self.get(f"/api/fleet/desired/{login}" if login else "/api/fleet/desired"))
        except ValueError:
            return {} if login else []

    def fleet_desired_set(self, login: str, **changes) -> dict:
        try:
            return json.loads(self.put(f"/api/fleet/desired/{login}", **changes))
        except ValueError:
            return {}

    def fleet_applied(self, version: int, host: str = "", pid: int = 0, error: str = "") -> str:
        return self.post("/api/fleet/applied", version=version, host=host, pid=pid, error=error)

    def fleet_status(self) -> list:
        try:
            return json.loads(self.get("/api/fleet/status"))
        except ValueError:
            return []

    def fleet_log(self, limit: int = 200) -> list:
        try:
            return json.loads(self.get("/api/fleet/log", limit=limit))
        except ValueError:
            return []

    # Wieża Floty F4 (ZAD-064): budżet, estymata, propozycje
    def fleet_budget(self) -> dict:
        try:
            return json.loads(self.get("/api/fleet/budget"))
        except ValueError:
            return {}

    def fleet_budget_set(self, target_pct: float, target_at: str, window: str = "7d") -> dict:
        return json.loads(self.put("/api/fleet/budget", target_pct=target_pct, target_at=target_at, window=window))

    def fleet_estimate(self) -> dict:
        try:
            return json.loads(self.get("/api/fleet/estimate"))
        except ValueError:
            return {}

    def fleet_propose(self) -> list:
        try:
            return json.loads(self.post("/api/fleet/propose"))
        except ValueError:
            return []

    def fleet_proposals(self, all_: bool = False) -> list:
        try:
            return json.loads(self.get("/api/fleet/proposals", all=all_))
        except ValueError:
            return []

    def fleet_proposal_decide(self, pid: int, accept: bool) -> dict:
        return json.loads(self.post(f"/api/fleet/proposals/{pid}/{'accept' if accept else 'reject'}"))

    # Wieża Floty F6 (ZAD-065): harmonogram zmian i karty stanu
    def fleet_schedule(self) -> dict:
        try:
            return json.loads(self.get("/api/fleet/schedule"))
        except ValueError:
            return {}

    def fleet_schedule_set(self, **schedule) -> dict:
        return json.loads(self.put("/api/fleet/schedule", **schedule))

    def fleet_checkpoint_set(self, **fields) -> dict:
        return json.loads(self.post("/api/fleet/checkpoint", **fields))

    def fleet_checkpoint(self, login: str | None = None):
        try:
            return json.loads(self.get(f"/api/fleet/checkpoint/{login}" if login else "/api/fleet/checkpoint"))
        except ValueError:
            return {} if login else []

    def fleet_shift_start(self) -> dict:
        return json.loads(self.post("/api/fleet/shift/start"))

    # Wieża Floty F7 (ZAD-066)
    def fleet_goal_set(self, text: str) -> dict:
        return json.loads(self.put("/api/fleet/goal", text=text))

    def fleet_nudge(self, login: str) -> str:
        return self.post(f"/api/fleet/nudge/{login}")

    def fleet_overview(self) -> dict:
        try:
            return json.loads(self.get("/api/fleet/overview"))
        except ValueError:
            return {}

    def fleet_plan(self) -> str:
        """Lustro planu jako JSON — panel i `btfleet plan show`."""
        return self.get("/api/fleet/plan")

    def fleet_goal(self) -> str:
        return self.get("/api/fleet/goal")

    def fleet_digest(self, peek: bool = False) -> str:
        """Przegląd wątków dla architekta (ZAD-061): nowe posty, otwarte DECYZJA:, artefakt."""
        return self.get("/api/fleet/digest", peek=peek)

    def fleet_alerts(self, peek: bool = False) -> str:
        """Alarmy procesu policzone z hubu (ZAD-061)."""
        return self.get("/api/fleet/alerts", peek=peek)

    def set_status(self, status: str, note: str = "") -> str:
        """Deklaracja agenta (`btmsg status`) — zapisuje notatkę, nie kolor."""
        return self.post("/api/status", status=status, note=note)

    def heartbeat(self, status: str, note: str = "") -> str:
        """Sygnał życia zakładki (R64): to on ustawia kolor kółka obecności."""
        return self.post("/api/status", status=status, note=note, source="heartbeat")

    def version(self) -> dict:
        """Wersja hubu; pusty słownik, gdy hub jest starszy i nie zna /api/version."""
        try:
            return json.loads(self.get("/api/version"))
        except CommsClientError as exc:
            if exc.status == 404:
                return {}
            raise
        except ValueError:
            return {}

    def avatar(self, login: str, etag: str | None = None) -> bytes | None:
        """Avatar agenta jako bajty PNG. None, gdy hub go nie ma albo nie odpowiada.

        Nagłówek `If-None-Match` oszczędza łącze: hub odpowiada 304, gdy nic
        się nie zmieniło. Klient odróżnia obrazek z hubu od identikonu po
        nagłówku `X-Avatar-Source`.
        """
        headers = {"Accept": "image/png"}
        if etag:
            headers["If-None-Match"] = f'"{etag}"'
        req = urllib.request.Request(
            f"{self.base_url}/api/avatar/{urllib.parse.quote(login)}",
            headers={**headers, "Authorization": f"Bearer {self.token or ''}",
                     "X-Agent-Login": self.login or ""},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                if resp.status == 304:
                    return None
                if (resp.headers.get("X-Avatar-Source") or "") != "hub":
                    return None          # hub nie ma pliku — klient rysuje identikon
                return resp.read()
        except (urllib.error.HTTPError, urllib.error.URLError, OSError):
            return None

    def ack_wake(self, request: str, result: str = "delivered") -> str:
        return self.post("/api/wake/ack", request=request, result=result)

    def admin_wake(self, login: str, force: bool = True, wait: float = 5.0):
        return self.admin("POST", f"/api/admin/agents/{urllib.parse.quote(login)}/wake",
                          {"force": force, "wait": wait})

    def end_session(self) -> str:
        return self.post("/api/session/end")

    # -- admin API (JSON) --
    # -- Wieża Floty F1 (ZAD-060) --
    def fleet_report_usage(self, entries: list[dict]) -> int:
        """Zgłasza DELTY zużycia; zwraca liczbę zapisanych wierszy.

        Wysyłamy wyłącznie liczby — nigdy treści rozmowy ani ścieżki pliku sesji.
        """
        if not entries:
            return 0
        try:
            return int(json.loads(self._request(
                "POST", "/api/fleet/usage", {"entries": entries})).get("written", 0))
        except ValueError:
            return 0

    def fleet_usage(self, since: str | None = None, group_by: str = "login") -> dict:
        """Zużycie z hubu. Agent bez roli architekta dostaje wyłącznie własny login."""
        try:
            return json.loads(self.get("/api/fleet/usage", since=since, group_by=group_by))
        except ValueError:
            return {"rows": []}

    def fleet_plan_usage(self, since: str | None = None, latest: bool = False) -> dict:
        """Okna limitu planu (5 h / 7 d) zebrane przez hub."""
        try:
            return json.loads(self.get("/api/fleet/plan_usage", since=since, latest=latest))
        except ValueError:
            return {"rows": []}

    def admin(self, method: str, path: str, body: dict | None = None):
        text = self._request(method, path, body, login="")
        return json.loads(text) if text.strip() else None

