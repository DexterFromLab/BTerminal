"""bterminal.providers.codex — OpenAI Codex CLI provider.

Codex CLI (npm `@openai/codex`, binarka `codex`) to interaktywny agent w
terminalu, tak jak Claude Code i Copilot CLI. Interfejs zweryfikowany na
codex-cli 0.167.2:

    codex [OPTIONS] [PROMPT]                 nowa sesja, PROMPT = pierwsza wiadomość
    codex resume [OPTIONS]                   wybór sesji (picker, filtr po cwd)
    codex resume --last [OPTIONS]            najnowsza sesja w bieżącym katalogu
    -m, --model <MODEL>                      model
    --dangerously-bypass-approvals-and-sandbox   bez pytań o zgodę i bez sandboksa
    --search                                 wyszukiwanie w sieci (narzędzie web_search)

Podkomenda `resume` przyjmuje te same opcje co tryb interaktywny.

Wznawianie NIE dostaje intro promptu: w `codex resume [SESSION_ID] [PROMPT]`
pierwszy argument pozycyjny to identyfikator albo nazwa sesji, więc tekst
intro zostałby potraktowany jak nazwa sesji (ten sam błąd co PRB-001 w
Claude Code, gdzie intro po `--resume` stawało się frazą wyszukiwania).

Log sesji: `~/.codex/sessions/RRRR/MM/DD/rollout-<czas>-<uuid>.jsonl`;
pierwsza linia (`session_meta`) zawiera `cwd`, a zdarzenia `token_count`
niosą skumulowane tokeny i limity planu — parsuje je
`bterminal.ui.stats.codex.CodexStatsReader`.
"""
from __future__ import annotations

import glob
import os
import shutil
from typing import Optional

from bterminal.i18n import N_
from bterminal.providers.base import (
    AIProvider,
    ProviderCapabilities,
    ProviderDisplay,
    SessionStats,
)


class CodexProvider(AIProvider):
    """OpenAI Codex CLI."""

    name = "codex"

    def __init__(self, config: dict):
        self._config = config
        self.display = ProviderDisplay(**config["display"])
        self.capabilities = ProviderCapabilities.from_config(
            config["capabilities"], provider="codex")
        self.pricing = config.get("pricing", {})
        self._argv_spec = config.get("argv", {})
        self._binary_spec = config.get("binary", {})

    # ─── Binary lookup ─────────────────────────────────────────────────────

    def find_binary(self) -> Optional[str]:
        """`codex` z listy ścieżek (z globami nvm), potem z PATH.

        PATH uzupełniamy o ~/.npm-global/bin i ~/.local/bin, bo BTerminal
        uruchomiony z pliku .desktop często ich nie ma.
        """
        for entry in self._binary_spec.get("search_paths", []):
            expanded = os.path.expanduser(entry)
            if "*" in expanded:
                for p in sorted(glob.glob(expanded), reverse=True):
                    if os.path.isfile(p) and os.access(p, os.X_OK):
                        return p
            elif os.path.isfile(expanded) and os.access(expanded, os.X_OK):
                return expanded
        extra = os.pathsep.join([
            os.path.expanduser("~/.npm-global/bin"),
            os.path.expanduser("~/.local/bin"),
        ])
        env_path = os.environ.get("PATH", "") + os.pathsep + extra
        return shutil.which(self.name, path=env_path)

    # ─── argv ──────────────────────────────────────────────────────────────

    def build_argv(self, config: dict, intro_prompt: str) -> list[str]:
        """argv dla spawnu (pierwszy element = ścieżka binarki).

        Kolejność: binarka → (opcjonalnie) `resume [--last]` → opcje →
        intro jako argument pozycyjny (tylko dla nowej sesji).
        """
        binary = self.find_binary()
        if not binary:
            return []

        argv: list[str] = [binary]
        opts = config.get("provider_options") or config

        resuming = False
        if opts.get("resume") and self.capabilities.resume_flag:
            argv.extend(self._argv_spec.get("resume", ["resume"]))
            resuming = True
        elif opts.get("continue") and self.capabilities.continue_flag:
            argv.extend(self._argv_spec.get("continue", ["resume", "--last"]))
            resuming = True

        if opts.get("skip_permissions") and self.capabilities.skip_permissions:
            argv.extend(self._argv_spec.get(
                "yolo", ["--dangerously-bypass-approvals-and-sandbox"]))

        model = opts.get("model")
        if model:
            template = self._argv_spec.get("model", ["-m", "{model}"])
            argv.extend(s.format(model=model) for s in template)

        if opts.get("search"):
            argv.extend(self._argv_spec.get("search", ["--search"]))

        if intro_prompt and self.capabilities.intro_prompt and not resuming:
            argv.append(intro_prompt)

        return argv

    # ─── Session log ───────────────────────────────────────────────────────

    def session_log_glob(self, project_dir: str) -> Optional[str]:
        """Glob wszystkich logów sesji Codexa (dopasowanie do projektu
        po `cwd` z `session_meta` robi CodexStatsReader)."""
        if not self.capabilities.session_log:
            return None
        template = self.capabilities.session_log_path
        if not template:
            return None
        return os.path.expanduser(template)

    def parse_session_stats(self, log_path: str) -> SessionStats:
        """Tokeny z logu sesji — przez wspólny parser czytnika statystyk."""
        from bterminal.ui.stats.codex import parse_codex_log

        parsed = parse_codex_log(log_path)
        tokens = parsed["tokens"]
        return SessionStats(
            input_tokens=tokens.input,
            output_tokens=tokens.output,
            cache_creation_tokens=tokens.cache_write,
            cache_read_tokens=tokens.cache_read,
            cost_usd=0.0,
            response_count=tokens.responses,
            model=tokens.model or None,
        )

    # ─── Dialog schema ─────────────────────────────────────────────────────

    def get_dialog_schema(self) -> list[tuple]:
        """Pola sesji Codexa w AISessionDialog.

        Model zostawiamy CLI (`/model` w trakcie sesji albo
        ~/.codex/config.toml) — z tego samego powodu, dla którego Copilot
        nie ma combo modelu: lista modeli zmienia się szybciej niż BT.
        Bez pola sudo: `supports_sudo` jest wyłączone, bo pod rootem
        Codex nie widzi ~/.codex/auth.json użytkownika.
        """
        return [
            ("resume", "checkbox", N_("Resume — pick a session (codex resume)")),
            ("continue", "checkbox",
             N_("Continue the most recent session (codex resume --last)")),
            ("skip_permissions", "checkbox",
             N_("Bypass approvals and sandbox "
                "(--dangerously-bypass-approvals-and-sandbox)")),
            ("search", "checkbox", N_("Enable web search (--search)")),
        ]


__all__ = ["CodexProvider"]
