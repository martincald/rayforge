"""
Refuses an SVG whose elements are nested too deeply to be read.

raygeo and what walks the tree here call themselves for each level: some
500 levels of groups end in a RecursionError, some 15000 end the program.
"""

from gettext import gettext as _
from xml.parsers import expat

MAX_DEPTH = 300
"""Levels accepted. A drawing has a handful; tens are already unusual."""


class SvgDepthError(ValueError):
    """An SVG nested too deeply. The message is for the user."""


def check_depth(data: bytes) -> None:
    """
    Raises SvgDepthError for an SVG of more than MAX_DEPTH levels. It is
    read from start to end, never by level. Damaged XML is left to the
    reader that follows.
    """
    depth = 0

    def start(_name, _attributes):
        nonlocal depth
        depth += 1
        if depth > MAX_DEPTH:
            raise SvgDepthError(
                _(
                    "This SVG file has more than {levels} groups inside "
                    "each other, too many to import."
                ).format(levels=MAX_DEPTH)
            )

    def end(_name):
        nonlocal depth
        depth -= 1

    parser = expat.ParserCreate()
    parser.StartElementHandler = start
    parser.EndElementHandler = end
    try:
        parser.Parse(data, True)
    except expat.ExpatError:
        pass
