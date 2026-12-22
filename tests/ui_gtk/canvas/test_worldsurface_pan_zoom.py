"""Characterization tests for WorldSurface pan/zoom (Package D, stage 1).

These tests pin the CURRENT, ACTUAL behaviour of the pan/zoom code paths
in ``rayforge/ui_gtk/canvas/worldsurface.py`` and
``rayforge/ui_gtk/canvas/canvas.py`` before any refactor touches them.
Where the observed behaviour is surprising, the test says so in its
docstring rather than "fixing" it.
"""

from unittest.mock import MagicMock

import pytest
from gi.repository import Gtk
from raygeo.geo import Matrix

pytestmark = pytest.mark.ui


class TestSetZoomAndRebuildViewTransform:
    """Pins the exact view_transform produced by set_zoom/set_pan."""

    def test_identity_zoom_no_pan_matches_documented_composition(
        self, world_surface_factory
    ):
        """
        For a 200x150mm world surface in an 800x600px widget at
        zoom=1.0, pan=(0,0), the matrix is pinned element by element
        from the content layout of the AxisRenderer: scale_x and
        scale_y px/mm on the diagonal (y flipped), the layout's origin
        and height in the translation. The layout itself is not
        pinned: its margins follow the font's label sizes (x=25.0 with
        one font, 24.5 with another), so a literal 3.81 failed on any
        machine whose font differs.
        """
        s = world_surface_factory()
        content_x, content_y, content_w, content_h = (
            s._axis_renderer.get_content_layout(800, 600)
        )
        scale_x = content_w / s.width_mm
        scale_y = content_h / s._axis_renderer.get_effective_height()
        # The 200x150 mm bed in 800x600 px fits by its width here.
        assert 3.5 < scale_x < 3.9

        m = s.view_transform
        assert m.get(0, 0) == pytest.approx(scale_x)
        assert m.get(0, 1) == pytest.approx(0.0)
        assert m.get(0, 2) == pytest.approx(content_x)
        assert m.get(1, 0) == pytest.approx(0.0)
        assert m.get(1, 1) == pytest.approx(-scale_y)
        assert m.get(1, 2) == pytest.approx(content_y + content_h)
        assert m.get(2, 0) == pytest.approx(0.0)
        assert m.get(2, 1) == pytest.approx(0.0)
        assert m.get(2, 2) == pytest.approx(1.0)

    @pytest.mark.parametrize(
        "zoom, pan",
        [
            (1.0, (0.0, 0.0)),
            (2.0, (10.0, -5.0)),
            (0.5, (-30.0, 40.0)),
            (3.25, (0.0, 0.0)),
        ],
    )
    def test_matches_documented_composition_formula(
        self, world_surface_factory, zoom, pan
    ):
        """
        Rebuilds the expected matrix independently from the exact
        composition documented for _rebuild_view_transform:

            final = m_offset @ m_zoom @ m_scale @ pan_transform
            m_offset = translation(content_x, content_y)
            m_zoom = scale(zoom, zoom)
            m_scale = translation(0, content_h) @ scale(sx, -sy)
            pan_transform = translation(-pan_x, -pan_y)

        using only the real AxisRenderer layout and the public Matrix
        API -- not by calling _rebuild_view_transform's internals.
        """
        s = world_surface_factory()
        s.set_zoom(zoom)
        s.set_pan(*pan)

        content_x, content_y, content_w, content_h = (
            s._axis_renderer.get_content_layout(800, 600)
        )
        effective_height = s._axis_renderer.get_effective_height()
        scale_x = content_w / s.width_mm
        scale_y = content_h / effective_height

        m_offset = Matrix.translation(content_x, content_y)
        m_zoom = Matrix.scale(zoom, zoom)
        m_scale = Matrix.translation(0, content_h) @ Matrix.scale(
            scale_x, -scale_y
        )
        pan_transform = Matrix.translation(-pan[0], -pan[1])
        expected = m_offset @ m_zoom @ m_scale @ pan_transform

        assert s.view_transform.is_close(expected, tol=1e-9)

    def test_set_zoom_clamps_to_min_zoom_factor(self, world_surface_factory):
        """
        Package D stage 2 moved zoom clamping from the caller (on_scroll)
        into the Camera, so it cannot be bypassed by calling set_zoom
        directly. This intentionally changes the previous "unclamped"
        behaviour: a value a real caller (on_scroll) would never produce,
        like -5.0, is now clamped to MIN_ZOOM_FACTOR instead of being
        applied as-is.
        """
        s = world_surface_factory()
        s.set_zoom(-5.0)
        assert s.zoom_level == pytest.approx(s.MIN_ZOOM_FACTOR)


