"""Szerokość dymków w oknie rozmowy (ZAD-043, uwaga użytkownika do ZAD-038).

Na szerokim oknie dymki kończyły się na ok. 520 px (stałe `max_width_chars=60`
i margines 60 px) i zostawiały pustą przestrzeń. Dymek ma zajmować do 70 %
szerokości wątku, nie mniej niż 320 px, tak samo z lewej i z prawej strony.
"""

from __future__ import annotations

import pytest

from bterminal.ui.comms_view import (
    BUBBLE_EDGE_PX,
    BUBBLE_MIN_PX,
    BUBBLE_WIDTH_RATIO,
    bubble_side_margin,
    bubble_width_px,
)


@pytest.mark.parametrize("width", [1280, 1600, 1900])
def test_bubble_takes_the_declared_share_of_the_thread(width):
    assert bubble_width_px(width) == int(width * BUBBLE_WIDTH_RATIO)


@pytest.mark.parametrize("width", [1280, 1600, 1900])
def test_wide_window_leaves_no_dead_space(width):
    """Regresja: przy 1900 px dymek ma być wyraźnie szerszy niż dawne 520 px."""
    assert bubble_width_px(width) > 520


def test_narrow_window_keeps_the_minimum():
    assert bubble_width_px(400) == BUBBLE_MIN_PX


def test_bubble_never_exceeds_the_thread():
    # Okno węższe niż minimum: dymek schodzi do szerokości wątku, nie poza nią.
    assert bubble_width_px(240) == 240


@pytest.mark.parametrize("width", [0, None, "", -5])
def test_unknown_width_falls_back_before_gtk_lays_out(width):
    """Pierwsze dymki powstają, zanim GTK rozłoży widżety — bez sensownej
    szerokości bierzemy wartość zastępczą, nie zero."""
    assert bubble_width_px(width) > BUBBLE_MIN_PX


@pytest.mark.parametrize("width", [1280, 1600, 1900])
def test_margin_is_the_free_space_on_the_other_side(width):
    assert bubble_side_margin(width) == width - bubble_width_px(width)


def test_margin_never_touches_the_edge():
    assert bubble_side_margin(240) == BUBBLE_EDGE_PX


def test_both_sides_get_the_same_ceiling():
    """Lewa i prawa strona liczą się tą samą funkcją — dymek cudzy i własny
    mają ten sam sufit szerokości."""
    from bterminal.ui.comms_view import CommsView

    margin = bubble_side_margin(1600)

    class _Line:
        def __init__(self):
            self.start = self.end = None

        def set_margin_start(self, value):
            self.start = value

        def set_margin_end(self, value):
            self.end = value

    left, right = _Line(), _Line()
    CommsView._apply_bubble_margin_to(left, False, margin)
    CommsView._apply_bubble_margin_to(right, True, margin)
    assert (left.start, left.end) == (BUBBLE_EDGE_PX, margin)
    assert (right.start, right.end) == (margin, BUBBLE_EDGE_PX)


def test_fixed_bubble_width_is_gone_from_the_view():
    """Stałe 60 znaków nie może wrócić — to była przyczyna pustej przestrzeni."""
    from pathlib import Path

    src = (Path(__file__).resolve().parent.parent
           / "bterminal" / "ui" / "comms_view.py").read_text(encoding="utf-8")
    assert "set_max_width_chars(60)" not in src
    assert "set_margin_start(60" not in src
