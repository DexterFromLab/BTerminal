"""Council — multi-agent consultation on local AI CLIs (`consult council`).

Every consultant is a separate CLI agent (Codex CLI, Claude Code) running in
its own BTerminal tab inside a dedicated tab group, with its own session that
is resumed between rounds. The moderator (`consult council …`) drives the
rounds through files in the consultation directory and hands the caller a
summary of how the consultation went plus the path of the final report.

The package does not import GTK: it runs in a tab, headless and in tests.
User-facing labels live in `labels.json` (one entry per output language);
prompts are English and ask the agents to answer in the chosen language.
"""
