'''Stage 3b: paint the day's forecast as one rounded parchment chip at the panel's bottom middle.

A panel under one auto-sized chip: a stacked HI/LO numbers column on the left,
and the day's two composed lines — the event clause and the tail — on the right.
The chip is two tones — one flat opaque fill and one ink — because the Spectra6
dither renders a gradient, a texture or any transparency as mottling; the rounded
corners reveal the art, they do not blend it.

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
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from forecats_pipeline.contracts import Occasion, WeatherToday

__all__ = ["chip_rect", "fit_to_width", "overlay_forecast", "panel_occasion"]

# The chip is sized in pixels and auto-sized to its content, not in fractions of
# the panel: it is a caption on the art, and the art is the picture.
_FONT_PX = 15
_PAD_PX = 10
_GAP_PX = 10
# The optical gap between the numbers column and the words column.
_WORD_GAP_PX = 2 * _GAP_PX
_MARGIN_PX = 12
# Height allocated for one line of text including leading. Two lines stacked
# give the chip its content-independent height.
_LINE_H_PX = _FONT_PX + 6
# The chip's non-text width: padding both sides and the gap between columns.
# chip_rect and the fit budget both read this, so a layout change cannot
# leave one of them spelling the same sum differently.
_FIXED_PX = 2 * _PAD_PX + _WORD_GAP_PX

# The outline goes around the whole chip: a rule on the top edge only would leave
# a floating chip's bottom edge bare.
_RADIUS_PX = 8
_OUTLINE_PX = 2

# Two tones only, and the fill flat: a lighter fill, a gradient across it, or any
# alpha over the art reads as mottling once the Spectra6 dither has been over the
# panel.
_PARCHMENT = (241, 232, 210)
_INK = (36, 27, 18)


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

    The chip is auto-sized to its content: the caller measures the HI/LO column
    and the words column and passes their widths, and the chip is the two
    columns, the gap and the padding. Centred horizontally, its bottom edge
    _MARGIN_PX above the panel's bottom edge, and never wider than the panel.

    The height is constant — two text lines plus padding — and never varies with
    the content, because the caption's bottom-clearance clause is written before
    anyone knows the forecast.
    """
    # Capped at the panel because a wider box gives x0 below zero, and a negative
    # x0 is a composite with nowhere to put the box.
    chip_w = min(width, int(_FIXED_PX + numbers_w + words_w))
    chip_h = 2 * _LINE_H_PX + 2 * _PAD_PX
    return (width - chip_w) // 2, height - _MARGIN_PX - chip_h, chip_w, chip_h


def fit_to_width(text: str, font_path: Path, size: int, max_width: float) -> ImageFont.FreeTypeFont:
    """The font at `size`, shrunk a point at a time until `text` fits `max_width`.

    Every line of the chip goes through this. The chip is auto-sized to its
    lines, so `max_width` is the room the panel leaves beside them and the
    shrinking is a backstop for one line too long in a panel too narrow for it,
    not a chip too wide — no condition string reaches it at the widths the
    pipeline renders. The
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


def _degrees_f(celsius: float) -> int:
    # The card is read in Fahrenheit; every value upstream is Celsius and stays so.
    return round(celsius * 9 / 5 + 32)


def _draw_chip(canvas: Image.Image, weather: WeatherToday, font_path: Path) -> None:
    width, height = canvas.size
    hi = f"HI {_degrees_f(weather.temperature_high_c)}°"
    lo = f"LO {_degrees_f(weather.temperature_low_c)}°"
    line_one = weather.chip_lines[0]
    line_two = weather.chip_lines[1]

    # The room the panel leaves for the text columns beside the gap and padding.
    budget = width - _FIXED_PX
    # Numbers column: the wider of the two stacked lines.
    numbers_font = fit_to_width(hi, font_path, _FONT_PX, budget)
    numbers_font_lo = fit_to_width(lo, font_path, _FONT_PX, budget)
    numbers_w = max(numbers_font.getlength(hi), numbers_font_lo.getlength(lo))
    # The words column is fitted against what is left after the numbers column's
    # measured width, not the whole budget: two columns fitted independently can
    # each reach past their share and sum beyond the panel.
    # Clamped at zero because a numbers column wider than the room the panel
    # leaves would hand fit_to_width a negative width no font size fits, and the
    # shrink floor would be the only thing stopping that loop.
    words_budget = max(0, budget - numbers_w)
    words_font = fit_to_width(line_one, font_path, _FONT_PX, words_budget)
    words_font_two = fit_to_width(line_two, font_path, _FONT_PX, words_budget)
    words_w = max(words_font.getlength(line_one), words_font_two.getlength(line_two))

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

    # Vertical centers for the two lines within the chip.
    y_line1 = _PAD_PX + _LINE_H_PX // 2
    y_line2 = _PAD_PX + _LINE_H_PX + _LINE_H_PX // 2
    x_numbers = _PAD_PX
    x_words = _PAD_PX + int(numbers_w) + _WORD_GAP_PX

    # Stacked HI / LO column.
    draw.text((x_numbers, y_line1), hi, font=numbers_font, fill=_INK, anchor="lm")
    draw.text((x_numbers, y_line2), lo, font=numbers_font_lo, fill=_INK, anchor="lm")
    # Words that do not fit the room the panel left them are not drawn, because
    # the chip is one flat opaque rectangle and a word cut to it is half a glyph
    # on the art.
    if words_w <= words_budget:
        # Two composed lines: event clause on top, tail below.
        draw.text((x_words, y_line1), line_one, font=words_font, fill=_INK, anchor="lm")
        draw.text((x_words, y_line2), line_two, font=words_font_two, fill=_INK, anchor="lm")

    canvas.alpha_composite(chip, (x0, y0))


def _as_png(canvas: Image.Image) -> bytes:
    buffer = BytesIO()
    canvas.convert("RGB").save(buffer, format="PNG")
    return buffer.getvalue()