class TestScrollZoomClamping:
    """
    Pins on_scroll's zoom bounds: MIN_ZOOM_FACTOR and the
    MAX_PIXELS_PER_MM pixel-density ceiling (~26.2 for this
    800x600px / 200x150mm setup). Package D5's "keep >=20% of the bed
    visible" rule is a SOFT PAN clamp, not a zoom bound -- see
    test_worldsurface_pan_clamp.py -- so it does not affect max zoom
    here.

    Wheel-notch zoom is an animated discrete step (Package D3) instead
    of an instant jump, so each step's ~180ms animation must be
    finished (via the finish_animation fixture) before the next
    scroll, for a loop of repeated notches to reach the clamp.
    """

    def test_zoom_in_is_clamped_to_max_pixels_per_mm(
        self, world_surface_factory, wheel_scroll_controller, finish_animation
    ):
        s = world_surface_factory()
        s._mouse_pos = (400.0, 300.0)
        controller = wheel_scroll_controller()
        base_ppm = s._axis_renderer.get_base_pixels_per_mm(800, 600)

        # Scroll "up" (dy < 0 means zoom in) far more than enough steps
        # to hit the clamp.
        for _ in range(200):
            s.on_scroll(controller, 0.0, -1.0)
            finish_animation(s)

        achieved_ppm = base_ppm * s.zoom_level
        assert achieved_ppm == pytest.approx(s.MAX_PIXELS_PER_MM)

    def test_zoom_out_is_clamped_to_min_zoom_factor(
        self, world_surface_factory, wheel_scroll_controller, finish_animation
    ):
        s = world_surface_factory()
        s._mouse_pos = (400.0, 300.0)
        controller = wheel_scroll_controller()

        # Scroll "down" (dy > 0 means zoom out) far more than enough
        # steps to hit the clamp.
        for _ in range(200):
            s.on_scroll(controller, 0.0, 1.0)
            finish_animation(s)

        assert s.zoom_level == pytest.approx(s.MIN_ZOOM_FACTOR)


class TestMaxZoomOnLargeBed:
    """
    REQUIRED REGRESSION TEST (Package D5 fix): on a large bed
    (1400x900mm, the bundled ilab-614 profile's size), max zoom must
    be governed by the MAX_PIXELS_PER_MM pixel-density bound, not a
    constant 5.0x ceiling -- that was the D5 rejection: making the
    MIN_VISIBLE_BED_FRACTION rule a max-zoom ceiling instead of a pan
    clamp made 5.0x the closest zoom reachable on any realistic bed.
    """

    def test_max_zoom_is_the_density_bound_not_a_constant_ceiling(
        self, world_surface_factory
    ):
        s = world_surface_factory(width_mm=1400.0, height_mm=900.0)
        base_ppm = s._axis_renderer.get_base_pixels_per_mm(
            s.get_width(), s.get_height()
        )
        expected_max_zoom = s.MAX_PIXELS_PER_MM / base_ppm

        s.set_zoom(1_000_000.0)

        assert s.zoom_level == pytest.approx(expected_max_zoom)
        assert s.zoom_level > 50.0  # far greater than the old 5.0 cap


