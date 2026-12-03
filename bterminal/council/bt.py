"""BTerminal tab client (remote control on the loopback interface).

Uses the tab-group routes of `remote_routes.py`:
  GET /api/groups, POST /api/groups/<group>/tabs,
  POST /api/tabs/id/<tab_id>/title, POST /api/groups/<group>/show.
When remote control is disabled, BTerminal is not running or does not know
the group routes (older version), `connect()` returns (None, reason) and the
council runs headless.

Address and token: the `remote_control` section of
`~/.config/bterminal/options.json` and the token file (default
`~/.config/bterminal/remote_token`). For tests: BT_COUNCIL_URL and
BT_COUNCIL_TOKEN_FILE.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request

CONFIG_DIR = os.path.expanduser("~/.config/bterminal")
DEFAULT_PORT = 7790
TIMEOUT_S = 5


class BTError(RuntimeError):
    pass


def _options() -> dict:
    try:
        with open(os.path.join(CONFIG_DIR, "options.json"), encoding="utf-8") as fh:
            section = json.load(fh).get("remote_control")
        return section if isinstance(section, dict) else {}
    except (OSError, ValueError, AttributeError):
        return {}


def _address_and_token() -> tuple[str, str, str]:
    """(url, token, reason_when_unavailable)."""
    opts = _options()
    url = os.environ.get("BT_COUNCIL_URL", "").strip()
    if not url:
        if not opts.get("enabled"):
            return "", "", "BTerminal remote control is disabled (options.json → remote_control.enabled)"
        try:
            port = int(opts.get("port") or DEFAULT_PORT)
        except (TypeError, ValueError):
            port = DEFAULT_PORT
        url = f"http://127.0.0.1:{port}"
    token_file = (os.environ.get("BT_COUNCIL_TOKEN_FILE", "").strip()
                  or os.path.expanduser(str(opts.get("token_file") or "").strip())
                  or os.path.join(CONFIG_DIR, "remote_token"))
    try:
        with open(token_file, encoding="utf-8") as fh:
            token = fh.read().strip()
    except OSError:
        return url, "", f"no remote-control token file ({token_file})"
    return url.rstrip("/"), token, ""


class BTClient:
    def __init__(self, url: str, token: str):
        self.url, self._token = url, token

    def _request(self, method: str, path: str, data: dict | None = None):
        body = json.dumps(data).encode() if data is not None else None
        req = urllib.request.Request(
            self.url + path, data=body, method=method,
            headers={"Authorization": f"Bearer {self._token}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
                text = resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            try:
                detail = e.read().decode("utf-8", "replace")[:300]
            except OSError:
                detail = ""
            raise BTError(f"BTerminal {method} {path}: HTTP {e.code} {detail}".strip()) from None
        except (urllib.error.URLError, OSError) as e:
            raise BTError(f"BTerminal unreachable ({self.url}): {getattr(e, 'reason', e)}") from None
        try:
            return json.loads(text) if text.strip() else {}
        except ValueError:
            raise BTError(f"BTerminal {method} {path}: the response is not JSON") from None

    @staticmethod
    def _q(value: str) -> str:
        return urllib.parse.quote(value, safe="")

    def groups(self) -> list[dict]:
        return self._request("GET", "/api/groups")

    def group_tabs(self, group: str) -> list[dict]:
        return self._request("GET", f"/api/groups/{self._q(group)}/tabs")

    def open_tab(self, group: str, title: str, argv: list[str], cwd: str,
                 env: dict | None = None, focus: bool = False) -> dict:
        data = {"title": title, "argv": argv, "cwd": cwd, "focus": bool(focus)}
        if env:
            data["env"] = env
        return self._request("POST", f"/api/groups/{self._q(group)}/tabs", data)

    def set_title(self, tab_id: str, title: str) -> None:
        self._request("POST", f"/api/tabs/id/{self._q(tab_id)}/title", {"title": title})

    def show_group(self, group: str) -> None:
        self._request("POST", f"/api/groups/{self._q(group)}/show", {})


def connect() -> tuple[BTClient | None, str]:
    """(client, "") when BTerminal accepts group tabs, otherwise (None, reason)."""
    url, token, reason = _address_and_token()
    if reason:
        return None, reason
    client = BTClient(url, token)
    try:
        client.groups()
    except BTError as e:
        if "HTTP 404" in str(e):
            return None, "the installed BTerminal has no tab groups (no /api/groups)"
        return None, str(e)
    return client, ""
