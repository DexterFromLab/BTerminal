"""Builds the "--- Comms ---" section of the AI intro prompt.

Pure function over the onboarding dict produced by identity.register_tab().
Mirrors the layout of the other tool sections in helpers._tools_help() so the
agent meets Comms the same way it meets consult / tasks / memory_wizard.
"""

from __future__ import annotations

COMMANDS_HELP = """\
  btmsg who                          list agents you may write to (login, role, group, status)
  btmsg send <login> "text"          direct message
  btmsg inbox [--all]                unread (or all) messages to you
  btmsg reply <ID|latest> "text"     reply to a message (IDs are the 8-char [brackets])
  btmsg history <login> [--all]      conversation with an agent (default: this session only)
  btmsg channels                     named channels you can read ([rw] = you may post, [wake])
  btmsg post #channel "[ZAD-nnn] …"  post on a named channel — every post carries its task tag
  btmsg read #channel [--all]        a named channel since your last read
  btmsg thread ZAD-nnn               everything tagged [ZAD-nnn] that you may see
  btmsg post "text" / btmsg read     your group's own channel
  btmsg status busy|free "note"      status shown to others in `btmsg who`
  btmsg unread                       counters + one-line previews"""

#: Ostatnia linia każdej koperty [COMMS].
REPLY_HINT = ('Odpowiedz przez: btmsg reply <ID> "…" — tekst wpisany w konsoli '
              "nie dociera do nikogo.")

RULES = """\
Rules: when you see [COMMS] in the terminal, run `btmsg inbox` before continuing.
Reply with `btmsg reply`, not a fresh `send`. To retract or correct something you
already sent, resend with `--supersedes <ID>` — the old message is voided for the
recipient and marked [SUPERSEDED]; never rely on a plain follow-up to override it.
Named channels: one thread per task — put [ZAD-nnn] in every post and DM about
that task, and mention an agent with @login when you need them to act.
Do not message the operator unless you are blocked or asked to report.
A reply typed into the console reaches nobody — answer with `btmsg reply`/`send`/`post`.
After every finished stage of a task (plan before code, PR opened, fix pushed, blocker,
empty queue) report twice: post on the task channel with the [ZAD-nnn] tag and an
@mention of the coordinator, and a direct message to them — the coordinator is not
woken by channels."""


def build_comms_section(onboarding: dict | None, error: str | None = None,
                        identity: dict | None = None) -> str:
    """Return the section text ('' when Comms is not configured for this tab)."""
    if onboarding is None:
        if error and identity and identity.get("login"):
            return (
                "--- Comms ---\n"
                f"You are agent \"{identity['login']}\" but the Comms hub could not be reached "
                f"({error}). Messaging is unavailable in this session; `btmsg` commands will "
                "fail until the hub is back. Do not retry in a loop."
            )
        return ""
    o = onboarding
    lines = ["--- Comms ---"]
    lines.append(f"You are agent \"{o['login']}\" (role: {o['role']}).")
    if o.get("description"):
        lines.append(f"Description: {o['description']}")
    lines.append(f"Hub: {o['url']} · session: {o['session'][:8]}… · unread: {o['unread']}"
                 + (f" · channel unread: {o['channel_unread']}" if o.get("channel_unread") else ""))
    lines.append("")
    who = (o.get("who") or "").strip()
    if who and not who.startswith("No agents"):
        lines.append("Agents you can message:")
        lines.extend("  " + l for l in who.splitlines())
    else:
        lines.append("No other agents are reachable for you right now (ACL or nobody online).")
    chans = (o.get("channels") or "").strip()
    if chans and not chans.startswith("No named"):
        lines.append("")
        lines.append("Named channels ([rw] = you may post, [wake] = new posts wake you):")
        lines.extend("  " + l for l in chans.splitlines())
    lines.append("")
    lines.append(COMMANDS_HELP)
    lines.append("")
    lines.append(RULES)
    if o.get("unread"):
        lines.append("")
        lines.append(f"You have {o['unread']} unread message(s): run `btmsg inbox` first.")
    return "\n".join(lines)


def build_notification(unread: dict, login: str) -> str:
    """Short [COMMS] line injected into the terminal on idle."""
    dm = unread.get("dm", 0)
    ch = unread.get("channel", 0)
    parts = []
    if dm:
        senders = unread.get("senders") or []
        preview = "; ".join(f"{who} ({cnt}) \"{prev[:80]}\"" for who, cnt, prev in senders[:3])
        parts.append(f"{dm} new message(s)" + (f": {preview}" if preview else ""))
    if ch:
        parts.append(f"{ch} new on your group channel")
    wake = unread.get("wake") or {}
    mentions = unread.get("mentions") or []
    cmds = []
    if dm:
        cmds.append("btmsg inbox")
    if ch:
        cmds.append("btmsg read")
    for name, cnt in wake.items():
        if cnt:
            parts.append(f"{cnt} new on #{name}")
            cmds.append(f"btmsg read #{name}")
    for chan, who, prev in mentions[:3]:
        parts.append(f"@mention by {who} on #{chan} \"{prev[:80]}\"")
        cmd = f"btmsg read #{chan}"
        if cmd not in cmds:
            cmds.append(cmd)
    if not parts:
        return ""
    # R64 (ZAD-037, PRB-001): koperta kończy się instrukcją odpowiedzi.
    # Agenci odpisywali w konsoli, gdzie nikt tego nie czyta.
    return (f"[COMMS] {login}: " + " · ".join(parts) + ". Run: " + " && ".join(cmds)
            + ". " + REPLY_HINT)