class TestScrollZoomAboutCursor:
    """Pins on_scroll's zoom-about-pointer invariant."""

    def test_world_point_under_cursor_is_stable_across_a_zoom_step(
        self, world_surface_factory, wheel_scroll_controller, finish_animation
    ):
        """
        Package D3 made wheel-notch zoom an animated discrete step, so
        this invariant now holds once the animation completes (fast-
        forwarded here via finish_animation), rather than immediately
        after on_scroll returns as in stage 1. The achieved precision
        (within 1e-9) is unchanged: Package D2's exact closed-form
        zoom-about-point (Camera.zoom_about_point) is algebraically
        equivalent to stage 1's world-coordinate round-trip.
        """
        s = world_surface_factory()
        cursor_px = (300.0, 250.0)
        s._mouse_pos = cursor_px
        world_before = s._get_world_coords(*cursor_px)

        controller = wheel_scroll_controller()
        s.on_scroll(controller, 0.0, -1.0)
        finish_animation(s)

        world_after = s._get_world_coords(*cursor_px)
        assert world_after[0] == pytest.approx(world_before[0], abs=1e-9)
        assert world_after[1] == pytest.approx(world_before[1], abs=1e-9)


class TestPanEquivalence:
    """
    Pins that set_pan, middle-drag (on_pan_update) and space+drag
    (on_mouse_drag) all agree, since on_mouse_drag's space+drag branch
    duplicates on_pan_update's math rather than sharing it.
    """

    def test_set_pan_updates_pan_attributes(self, world_surface_factory):
        s = world_surface_factory()
        s.set_pan(12.5, -7.25)
        assert s.pan_x_mm == 12.5
        assert s.pan_y_mm == -7.25
        # The exact effect on view_transform is pinned by
        # test_matches_documented_composition_formula above.

    @pytest.mark.parametrize(
        "offset_x, offset_y",
        [
            (37.0, -21.0),
            (0.0, 0.0),
            (-120.3, 84.9),
        ],
    )
    def test_middle_drag_matches_space_drag(
        self, world_surface_factory, offset_x, offset_y
    ):
        s1 = world_surface_factory()
        s1.set_zoom(1.3)
        s1.set_pan(5.0, -3.0)
        s1._pan_start = (s1.pan_x_mm, s1.pan_y_mm)
        g1 = MagicMock()
        g1.get_offset.return_value = (True, offset_x, offset_y)
        s1.on_pan_update(g1, 0.0, 0.0)

        s2 = world_surface_factory()
        s2.set_zoom(1.3)
        s2.set_pan(5.0, -3.0)
        s2._space_pressed = True
        s2._pan_start = (s2.pan_x_mm, s2.pan_y_mm)
        g2 = MagicMock()
        g2.get_offset.return_value = (True, offset_x, offset_y)
        s2.on_mouse_drag(g2, offset_x, offset_y)

        assert s1.pan_x_mm == s2.pan_x_mm
        assert s1.pan_y_mm == s2.pan_y_mm

    def test_drag_pan_uses_the_effective_height_like_scroll_pan(
        self, world_surface_factory, monkeypatch
    ):
        """
        When the effective height differs from height_mm (the rotary
        case), a drag pan must move the view exactly as far as a
        scroll pan of the same pixel offset: both take their scale
        from get_view_scale, which uses the effective height.
        """
        surfaces = []
        for _ in range(2):
            s = world_surface_factory()
            # Half of the 150 mm bed, as a rotary axis would report.
            monkeypatch.setattr(
                s._axis_renderer, "get_effective_height", lambda: 75.0
            )
            s.set_zoom(1.3)
            s.set_pan(5.0, -3.0)
            surfaces.append(s)
        drag, scroll = surfaces

        drag._pan_start = (drag.pan_x_mm, drag.pan_y_mm)
        drag._pan_by_drag_offset(37.0, -21.0)
        # Scroll pan negates its delta ("natural" scrolling).
        scroll._pan_by_scroll_delta(-37.0, 21.0)

        assert drag.pan_x_mm == pytest.approx(scroll.pan_x_mm)
        assert drag.pan_y_mm == pytest.approx(scroll.pan_y_mm)
        assert drag.view_transform.is_close(scroll.view_transform, tol=1e-9)


