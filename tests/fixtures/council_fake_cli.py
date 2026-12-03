#!/usr/bin/env python3
"""Fake `codex` and `claude` for the council tests (no network, instant).

Run through a symlink named `codex` or `claude`. Reads the prompt from stdin,
prints JSON events like the real CLI and answers according to the stage.
Every call appends {tool, argv, cwd} to $FAKE_CLI_LOG (one JSON per line).
Models listed in $FAKE_CLI_BROKEN (comma separated) fail.
"""
import json
import os
import sys
import uuid

tool = os.path.basename(sys.argv[0])
argv = sys.argv[1:]
prompt = sys.stdin.read()


def option(name, default=""):
    if name in argv:
        i = argv.index(name)
        if i + 1 < len(argv):
            return argv[i + 1]
    return default


model = option("-m") or option("--model")
with open(os.environ["FAKE_CLI_LOG"], "a", encoding="utf-8") as fh:
    fh.write(json.dumps({"tool": tool, "argv": argv, "cwd": os.getcwd(), "prompt_len": len(prompt)}) + "\n")

if model in [m for m in os.environ.get("FAKE_CLI_BROKEN", "").split(",") if m]:
    if tool == "codex":
        print(json.dumps({"type": "turn.failed", "error": {"message": "fake: broken model"}}), flush=True)
    else:
        print(json.dumps({"type": "result", "is_error": True, "result": "fake: broken model"}), flush=True)
    sys.exit(1)

if "ROUND 1" in prompt:
    answer = f"SUMMARY: assessment by {model}\n\n## Assessment\nGood.\n\n## Proposals\n1. P1 change A"
elif "CROSS-CRITIQUE" in prompt:
    answer = (f"SUMMARY: critique by {model}\nPOSITION: {os.environ.get('FAKE_CLI_POSITION', 'CONVERGED')}"
              "\n\n## Agreement\nA")
elif "RAPPORTEUR" in prompt:
    answer = "# Council report: test\n\nSUMMARY: fake report\n\n## Recommendations\n| No. | P |\n|---|---|\n| 1 | P1 |"
elif "DISSENTING OPINION" in prompt:
    answer = "SUMMARY: fake remarks\nVERDICT: OBJECTIONS\n\n## Objections\n1. B is missing"
else:
    answer = "SUMMARY: prompt not recognised"

if tool == "codex":
    session = argv[-1] if "resume" in argv else str(uuid.uuid4())
    print(json.dumps({"type": "thread.started", "thread_id": session}), flush=True)
    print(json.dumps({"type": "item.started", "item": {"type": "command_execution",
                                                       "command": "/bin/bash -lc 'cat TASK.md'"}}), flush=True)
    print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": answer}}), flush=True)
    print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 1000, "cached_input_tokens": 600,
                                                          "output_tokens": 50, "reasoning_output_tokens": 10}}),
          flush=True)
    out = option("-o")
    if out:
        with open(out, "w", encoding="utf-8") as fh:
            fh.write(answer)
else:
    session = option("--resume") or option("--session-id")
    print(json.dumps({"type": "system", "subtype": "init", "session_id": session}), flush=True)
    print(json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "name": "Read", "input": {"file_path": "TASK.md"}},
        {"type": "text", "text": answer}]}}), flush=True)
    print(json.dumps({"type": "result", "is_error": False, "result": answer, "total_cost_usd": 0.01,
                      "usage": {"input_tokens": 10, "cache_read_input_tokens": 500,
                                "cache_creation_input_tokens": 100, "output_tokens": 40}}), flush=True)
