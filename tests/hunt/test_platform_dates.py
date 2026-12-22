"""Dates and clocks: the date a text burns, and undo after the Mac's
clock is set back.
"""

import time
from datetime import datetime, timedelta

import pytest
from sketcher.core import Sketch

from swiftcut.core.undo import ChangePropertyCommand, HistoryManager


@pytest.fixture
def at_home(monkeypatch):
    """Moves this process to a time zone."""

    def move(zone):
        monkeypatch.setenv("TZ", zone)
        time.tzset()

    yield move
    monkeypatch.undo()
    time.tzset()


def _date_in_a_text(content="{today()}") -> str | None:
    sketch = Sketch(name="tag")
    corner = sketch.add_point(0, 0)
    box = sketch.registry.add_text_box(
        corner, sketch.add_point(50, 0), sketch.add_point(0, 10), content
    )
    return sketch._resolve_text_content(sketch.registry.get_entity(box))


def test_a_date_stamp_is_the_date_where_the_laser_is(at_home):
    """At any moment one of these two zones is on another day than UTC:
    they are 26 hours apart. In California it is every day from 16:00.
    """
    wrong = []
    for zone in ("HERE+12", "HERE-14"):
        at_home(zone)
        today = time.strftime("%Y-%m-%d")
        if (stamp := _date_in_a_text()) != today:
            wrong.append((zone, stamp, today))

    assert wrong == []


def test_a_time_stamp_is_the_time_where_the_laser_is(at_home):
    at_home("HERE-14")

    stamp = datetime.fromisoformat(_date_in_a_text("{now()}") or "")

    assert stamp.utcoffset() == timedelta(hours=14)
    assert abs(datetime.now().astimezone() - stamp) < timedelta(minutes=1)


class _Shape:
    x = 0.0


@pytest.mark.xfail(strict=True, reason="a negative time counts as recent")
def test_moves_far_apart_stay_apart_when_the_clock_is_set_back(monkeypatch):
    now = [1_790_000_000.0]
    monkeypatch.setattr("swiftcut.core.undo.command.time.time", lambda: now[0])
    history = HistoryManager()
    shape = _Shape()
    history.execute(ChangePropertyCommand(shape, "x", 10.0))
    # A minute later; the clock was three minutes fast and was put right.
    now[0] += 60.0 - 180.0
    history.execute(ChangePropertyCommand(shape, "x", 20.0))

    history.undo()

    assert shape.x == 10.0
