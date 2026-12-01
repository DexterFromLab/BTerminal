"""Sklejanie zawiniętego adresu logowania (ZAD-047) — logika czysta.

Terminal łamie długi URL na kilka wierszy; kopiowanie musi oddać go
w całości, bez znaków łamania i bez spacji z zawijania. Sklejanie ma
jedno źródło: `remote_control.join_wrapped_lines`, z którego korzysta
zarówno `find_login_url`, jak i kopiowanie zaznaczenia.
"""
from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from bterminal import remote_control as rc  # noqa: E402

URL = ("https://claude.ai/oauth/authorize?code=true&client_id=9d1c250a-e61b-44d9"
       "-88ed-5944d1962f5e&response_type=code&redirect_uri=https%3A%2F%2Fconsole"
       ".anthropic.com%2Foauth%2Fcode%2Fcallback&scope=org%3Acreate_api_key")


def _wrapped(url: str, width: int) -> list[str]:
    return [url[i:i + width] for i in range(0, len(url), width)]


def test_sklejenie_zwraca_pelny_url_bez_bialych_znakow():
    lines = _wrapped(URL, 80)
    assert len(lines) >= 3
    joined = rc.join_wrapped_text("\n".join(lines))
    assert joined == URL
    assert " " not in joined and "\n" not in joined


def test_sklejenie_zachowuje_kontekst_wokol_adresu():
    screen = "Zaloguj się:\n" + "\n".join(_wrapped(URL, 70)) + "\nCzekam…"
    joined = rc.join_wrapped_text(screen)
    assert joined.splitlines() == ["Zaloguj się:", URL, "Czekam…"]


def test_zwykly_tekst_zostaje_nietkniety():
    text = "pierwsza linia\ndruga linia\ntrzecia"
    assert rc.join_wrapped_text(text) == text


def test_pusty_tekst_nie_wybucha():
    assert rc.join_wrapped_text("") == ""
    assert rc.join_wrapped_text(None) == ""


def test_find_login_url_daje_ten_sam_pelny_adres():
    screen = "$ claude\n" + "\n".join(_wrapped(URL, 64)) + "\n"
    found = rc.find_login_url(screen)
    assert found == URL
    assert found == rc.find_login_url(rc.join_wrapped_text(screen))
