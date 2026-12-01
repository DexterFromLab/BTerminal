"""btfleetd — odbiornik floty na maszynie bez GTK (Wieża Floty F6, ZAD-065).

Na bt1/bt2/bt4 BTerminal to aplikacja GTK uruchamiana ręcznie; „jeden przycisk” z panelu nie dotrze
do maszyny, na której nie działa odbiornik. btfleetd to lekka usługa systemd: trzyma sesje agentów
w `tmux`, melduje heartbeat do hubu, stosuje stan pożądany (effort, pauza), reaguje na fazy zmiany
(warn/checkpoint/compact/off) i przy starcie zmiany wznawia sesję z `--resume <id>` z karty stanu.

Skład: czyste funkcje (budowanie poleceń, wybór sesji) + klasa `Daemon` z wstrzykiwanym wykonawcą
poleceń, żeby test nie potrzebował tmuksa ani hubu.

Konfiguracja: `~/.config/bterminal/fleetd.json`:
  {"url": "http://192.168.0.67:7781", "interval": 30,
   "sessions": [{"login": "programista", "token": "…", "role": "programista", "project_dir": "/home/agent/operaty",
                 "model": "claude-sonnet-5", "skip_permissions": true}]}
Brak pliku = sesje z `~/.config/bterminal/ai_sessions.json` (wpisy z `agent_identity.login`).
"""
from __future__ import annotations

import json
import os
import re
import shlex
import socket
import subprocess
import time
from pathlib import Path

from bterminal.comms import fleet, fleet_control, focus, intro as intro_mod
from bterminal.comms.client import CommsClient, CommsClientError

ADMIN_TOKEN_FILE = os.path.expanduser("~/.config/bterminal/comms_admin_token")
REPEAT_AFTER_SEC = 600.0

CONFIG_PATH = os.path.expanduser("~/.config/bterminal/fleetd.json")
SESSIONS_PATH = os.path.expanduser("~/.config/bterminal/ai_sessions.json")
TMUX_PREFIX = "bt-"


def tmux_name(login: str) -> str:
    return TMUX_PREFIX + re.sub(r"[^A-Za-z0-9_-]", "-", login)[:40]


def sanitize_cwd(project_dir: str) -> str:
    return re.sub(r"[^a-zA-Z0-9-]", "-", project_dir.rstrip("/"))


def newest_jsonl(project_dir: str, projects_dir: str | None = None) -> tuple[str, str]:
    """(id sesji CLI, ścieżka) — najnowszy JSONL katalogu projektu; ('', '') gdy brak."""
    base = Path(projects_dir or os.path.expanduser("~/.claude/projects")) / sanitize_cwd(project_dir)
    pliki = sorted(base.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True) if base.is_dir() else []
    return (pliki[0].stem, str(pliki[0])) if pliki else ("", "")


def claude_argv(session: dict, desired: dict | None, resume_id: str = "", binary: str = "claude",
                intro: str = "") -> list[str]:
    """argv sesji agenta: model, effort z hubu, hooki fokusu, `--resume <id>` z karty stanu, intro (rola + Comms)."""
    argv = [binary]
    if resume_id:
        argv += ["--resume", resume_id]
    if session.get("skip_permissions", True):
        argv.append("--dangerously-skip-permissions")
    model = (desired or {}).get("model") or session.get("model")
    if model:
        argv += ["--model", str(model)]
    argv += fleet_control.effort_argv(desired)
    argv += ["--settings", focus.hook_settings_json()]
    if intro and not resume_id:
        argv.append(intro)          # jak w zakładce GTK: intro jako pozycyjny prompt; przy --resume kontekst już jest
    return argv


def env_exports(session: dict, url: str, session_id: str) -> str:
    from bterminal.comms import identity
    ident = {"login": session["login"], "role": session.get("role") or "agent", "token": session.get("token") or ""}
    return identity.spawn_env_exports(ident, url, session_id)


def build_intro(session: dict, onboarding: dict | None, error: str | None = None) -> str:
    """Prompt startowy jak w zakładce GTK: prompt roli z `ai_sessions.json` + sekcja Comms (peer list, unread)."""
    ident = {"login": session.get("login"), "role": session.get("role") or "agent",
             "description": session.get("description") or ""}
    czesci = [str(session.get("prompt") or "").strip(),
              intro_mod.build_comms_section(onboarding, error=error, identity=ident).strip()]
    return "\n\n".join(c for c in czesci if c)


