import threading

from swiftcut.shared.util.render_budget import RenderBudget


def _dropper(log, key):
    return lambda: log.append(key)


def test_put_over_the_limit_drops_the_least_recently_used():
    budget = RenderBudget(limit_bytes=100)
    dropped = []
    for key in ("a", "b", "c"):
        budget.put(key, 40, _dropper(dropped, key))
    assert dropped == ["a"]
    assert budget.total_bytes == 80
    assert "a" not in budget and "b" in budget and "c" in budget


def test_touch_keeps_an_entry_that_is_drawn():
    budget = RenderBudget(limit_bytes=100)
    dropped = []
    budget.put("a", 40, _dropper(dropped, "a"))
    budget.put("b", 40, _dropper(dropped, "b"))
    budget.touch("a")
    budget.put("c", 40, _dropper(dropped, "c"))
    assert dropped == ["b"]


def test_touch_many_keeps_the_entries_drawn_and_skips_unknown_keys():
    budget = RenderBudget(limit_bytes=100)
    dropped = []
    for key in "abc":
        budget.put(key, 30, _dropper(dropped, key))
    budget.touch_many(["a", "gone", "b"])
    budget.put("d", 30, _dropper(dropped, "d"))
    assert dropped == ["c"]


def test_the_entry_put_is_never_dropped_by_its_own_put():
    budget = RenderBudget(limit_bytes=100)
    dropped = []
    budget.put("small", 10, _dropper(dropped, "small"))
    budget.put("huge", 500, _dropper(dropped, "huge"))
    assert dropped == ["small"]
    assert "huge" in budget
    assert budget.total_bytes == 500


def test_replacing_an_entry_counts_it_once_and_does_not_drop_it():
    budget = RenderBudget(limit_bytes=100)
    dropped = []
    budget.put("a", 60, _dropper(dropped, "a1"))
    budget.put("a", 30, _dropper(dropped, "a2"))
    assert dropped == []
    assert budget.total_bytes == 30
    assert budget.size_of("a") == 30


def test_discard_stops_counting_without_calling_drop():
    budget = RenderBudget(limit_bytes=100)
    dropped = []
    budget.put("a", 60, _dropper(dropped, "a"))
    budget.discard("a")
    budget.discard("missing")
    assert dropped == []
    assert budget.total_bytes == 0
    assert len(budget) == 0


def test_discard_where_forgets_every_matching_key():
    budget = RenderBudget(limit_bytes=1000)
    for uid in ("w1", "w2"):
        for step in ("s1", "s2"):
            budget.put(("view", uid, step), 10, lambda: None)
    budget.discard_where(lambda k: k[1] == "w1")
    assert budget.total_bytes == 20
    assert ("view", "w2", "s1") in budget


def test_lower_limit_drops_at_once_and_reset_restores():
    budget = RenderBudget(limit_bytes=100)
    dropped = []
    for key in ("a", "b", "c"):
        budget.put(key, 30, _dropper(dropped, key))
    budget.set_limit(40)
    assert dropped == ["a", "b"]
    assert budget.total_bytes == 30
    budget.reset_limit()
    assert budget.limit_bytes == 100


def test_a_drop_that_raises_does_not_stop_the_others(caplog):
    budget = RenderBudget(limit_bytes=10)
    dropped = []

    def bad():
        raise RuntimeError("boom")

    budget.put("bad", 10, bad)
    budget.put("ok", 10, _dropper(dropped, "ok"))
    budget.put("new", 10, lambda: None)
    assert dropped == ["ok"]
    assert "Render cache drop failed" in caplog.text


def test_a_drop_may_discard_its_own_key_again():
    budget = RenderBudget(limit_bytes=10)
    budget.put("a", 10, lambda: budget.discard("a"))
    budget.put("b", 10, lambda: None)
    assert "a" not in budget
    assert budget.total_bytes == 10


def test_stats_by_kind():
    budget = RenderBudget(limit_bytes=1000)
    budget.put(("view", "w1"), 10, lambda: None)
    budget.put(("view", "w2"), 20, lambda: None)
    budget.put(("base", "w1"), 5, lambda: None)
    budget.put("loose", 1, lambda: None)
    assert budget.stats() == {
        "view": (2, 30),
        "base": (1, 5),
        "other": (1, 1),
    }


def test_concurrent_puts_keep_the_total_exact():
    budget = RenderBudget(limit_bytes=10_000)

    def worker(n):
        for i in range(500):
            budget.put((n, i % 50), 7, lambda: None)
            budget.touch((n, (i * 7) % 50))

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    expected = sum(budget.size_of(k) for k in list(budget._entries))
    assert budget.total_bytes == expected
    assert budget.total_bytes <= 10_000


def test_drop_where_drops_the_matching_entries_and_calls_their_drops():
    dropped = []
    budget = RenderBudget(limit_bytes=1000)
    for key in (("a", 1), ("a", 2), ("b", 1)):
        budget.put(key, 10, _dropper(dropped, key))
    budget.drop_where(lambda k: k[0] == "a")
    assert sorted(dropped) == [("a", 1), ("a", 2)]
    assert ("b", 1) in budget and budget.total_bytes == 10
