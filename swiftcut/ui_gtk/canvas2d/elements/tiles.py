"""
Tiles of a shape zoomed in past the view.

A shape whose whole render would be larger than the canvas keeps a
whole buffer no larger than the view (blurred when drawn larger) and
draws over it the tiles of the part in view: TILE_PX square, in the
shape's pixels at a power-of-two resolution at or above the device's
(so a tile is drawn at most two times smaller), rendered on the
element worker pool. Each tile is an entry of the render budget.

A tile not rendered yet shows the nearest coarser one there is (up to
PARENT_LEVELS levels), else the whole buffer: no holes, and the drawing
settles to the exact tiles once they are rendered.

When the tiles a frame needs would take more than a share of the
budget (many large shapes in view), the canvas draws all of them a
level coarser (Canvas.tile_coarsen) until they fit, so they are not
evicted and rendered again over and over.
"""

from __future__ import annotations

import logging
import math
import weakref
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass
from typing import Any

import cairo
from gi.repository import GLib

from ....shared.util.render_budget import budget
from ...canvas import CanvasElement

logger = logging.getLogger(__name__)

TILE_PX = 256
TILE_BYTES = TILE_PX * TILE_PX * 4

# How many levels coarser a missing tile looks for one to show instead.
PARENT_LEVELS = 3

# The most tile renders submitted and not yet delivered to the main
# thread (finished ones included), over all shapes: what a burst of
# them can hold before the render budget counts it.
MAX_PENDING_TILES = 64
_in_flight: set[Future] = set()
# Canvases that had a tile wait for one of those: drawn again when one
# is delivered, whatever became of it.
_waiting: weakref.WeakSet = weakref.WeakSet()

# A tile that holds nothing: drawn as nothing, counted as a few bytes.
BLANK = None
BLANK_BYTES = 64

Rect = tuple[int, int, int, int]


@dataclass(frozen=True)
class TilePlan:
    """How a shape's tiles are drawn this frame."""

    #: log2 of the tiles' pixels per mm, and those pixels per mm.
    level: int
    ppm: float
    #: The shape's size in pixels at ppm (its local unit square).
    size_px: tuple[float, float]
    #: The part in view, in those pixels: (u0, v0, u1, v1), v down.
    visible: tuple[float, float, float, float]


def tile_level(device_ppm: float, coarsen: int) -> int:
    """The tile level for a device resolution, coarsen levels coarser."""
    return math.ceil(math.log2(device_ppm) - 1e-9) - coarsen


def finer_demand(plan: TilePlan, bounds: tuple) -> int:
    """
    The bytes of the tiles in view one level finer than plan, for a
    layer with content in bounds (u0, v0, u1, v1, in plan's pixels).
    """
    u0 = 2 * max(plan.visible[0], bounds[0])
    v0 = 2 * max(plan.visible[1], bounds[1])
    u1 = 2 * min(plan.visible[2], bounds[2])
    v1 = 2 * min(plan.visible[3], bounds[3])
    if u0 >= u1 or v0 >= v1:
        return 0
    t = TILE_PX
    columns = math.ceil(u1 / t) - math.floor(u0 / t)
    rows = math.ceil(v1 / t) - math.floor(v0 / t)
    return columns * rows * TILE_BYTES