def tmux_start_cmd(session: dict, url: str, session_id: str, desired: dict | None, resume_id: str = "",
                   binary: str = "claude", intro: str = "") -> list[str]:
    """`tmux new-session -d -s bt-<login> -c <project_dir> bash -c '<exports>; exec claude …'`."""
    cmd = env_exports(session, url, session_id) + "\nexec " + " ".join(shlex.quote(a) for a in claude_argv(session, desired, resume_id, binary, intro))
    return ["tmux", "new-session", "-d", "-s", tmux_name(session["login"]), "-c", session.get("project_dir") or os.getcwd(),
            "bash", "-c", cmd]


def load_sessions(config_path: str = CONFIG_PATH, sessions_path: str = SESSIONS_PATH) -> tuple[str, float, list[dict]]:
    """(url, interval, sesje) z fleetd.json albo z ai_sessions.json (wpisy z tożsamością agenta)."""
    url, interval, sessions = os.environ.get("BTERMINAL_COMMS_URL", ""), 30.0, []
    if not url:
        try:
            from bterminal.comms.identity import client_url    # tryb server → http://127.0.0.1:<port>
            url = client_url() or ""
        except Exception:                                  # noqa: BLE001
            url = ""
    try:
        cfg = json.loads(Path(config_path).read_text(encoding="utf-8"))
        url = cfg.get("url") or url
        interval = float(cfg.get("interval") or 30)
        sessions = [s for s in cfg.get("sessions") or [] if s.get("login")]
    except (OSError, ValueError):
        pass
    if not sessions:
        try:
            for e in json.loads(Path(sessions_path).read_text(encoding="utf-8")):
                ident = e.get("agent_identity") or {}
                if ident.get("login") and ident.get("token"):
                    opts = e.get("provider_options") or {}
                    sessions.append({"login": ident["login"], "token": ident["token"], "role": ident.get("role") or "agent",
                                     "description": ident.get("description") or "", "prompt": e.get("prompt") or "",
                                     "project_dir": e.get("project_dir") or os.getcwd(), "model": opts.get("model") or e.get("model"),
                                     "skip_permissions": bool(opts.get("skip_permissions", True))})
        except (OSError, ValueError):
            pass
    return url, interval, sessions


