"""
A rich document for the crash-recovery tests, the same every time
(fixed uids, sizes, places and image bytes): three layers with a step
each, one group of n members, nested groups, loose shapes, an imported
image (SourceAsset), item groups across layers and the last machine.

    python -m tests.doceditor.recovery_docs 3000

prints the sha256 of its project.json, as File > Save writes it (how
the golden value in test_recovery.py was taken, on the code before
the recovery changes to core).
"""

import hashlib
import sys
from pathlib import Path

from swiftcut.core.doc import Doc
from swiftcut.core.group import Group
from swiftcut.core.item_group import ItemGroup
from swiftcut.core.layer import Layer
from swiftcut.core.source_asset import SourceAsset
from swiftcut.core.step import Step
from swiftcut.core.workpiece import WorkPiece
from swiftcut.image.svg.renderer import SvgRenderer

#: Bytes of the imported image (fixed, not random).
IMAGE = bytes(range(256)) * 1024


def _piece(name: str, i: int) -> WorkPiece:
    wp = WorkPiece(name=name)
    wp.set_size(2.0 + i % 5, 3.0 + i % 7)
    wp.pos = (10.0 + (i % 100) * 6.5, 10.0 + (i // 100) * 6.5)
    return wp


def _walk(item):
    yield item
    for child in item.children:
        yield from _walk(child)


def rich_document(n: int = 3000) -> Doc:
    doc = Doc()
    first = doc.layers[0]
    second = Layer("Second")
    third = Layer("Third")
    doc.add_layer(second)
    doc.add_layer(third)
    for layer, label in ((first, "Cut"), (second, "Engrave"), (third, "Mill")):
        assert layer.workflow is not None
        layer.workflow.add_step(Step(typelabel=label, name=f"{label} step"))

    big = Group(name="Everything")
    for i in range(n):
        big.add_child(_piece(f"shape {i}", i))
    first.add_child(big)

    outer = Group(name="Outer")
    inner = Group(name="Inner")
    for i in range(20):
        inner.add_child(_piece(f"inner {i}", i))
    for i in range(10):
        outer.add_child(_piece(f"outer {i}", i))
    outer.add_child(inner)
    second.add_child(outer)

    loose = [_piece(f"loose {i}", i) for i in range(30)]
    for wp in loose:
        third.add_child(wp)

    for k, item in enumerate(_walk(doc)):
        item.uid = f"item-{k}"

    image = SourceAsset(
        source_file=Path("photo.png"),
        original_data=IMAGE,
        renderer=SvgRenderer(),
        base_render_data=IMAGE[:4096],
        thumbnail_data=IMAGE[:512],
        metadata={"dpi": 300},
        width_px=640,
        height_px=480,
        width_mm=54.2,
        height_mm=40.6,
    )
    image._uid = "asset-1"
    doc.add_asset(image)

    pair = ItemGroup([loose[0].uid, loose[1].uid], name="Pair")
    pair.uid = "group-1"
    doc.item_groups.add(pair)
    across = ItemGroup([pair.uid, outer.uid, loose[2].uid], name="Across")
    across.uid = "group-2"
    doc.item_groups.add(across)
    doc.last_machine = "Lab Laser"
    return doc


if __name__ == "__main__":
    from swiftcut.doceditor.file_cmd import project_json

    text = project_json(rich_document(int(sys.argv[1])))
    print(hashlib.sha256(text.encode("utf-8")).hexdigest(), len(text))
