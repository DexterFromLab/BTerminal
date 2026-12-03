"""Consultant providers: local CLI commands and their JSON event streams.

A provider knows how to
  * build the command for the first turn and for a resumed turn (same session),
  * read the CLI's JSON event stream line by line and turn it into display
    events for the tab,
  * extract the session id, the final answer and the token usage.

Consultants are READ-ONLY: Codex runs in the `read-only` sandbox, Claude Code
gets the Read/Grep/Glob tools only.
"""
from __future__ import annotations

import json
import os
import re
import unicodedata
import uuid
from dataclasses import dataclass, field

CONSULT_CONFIG = os.path.expanduser("~/.config/bterminal/consult.json")

PROVIDERS = ("codex", "claude", "openrouter")
EFFORTS = ("low", "medium", "high", "xhigh", "max")

def _ascii(text: str) -> str:
    # ł/Ł do not decompose under NFKD
    text = text.replace(chr(0x142), "l").replace(chr(0x141), "L")
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")


def _slugify(text: str, limit: int = 40, fallback: str = "x") -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", _ascii(text).lower()).strip("-")
    return slug[:limit].rstrip("-") or fallback


@dataclass(frozen=True)
class Consultant:
    name: str               # shown in the tab and in the report
    provider: str           # codex | claude | openrouter
    model: str              # gpt-6.2-astra, opus, openai/gpt-6.2-astra-pro …
    effort: str = ""        # model_reasoning_effort (codex) or --effort (claude)
    role: str = ""          # optional role description

    @property
    def slug(self) -> str:
        return _slugify(self.name, fallback="consultant")

    def describe(self) -> str:
        extra = f", effort {self.effort}" if self.effort else ""
        return f"{self.name} ({self.provider}: {self.model}{extra})"

    def to_dict(self) -> dict:
        return {"name": self.name, "provider": self.provider, "model": self.model,
                "effort": self.effort, "role": self.role}

    @classmethod
    def from_dict(cls, data: dict) -> "Consultant":
        return cls(name=str(data["name"]), provider=str(data["provider"]), model=str(data["model"]),
                   effort=str(data.get("effort") or ""), role=str(data.get("role") or ""))


def parse_consultant(spec: str) -> Consultant:
    """`Name=provider:model[:effort]` → Consultant.

    OpenRouter model ids contain `/` and may contain `:`, so the effort is
    recognised only as a trailing component from EFFORTS.
    """
    usage = f"consultant “{spec}”: expected Name=provider:model[:effort]"
    if "=" not in spec:
        raise ValueError(usage)
    name, rest = spec.split("=", 1)
    name = name.strip()
    parts = rest.strip().split(":")
    if len(parts) < 2 or not name:
        raise ValueError(usage)
    provider = parts[0].strip().lower()
    effort = ""
    if len(parts) >= 3 and parts[-1].strip().lower() in EFFORTS:
        effort = parts[-1].strip().lower()
        parts = parts[:-1]
    model = ":".join(parts[1:]).strip()
    if provider not in PROVIDERS:
        raise ValueError(f"consultant “{name}”: unknown provider “{provider}” (known: {', '.join(PROVIDERS)})")
    if not model:
        raise ValueError(f"consultant “{name}”: missing model")
    return Consultant(name=name, provider=provider, model=model, effort=effort)


# ─── one turn ───────────────────────────────────────────────────────────────

@dataclass
class TurnResult:
    session: str = ""
    answer: str = ""
    error: str = ""
    usage: dict = field(default_factory=dict)   # tokens_in, tokens_cached, tokens_out, cost_usd


def _openrouter_key() -> str:
    try:
        with open(CONSULT_CONFIG, encoding="utf-8") as fh:
            return str(json.load(fh).get("api_key") or "")
    except (OSError, ValueError):
        return ""


def build_command(c: Consultant, workdir: str, session: str, answer_file: str,
                  images: list[str] | None = None,
                  read_dirs: list[str] | None = None) -> tuple[list[str], dict, str]:
    """(argv, env_changes, session_to_store) for one turn; env value None = unset.

    Empty `session` = first turn. Claude gets an id from us (--session-id);
    Codex announces its id in the `thread.started` event. The prompt is fed
    on stdin, so there is no PROMPT argument (and `-i` — a multi-value
    option — is always last). `read_dirs` are extra readable locations
    (targets of the links in material/).
    """
    env: dict[str, str | None] = {}
    if c.provider in ("codex", "openrouter"):
        common = ["--json", "--skip-git-repo-check", "-o", answer_file]
        if c.model:
            common += ["-m", c.model]
        if c.effort:
            common += ["-c", f'model_reasoning_effort="{c.effort}"']
        if c.provider == "openrouter":
            common += [
                "-c", "model_provider=openrouter",
                "-c", 'model_providers.openrouter.name="OpenRouter"',
                "-c", 'model_providers.openrouter.base_url="https://openrouter.ai/api/v1"',
                "-c", 'model_providers.openrouter.env_key="OPENROUTER_API_KEY"',
                "-c", 'model_providers.openrouter.wire_api="responses"',
            ]
            env["OPENROUTER_API_KEY"] = _openrouter_key()   # env only — argv is visible in ps
        image_args = [arg for image in images or [] for arg in ("-i", image)]
        if not session:
            return ["codex", "exec", "-s", "read-only", "-C", workdir] + common + image_args, env, ""
        # `resume` has no -s/-C: sandbox via -c, directory via the process cwd
        return (["codex", "exec", "resume", "-c", 'sandbox_mode="read-only"'] + common + image_args
                + [session], env, session)
    if c.provider == "claude":
        argv = ["claude", "-p", "--output-format", "stream-json", "--verbose",
                "--model", c.model, "--tools", "Read,Grep,Glob",
                "--allowedTools", "Read,Grep,Glob", "--add-dir", workdir]
        for directory in read_dirs or []:
            argv += ["--add-dir", directory]
        if c.effort:
            argv += ["--effort", c.effort]
        if session:
            argv += ["--resume", session]
            new = session
        else:
            new = str(uuid.uuid4())
            argv += ["--session-id", new]
        # a nested `claude` inside a Claude Code session refuses to start with CLAUDECODE set
        return argv, {"CLAUDECODE": None}, new
    raise ValueError(f"unknown provider {c.provider}")


