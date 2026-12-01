"""Agent identity per AI session + registration at tab spawn.

Identity lives in the AI session record (ai_sessions.json):

    "agent_identity": {"login": "backend-dev", "role": "developer",
                       "description": "...", "token": "<issued by hub>"}

Instance-level Comms settings live in options.json under "comms":

    {"mode": "off" | "server" | "client", "bind": "0.0.0.0", "port": 7781,
     "url": "http://hub:7781", "join_token": "..."}

GTK-free. `register_tab()` is the only function with side effects (HTTP +
persisting the issued token); everything else is pure.
"""

from __future__ import annotations

import shlex
import socket
import uuid

from bterminal.comms import DEFAULT_BIND, DEFAULT_PORT
from bterminal.comms.client import CommsClient, CommsClientError

COMMS_OPTION_DEFAULTS = {
    "mode": "off",          # off | server | client
    "bind": DEFAULT_BIND,   # server mode
    "port": DEFAULT_PORT,   # server mode
    "url": "",              # client mode: http://<hub>:7781
    "join_token": "",       # client mode: hub's join token
    "admin_token": "",      # client mode, operator only: remote hub's admin token (Comms panel)
    # R66 (ZAD-038): czcionka okna rozmowy. Pusta rodzina = systemowa
    # bezszeryfowa; rozmiar w punktach (jak Tahoma 8 pt w GG).
    "font": {"family": "", "size": 10},
}

IDENTITY_KEY = "agent_identity"
ENV_LOGIN = "BTERMINAL_AGENT_LOGIN"
ENV_TOKEN = "BTERMINAL_AGENT_TOKEN"
ENV_URL = "BTERMINAL_COMMS_URL"
ENV_SESSION = "BTERMINAL_SESSION_ID"
ENV_ROLE = "BTERMINAL_AGENT_ROLE"


def comms_options(options: dict | None = None) -> dict:
    """Merged Comms options (defaults ← options.json['comms'])."""
    if options is None:
        from bterminal.config import _OPTIONS
        options = _OPTIONS
    raw = options.get("comms") if isinstance(options.get("comms"), dict) else {}
    merged = dict(COMMS_OPTION_DEFAULTS)
    merged.update({k: v for k, v in raw.items() if k in COMMS_OPTION_DEFAULTS})
    try:
        merged["port"] = int(merged["port"])
    except (TypeError, ValueError):
        merged["port"] = DEFAULT_PORT
    font = merged.get("font")
    if not isinstance(font, dict):
        font = {}
    try:
        size = int(font.get("size") or 10)
    except (TypeError, ValueError):
        size = 10
    merged["font"] = {"family": str(font.get("family") or ""), "size": max(6, min(size, 24))}
    return merged


def comms_font_css(options: dict | None = None) -> str:
    """Reguła CSS dla okna rozmowy — rodzina i rozmiar z ustawień."""
    font = comms_options(options)["font"]
    family = font["family"].strip()
    family_css = f'font-family: "{family}", sans-serif; ' if family else "font-family: sans-serif; "
    return (".comms-thread, .comms-thread label, .comms-list, .comms-list label { "
            + family_css + f'font-size: {font["size"]}pt; ' + "}")


def comms_enabled(options: dict | None = None) -> bool:
    return comms_options(options)["mode"] in ("server", "client")


def client_url(options: dict | None = None) -> str:
    """URL tabs of THIS instance should talk to ('' when Comms is off)."""
    o = comms_options(options)
    if o["mode"] == "server":
        return f"http://127.0.0.1:{o['port']}"
    if o["mode"] == "client":
        return (o["url"] or "").rstrip("/")
    return ""


def admin_token(app, options: dict | None = None) -> str:
    """Admin token for the hub this instance talks to: the in-process hub's own
    token in server mode, otherwise the one the operator saved in options."""
    srv = getattr(app, "comms_server", None)
    if srv is not None:
        return srv.admin_token
    return str(comms_options(options).get("admin_token") or "")


def admin_client(app, options: dict | None = None, timeout: float = 5.0):
    """CommsClient authenticated as `operator`, or None when Comms is off /
    no admin token is known (client mode without the hub's token)."""
    url = client_url(options)
    token = admin_token(app, options)
    if not url or not token:
        return None
    from bterminal.comms import OPERATOR_LOGIN
    return CommsClient(url, OPERATOR_LOGIN, token, timeout=timeout)


def get_identity(config: dict | None) -> dict:
    raw = (config or {}).get(IDENTITY_KEY)
    raw = raw if isinstance(raw, dict) else {}
    return {
        "login": (raw.get("login") or "").strip(),
        "role": (raw.get("role") or "").strip() or "agent",
        "description": (raw.get("description") or "").strip(),
        "group": (raw.get("group") or "").strip(),      # hub group at first registration
        "token": raw.get("token") or "",
    }


def has_identity(config: dict | None) -> bool:
    return bool(get_identity(config)["login"])


def new_session_id() -> str:
    return uuid.uuid4().hex


