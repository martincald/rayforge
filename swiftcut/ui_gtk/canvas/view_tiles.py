"""
The canvas as GPU textures while only the view moves.

GTK rasterizes a widget's cairo node on the CPU and uploads it whole on
every frame, so a canvas drawn as one cairo node pays its full device
pixel area per frame: on a Retina M1 that kept every pan and zoom
frame over the ~5 ms that holds 60 Hz (docs/PERF_AUDIT_M1.md). A pan
or a zoom only moves and scales what is drawn, so the canvas is cut
into square tiles drawn once, at the view they were drawn with (the
base view); a frame places them with the translation and uniform scale
that take the base view to the current one, and the GPU composites
them. Tiles are a fraction of the widget, so the first ones draw
exactly the widget's area, as a plain frame would; tiles a pan brings
into view are drawn as they come, one pass per row.

The tiles come in layers, composited in order: each layer has its own
drawing and may be placed with an offset of its own on top of the
view's (a moved selection over the still content, see
canvas.move_layers). A tile a layer leaves fully transparent is not
composited at all. The textures' bytes count against the render budget.
"""

import math
import sys
from collections.abc import Callable, Sequence

import cairo
import numpy as np
from gi.repository import Gdk, GLib, Graphene, Gtk
from raygeo.geo import Matrix

from ...shared.util.render_budget import budget

#: About how wide and high a tile is, in widget (logical) pixels: the
#: widget is cut into this many tiles, rounded, each way.
TILE = 256

#: A zoom further than this from the base view draws new tiles at the
#: current view: scaled textures blur (in) or need too many (out).
MAX_ZOOM_RATIO = 2.0

# cairo's ARGB32 is a native-endian 32-bit word.
_FORMAT = (
    Gdk.MemoryFormat.B8G8R8A8_PREMULTIPLIED
    if sys.byteorder == "little"
    else Gdk.MemoryFormat.A8R8G8B8_PREMULTIPLIED
)

#: Draws the canvas into ctx as seen through view (a world-to-surface
#: transform), on a surface of the given width and height.
DrawView = Callable[[cairo.Context, Matrix, int, int], None]

#: A layer's tiles: a texture, or None for a tile drawn fully clear.
Layer = dict[tuple[int, int], Gdk.Texture | None]