# ─── event stream ───────────────────────────────────────────────────────────
# Display events are (kind, text): kind ∈ session | command | message | note | error | text.

def _short(text: str, limit: int = 160) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _strip_shell(cmd: str) -> str:
    m = re.match(r"^/bin/(?:ba)?sh -lc '(.*)'$", cmd.strip(), re.S)
    return m.group(1) if m else cmd


class EventReader:
    """Turns CLI JSON lines into display events and collects the turn result."""

    def __init__(self, provider: str):
        self.provider = "codex" if provider == "openrouter" else provider
        self.result = TurnResult()
        self._last_message = ""

    def feed(self, line: str) -> list[tuple[str, str]]:
        line = line.strip()
        if not line:
            return []
        try:
            event = json.loads(line)
        except ValueError:
            return [("text", line)]   # plain CLI output (e.g. a warning) — show as is
        if not isinstance(event, dict):
            return []
        return self._codex(event) if self.provider == "codex" else self._claude(event)

    def _codex(self, event: dict) -> list[tuple[str, str]]:
        kind = event.get("type", "")
        item = event.get("item") or {}
        item_type = item.get("type", "")
        if kind == "thread.started":
            self.result.session = str(event.get("thread_id") or "")
            return [("session", self.result.session)]
        if kind == "item.started" and item_type == "command_execution":
            return [("command", _short(_strip_shell(item.get("command", ""))))]
        if kind == "item.completed":
            if item_type == "agent_message":
                self._last_message = str(item.get("text") or "")
                return [("message", self._last_message)]
            if item_type == "reasoning":
                text = item.get("text") or item.get("summary") or ""
                return [("note", _short(text, 200))] if text else []
            if item_type == "command_execution":
                code = item.get("exit_code")
                return [("note", f"exit {code}")] if code not in (0, None) else []
            if item_type in ("file_change", "web_search", "mcp_tool_call"):
                return [("note", item_type)]
            return []
        if kind == "turn.completed":
            usage = event.get("usage") or {}
            self.result.usage = {
                "tokens_in": int(usage.get("input_tokens") or 0),
                "tokens_cached": int(usage.get("cached_input_tokens") or 0),
                "tokens_out": int(usage.get("output_tokens") or 0) + int(usage.get("reasoning_output_tokens") or 0),
            }
            return []
        if kind in ("turn.failed", "error"):
            err = event.get("error")
            message = err.get("message") if isinstance(err, dict) else event.get("message")
            self.result.error = str(message or event)
            return [("error", _short(self.result.error, 300))]
        return []

    def _claude(self, event: dict) -> list[tuple[str, str]]:
        kind = event.get("type", "")
        if kind == "system" and event.get("subtype") == "init":
            self.result.session = str(event.get("session_id") or self.result.session)
            return [("session", self.result.session)]
        if kind == "assistant":
            out: list[tuple[str, str]] = []
            for part in (event.get("message") or {}).get("content") or []:
                if part.get("type") == "text" and part.get("text"):
                    self._last_message = str(part["text"])
                    out.append(("message", self._last_message))
                elif part.get("type") == "tool_use":
                    args = part.get("input") or {}
                    target = args.get("file_path") or args.get("pattern") or args.get("path") or ""
                    out.append(("command", f"{part.get('name', 'tool')} {_short(target, 140)}".rstrip()))
            return out
        if kind == "result":
            if event.get("is_error"):
                self.result.error = str(event.get("result") or event.get("subtype") or "error")
            elif event.get("result"):
                self._last_message = str(event["result"])
            usage = event.get("usage") or {}
            cached = int(usage.get("cache_read_input_tokens") or 0)
            self.result.usage = {
                "tokens_in": int(usage.get("input_tokens") or 0) + cached
                + int(usage.get("cache_creation_input_tokens") or 0),
                "tokens_cached": cached,
                "tokens_out": int(usage.get("output_tokens") or 0),
            }
            if event.get("total_cost_usd") is not None:
                self.result.usage["cost_usd"] = float(event["total_cost_usd"])
            return [("error", _short(self.result.error, 300))] if self.result.error else []
        return []

    def finish(self, answer_file: str | None = None) -> TurnResult:
        """The answer from Codex's -o file, else the last message of the stream."""
        text = ""
        if answer_file and os.path.isfile(answer_file):
            with open(answer_file, encoding="utf-8", errors="replace") as fh:
                text = fh.read().strip()
        self.result.answer = text or self._last_message.strip()
        return self.result
