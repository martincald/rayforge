"""
How often one build works out the same stock rectangles.

Every shape asks for all of them again, for every step with a transformer
switched on (Merge Lines and Optimize are by default), on as many threads
as there are. In the monkey's long sessions the window stood still for
10 to 30 s behind that (15 of 34 threads were in it). Counted, not timed.
"""

import threading

import pytest
from pipeline_harness import (
    F_SHAPE,
    add_shape,
    add_step,
    empty_doc,
    lab_machine,
    place,
)
from raygeo.geo import Geometry

from swiftcut.core.stock import StockItem
from swiftcut.core.stock_asset import StockAsset
from swiftcut.pipeline.intent_builder import IntentBuilder

SHAPES, STEPS, STOCKS = 30, 2, 3


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="every shape of every step works out every stock rectangle",
)
def test_a_build_works_out_each_stock_once(context_initializer, monkeypatch):
    machine = lab_machine(context_initializer, "ilab-614")
    doc = empty_doc()
    for n in range(STOCKS):
        asset = StockAsset(name=f"Sheet {n}")
        asset.geometry = Geometry()
        asset.geometry.move_to(0, 0)
        asset.geometry.line_to(300, 0)
        asset.geometry.line_to(300, 200)
        asset.geometry.close_path()
        doc.add_asset(asset)
        item = StockItem(stock_asset_uid=asset.uid, name=asset.name)
        doc.add_child(item)
        item.matrix = place(310 * n, 0, 300, 200)
    for n in range(SHAPES):
        add_shape(doc.active_layer, F_SHAPE, place(5 + 9 * n, 5, 8, 8))
    for n in range(STEPS):
        add_step(context_initializer, doc.active_layer, name=f"step {n}")
    calls = []
    lock = threading.Lock()
    original = StockItem.get_world_rect_geometry

    def counting(stock):
        with lock:
            calls.append(stock)
        return original(stock)

    monkeypatch.setattr(StockItem, "get_world_rect_geometry", counting)
    nodes = IntentBuilder(machine=machine, generation_id=1).build(doc)

    # A shape and step each, the step's aggregate, the three job nodes.
    if len(nodes) != SHAPES * STEPS + STEPS + 3:
        raise RuntimeError(f"unexpected build: {len(nodes)} nodes")
    assert len(calls) <= STOCKS
