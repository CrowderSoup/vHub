"""{% board_svg board %}: the board as an inline SVG, for the card on Home
and the slide on the idle screen. No JS, and its colours are CSS classes
(hub.css), so it follows the light and dark themes by itself."""

from django import template
from django.utils.html import format_html
from django.utils.safestring import mark_safe

from ..models import COLORS, HEIGHT, WIDTH, WIDTHS

register = template.Library()


def _thin(points, step):
    """Drops points closer than `step` to the last one kept: a small picture
    doesn't need every point, and Home's HTML stays small."""
    pairs = list(zip(points[0::2], points[1::2]))
    if len(pairs) <= 2 or step <= 0:
        return pairs
    kept = [pairs[0]]
    for x, y in pairs[1:-1]:
        lx, ly = kept[-1]
        if (x - lx) ** 2 + (y - ly) ** 2 >= step * step:
            kept.append((x, y))
    kept.append(pairs[-1])
    return kept


def path_d(points, step=0):
    pairs = _thin(points, step)
    if not pairs:
        return ""
    (x0, y0), rest = pairs[0], pairs[1:]
    if not rest:
        return f"M{x0} {y0}l0 0"  # a dot: a round cap on nothing
    # As board.js draws it: through the midpoints, bending at each point.
    d = [f"M{x0} {y0}"]
    for (x, y), (nx, ny) in zip(rest, rest[1:]):
        d.append(f"Q{x} {y} {(x + nx) / 2:g} {(y + ny) / 2:g}")
    lx, ly = rest[-1]
    d.append(f"L{lx} {ly}")
    return "".join(d)


@register.simple_tag
def board_svg(strokes, step=0, label="The board"):
    paths = []
    for s in strokes:
        color = s.color if s.color in COLORS else "ink"
        width = s.width if s.width in WIDTHS else "pen"
        d = path_d(s.points, step)
        if d:
            paths.append(f'<path class="bc-{color} bw-{width}" d="{d}"/>')
    return format_html(
        '<svg class="board-svg" viewBox="0 0 {} {}" preserveAspectRatio="xMidYMid meet" role="img" aria-label="{}">{}</svg>',
        WIDTH,
        HEIGHT,
        label,
        mark_safe("".join(paths)),  # numbers and whitelisted class names only
    )