class ViewTiles:
    """
    Textures of the base view: tile (i, j) of a layer holds that layer's
    pixels of the base view from (i * tile width, j * tile height).
    """

    def __init__(self):
        self._key: object = None
        self._base: Matrix | None = None
        self._size = (TILE, TILE)
        self._layers: list[Layer] = []
        self._budget_key = ("view_tiles", id(self))
        # Set by the render budget when it lets go of the tiles (any
        # thread); the next frame drops them and draws them again.
        self._evicted = False
        # Whether tiles are drawn through a recording (snapshot's record).
        self._record = False

    def __len__(self) -> int:
        """The tiles drawn, clear ones included, over all layers."""
        return sum(len(layer) for layer in self._layers)

    @property
    def key(self) -> object:
        return self._key

    @property
    def layer_count(self) -> int:
        return len(self._layers)

    @property
    def _tiles(self) -> Layer:
        """The first layer's tiles."""
        return self._layers[0] if self._layers else {}

    def textures(self, layer: int) -> int:
        """How many tiles of a layer are composited (not clear)."""
        return sum(1 for t in self._layers[layer].values() if t is not None)

    def clear(self):
        self._key = None
        self._base = None
        self._layers = []
        self._evicted = False
        budget.discard(self._budget_key)

    def fits(self, key: object, view: Matrix) -> bool:
        """
        Whether a frame with key seen through view reuses these tiles,
        as opposed to drawing them anew at view.
        """
        return (
            not self._evicted
            and key == self._key
            and self._from_base(view)[0] is not None
        )

    def snapshot(
        self,
        snapshot: Gtk.Snapshot,
        key: object,
        view: Matrix,
        size: tuple[int, int],
        scale: int,
        draws: Sequence[DrawView],
        offsets: Sequence[tuple[float, float]] | None = None,
        record: bool = False,
    ) -> float:
        """
        Appends the tiles covering a widget of the given size seen
        through view, a layer per drawing in draws, each moved by its
        offset (widget pixels, at the current view; none by default).
        key is everything else the drawing depends on: another key, or a
        view that is not the base view moved and uniformly scaled (by at
        most MAX_ZOOM_RATIO), starts the tiles over at this view.
        Returns the scale from the base view, 1.0 when only the offset
        moved. With record, missing tiles are drawn as GTK draws a cairo
        node on a scaled display (see _draw_block), so they match a
        frame drawn directly, text included.
        """
        self._record = record
        width, height = size
        ratio, shift = self._from_base(view)
        if (
            self._evicted
            or key != self._key
            or ratio is None
            or len(self._layers) != len(draws)
        ):
            self._start(key, view, size, len(draws))
            ratio, shift = 1.0, (0.0, 0.0)
        if offsets is None:
            offsets = [(0.0, 0.0)] * len(draws)

        snapshot.push_clip(Graphene.Rect().init(0, 0, width, height))
        tw, th = self._size
        changed = False
        for layer, draw, offset in zip(self._layers, draws, offsets):
            at = (shift[0] + offset[0], shift[1] + offset[1])
            if ratio == 1.0:
                # On the device pixel grid, so the textures stay sharp.
                at = (
                    round(at[0] * scale) / scale,
                    round(at[1] * scale) / scale,
                )
            visible = self._visible(ratio, at, size)
            missing = [ij for ij in visible if ij not in layer]
            if missing:
                changed = True
                self._draw_missing(layer, missing, visible, scale, draw)

            snapshot.save()
            snapshot.translate(Graphene.Point().init(*at))
            if ratio != 1.0:
                snapshot.scale(ratio, ratio)
            for i, j in visible:
                texture = layer[i, j]
                if texture is not None:
                    snapshot.append_texture(
                        texture,
                        Graphene.Rect().init(i * tw, j * th, tw, th),
                    )
            snapshot.restore()

            # A long pan leaves tiles behind; keep about one view's worth.
            if len(layer) > 2 * len(visible):
                keep = set(visible)
                for ij in [ij for ij in layer if ij not in keep]:
                    del layer[ij]
                changed = True
        snapshot.pop()

        if changed:
            self._count_bytes(scale)
        else:
            budget.touch(self._budget_key)
        return ratio

    def _start(
        self, key: object, view: Matrix, size: tuple[int, int], layers: int
    ):
        """Starts the tiles over at view, cut to fit a widget of size."""
        self.clear()
        self._key, self._base = key, view
        self._layers = [{} for _ in range(layers)]
        width, height = size
        self._size = (
            math.ceil(width / max(1, round(width / TILE))),
            math.ceil(height / max(1, round(height / TILE))),
        )

    def _visible(
        self, ratio: float, shift: tuple[float, float], size: tuple[int, int]
    ) -> list[tuple[int, int]]:
        """The tiles a widget of size shows, the view at ratio, shift."""
        tw, th = self._size
        width, height = size
        # The widget's rectangle, in base view pixels.
        x0, y0 = -shift[0] / ratio, -shift[1] / ratio
        x1, y1 = (width - shift[0]) / ratio, (height - shift[1]) / ratio
        cols = range(math.floor(x0 / tw), math.ceil(x1 / tw))
        rows = range(math.floor(y0 / th), math.ceil(y1 / th))
        return [(i, j) for j in rows for i in cols]

    def _from_base(
        self, view: Matrix
    ) -> tuple[float | None, tuple[float, float]]:
        """
        The uniform scale and the shift that take base view pixels to
        view pixels (p = ratio * q + shift); (None, ...) when view is
        not the base view moved and scaled within MAX_ZOOM_RATIO.
        """
        if self._base is None:
            return None, (0.0, 0.0)
        bxx, byx, bxy, byy, bx0, by0 = self._base.for_cairo()
        xx, yx, xy, yy, x0, y0 = view.for_cairo()
        if bxx == 0 or byy == 0 or byx or bxy or yx or xy:
            return None, (0.0, 0.0)
        ratio = xx / bxx
        if not math.isclose(yy / byy, ratio, rel_tol=1e-9):
            return None, (0.0, 0.0)
        if math.isclose(ratio, 1.0, rel_tol=1e-12):
            ratio = 1.0
        if not 1 / MAX_ZOOM_RATIO <= ratio <= MAX_ZOOM_RATIO:
            return None, (0.0, 0.0)
        return ratio, (x0 - ratio * bx0, y0 - ratio * by0)

    def _draw_missing(
        self,
        layer: Layer,
        missing: list[tuple[int, int]],
        visible: list[tuple[int, int]],
        scale: int,
        draw: DrawView,
    ):
        """
        Draws a layer's missing tiles: all of the view in one pass when
        none is there yet, else one pass per row over the run holding
        that row's missing tiles.
        """
        if len(missing) == len(visible):
            self._draw_block(layer, missing, scale, draw)
            return
        for row in sorted({j for _, j in missing}):
            self._draw_block(
                layer, [(i, j) for i, j in missing if j == row], scale, draw
            )

    def _draw_block(
        self,
        layer: Layer,
        tiles: list[tuple[int, int]],
        scale: int,
        draw: DrawView,
    ):
        """
        Draws the given tiles in one pass over the block that holds
        them; each tile's texture shares that pass's pixels, and a tile
        left fully clear gets none.
        """
        assert self._base is not None
        tw, th = self._size
        i0 = min(i for i, _ in tiles)
        j0 = min(j for _, j in tiles)
        cols = max(i for i, _ in tiles) - i0 + 1
        rows = max(j for _, j in tiles) - j0 + 1
        width, height = tw * scale, th * scale
        view = Matrix.translation(-i0 * tw, -j0 * th) @ self._base
        surface = cairo.ImageSurface(
            cairo.FORMAT_ARGB32, cols * width, rows * height
        )
        surface.set_device_scale(scale, scale)
        if self._record:
            # Recorded in widget pixels, then played onto device pixels,
            # as GTK draws a cairo node on a scaled display: text is laid
            # out at the widget's size (hinted glyph advances differ at
            # twice it), and what reads the target's device scale sees 1.
            block = cairo.RecordingSurface(
                cairo.CONTENT_COLOR_ALPHA,
                cairo.Rectangle(0, 0, cols * tw, rows * th),  # pyright: ignore[reportCallIssue]
            )
            draw(cairo.Context(block), view, cols * tw, rows * th)
            play = cairo.Context(surface)
            play.set_source_surface(block, 0, 0)
            play.paint()
            del play
            block.finish()
        else:
            draw(cairo.Context(surface), view, cols * tw, rows * th)
        surface.flush()
        stride = surface.get_stride()
        data = surface.get_data()
        words = np.frombuffer(data, np.uint32).reshape(
            rows * height, stride // 4
        )
        pixels = GLib.Bytes.new(bytes(data))
        length = (height - 1) * stride + width * 4
        for i, j in tiles:
            x, y = (i - i0) * width, (j - j0) * height
            if not words[y : y + height, x : x + width].any():
                layer[i, j] = None
                continue
            layer[i, j] = Gdk.MemoryTexture.new(
                width,
                height,
                _FORMAT,
                GLib.Bytes.new_from_bytes(pixels, y * stride + x * 4, length),
                stride,
            )

    def _count_bytes(self, scale: int):
        """Puts the textures' bytes (w * h * 4 each) in the budget."""
        tw, th = self._size
        count = sum(
            1
            for layer in self._layers
            for texture in layer.values()
            if texture is not None
        )
        budget.put(
            self._budget_key, count * tw * th * scale * scale * 4, self._drop
        )

    def _drop(self):
        """The render budget lets go of the tiles (any thread)."""
        self._evicted = True
