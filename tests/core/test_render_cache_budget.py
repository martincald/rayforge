"""
The workpiece's renderer caches in the one render budget.

A vips image holds the operations that made it besides its pixels:
some 70 KB even for a render of a few pixels. The canvas rendered every
shape at every zoom through get_vips_image, whose per-size cache was
never emptied: 8000 cached images at 3000 shapes held over 500 MB that
the budget, counting only pixels, saw as 3 MB.
"""

from pathlib import Path
from typing import cast
from unittest.mock import Mock

import pytest
import pyvips
from raygeo.geo import Matrix

from swiftcut.core.source_asset import SourceAsset
from swiftcut.core.workpiece import WorkPiece
from swiftcut.image import SVG_RENDERER
from swiftcut.image.svg.importer import SvgImporter
from swiftcut.shared.util.render_budget import VIPS_IMAGE_OVERHEAD, budget

SVG = b"""<svg width="50mm" height="30mm" viewBox="0 0 50 30"
xmlns="http://www.w3.org/2000/svg">
<rect x="2" y="2" width="46" height="26" fill="none" stroke="black"/>
</svg>"""


@pytest.fixture
def workpiece():
    result = SvgImporter(SVG).get_doc_items(vectorization_spec=None)
    assert result and result.payload
    wp = cast(WorkPiece, result.payload.items[0])
    source = result.payload.source
    doc = Mock()
    doc.source_assets = {source.uid: source}
    doc.get_source_asset_by_uid.side_effect = doc.source_assets.get
    parent = Mock()
    parent.doc = doc
    parent.get_world_transform.return_value = Matrix.identity()
    wp.parent = parent
    yield wp
    budget.reset_limit()
    wp.clear_render_cache()


def test_a_render_for_the_canvas_keeps_no_vips_image(workpiece):
    surface = workpiece.render_view_to_pixels(120, 72)
    assert surface is not None
    assert (surface.get_width(), surface.get_height()) == (120, 72)
    assert workpiece._render_cache == {}
    assert ("vips", workpiece.uid, 120, 72) not in budget


def test_a_canvas_render_is_the_same_pixels_as_render_to_pixels(workpiece):
    view = workpiece.render_view_to_pixels(120, 72)
    whole = workpiece.render_to_pixels(120, 72)
    assert bytes(view.get_data()) == bytes(whole.get_data())


def test_a_cached_render_counts_its_operations_too(workpiece):
    workpiece.get_vips_image(120, 72)
    key = ("vips", workpiece.uid, 120, 72)
    assert budget.size_of(key) == 120 * 72 * 4 + VIPS_IMAGE_OVERHEAD


def test_the_budget_drops_a_cached_render(workpiece):
    workpiece.get_vips_image(120, 72)
    assert (120, 72) in workpiece._render_cache
    budget.set_limit(1)
    budget.put(("other", 1), 1, lambda: None)
    assert (120, 72) not in workpiece._render_cache
    budget.discard(("other", 1))


def test_clearing_the_cache_takes_its_entries_out_of_the_budget(workpiece):
    workpiece.get_vips_image(120, 72)
    workpiece.clear_render_cache()
    assert ("vips", workpiece.uid, 120, 72) not in budget


def test_the_source_asset_cache_is_counted_and_dropped():
    source = SourceAsset(
        Path("a.svg"), original_data=SVG, renderer=SVG_RENDERER
    )
    image = pyvips.Image.black(40, 30, bands=4)
    source.cache_base_image(7, 40, 30, image)
    key = ("asset", source.uid, 7, 40, 30)
    assert budget.size_of(key) == 40 * 30 * 4 + VIPS_IMAGE_OVERHEAD
    assert source.get_cached_base_image(7, 40, 30) is image
    budget.drop_where(lambda k: k == key)
    assert source.get_cached_base_image(7, 40, 30) is None


def test_a_base_image_dropped_by_another_thread_mid_cache_is_no_error():
    """
    Earlier Codex item (e): the budget drops an asset's cached render
    from whichever thread evicts. Dropped between cache_base_image's
    membership test and its move_to_end (another render cached the same
    key meanwhile), the render failed with a KeyError.
    """
    from collections import OrderedDict

    class DroppedAfterTheTest(OrderedDict):
        def __contains__(self, key):
            found = super().__contains__(key)
            self.pop(key, None)  # the other thread's drop
            return found

    source = SourceAsset(
        Path("a.svg"), original_data=SVG, renderer=SVG_RENDERER
    )
    image = pyvips.Image.black(40, 30, bands=4)
    source._base_image_cache = DroppedAfterTheTest()
    source._base_image_cache[(7, 40, 30)] = image
    source.cache_base_image(7, 40, 30, image)
    assert source.get_cached_base_image(7, 40, 30) is image
    assert budget.size_of(("asset", source.uid, 7, 40, 30)) > 0
