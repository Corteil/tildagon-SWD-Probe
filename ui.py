"""Drawing helpers: palette, vector icons, progress ring and bar, text.

Everything draws with the origin at the centre of the 240x240 round display.
"""
import math

from . import look

try:
    from app_components.tokens import small_font_size, label_font_size
except ImportError:  # off the badge (tests)
    small_font_size, label_font_size = 13.5, 19.0

tiny_font_size = small_font_size * 0.8  # status line, toast, dense lists
TAU = 2 * math.pi
# Names of colours in look.py, which has them for each of the three sets. A tile's own colour is (r, g, b).
TEXT, MUTED, DIM, PICKED, OK, WARN, BAD = "TEXT", "MUTED", "DIM", "ACCENT", "OK", "WARN", "BAD"
TRACK = "TRACK"   # the empty part of a progress bar
inputs = None     # the shared buttons, once the app runs


def colour(c):
    if c == TRACK:
        return (0.35, 0.35, 0.35) if look.which() == 1 else look.colour(DIM)
    if isinstance(c, str):
        return look.colour(c)
    return look.colour(TEXT) if look.which() == 1 else c     # high contrast has no tile colours


def press(**does):
    """press(C="choose"): "C: choose", or "Enter: choose" after a press on a keyboard."""
    if inputs is None:
        return "  ".join(["%s: %s" % (k, does[k]) for k in sorted(does)])
    return inputs.hint(**does)


def picked(ctx, x, y, w, h):
    """The bar behind the picked line."""
    ctx.rgb(*colour(DIM)).rectangle(x, y, w, h).fill()


def more(ctx, x, y, up):
    """A small triangle: the list goes on this way."""
    d = -5 if up else 5
    ctx.rgb(*colour(MUTED)).move_to(x - 6, y - d).line_to(x + 6, y - d).line_to(x, y + d).close_path().fill()


def clip(s, n):  # fixed-length shortening; text() already fits to the screen edge
    return s if len(s) <= n else s[:n - 2] + ".."


RADIUS = 116  # usable radius of the round display, a little inside the glass


def _chord(y, size):
    """Width of the display at the top and bottom edge of a line of text centred on y."""
    edge = abs(y) + size / 2
    return 2 * math.sqrt(max(0.0, RADIUS * RADIUS - edge * edge))


def fit(ctx, s, avail, tail=0):
    """s, shortened with ".." until it is no wider than avail pixels (current font).
    With tail > 0 the last `tail` characters are kept (so a file extension survives)."""
    if ctx.text_width(s) <= avail:
        return s
    keep = s[-tail:] if tail else ""
    s = s[:-tail] if tail else s
    while len(s) > 1 and ctx.text_width(s + ".." + keep) > avail:
        s = s[:-1]
    return s + ".." + keep


def text(ctx, s, x, y, rgb=TEXT, size=None, align="c", tail=0):
    """Draw text, shortened if it would run off the round edge of the screen."""
    ctx.font_size = size or small_font_size
    ctx.text_align = ctx.LEFT if align == "l" else ctx.CENTER
    ctx.text_baseline = ctx.MIDDLE
    chord = _chord(y, ctx.font_size)
    if align == "l":
        s = fit(ctx, s, chord / 2 - x, tail)   # from x to the right edge of the chord
    else:
        s = fit(ctx, s, chord - 2 * abs(x), tail)
    ctx.rgb(*colour(rgb)).move_to(x, y).text(s)


def toast(ctx, msg, rgb=WARN):
    """A message on a dark band near the bottom, wrapped onto two lines if needed."""
    ctx.font_size = tiny_font_size
    first, second = msg, ""
    if ctx.text_width(msg) > _chord(82, tiny_font_size):
        cut = msg.rfind(" ", 0, 21)
        if cut > 0:
            first, second = msg[:cut], msg[cut + 1:]
    ctx.rgba(0, 0, 0, 0.9).rectangle(-100, 71, 200, 38 if second else 22).fill()
    text(ctx, first, 0, 82, rgb, tiny_font_size)
    if second:
        text(ctx, second, 0, 98, rgb, tiny_font_size)


def bar(ctx, x, y, w, h, frac, rgb):
    """Horizontal progress bar with its left edge at x."""
    frac = max(0.0, min(1.0, frac))
    ctx.rgb(*colour(TRACK)).rectangle(x, y, w, h).fill()
    if frac > 0:
        ctx.rgb(*colour(rgb)).rectangle(x, y, w * frac, h).fill()


def ring(ctx, frac, rgb, r=112, width=8):
    """Progress ring round the edge of the display, starting at the top."""
    frac = max(0.0, min(1.0, frac))
    ctx.line_width = width
    ctx.rgb(*colour(TRACK)).arc(0, 0, r, 0, TAU, 0).stroke()
    if frac > 0:
        ctx.rgb(*colour(rgb)).arc(0, 0, r, -TAU / 4, -TAU / 4 + TAU * frac, 0).stroke()


