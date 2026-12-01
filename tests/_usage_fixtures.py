"""Syntetyczne logi agentów do testów zużycia (bez danych użytkownika).

Formaty odwzorowane z prawdziwych plików: Claude Code 2.x
(`~/.claude/projects/<klucz>/<sesja>.jsonl` + subagenci), Codex CLI
0.167.2 (`~/.codex/sessions/RRRR/MM/DD/rollout-*.jsonl`) i Copilot CLI
1.0.4x (`~/.copilot/session-state/<id>/events.jsonl` + `workspace.yaml`).
"""
from __future__ import annotations

import json
import re
from pathlib import Path


def write_jsonl(path: Path, events, newline_at_end: bool = True) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "\n".join(json.dumps(e) for e in events)
    path.write_text(text + ("\n" if newline_at_end and events else ""))
    return path


def append_jsonl(path: Path, events) -> Path:
    with open(path, "a", encoding="utf-8") as fh:
        for e in events:
            fh.write(json.dumps(e) + "\n")
    return path


# ─── Claude Code ────────────────────────────────────────────────────────────

def claude_key(project_dir: str) -> str:
    return re.sub(r"[^a-zA-Z0-9-]", "-", project_dir)


def claude_user(cwd: str, ts: str) -> dict:
    return {"type": "user", "timestamp": ts, "cwd": cwd,
            "message": {"role": "user", "content": "zrób coś"}}


def claude_msg(msg_id: str, model: str, inp: int, out: int, *, cache_read=0,
               cache_write=0, ts="2026-12-01T10:00:00.000Z", cwd="/home/u/proj",
               sidechain=False, block="text") -> dict:
    return {
        "type": "assistant", "timestamp": ts, "cwd": cwd, "isSidechain": sidechain,
        "requestId": "req-" + msg_id,
        "message": {
            "id": msg_id, "role": "assistant", "model": model,
            "content": [{"type": block, "text": "…"}],
            "usage": {"input_tokens": inp, "output_tokens": out,
                      "cache_read_input_tokens": cache_read,
                      "cache_creation_input_tokens": cache_write},
        },
    }


def claude_session(home: Path, project_dir: str, sid: str, events,
                   newline_at_end: bool = True) -> Path:
    path = home / ".claude" / "projects" / claude_key(project_dir) / f"{sid}.jsonl"
    return write_jsonl(path, events, newline_at_end)


def claude_subagent(home: Path, project_dir: str, sid: str, agent_id: str,
                    agent_type: str, events) -> Path:
    base = home / ".claude" / "projects" / claude_key(project_dir) / sid / "subagents"
    path = write_jsonl(base / f"agent-{agent_id}.jsonl", events)
    (base / f"agent-{agent_id}.meta.json").write_text(json.dumps(
        {"agentType": agent_type, "description": "test", "spawnDepth": 1}))
    return path


# ─── Codex ──────────────────────────────────────────────────────────────────

def codex_meta(cwd: str, sid: str = "c1", ts="2026-12-01T10:00:00.000Z") -> dict:
    return {"timestamp": ts, "type": "session_meta",
            "payload": {"id": sid, "session_id": sid, "cwd": cwd,
                        "cli_version": "0.167.2"}}


def codex_turn(model: str, ts="2026-12-01T10:00:01.000Z") -> dict:
    return {"timestamp": ts, "type": "turn_context",
            "payload": {"model": model, "cwd": "/x"}}


def codex_tokens(inp: int, cached: int, out: int, *, last_input: int = 0,
                 ts="2026-12-01T10:00:05.000Z", limits=None) -> dict:
    payload = {"type": "token_count", "info": {
        "total_token_usage": {
            "input_tokens": inp, "cached_input_tokens": cached,
            "cache_write_input_tokens": 0, "output_tokens": out,
            "reasoning_output_tokens": 0, "total_tokens": inp + out},
        "last_token_usage": {"input_tokens": last_input,
                             "cached_input_tokens": 0, "output_tokens": 0,
                             "cache_write_input_tokens": 0,
                             "reasoning_output_tokens": 0,
                             "total_tokens": last_input}}}
    if limits is not None:
        payload["rate_limits"] = limits
    return {"timestamp": ts, "type": "event_msg", "payload": payload}


def codex_limits(five_h: float, week: float, reset_5h=1_900_000_000,
                 reset_7d=1_900_500_000) -> dict:
    return {"primary": {"used_percent": five_h, "window_minutes": 300,
                        "resets_at": reset_5h},
            "secondary": {"used_percent": week, "window_minutes": 10080,
                          "resets_at": reset_7d}}


def codex_session(home: Path, name: str, events, day="2026/12/01") -> Path:
    path = home / ".codex" / "sessions" / day / f"rollout-{name}.jsonl"
    return write_jsonl(path, events)


# ─── Copilot ────────────────────────────────────────────────────────────────

def copilot_session(home: Path, sid: str, cwd: str, *, model="gpt-6.1-sol",
                    out_tokens=(100, 200), shutdown=True,
                    start="2026-12-01T09:00:00.000Z",
                    end="2026-12-01T09:30:00.000Z") -> Path:
    base = home / ".copilot" / "session-state" / sid
    base.mkdir(parents=True, exist_ok=True)
    (base / "workspace.yaml").write_text(f"id: {sid}\ncwd: {cwd}\n")
    events = [{"type": "session.start", "timestamp": start,
               "data": {"sessionId": sid, "model": model,
                        "context": {"cwd": cwd}}}]
    for i, n in enumerate(out_tokens):
        events.append({"type": "assistant.message", "timestamp": start,
                       "data": {"messageId": f"m{i}", "outputTokens": n,
                                "model": model}})
    if shutdown:
        events.append({"type": "session.shutdown", "timestamp": end,
                       "data": {"totalPremiumRequests": 3, "currentModel": model,
                                "modelMetrics": {model: {
                                    "usage": {"inputTokens": 5000,
                                              "outputTokens": sum(out_tokens),
                                              "cacheReadTokens": 1000,
                                              "cacheWriteTokens": 0},
                                    "requests": {"count": 2, "cost": 3}}}}})
    return write_jsonl(base / "events.jsonl", events)
