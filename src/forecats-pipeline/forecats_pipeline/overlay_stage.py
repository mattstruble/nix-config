'''Stage 3b: paint the day's forecast as a caption strip along the panel's bottom edge.

A full-bleed panel under one opaque parchment bar across the bottom: the
condition glyph, the day's high and low, and the day's condition in words. The
strip is two tones — one flat fill and one ink — because the Spectra6 dither
renders a gradient, a texture or any transparency as mottling.

The numbers come from the `DayContext` and never from the model, for one
reason: a model that can render `16°` can render `86°`, and a wrong temperature
on a wall nobody is watching is a wrong temperature forever, with no log that
says so. The render supplies the art; the numbers come from the forecast.

The strip describes the day and not the hour it was drawn at, so nothing here
reads the panel time or the live reading: the composite runs at ~03:00, where
the panel time is night, and a moon over a strip stating the day's high and low
states two skies at once.

The composite is a pure function of the base render and the forecast, and the
base render's bytes are never written over: the pipeline composites the strip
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

__all__ = ["fit_to_width", "glyph_tile", "overlay_forecast", "panel_occasion", "strip_rect"]

# The strip is sized in fractions of the panel, not in points, so it is the same
# fraction of the picture whatever the render resolution turns out to be.
_STRIP_HEIGHT_FRACTION = 1 / 6
_PAD_FRACTION = 0.06
_GLYPH_FRACTION = 0.76
_TEXT_SIZE_FRACTION = 0.32
# The share of the space left after the glyph that the HI/LO column takes; the
# words take the rest, which is the wider of the two columns and carries the
# longer of the two lines.
_NUMBERS_FRACTION = 0.34

# The rule is a fixed pixel width and not a fraction of the band: it is the seam
# between the art and the strip, and a seam that grew with the panel would be a
# band.
_RULE_PX = 3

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


def _strip_slots(width: int, band_h: int) -> tuple[int, int, int, int, int, int]:
    """The strip's geometry as (glyph x, glyph size, HI/LO x, HI/LO width,
    words x, words width).

    One source for the columns' offsets and widths, so a column's own rendered
    width can never push the next column off the strip's right edge.
    """
    pad = max(2, int(band_h * _PAD_FRACTION))
    glyph_h = int(band_h * _GLYPH_FRACTION)
    numbers_x = pad + glyph_h + pad
    numbers_w = max(1, int((width - numbers_x - pad) * _NUMBERS_FRACTION))
    words_x = numbers_x + numbers_w + pad
    return pad, glyph_h, numbers_x, numbers_w, words_x, max(1, width - words_x - pad)


def strip_rect(width: int, height: int) -> tuple[int, int, int, int]:
    """The strip's placement as (x, y, width, height).

    The full width along the bottom, its height a fraction of the panel, so the
    strip is the same fraction of the picture at any render resolution.
    """
    band_h = max(1, int(height * _STRIP_HEIGHT_FRACTION))
    return 0, height - band_h, width, band_h


def fit_to_width(text: str, font_path: Path, size: int, max_width: float) -> ImageFont.FreeTypeFont:
    """The font at `size`, shrunk a point at a time until `text` fits `max_width`.

    Every line of the strip goes through this. The shrinking is best-effort and
    stops at the 8-point floor: a line still too long there is returned at the
    floor rather than refused, because a strip the renderer must draw is worth
    more than a small overflow. No valid strip content reaches that floor —
    `WeatherToday` refuses temperatures outside the humane physical range at
    its boundary, which bounds the digits of every drawn line, and the words are
    the longest wording the one mapping carries, which fits its own column — so
    the floor is a backstop for content that should never arrive, not a state the
    strip is designed to be read in.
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
    """Return the panel with the caption strip painted across its bottom edge.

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
    _draw_strip(canvas, weather, font_path)
    return _as_png(canvas)


def _draw_strip(canvas: Image.Image, weather: WeatherToday, font_path: Path) -> None:
    width, height = canvas.size
    x0, y0, band_w, band_h = strip_rect(width, height)

    draw = ImageDraw.Draw(canvas)
    draw.rectangle((x0, y0, x0 + band_w - 1, y0 + band_h - 1), fill=_PARCHMENT)
    draw.rectangle((x0, y0, x0 + band_w - 1, y0 + _RULE_PX - 1), fill=_INK)

    pad, glyph_h, numbers_x, numbers_w, words_x, words_w = _strip_slots(width, band_h)
    # Centred on the band under the rule and not on the whole band, or the rule
    # would sit under half the type.
    middle = y0 + _RULE_PX + (band_h - _RULE_PX) // 2
    size = max(8, int(band_h * _TEXT_SIZE_FRACTION))

    # The day variant whatever the panel time says, for the reason in the module
    # docstring: the strip states the day.
    glyph = glyph_tile(weather.condition, True).resize((glyph_h, glyph_h), Image.LANCZOS)
    canvas.paste(glyph, (x0 + pad, middle - glyph_h // 2), glyph)

    hi_lo = f"HI {round(weather.temperature_high_c)}° · LO {round(weather.temperature_low_c)}°"
    draw.text(
        (x0 + numbers_x, middle),
        hi_lo,
        font=fit_to_width(hi_lo, font_path, size, numbers_w),
        fill=_INK,
        anchor="lm",
    )
    # The glyph and the words are the day's condition through the one mapping the
    # published page uses, so a thunderstorm glyph never sits beside "Snow
    # falling".
    words = weather_words(weather.condition)
    draw.text(
        (x0 + words_x, middle),
        words,
        font=fit_to_width(words, font_path, size, words_w),
        fill=_INK,
        anchor="lm",
    )


# ---------------------------------------------------------------- glyphs
# Each glyph draws into a 256x256 RGBA tile; the strip scales the tile down.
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