class TileLayer:
    """
    The tiles of one layer of a shape (its base image or its ops), by
    (version, level, i, j). A render function makes a tile on a worker:
    render(plan, rect, job) gives a cairo surface of rect's size, or
    BLANK; job is what the caller snapshot on the main thread for it.
    """

    def __init__(
        self,
        uid: str,
        name: str,
        render: Callable[[TilePlan, Rect, Any], cairo.ImageSurface | None],
        on_ready: Callable[[], None],
    ):
        self._uid = uid
        self._name = name
        self._render = render
        self._on_ready = on_ready
        # key -> (surface or BLANK, x, y): the surface's origin in the
        # level's pixels.
        self._tiles: dict[tuple, tuple] = {}
        self._pending: dict[tuple, Future] = {}
        self._version = 0
        self._touch_epoch = -1
        # What the last draw drew: (exact tiles, coarser tiles in place
        # of missing ones, missing ones the fallback stood in for).
        self.drawn = (0, 0, 0)

    def __len__(self) -> int:
        return len(self._tiles)

    def invalidate(self):
        """Forgets every tile (the content changed)."""
        self._version += 1
        if not self._tiles and not self._pending:
            return
        self._tiles.clear()
        for future in self._pending.values():
            if future.cancel():
                _in_flight.discard(future)
        self._pending.clear()
        uid, name = self._uid, self._name
        budget.discard_where(
            lambda k: isinstance(k, tuple) and k[:3] == ("tile", uid, name)
        )

    def draw(
        self,
        ctx: cairo.Context,
        canvas,
        plan: TilePlan,
        size_px: tuple[float, float],
        bounds: tuple[float, float, float, float],
        fallback: Callable[[cairo.Context], None],
        request: bool,
        job: Any,
    ):
        """
        Draws the tiles in view, in the element's local Y-up unit space
        (ctx), the layer's pixels being size_px for that square. bounds
        (u0, v0, u1, v1) is where the layer has content; fallback draws
        the whole buffer, under the tiles missing. With request, missing
        tiles are rendered.
        """
        if canvas.tile_coarsen:
            canvas.tile_demand_finer += finer_demand(plan, bounds)
        u0 = max(plan.visible[0], bounds[0])
        v0 = max(plan.visible[1], bounds[1])
        u1 = min(plan.visible[2], bounds[2])
        v1 = min(plan.visible[3], bounds[3])
        if u0 >= u1 or v0 >= v1:
            self.drawn = (0, 0, 0)
            return
        t = TILE_PX
        level, version = plan.level, self._version
        needed: list[tuple[tuple, Rect]] = []
        for j in range(math.floor(v0 / t), math.ceil(v1 / t)):
            for i in range(math.floor(u0 / t), math.ceil(u1 / t)):
                x0 = max(i * t, math.floor(bounds[0]))
                y0 = max(j * t, math.floor(bounds[1]))
                x1 = min((i + 1) * t, math.ceil(bounds[2]))
                y1 = min((j + 1) * t, math.ceil(bounds[3]))
                if x1 > x0 and y1 > y0:
                    rect = (x0, y0, x1 - x0, y1 - y0)
                    needed.append(((version, level, i, j), rect))
        canvas.tile_demand += len(needed) * TILE_BYTES
        # Past what the canvas draws a level coarser after this frame:
        # nothing is rendered at this level, which would not fit.
        request = request and (
            canvas.tile_demand <= canvas.TILE_DEMAND_HIGH * budget.limit_bytes
        )

        wanted = {key for key, _rect in needed}
        for key in [k for k in self._pending if k not in wanted]:
            future = self._pending[key]
            if future.cancel():
                _in_flight.discard(future)
                del self._pending[key]

        tiles = self._tiles
        exact, parents, missing = [], [], []
        for key, rect in needed:
            i_j = key[2:]
            tile = tiles.get(key)
            if tile is not None:
                exact.append((key, rect, tile, 1))
                continue
            if request and key not in self._pending:
                if len(_in_flight) < MAX_PENDING_TILES:
                    self._submit(key, plan, rect, job)
                else:
                    _waiting.add(canvas)
            for up in range(1, PARENT_LEVELS + 1):
                scale = 1 << up
                parent_key = (
                    version,
                    level - up,
                    i_j[0] // scale,
                    i_j[1] // scale,
                )
                parent = tiles.get(parent_key)
                if parent is not None:
                    parents.append((parent_key, rect, parent, scale))
                    break
            else:
                missing.append(rect)
        self.drawn = (len(exact), len(parents), len(missing))

        epoch = canvas.render_epoch
        if epoch != self._touch_epoch:
            self._touch_epoch = epoch
            uid, name = self._uid, self._name
            canvas.touched.extend(
                ("tile", uid, name, *key)
                for key, _rect, _tile, _scale in exact + parents
            )

        local = ctx.get_matrix()
        ctx.save()
        ctx.translate(0, 1)
        ctx.scale(1.0 / size_px[0], -1.0 / size_px[1])
        # Tile edges meet exactly: each device pixel is in one tile.
        ctx.set_antialias(cairo.ANTIALIAS_NONE)
        if missing:
            ctx.save()
            for rect in missing:
                ctx.rectangle(*rect)
            ctx.clip()
            ctx.set_matrix(local)
            ctx.set_antialias(cairo.ANTIALIAS_DEFAULT)
            fallback(ctx)
            ctx.restore()
        for _key, rect, (surface, x, y), scale in parents + exact:
            if surface is BLANK:
                continue
            ctx.save()
            ctx.rectangle(*rect)
            ctx.clip()
            ctx.scale(scale, scale)
            ctx.set_source_surface(surface, x, y)
            pattern = ctx.get_source()
            pattern.set_extend(cairo.EXTEND_PAD)
            pattern.set_filter(cairo.FILTER_GOOD)
            ctx.paint()
            ctx.restore()
        ctx.restore()

    def _submit(self, key: tuple, plan: TilePlan, rect: Rect, job: Any):
        future = CanvasElement._executor.submit(self._render, plan, rect, job)
        self._pending[key] = future
        _in_flight.add(future)
        ref = weakref.ref(self)
        future.add_done_callback(
            lambda f: GLib.idle_add(_tile_done, ref, key, rect, f)
        )

    def _store(self, key: tuple, rect: Rect, surface):
        tiles = self._tiles
        tiles[key] = (surface, rect[0], rect[1])
        nbytes = (
            BLANK_BYTES
            if surface is BLANK
            else surface.get_stride() * surface.get_height()
        )

        def drop():
            tiles.pop(key, None)

        budget.put(("tile", self._uid, self._name, *key), nbytes, drop)


def _tile_done(ref, key: tuple, rect: Rect, future: Future) -> bool:
    """A tile render finished or was cancelled (main thread)."""
    _in_flight.discard(future)
    if _waiting and len(_in_flight) < MAX_PENDING_TILES:
        for canvas in list(_waiting):
            canvas.queue_draw_coalesced()
        _waiting.clear()
    layer = ref()
    if layer is None:
        return False
    if layer._pending.get(key) is future:
        del layer._pending[key]
    if future.cancelled() or key[0] != layer._version:
        return False
    try:
        surface = future.result()
    except Exception:
        logger.exception("A tile render failed")
        return False
    layer._store(key, rect, surface)
    layer._on_ready()
    return False