def spawn_env_map(identity: dict, url: str, session_id: str) -> dict:
    """Agent identity as an env dict — one source for both spawn paths.

    Native sessions turn this into bash `export` lines
    (`spawn_env_exports`); container sessions (R63) pass the same pairs
    to `docker run -e`, because a container inherits nothing from the
    BTerminal process.
    """
    if not identity.get("login") or not url:
        return {}
    return {
        ENV_URL: url,
        ENV_LOGIN: identity["login"],
        ENV_ROLE: identity.get("role") or "agent",
        ENV_TOKEN: identity.get("token") or "",
        ENV_SESSION: session_id,
    }


def spawn_env_exports(identity: dict, url: str, session_id: str) -> str:
    """Bash prologue lines exporting the agent identity into the AI CLI's env."""
    env = spawn_env_map(identity, url, session_id)
    if not env:
        return ""
    order = (ENV_URL, ENV_LOGIN, ENV_ROLE, ENV_TOKEN, ENV_SESSION)
    lines = [f"export {key}={shlex.quote(env[key])}" for key in order]
    return "\n".join(lines) + "\n"


def _join_token(app, opts: dict) -> str:
    if opts["mode"] == "server":
        srv = getattr(app, "comms_server", None)
        if srv is not None:
            return srv.join_token
    return opts.get("join_token") or ""


def register_tab(app, tab, options: dict | None = None) -> dict | None:
    """Register the tab's agent on the hub. Returns onboarding data or None.

    Side effects: HTTP POST /api/register; persists a newly issued token
    into the session record via app.claude_manager. Never raises — a hub
    that is down must not block the tab from spawning; the failure reason
    is stored in tab._comms_error for the intro section.
    """
    config = getattr(tab, "ai_config", None) or {}
    identity = get_identity(config)
    opts = comms_options(options)
    url = client_url(options)
    tab._comms_onboarding = None
    tab._comms_error = None
    if not identity["login"] or not url:
        return None
    session_id = getattr(tab, "_comms_session_id", None) or new_session_id()
    tab._comms_session_id = session_id
    client = CommsClient(url, identity["login"], identity["token"] or None, timeout=4.0)
    try:
        fields = client.register(
            _join_token(app, opts), identity["login"], role=identity["role"],
            description=identity["description"], token=identity["token"] or None,
            host=socket.gethostname(), session_id=session_id,
            group=identity.get("group") or None,
        )
        who = client.who()
        try:
            channels = client.channels()
        except CommsClientError:
            channels = ""  # older hub without named channels
    except CommsClientError as exc:
        tab._comms_error = exc.text
        return None
    token = fields.get("token", "")
    if token and token != identity["token"]:
        _persist_token(app, config, token)
    tab._comms_client = client
    onboarding = {
        "url": url,
        "login": identity["login"],
        "role": identity["role"],
        "description": identity["description"],
        "session": fields.get("session", session_id),
        "unread": int(fields.get("unread") or 0),
        "channel_unread": int(fields.get("channel_unread") or 0),
        "who": who.strip(),
        "channels": channels.strip(),
        "created": fields.get("created") == "1",
    }
    tab._comms_onboarding = onboarding
    return onboarding


def _persist_token(app, config: dict, token: str) -> None:
    ident = config.setdefault(IDENTITY_KEY, {})
    if isinstance(ident, dict):
        ident["token"] = token
    manager = getattr(app, "claude_manager", None)
    sid = config.get("id")
    if manager is None or not sid:
        return
    try:
        stored = next((s for s in manager.all() if s.get("id") == sid), None)
        if stored is not None:
            stored_ident = stored.setdefault(IDENTITY_KEY, {})
            if isinstance(stored_ident, dict):
                stored_ident["token"] = token
            manager.save()
    except Exception:
        pass


def end_tab_session(tab) -> None:
    """Best-effort POST /api/session/end in a daemon thread (tab close).
    Also stops the tab's inbox poller."""
    notifier = getattr(tab, "_comms_notifier", None)
    if notifier is not None:
        try:
            notifier.stop()
        except Exception:
            pass
        tab._comms_notifier = None
    client = getattr(tab, "_comms_client", None)
    if client is None:
        return
    import threading

    def _run():
        try:
            client.end_session()
        except CommsClientError:
            pass

    threading.Thread(target=_run, name="comms-end-session", daemon=True).start()


def desired_at_spawn(identity: dict, url: str, timeout: float = 2.0) -> dict:
    """Stan pożądany agenta z hubu przy starcie zakładki (F2) — najlepiej jak się da, nigdy nie blokuje."""
    login, token = (identity or {}).get("login"), (identity or {}).get("token")
    if not login or not token or not url:
        return {}
    try:
        from bterminal.comms.client import CommsClient
        d = CommsClient(url, login, token, timeout=timeout).fleet_desired(login)
        return d if isinstance(d, dict) else {}
    except Exception:                                  # noqa: BLE001 — hub może nie działać
        return {}
