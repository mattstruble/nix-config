'''Stage 3b: paint the day's forecast as one rounded parchment chip at the panel's bottom middle.

A panel under one auto-sized chip: the condition glyph, the day's high and low,
and the day's condition in words, on a single line. The chip is two tones — one
flat opaque fill and one ink — because the Spectra6 dither renders a gradient,
a texture or any transparency as mottling; the rounded corners reveal the art,
they do not blend it.

The numbers come from the `DayContext` and never from the model, for one
reason: a model that can render `16°` can render `86°`, and a wrong temperature
on a wall nobody is watching is a wrong temperature forever, with no log that
says so. The render supplies the art; the numbers come from the forecast.

The chip describes the day and not the hour it was drawn at, so nothing here
reads the panel time or the live reading: the composite runs at ~03:00, where
the panel time is night, and a moon over a chip stating the day's high and low
states two skies at once.

The composite is a pure function of the base render and the forecast, and the
base render's bytes are never written over: the pipeline composites the chip
onto the render as drawn, publishes the result as the day's weather variant,
and dithers the e-ink derivative from that composite. With no font nothing is
drawn and the base render's own bytes come back unchanged.
'''

from io import BytesIO
from math import cos, pi, sin
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from day_context import WeatherCondition
from forecats_pipeline.contracts import Occasion, WeatherToday, weather_words

__all__ = ["chip_rect", "fit_to_width", "glyph_tile", "overlay_forecast", "panel_occasion"]

# The chip is sized in pixels and auto-sized to its content, not in fractions of
# the panel: it is a caption on the art, and the art is the picture.
_FONT_PX = 15
_PAD_PX = 10
_GAP_PX = 10
_MARGIN_PX = 12
_GLYPH_H_PX = _FONT_PX + 6
_TEXT_H_PX = _FONT_PX + 4

# The outline goes around the whole chip: a rule on the top edge only would leave
# a floating chip's bottom edge bare.
_RADIUS_PX = 8
_OUTLINE_PX = 2

# Two tones only, and the fill flat: a lighter fill, a gradient across it, or any
# alpha over the art reads as mottling once the Spectra6 dither has been over the
# panel.
_PARCHMENT = (241, 232, 210)
_INK = (36, 27, 18)

_GLYPH_TILE = 256


def panel_occasion(occasions: tuple[Occasion, ...]) -> str | None:
    """The one occasion a day is about: the first of them, as the plate names it.

    The published prompt artefact carries the same title, so which of several
    events a panel picks is decided here and nowhere else.
    """
    return occasions[0].title if occasions else None


def chip_rect(
    width: int, height: int, *, numbers_w: float, words_w: float
) -> tuple[int, int, int, int]:
    """The chip's placement as (x, y, chip_w, chip_h).

    The chip is auto-sized to its content on one line: the caller measures the
    HI/LO line and the words line and passes their widths, and the chip is the
    glyph, the two lines, the gaps and the padding, so no line is ever shrunk
    into a fixed column. Centred horizontally, its bottom edge _MARGIN_PX above
    the panel's bottom edge.
    """
    chip_w = int(2 * _PAD_PX + _GLYPH_H_PX + 3 * _GAP_PX + numbers_w + words_w)
    chip_h = max(_GLYPH_H_PX, _TEXT_H_PX) + 2 * _PAD_PX
    return (width - chip_w) // 2, height - _MARGIN_PX - chip_h, chip_w, chip_h


def fit_to_width(text: str, font_path: Path, size: int, max_width: float) -> ImageFont.FreeTypeFont:
    """The font at `size`, shrunk a point at a time until `text` fits `max_width`.

    Every line of the chip goes through this. The chip is auto-sized to its
    lines, so `max_width` is the room the panel leaves beside them and the
    shrinking is a backstop for a panel too narrow to carry the chip at all —
    no condition string reaches it at the widths the pipeline renders. The
    shrinking is best-effort and stops at the 8-point floor: a line still too
    long there is returned at the floor rather than refused, because a chip the
    renderer must draw is worth more than a small overflow.
    """
    font = ImageFont.truetype(str(font_path), size)
    while font.getlength(text) > max_width and font.size > 8:
        font = ImageFont.truetype(str(font_path), font.size - 1)
    return font


