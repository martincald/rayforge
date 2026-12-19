"""
The material test grid's canvas preview at deep zoom: the view asks for
one tile of a render many thousand pixels wide, and the preview must
not rasterize the whole grid at that size (monkey zoom seed 64: an OOM
kill at 4 GB with six grids on the canvas).
"""

import cairo
import laser_essentials.material_test_helpers as helpers
import numpy as np

#: 64 MiB of RGBA: as large as a whole render of a shape on the screen.
CAP = 16 * 1024 * 1024

PARAMS = {
    "grid_dimensions": (5, 5),
    "shape_size": 10.0,
    "spacing": 2.0,
    "include_labels": True,
}


def _record(monkeypatch):
    asked = []
    real = helpers.generate_material_test_grid_preview

    def recording(*, size_mm, dpi, **kw):
        w = round(size_mm[0] / helpers._MM_PER_INCH * dpi)
        h = round(size_mm[1] / helpers._MM_PER_INCH * dpi)
        asked.append(w * h)
        if w * h > CAP:
            # What the real call would allocate (and then copy): too much
            # to run here.
            return np.zeros((1, 1, 4), dtype=np.uint8)
        return real(size_mm=size_mm, dpi=dpi, **kw)

    monkeypatch.setattr(
        helpers, "generate_material_test_grid_preview", recording
    )
    return asked


def test_a_deep_zoom_tile_does_not_rasterize_the_whole_grid(monkeypatch):
    asked = _record(monkeypatch)
    # One 512 px tile of a render 60000 px wide (max zoom on a 75 mm grid).
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 512, 512)
    ctx = cairo.Context(surface)
    ctx.translate(-30000, -30000)

    helpers.draw_material_test_preview(ctx, 60000.0, 60000.0, PARAMS)

    assert asked and max(asked) <= CAP


def _drawn(surface):
    surface.flush()
    w, h = surface.get_width(), surface.get_height()
    return np.ndarray(
        (h, surface.get_stride() // 4, 4),
        dtype=np.uint8,
        buffer=surface.get_data(),
    )[:, :w].copy()


def test_a_preview_at_view_size_is_drawn_as_before():
    """Up to the cap the grid is rasterized at the size asked, as
    before: the pixels are those of a direct blit."""
    width, height = 900, 700
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, width, height)
    helpers.draw_material_test_preview(
        cairo.Context(surface), float(width), float(height), PARAMS
    )

    size_mm = helpers.get_material_test_proportional_size(PARAMS)
    dpi = (
        width / size_mm[0] * helpers._MM_PER_INCH
        + height / size_mm[1] * helpers._MM_PER_INCH
    ) / 2.0
    img = helpers.generate_material_test_grid_preview(
        size_mm=size_mm,
        dpi=dpi,
        cols=5,
        rows=5,
        min_speed=100.0,
        max_speed=500.0,
        min_power=10.0,
        max_power=100.0,
        min_passes=1,
        max_passes=5,
        min_offset=-0.5,
        max_offset=0.5,
        fixed_speed=1000.0,
        fixed_power=50.0,
        shape_size=10.0,
        spacing=2.0,
        mode="cut",
        grid_mode="Power vs Speed",
        include_labels=True,
        label_power_percent=10.0,
        label_speed=1000.0,
    )
    bgra = np.ascontiguousarray(img[:, :, [2, 1, 0, 3]])
    ref = cairo.ImageSurface(cairo.FORMAT_ARGB32, width, height)
    ctx = cairo.Context(ref)
    src = cairo.ImageSurface.create_for_data(
        bgra, cairo.FORMAT_ARGB32, img.shape[1], img.shape[0]
    )
    ctx.set_source_surface(src, 0, 0)
    ctx.paint()

    drawn = _drawn(surface)
    assert drawn[..., 3].any(), "the grid is drawn"
    assert np.array_equal(drawn, _drawn(ref))