class TestScreenWorldRoundTrip:
    """Pins Canvas._get_world_coords for several zoom/pan states."""

    @pytest.mark.parametrize(
        "zoom, pan",
        [
            (1.0, (0.0, 0.0)),
            (2.0, (10.0, -5.0)),
            (0.3, (50.0, 50.0)),
            (5.0, (-20.0, 30.0)),
        ],
    )
    def test_roundtrip_through_the_forward_matrix(
        self, world_surface_factory, zoom, pan
    ):
        s = world_surface_factory()
        s.set_zoom(zoom)
        s.set_pan(*pan)

        for px, py in [(0.0, 0.0), (800.0, 600.0), (400.0, 300.0),
                       (123.4, 55.1)]:
            wx, wy = s._get_world_coords(px, py)
            back_x, back_y = s.view_transform.transform_point((wx, wy))
            assert back_x == pytest.approx(px, abs=1e-6)
            assert back_y == pytest.approx(py, abs=1e-6)

    def test_degenerate_matrix_raises_instead_of_falling_back(
        self, world_surface_factory
    ):
        """
        _get_world_coords catches ``numpy.linalg.LinAlgError`` and
        falls back to returning the raw pixel coordinates 1:1 when the
        matrix cannot be inverted. However, the raygeo Matrix binding
        actually raises a plain ``ValueError`` ("Matrix is singular
        (zero scale) and cannot be inverted") for a non-invertible
        matrix, not ``numpy.linalg.LinAlgError``. The except clause
        therefore never catches in practice, and a degenerate
        view_transform currently propagates a ValueError instead of
        silently falling back. This is captured here as CURRENT
        behaviour, not corrected.
        """
        s = world_surface_factory()
        s.view_transform = Matrix.scale(0.0, 0.0)

        with pytest.raises(ValueError):
            s._get_world_coords(123.0, 456.0)


class TestViewScaleAgreement:
    """
    Pins whether WorldSurface.get_view_scale (which recomputes scale
    from get_content_layout * zoom_level) agrees with the scale
    encoded in view_transform (the ONLY writer of which is
    _rebuild_view_transform). These are two parallel code paths that
    could drift; today, for a plain WorldSurface, they agree.
    """

    @pytest.mark.parametrize(
        "width_mm, height_mm, widget_w, widget_h, zoom, pan",
        [
            (200.0, 150.0, 800, 600, 1.0, (0.0, 0.0)),
            (200.0, 150.0, 800, 600, 2.5, (10.0, -5.0)),
            (100.0, 100.0, 500, 500, 0.5, (0.0, 0.0)),
            (300.0, 100.0, 900, 600, 1.7, (20.0, 30.0)),
            (100.0, 300.0, 900, 600, 1.7, (20.0, 30.0)),
        ],
    )
    def test_get_view_scale_matches_matrix_abs_scale(
        self,
        world_surface_factory,
        width_mm,
        height_mm,
        widget_w,
        widget_h,
        zoom,
        pan,
    ):
        s = world_surface_factory(
            width_mm=width_mm,
            height_mm=height_mm,
            widget_w=widget_w,
            widget_h=widget_h,
        )
        s.set_zoom(zoom)
        s.set_pan(*pan)

        view_scale = s.get_view_scale()
        matrix_scale = s.view_transform.get_abs_scale()

        assert view_scale[0] == pytest.approx(matrix_scale[0])
        assert view_scale[1] == pytest.approx(matrix_scale[1])