def dots(ctx, n, i, y, rgb):
    gap = 14
    x0 = -gap * (n - 1) / 2
    for k in range(n):
        ctx.rgb(*colour(rgb if k == i else TRACK)).arc(x0 + k * gap, y, 4 if k == i else 2.5, 0, TAU, 0).fill()


def chevron(ctx, x, y, direction, rgb=MUTED):
    ctx.line_width = 3
    ctx.rgb(*colour(rgb)).move_to(x - 5 * direction, y - 9).line_to(x + 5 * direction, y).line_to(x - 5 * direction, y + 9).stroke()


def header(ctx, link):
    text(ctx, link.label(), 0, -92, link.colour(), look.tiny())


# --- icons ---------------------------------------------------------------
# icon(ctx, name, cx, cy, s, rgb): s is the half-size in pixels.

def _line(ctx, x0, y0, x1, y1):
    ctx.move_to(x0, y0).line_to(x1, y1).stroke()


def _plug(ctx, cx, cy, s):
    ctx.rectangle(cx - s, cy - 0.45 * s, 0.9 * s, 0.9 * s).stroke()
    ctx.rectangle(cx + 0.1 * s, cy - 0.45 * s, 0.9 * s, 0.9 * s).stroke()
    _line(ctx, cx - 0.1 * s, cy - 0.2 * s, cx + 0.1 * s, cy - 0.2 * s)
    _line(ctx, cx - 0.1 * s, cy + 0.2 * s, cx + 0.1 * s, cy + 0.2 * s)


def _flash(ctx, cx, cy, s):
    """An arrow down to a chip, with its legs on both sides."""
    _line(ctx, cx, cy - s, cx, cy - 0.25 * s)
    ctx.move_to(cx - 0.35 * s, cy - 0.55 * s).line_to(cx, cy - 0.2 * s).line_to(cx + 0.35 * s, cy - 0.55 * s).stroke()
    ctx.rectangle(cx - 0.6 * s, cy + 0.2 * s, 1.2 * s, 0.85 * s).stroke()
    for k in (0.38, 0.625, 0.87):
        _line(ctx, cx - 0.9 * s, cy + k * s, cx - 0.6 * s, cy + k * s)
        _line(ctx, cx + 0.6 * s, cy + k * s, cx + 0.9 * s, cy + k * s)


def _folder(ctx, cx, cy, s):
    ctx.rectangle(cx - s, cy - 0.7 * s, 0.7 * s, 0.25 * s).stroke()
    ctx.rectangle(cx - s, cy - 0.45 * s, 2 * s, 1.2 * s).stroke()


def _memory(ctx, cx, cy, s):
    c = 0.5 * s
    for i in (-1, 0, 1):
        for j in (-1, 0, 1):
            ctx.rectangle(cx + i * 0.7 * s - c / 2, cy + j * 0.7 * s - c / 2, c, c).fill()


def _fuse(ctx, cx, cy, s):
    ctx.rectangle(cx - 0.6 * s, cy - 0.35 * s, 1.2 * s, 0.7 * s).stroke()
    _line(ctx, cx - s, cy, cx + s, cy)


def _core(ctx, cx, cy, s):
    ctx.move_to(cx - s, cy - 0.7 * s).line_to(cx - s, cy + 0.7 * s).line_to(cx - 0.1 * s, cy).close_path().fill()
    ctx.rectangle(cx + 0.3 * s, cy - 0.7 * s, 0.25 * s, 1.4 * s).fill()
    ctx.rectangle(cx + 0.75 * s, cy - 0.7 * s, 0.25 * s, 1.4 * s).fill()


def _serial(ctx, cx, cy, s):
    ctx.rectangle(cx - s, cy - 0.75 * s, 2 * s, 1.5 * s).stroke()
    ctx.move_to(cx - 0.6 * s, cy - 0.3 * s).line_to(cx - 0.2 * s, cy).line_to(cx - 0.6 * s, cy + 0.3 * s).stroke()
    _line(ctx, cx, cy + 0.35 * s, cx + 0.5 * s, cy + 0.35 * s)


def _settings(ctx, cx, cy, s):
    ctx.arc(cx, cy, 0.5 * s, 0, TAU, 0).stroke()
    for k in range(8):
        a = k * TAU / 8
        _line(ctx, cx + 0.7 * s * math.cos(a), cy + 0.7 * s * math.sin(a),
              cx + 1.0 * s * math.cos(a), cy + 1.0 * s * math.sin(a))


ICONS = {
    "connect": _plug, "flash": _flash, "files": _folder, "memory": _memory,
    "backup": _folder, "fuses": _fuse, "core": _core, "serial": _serial, "settings": _settings,
}


def icon(ctx, name, cx, cy, s, rgb):
    ctx.line_width = max(2, s / 9)
    ctx.rgb(*colour(rgb))
    ICONS[name](ctx, cx, cy, s)