def overlay_forecast(
    panel: Path,
    weather: WeatherToday,
    *,
    font_path: Path | None = None,
) -> bytes:
    """Return the panel with the caption chip composited at its bottom middle.

    The panel is read and never written: the bytes come back and the caller
    decides where the composite is published. With no `font_path` nothing is drawn
    and the panel's bytes come back unchanged. `font_path` must be a file in the
    nix store: a font resolved from a system path is a pipeline that works until
    the host changes.
    """
    source = Path(panel).read_bytes()
    if font_path is None:
        return source
    with Image.open(panel) as opened:
        canvas = opened.convert("RGBA")
    _draw_chip(canvas, weather, font_path)
    return _as_png(canvas)


def _draw_chip(canvas: Image.Image, weather: WeatherToday, font_path: Path) -> None:
    width, height = canvas.size
    hi_lo = f"HI {round(weather.temperature_high_c)}° · LO {round(weather.temperature_low_c)}°"
    words = weather_words(weather.condition)

    # The room the panel leaves for one line beside the glyph and the other
    # line: a line only shrinks in a panel too narrow to carry the chip.
    budget = width - 2 * _PAD_PX - _GLYPH_H_PX - 3 * _GAP_PX
    numbers_font = fit_to_width(hi_lo, font_path, _FONT_PX, budget)
    words_font = fit_to_width(words, font_path, _FONT_PX, budget)
    numbers_w = numbers_font.getlength(hi_lo)
    words_w = words_font.getlength(words)

    x0, y0, chip_w, chip_h = chip_rect(width, height, numbers_w=numbers_w, words_w=words_w)

    chip = Image.new("RGBA", (chip_w, chip_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(chip)
    draw.rounded_rectangle(
        (0, 0, chip_w - 1, chip_h - 1),
        radius=_RADIUS_PX,
        fill=_PARCHMENT,
        outline=_INK,
        width=_OUTLINE_PX,
    )

    middle = chip_h // 2
    # The day variant whatever the panel time says, for the reason in the module
    # docstring: the chip states the day.
    glyph = glyph_tile(weather.condition, True).resize(
        (_GLYPH_H_PX, _GLYPH_H_PX), Image.LANCZOS
    )
    chip.paste(glyph, (_PAD_PX, middle - _GLYPH_H_PX // 2), glyph)

    draw.text(
        (_PAD_PX + _GLYPH_H_PX + _GAP_PX, middle),
        hi_lo,
        font=numbers_font,
        fill=_INK,
        anchor="lm",
    )
    # The glyph and the words are the day's condition through the one mapping the
    # published page uses, so a thunderstorm glyph never sits beside "Snow
    # falling".
    draw.text(
        (_PAD_PX + _GLYPH_H_PX + _GAP_PX + int(numbers_w) + _GAP_PX * 2, middle),
        words,
        font=words_font,
        fill=_INK,
        anchor="lm",
    )

    canvas.alpha_composite(chip, (x0, y0))


# ---------------------------------------------------------------- glyphs
# Each glyph draws into a 256x256 RGBA tile; the chip scales the tile down.
# Every part is the one ink: on the flat fill a light or saturated fill is a
# shape the dither cannot resolve, and the shapes alone carry the condition.


def _new_tile() -> Image.Image:
    return Image.new("RGBA", (_GLYPH_TILE, _GLYPH_TILE), (0, 0, 0, 0))


def _sun(tile: Image.Image, cx: int, cy: int, r: int) -> None:
    d = ImageDraw.Draw(tile)
    d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=_INK)
    for i in range(8):
        angle = i * pi / 4
        x0, y0 = cx + cos(angle) * r * 1.35, cy + sin(angle) * r * 1.35
        x1, y1 = cx + cos(angle) * r * 1.8, cy + sin(angle) * r * 1.8
        d.line((x0, y0, x1, y1), fill=_INK, width=14)


def _moon(tile: Image.Image, cx: int, cy: int, r: int) -> None:
    disc = _new_tile()
    ImageDraw.Draw(disc).ellipse((cx - r, cy - r, cx + r, cy + r), fill=_INK)
    bite = Image.new("L", tile.size, 0)
    ImageDraw.Draw(bite).ellipse(
        (cx - r // 3, cy - int(r * 1.4), cx + int(r * 1.9), cy + int(r * 1.0)), fill=255
    )
    # Where the bite mask is set the disc's alpha goes to zero: a crescent is
    # a disc with a bite composited out of it, not a drawn shape.
    disc.putalpha(Image.composite(Image.new("L", tile.size, 0), disc.getchannel("A"), bite))
    tile.alpha_composite(disc)


def _cloud(tile: Image.Image, cx: int, cy: int, s: int) -> None:
    d = ImageDraw.Draw(tile)
    d.ellipse((cx - s, cy - s * 0.55, cx + s * 0.1, cy + s * 0.55), fill=_INK)
    d.ellipse((cx - s * 0.45, cy - s, cx + s * 0.55, cy), fill=_INK)
    d.ellipse((cx, cy - s * 0.45, cx + s, cy + s * 0.55), fill=_INK)
    d.rectangle((cx - s * 0.6, cy, cx + s * 0.7, cy + s * 0.55), fill=_INK)


def _drops(tile: Image.Image, cy: int) -> None:
    d = ImageDraw.Draw(tile)
    for x in (96, 128, 160):
        d.line((x + 6, cy, x - 4, cy + 40), fill=_INK, width=12)


def _flakes(tile: Image.Image, cy: int) -> None:
    d = ImageDraw.Draw(tile)
    for x in (96, 128, 160):
        d.line((x - 10, cy + 10, x + 10, cy + 30), fill=_INK, width=8)
        d.line((x - 10, cy + 30, x + 10, cy + 10), fill=_INK, width=8)
        d.line((x, cy, x, cy + 40), fill=_INK, width=8)


def _bolt(tile: Image.Image, cy: int) -> None:
    ImageDraw.Draw(tile).polygon(
        (
            (140, cy),
            (110, cy + 44),
            (132, cy + 44),
            (112, cy + 84),
            (162, cy + 34),
            (138, cy + 34),
            (160, cy),
        ),
        fill=_INK,
    )


def _fog(tile: Image.Image, cy: int) -> None:
    d = ImageDraw.Draw(tile)
    for i, y in enumerate((cy, cy + 26, cy + 52)):
        d.rounded_rectangle((70 + i * 12, y, 186 - i * 12, y + 14), radius=7, fill=_INK)


def glyph_tile(condition: WeatherCondition, daylight: bool) -> Image.Image:
    """One glyph per condition; sun and moon swap with day and night.

    Only the enum: a caller holding a bare condition string maps it here, so a
    misspelt label fails at that boundary instead of silently drawing the
    plain cloud. The enum's own `unknown` member draws that plain cloud — a
    sky the source did not describe gets no invented one.
    """
    tile = _new_tile()
    match condition.value:
        case "clear":
            if daylight:
                _sun(tile, 128, 128, 62)
            else:
                _moon(tile, 128, 128, 70)
        case "mainly-clear":
            if daylight:
                _sun(tile, 150, 100, 44)
            else:
                _moon(tile, 150, 100, 50)
            _cloud(tile, 110, 160, 58)
        case "partly-cloudy":
            if daylight:
                _sun(tile, 156, 96, 42)
            else:
                _moon(tile, 156, 96, 48)
            _cloud(tile, 108, 158, 62)
        case "overcast":
            _cloud(tile, 100, 130, 56)
            _cloud(tile, 156, 118, 44)
        case "fog":
            _cloud(tile, 128, 96, 52)
            _fog(tile, 150)
        case "drizzle" | "rain":
            _cloud(tile, 128, 100, 60)
            _drops(tile, 168)
        case "snow" | "freezing-precipitation":
            _cloud(tile, 128, 100, 60)
            _flakes(tile, 168)
        case "thunderstorm":
            _cloud(tile, 128, 92, 62)
            _bolt(tile, 148)
        case _:
            _cloud(tile, 128, 128, 60)
    return tile


def _as_png(canvas: Image.Image) -> bytes:
    buffer = BytesIO()
    canvas.convert("RGB").save(buffer, format="PNG")
    return buffer.getvalue()
