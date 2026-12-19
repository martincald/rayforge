"""
The canvas cut in z-order for a move: runs of still and moving drawing.

A frame draws the elements in one pass, each element's own drawing
before its children's (the z-order), then the overlays. While a
selection is dragged, only the moving elements change, so the pass is
cut into maximal runs of consecutive drawings that stay still or move
together: the first run also holds what draw_frame draws underneath
(the grid). Each run is drawn once into a layer of view tiles (see
view_tiles), and a drag frame composites the layers in order, the
moving ones at the drag's offset: what moves stays below what it was
below and above what it was above.

An element that draws nothing (the default drawing of a clear
background, no buffer) starts no run, so the transparent containers
(layers, the root) do not cut a selection on several layers apart.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

import cairo

from .element import CanvasElement

if TYPE_CHECKING:
    from collections.abc import Collection


def draws_nothing(elem: CanvasElement) -> bool:
    """
    Whether elem's own drawing leaves every pixel as it was: the base
    drawing of a fully clear background, with no buffer to paint.
    """
    return (
        type(elem).draw is CanvasElement.draw
        and len(elem.background) == 4
        and elem.background[3] == 0
        and not (elem.buffered and elem.surface is not None)
    )


class RunPlan:
    """
    The runs of a canvas for a move. Run 0 is still and holds what is
    drawn under the elements; runs then alternate between moving and
    still.
    """

    def __init__(
        self,
        root: CanvasElement,
        moving: list[bool],
        own: dict[CanvasElement, int],
        span: dict[CanvasElement, tuple[int, int]],
    ):
        self.root = root
        #: Per run, whether it moves.
        self.moving = moving
        self._own = own
        self._span = span

    @property
    def moving_runs(self) -> int:
        return sum(self.moving)

    @classmethod
    def build(
        cls,
        root: CanvasElement,
        moving_roots: Collection[CanvasElement],
        max_moving_runs: int,
    ) -> RunPlan | None:
        """
        The plan of root's tree with moving_roots (and everything under
        them) moving; None when it takes more than max_moving_runs
        moving runs, or when a container holding both still and moving
        drawing renders in a way of its own (render overridden), which
        a run could not reproduce.
        """
        moving_set = set(moving_roots)
        runs = [False]
        own: dict[CanvasElement, int] = {}
        span: dict[CanvasElement, tuple[int, int]] = {}

        class _Infeasible(Exception):
            pass

        def visit(elem: CanvasElement, moving: bool) -> tuple[int, int] | None:
            moving = moving or elem in moving_set
            if not elem.visible:
                return None
            bounds: tuple[int, int] | None = None
            if not draws_nothing(elem):
                if runs[-1] != moving:
                    runs.append(moving)
                    if moving and sum(runs) > max_moving_runs:
                        raise _Infeasible
                own[elem] = len(runs) - 1
                bounds = (own[elem], own[elem])
            for child in elem.children:
                sub = visit(child, moving)
                if sub is not None:
                    bounds = (sub[0] if bounds is None else bounds[0], sub[1])
            if bounds is None:
                return None
            if (
                bounds[0] != bounds[1]
                and type(elem).render is not CanvasElement.render
            ):
                raise _Infeasible
            span[elem] = bounds
            return bounds

        try:
            visit(root, False)
        except _Infeasible:
            return None
        return cls(root, runs, own, span)

    def render(self, ctx: cairo.Context, run: int):
        """
        Renders the elements whose own drawing is in run, each under the
        transforms and clips of its ancestors as root.render applies
        them, and nothing else.
        """
        self._render(ctx, self.root, run)

    def _render(self, ctx: cairo.Context, elem: CanvasElement, run: int):
        bounds = self._span.get(elem)
        if bounds is None or not bounds[0] <= run <= bounds[1]:
            return
        if bounds[0] == bounds[1]:
            # All of it is in the run: its own render, overrides and all.
            elem.render(ctx)
            return
        # As CanvasElement.render, keeping to the run.
        ctx.save()
        ctx.transform(cairo.Matrix(*elem.transform.for_cairo()))
        if elem.clip:
            ctx.rectangle(0, 0, elem.width, elem.height)
            ctx.clip()
        if self._own.get(elem) == run:
            elem.draw(ctx)
        for child in elem.children:
            self._render(ctx, child, run)
        ctx.restore()


def moving_closure(roots: Iterable[CanvasElement]) -> set[CanvasElement]:
    """The roots and everything under them."""
    out: set[CanvasElement] = set()
    for elem in roots:
        out.add(elem)
        out.update(elem.get_all_children_recursive())
    return out
