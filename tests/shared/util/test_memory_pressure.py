import pytest

from swiftcut.shared.util import memory_pressure as mp
from swiftcut.shared.util.render_budget import RenderBudget


@pytest.mark.parametrize(
    "available, short, warned, expected",
    [
        (0.50, False, False, False),
        (0.09, False, False, True),  # under LOW: short
        (0.15, False, False, False),  # between: stays fine
        (0.15, True, False, True),  # between: stays short
        (0.21, True, False, False),  # over HIGH: recovered
        (0.50, False, True, True),  # a warning, whatever the level
        (None, False, False, False),  # cannot tell: no cut
        (None, True, False, False),  # cannot tell, warning over
    ],
)
def test_decide(available, short, warned, expected):
    assert mp.decide(available, short, warned) is expected


def test_the_budget_follows_the_level_with_hysteresis(monkeypatch):
    monkeypatch.setattr(mp, "trim_allocator", lambda: None)
    budget = RenderBudget(limit_bytes=256)
    dropped = []
    for k in range(4):
        budget.put(k, 60, lambda k=k: dropped.append(k))
    levels = iter([0.5, 0.05, 0.15, 0.3])
    watch = mp.MemoryPressure(budget=budget, read=lambda: next(levels))

    watch.update()
    assert not watch.short and budget.limit_bytes == 256
    watch.update()
    assert watch.short and budget.limit_bytes == mp.PRESSURE_LIMIT_BYTES
    watch.update()  # between the thresholds: still short
    assert watch.short
    watch.update()
    assert not watch.short and budget.limit_bytes == 256


def test_a_warning_cuts_the_budget_until_it_expires(monkeypatch):
    monkeypatch.setattr(mp, "trim_allocator", lambda: None)
    now = [1000.0]
    monkeypatch.setattr(mp.time, "monotonic", lambda: now[0])
    budget = RenderBudget(limit_bytes=256 * 1024 * 1024)
    watch = mp.MemoryPressure(budget=budget, read=lambda: 0.5)

    watch._on_warning(None, "low")
    assert watch.short
    now[0] += mp.WARNING_HOLD_S + 1
    watch.update()
    assert not watch.short
    assert budget.limit_bytes == 256 * 1024 * 1024


def test_the_level_is_read_on_this_system():
    level = mp.available_fraction()
    assert level is None or 0.0 <= level <= 1.0


def test_a_cgroup_limit_counts_what_is_left_of_it(tmp_path):
    (tmp_path / "memory.max").write_text("1000\n")
    (tmp_path / "memory.current").write_text("900\n")
    (tmp_path / "memory.stat").write_text("anon 700\ninactive_file 100\n")
    # 900 charged, 100 of it page cache the kernel can drop: 800 used.
    assert mp.cgroup_fraction(tmp_path) == pytest.approx(0.2)


def test_no_cgroup_limit_is_no_answer(tmp_path):
    (tmp_path / "memory.max").write_text("max\n")
    assert mp.cgroup_fraction(tmp_path) is None
    assert mp.cgroup_fraction(tmp_path / "missing") is None
