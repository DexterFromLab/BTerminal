"""BTerminal Comms — inter-agent messaging (hub server, client, identity, notifier).

Layers (GTK-free unless stated):
  db.py        SQLite schema `comms_*` inside the BTerminal context DB, ACL, retention
  server.py    ThreadingHTTPServer bound on the LAN, text/plain API for agents,
               JSON admin API for the operator panel
  client.py    urllib client used by TerminalTab (register at spawn) and the notifier
  identity.py  agent identity stored per AI session (login / role / description / token)
  intro.py     builds the "--- Comms ---" intro-prompt section
  notifier.py  per-tab inbox poller feeding the idle-injection slot (GTK, GLib)

The operator-facing panel lives in bterminal/ui/panels/comms.py and the agent CLI
in tools/btmsg.
"""

DEFAULT_PORT = 7781
DEFAULT_BIND = "0.0.0.0"
OPERATOR_LOGIN = "operator"
DEFAULT_GROUP = "default"