class Daemon:
    """Pętla odbiornika; `run` = wykonawca poleceń (podmieniany w testach)."""

    def __init__(self, url: str, sessions: list[dict], run=None, binary: str = "claude", log=print):
        self.url = url
        self.sessions = sessions
        self.run = run or self._run
        self.binary = binary
        self.log = log
        self.state: dict[str, dict] = {s["login"]: {"desired": None, "phase": None, "session_id": _sid(),
                                                     "fp": None, "notified_at": 0.0} for s in sessions}
        self.host = socket.gethostname()
        self.join_token = os.environ.get("BTERMINAL_JOIN_TOKEN", "")
        if not self.join_token:
            try:
                self.join_token = open(ADMIN_TOKEN_FILE, encoding="utf-8").read().strip()   # maszyna hubu: token admina
            except OSError:
                self.join_token = ""

    @staticmethod
    def _run(argv: list[str]) -> tuple[int, str]:
        try:
            r = subprocess.run(argv, capture_output=True, text=True, timeout=30)
            return r.returncode, (r.stdout + r.stderr)
        except (OSError, subprocess.SubprocessError) as exc:
            return 1, str(exc)

    def _client(self, s: dict) -> CommsClient:
        return CommsClient(self.url, s["login"], s.get("token") or "", timeout=5.0)

    def running(self, login: str) -> bool:
        return self.run(["tmux", "has-session", "-t", tmux_name(login)])[0] == 0

    def send_keys(self, login: str, text: str, enter: bool = True) -> None:
        """Wpis do sesji tmux. `Escape` idzie osobno i z przerwą — sklejone z `[F…` dałoby sekwencję CSI
        (klawisz End), a nie Esc + tekst (zmierzone na bt1 2026-09-08). Polecenia `/effort` i `/model`
        otwierają w Claude Code okno potwierdzenia — drugi Enter wybiera „Yes”."""
        if text == "Escape":
            self.run(["tmux", "send-keys", "-t", tmux_name(login), "Escape"])
            time.sleep(0.4)
            return
        argv = ["tmux", "send-keys", "-t", tmux_name(login), "-l", text]
        self.run(argv)
        if enter:
            self.run(["tmux", "send-keys", "-t", tmux_name(login), "Enter"])
            if text.startswith(("/effort", "/model")):
                time.sleep(1.5)
                self.run(["tmux", "send-keys", "-t", tmux_name(login), "Enter"])

    def register(self, s: dict, c: CommsClient) -> tuple[dict | None, str | None]:
        """Rejestracja sesji na hubie (jak `register_tab`): onboarding do intro albo tekst błędu."""
        st = self.state[s["login"]]
        try:
            fields = c.register(self.join_token, s["login"], role=s.get("role") or "agent",
                                description=s.get("description") or "", token=s.get("token") or None,
                                host=self.host, session_id=st["session_id"])
            who = c.who()
            try:
                channels = c.channels()
            except CommsClientError:
                channels = ""
        except CommsClientError as exc:
            return None, exc.text
        if fields.get("token") and fields["token"] != s.get("token"):
            s["token"] = fields["token"]
        return {"url": self.url, "login": s["login"], "role": s.get("role") or "agent",
                "description": s.get("description") or "", "session": fields.get("session", st["session_id"]),
                "unread": int(fields.get("unread") or 0), "channel_unread": int(fields.get("channel_unread") or 0),
                "who": (who or "").strip(), "channels": (channels or "").strip(),
                "created": fields.get("created") == "1"}, None

    def start(self, s: dict, desired: dict | None, resume_id: str = "", c: CommsClient | None = None) -> bool:
        st = self.state[s["login"]]
        onboarding, err = self.register(s, c or self._client(s))
        intro = build_intro(s, onboarding, err)
        code, out = self.run(tmux_start_cmd(s, self.url, st["session_id"], desired, resume_id, self.binary, intro))
        self.log(f"[btfleetd] start {s['login']} resume={resume_id or '-'} -> {code} {out.strip()[:120]}")
        return code == 0

    def stop(self, s: dict) -> None:
        self.run(["tmux", "kill-session", "-t", tmux_name(s["login"])])

    def checkpoint(self, s: dict, c: CommsClient) -> None:
        sid, path = newest_jsonl(s.get("project_dir") or os.getcwd())
        try:
            c.fleet_checkpoint_set(host=self.host, cwd=s.get("project_dir") or "", claude_session_id=sid, jsonl_path=path,
                                   status="saved")
        except CommsClientError as exc:
            self.log(f"[btfleetd] checkpoint {s['login']}: {exc.text}")

    def tick_session(self, s: dict) -> None:
        login = s["login"]
        st = self.state[login]
        c = self._client(s)
        try:
            desired = c.fleet_desired(login)
        except CommsClientError as exc:
            self.log(f"[btfleetd] {login}: hub {exc.text}")
            return
        if not isinstance(desired, dict):
            return
        alive = self.running(login)
        try:
            c.heartbeat("free" if alive else "offline", note="btfleetd")
        except CommsClientError:
            pass
        phase = desired.get("phase") or "work"
        enabled = int(desired.get("enabled", 1))
        # start / wznowienie: w fazie pracy, włączony, a sesji nie ma
        if not alive and phase in ("work", "warn") and enabled:
            if self.start(s, desired, desired.get("resume_id") or "", c):
                st["desired"] = desired
                st["phase"] = phase
                try:
                    c.fleet_applied(int(desired.get("version") or 0), host=self.host, pid=0)
                except CommsClientError:
                    pass
            return
        acts = fleet_control.plan_actions(st["desired"], desired)
        acts += fleet_control.plan_phase_actions(st["phase"], phase, desired.get("phase_end_at"), desired.get("card"))
        st["desired"], st["phase"] = desired, phase
        error = ""
        for a in acts:
            try:
                if a["type"] == "pause":
                    self.send_keys(login, "Escape", enter=False)
                    time.sleep(0.6)
                elif a["type"] == "resume":
                    pass
                elif a["type"] == "checkpoint":
                    self.checkpoint(s, c)
                elif a["type"] == "inject":
                    if alive:
                        self.send_keys(login, a["text"])
            except Exception as exc:                      # noqa: BLE001
                error = f"{type(exc).__name__}: {exc}"
        if alive:
            self.report_usage(s, c)
        if alive and not fleet_control_paused(desired):
            self.notify_unread(s, c)
        if phase == "off" and alive:
            time.sleep(2)
            self.stop(s)
        if acts:
            try:
                c.fleet_applied(int(desired.get("version") or 0), host=self.host, pid=0, error=error)
            except CommsClientError:
                pass

    def report_usage(self, s: dict, c: CommsClient) -> None:
        """Delta zużycia tokenów sesji (jak notifier zakładki): najnowszy JSONL projektu → parse_session_stats → hub."""
        login = s["login"]
        sid, path = newest_jsonl(s.get("project_dir") or os.getcwd())
        if not path:
            return
        try:
            from bterminal.providers import get_registry
            stats = get_registry().get("claude").parse_session_stats(path)
        except Exception:                                  # noqa: BLE001 — pomiar nie kładzie usługi
            return
        sample = {"session_id": sid, "model": getattr(stats, "model", None) or "",
                  "in_tok": int(getattr(stats, "input_tokens", 0) or 0), "out_tok": int(getattr(stats, "output_tokens", 0) or 0),
                  "cache_r": int(getattr(stats, "cache_read_tokens", 0) or 0), "cache_w": int(getattr(stats, "cache_creation_tokens", 0) or 0),
                  "cost_usd": float(getattr(stats, "cost_usd", 0.0) or 0.0)}
        state_path = fleet.state_path(login)
        state = fleet.load_state(state_path)
        delta = fleet.usage_delta(state.get(sid), sample)
        if fleet.is_empty(delta):
            fleet.save_state(state_path, {sid: sample})
            return
        try:
            c.fleet_report_usage([{"session_id": sid, "host": self.host, "model": sample["model"], **delta}])
            fleet.save_state(state_path, {sid: sample})
        except CommsClientError:
            pass

    def notify_unread(self, s: dict, c: CommsClient) -> None:
        """Koperta [COMMS] jak z notifiera zakładki: przy nowych DM/kanałach/wzmiankach, nie częściej niż co 10 min tę samą."""
        st = self.state[s["login"]]
        try:
            data = c.unread()
        except CommsClientError:
            return
        if not isinstance(data, dict):
            return
        dm, ch = int(data.get("dm") or 0), int(data.get("channel") or 0)
        wake = {k: v for k, v in (data.get("wake") or {}).items() if v}
        mentions = tuple((x[0], x[1], x[2]) for x in (data.get("mentions") or []) if len(x) >= 3)
        if not dm and not ch and not wake and not mentions:
            st["fp"] = None
            return
        if data.get("muted"):
            return
        fp = (dm, ch, tuple((w[0], w[1]) for w in data.get("senders", []) if len(w) >= 2), tuple(sorted(wake.items())), mentions)
        now = time.time()
        if fp == st["fp"] and (now - st["notified_at"]) < REPEAT_AFTER_SEC and not data.get("nudge"):
            return
        text = intro_mod.build_notification(data, s["login"])
        if not text:
            return
        st["fp"], st["notified_at"] = fp, now
        self.send_keys(s["login"], text)
        try:
            ids = list(data.get("ids") or [])
            if ids:
                c.post("/api/notified", ids=ids)
            if data.get("wake_request"):
                c.post("/api/wake/ack", request=data["wake_request"], result="delivered")
        except CommsClientError:
            pass

    def tick(self) -> None:
        for s in self.sessions:
            try:
                self.tick_session(s)
            except Exception as exc:                      # noqa: BLE001 — jedna sesja nie kładzie usługi
                self.log(f"[btfleetd] {s.get('login')}: {type(exc).__name__}: {exc}")

    def loop(self, interval: float = 30.0, once: bool = False) -> None:
        while True:
            self.tick()
            if once:
                return
            time.sleep(max(5.0, interval))


def fleet_control_paused(desired: dict | None) -> bool:
    return bool(desired) and not int(desired.get("enabled", 1))


def _sid() -> str:
    import uuid
    return uuid.uuid4().hex
