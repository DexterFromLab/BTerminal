"""Output-language labels (tab titles, progress, summary, report frame)."""
from __future__ import annotations

import json
import os

_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "labels.json")
DEFAULT_LANG = "en"


def _all() -> dict:
    with open(_FILE, encoding="utf-8") as fh:
        return json.load(fh)


def languages() -> list[str]:
    return sorted(_all())


def resolve_lang(requested: str = "") -> str:
    """Explicit choice, else the locale ($LC_ALL/$LC_MESSAGES/$LANG), else English."""
    known = _all()
    for candidate in (requested, os.environ.get("LC_ALL", ""), os.environ.get("LC_MESSAGES", ""),
                      os.environ.get("LANG", "")):
        code = (candidate or "").split(".")[0].split("_")[0].lower()
        if code in known:
            return code
    return DEFAULT_LANG


class Labels:
    """`L["key"]` or `L("key", name=…)`; a missing key falls back to English."""

    def __init__(self, lang: str):
        data = _all()
        self.lang = lang if lang in data else DEFAULT_LANG
        self._base = data[DEFAULT_LANG]
        self._own = data[self.lang]

    def __getitem__(self, key: str) -> str:
        return self._own.get(key, self._base[key])

    def __call__(self, key: str, **values) -> str:
        return self[key].format(**values)