class TestRevealWorldBox:
    """What was just imported can be found without zooming to it."""

    #: The factory's surface is 800x600 px over a 200x150 mm bed.
    WIDTH, HEIGHT = 800, 600

    def _on_screen(self, s, x0, y0, x1, y1):
        ax, ay = s.view_transform.transform_point((x0, y0))
        bx, by = s.view_transform.transform_point((x1, y1))
        return min(ax, bx), min(ay, by), max(ax, bx), max(ay, by)

    def test_a_speck_is_brought_up_to_a_third_of_the_view(
        self, world_surface_factory, finish_animation
    ):
        s = world_surface_factory()
        box = (120.0, 40.0, 126.0, 43.0)

        assert s.reveal_world_box(*box)
        finish_animation(s)

        left, top, right, bottom = self._on_screen(s, *box)
        assert right - left == pytest.approx(self.WIDTH / 3, rel=0.02)
        assert (left + right) / 2 == pytest.approx(self.WIDTH / 2, abs=1)
        assert (top + bottom) / 2 == pytest.approx(self.HEIGHT / 2, abs=1)

    def test_it_lands_beside_a_panel_not_under_it(
        self, world_surface_factory, finish_animation
    ):
        s = world_surface_factory()
        box = (120.0, 40.0, 126.0, 43.0)

        assert s.reveal_world_box(*box, covered_right=300)
        finish_animation(s)

        left, _top, right, _bottom = self._on_screen(s, *box)
        assert (left + right) / 2 == pytest.approx(250, abs=1)
        assert right < self.WIDTH - 300

    def test_a_shape_under_a_panel_comes_out_from_it(
        self, world_surface_factory, finish_animation
    ):
        for box in ((150.0, 60.0, 180.0, 80.0), (110.0, 5.0, 198.0, 140.0)):
            s = world_surface_factory()
            assert min(self._on_screen(s, *box)[2:]) < self.WIDTH
            covered = 420

            assert not s.reveal_world_box(*box)
            assert s.reveal_world_box(*box, covered_right=covered)
            finish_animation(s)

            left, top, right, bottom = self._on_screen(s, *box)
            assert left >= 0
            assert top >= 0
            assert right <= self.WIDTH - covered
            assert bottom <= self.HEIGHT

    def test_a_shape_partly_under_a_panel_moves_nothing(
        self, world_surface_factory
    ):
        s = world_surface_factory()

        assert not s.reveal_world_box(20, 40, 170, 90, covered_right=300)

    def test_a_shape_easy_to_see_moves_nothing(self, world_surface_factory):
        s = world_surface_factory()

        assert not s.reveal_world_box(50, 40, 130, 90)
        assert s.zoom_level == 1.0

    def test_a_shape_that_overflows_a_zoomed_view_is_fitted(
        self, world_surface_factory, finish_animation
    ):
        s = world_surface_factory()
        box = (90.0, 65.0, 110.0, 85.0)
        s.set_zoom(20.0)
        s.set_pan(95.0, -68.0)
        left, top, right, bottom = self._on_screen(s, *box)
        assert left < 0 or top < 0 or right > 800 or bottom > 600

        assert s.reveal_world_box(*box)
        finish_animation(s)

        left, top, right, bottom = self._on_screen(s, *box)
        assert left >= 0
        assert top >= 0
        assert right <= self.WIDTH
        assert bottom <= self.HEIGHT

    def test_a_big_shape_out_of_view_brings_the_bed_back(
        self, world_surface_factory, finish_animation
    ):
        s = world_surface_factory()
        s.set_zoom(8.0)
        s.set_pan(0.0, 0.0)

        assert s.reveal_world_box(60, 20, 195, 60)
        finish_animation(s)

        assert s.zoom_level == pytest.approx(1.0)
        assert (s.pan_x_mm, s.pan_y_mm) == pytest.approx((0.0, 0.0))


def test_reduce_motion_takes_the_view_there_at_once(world_surface_factory):
    settings = Gtk.Settings.get_default()
    before = settings.props.gtk_enable_animations
    s = world_surface_factory()
    s.set_zoom(8.0)
    settings.props.gtk_enable_animations = False
    try:
        s.zoom_to_fit()

        assert s.zoom_level == pytest.approx(1.0)
        assert s._animation_tick_id is None
        assert not s._camera_animator.is_running
    finally:
        settings.props.gtk_enable_animations = before
