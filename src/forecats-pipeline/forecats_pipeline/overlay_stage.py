'''Stage 3b: draw the weather card into the panel's lower-left corner.

The card is the layout the owner approved, vendored at
`reference/card_proto_v2.py` and laid out against the sample panel at
`reference/panel-2026-12-12.png`: a glass panel — the art under the card
blurred, tinted and rounded — carrying the live current temperature, a Hi/Lo
stack of the day's bounds and the condition. The prototype's date-and-time
stamp is gone: the owner removed it after approving the layout (2026-12-12),
and the freed space went to the temperature.

The numbers come from the `DayContext` and never from the model, for one
reason: a model that can render `16°` can render `86°`, and a wrong temperature
on a wall nobody is watching is a wrong temperature forever, with no log that
says so. The render supplies the art; the numbers come from the forecast.

The live reading is always "now", never the card's day: the redraw/backfill
path (`FORECATS_FOR_DAY` in the RUNBOOK) re-runs the nightly for an earlier
date, so a redrawn past day's card carries the redraw moment's temperature
beside that day's Hi/Lo, with nothing recording which moment the reading
belongs to.

The composite is a pure function of the base render and the forecast, and the
base render's bytes are never written over: the pipeline composites the card
onto the render as drawn, publishes the result as the day's weather variant,
and dithers the e-ink derivative from that composite. With no font nothing is
drawn and the base render's own bytes come back unchanged.
'''

from io import BytesIO
from math import cos, pi, sin
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from day_context import WeatherCondition
from forecats_pipeline.contracts import Occasion, WeatherToday, weather_words

__all__ = ["card_rect", "fit_to_width", "glyph_tile", "overlay_forecast", "panel_occasion"]


def _text_bounds(card_w: int) -> tuple[int, int]:
    """The text column's left offset within the card and its usable width.

    One source for the geometry every line is fitted to, so a line's own
    rendered width can never move the next line off the card's right edge.
    """
    left = int(card_w * 0.42)
    right = card_w - int(card_w * 0.05)
    return left, right - left

# The card is sized in fractions of the panel, not in points, so it is the same
# fraction of the picture whatever the render resolution turns out to be.
_CARD_WIDTH_FRACTION = 0.38
_CARD_HEIGHT_FRACTION = 0.36
_MARGIN_FRACTION = 0.045
_RADIUS_FRACTION = 0.14

# The tint the owner approved at alpha 92 — more of the picture through than
# the flat plate's 178 let — over the blurred art of the card region itself.
_TINT_ALPHA = 92
_TINT_COLOUR = (14, 16, 24, _TINT_ALPHA)

_GLYPH_TILE = 256
_WARM = (250, 244, 214, 255)
_COOL = (222, 226, 234, 255)
_RAIN = (168, 200, 232, 255)
_BOLT = (244, 224, 130, 255)


def panel_occasion(occasions: tuple[Occasion, ...]) -> str | None:
    """The one occasion a day is about: the first of them, as the plate names it.

    The published prompt artefact carries the same title, so which of several
    events a panel picks is decided here and nowhere else.
    """
    return occasions[0].title if occasions else None


def card_rect(width: int, height: int) -> tuple[int, int, int, int, int]:
    """The card's placement as (x, y, width, height, corner radius).

    Lower-left at the margin, sized in fractions of the panel, so the card is
    the same fraction of the picture at any render resolution.
    """
    card_w = int(width * _CARD_WIDTH_FRACTION)
    card_h = int(height * _CARD_HEIGHT_FRACTION)
    margin = int(height * _MARGIN_FRACTION)
    return margin, height - margin - card_h, card_w, card_h, int(card_h * _RADIUS_FRACTION)


def fit_to_width(text: str, font_path: Path, size: int, max_width: float) -> ImageFont.FreeTypeFont:
    """The font at `size`, shrunk a point at a time until `text` fits `max_width`.

    Every line of the card goes through this. The shrinking is best-effort and
    stops at the 8-point floor: a line still too long there is returned at the
    floor rather than refused, because a card the renderer must draw is worth
    more than a small overflow. No valid card content reaches that floor —
    `WeatherToday` refuses temperatures outside the humane physical range at
    its boundary, which bounds the digits of every drawn line — so the floor
    is a backstop for content that should never arrive, not a state the card
    is designed to be read in.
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
    """Return the panel with the weather card composited into its lower-left.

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
    _draw_card(canvas, weather, font_path)
    return _as_png(canvas)


def _draw_card(canvas: Image.Image, weather: WeatherToday, font_path: Path) -> None:
    width, height = canvas.size
    x0, y0, card_w, card_h, radius = card_rect(width, height)

    glass = canvas.crop((x0, y0, x0 + card_w, y0 + card_h)).filter(
        ImageFilter.GaussianBlur(radius=max(6, card_w // 40))
    )
    glass = Image.alpha_composite(glass, Image.new("RGBA", (card_w, card_h), _TINT_COLOUR))
    canvas.paste(glass, (x0, y0), _rounded_mask((card_w, card_h), radius))

    glyph = glyph_tile(weather.current_condition, weather.is_daylight_at_panel_time)
    glyph_h = int(card_h * 0.52)
    glyph = glyph.resize((glyph_h, glyph_h), Image.LANCZOS)
    canvas.paste(glyph, (x0 + int(card_w * 0.045), y0 + (card_h - glyph_h) // 2), glyph)

    draw = ImageDraw.Draw(canvas)
    white = (252, 250, 245, 255)
    dim = (214, 212, 204, 240)
    left, available = _text_bounds(card_w)
    text_x = x0 + left
    text_y = y0 + int(card_h * 0.05)

    # The big number is the reading of now and the Hi/Lo lines below are the
    # day's bounds: the two used to be the same number, which is why the live
    # reading became a field of `WeatherToday` rather than a guess made here.
    current = f"{round(weather.current_temperature_c)}°"
    font_current = fit_to_width(current, font_path, int(card_h * 0.44), available)
    draw.text((text_x, text_y), current, font=font_current, fill=white)

    for index, (label, value) in enumerate(
        (("Hi", weather.temperature_high_c), ("Lo", weather.temperature_low_c))
    ):
        line = f"{label} {round(value)}°"
        font_mid = fit_to_width(line, font_path, int(card_h * 0.125), available)
        draw.text(
            (text_x, text_y + int(card_h * (0.46 + 0.14 * index))), line, font=font_mid, fill=dim
        )

    # The words follow the live condition, the same one the glyph above draws:
    # one mapping of condition to words for both surfaces, one condition for
    # both readings on the card, so a thunderstorm glyph never sits beside
    # "Snow falling". The Hi/Lo bounds stay the day's own.
    words = weather_words(weather.current_condition)
    draw.text(
        (text_x, text_y + int(card_h * 0.78)),
        words,
        font=fit_to_width(words, font_path, int(card_h * 0.125), available),
        fill=white,
    )

    draw.rounded_rectangle(
        (x0, y0, x0 + card_w - 1, y0 + card_h - 1),
        radius=radius,
        outline=(255, 255, 255, 56),
        width=2,
    )


def _rounded_mask(size: tuple[int, int], radius: int) -> Image.Image:
    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, size[0] - 1, size[1] - 1), radius=radius, fill=255
    )
    return mask


# ---------------------------------------------------------------- glyphs
# Each glyph draws into a 256x256 RGBA tile; the card scales the tile down.
# Ink colours: warm white for celestial bodies, cool grey for cloud.


def _new_tile() -> Image.Image:
    return Image.new("RGBA", (_GLYPH_TILE, _GLYPH_TILE), (0, 0, 0, 0))


def _sun(tile: Image.Image, cx: int, cy: int, r: int, colour=_WARM) -> None:
    d = ImageDraw.Draw(tile)
    d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=colour)
    for i in range(8):
        angle = i * pi / 4
        x0, y0 = cx + cos(angle) * r * 1.35, cy + sin(angle) * r * 1.35
        x1, y1 = cx + cos(angle) * r * 1.8, cy + sin(angle) * r * 1.8
        d.line((x0, y0, x1, y1), fill=colour, width=14)


def _moon(tile: Image.Image, cx: int, cy: int, r: int, colour=_WARM) -> None:
    disc = _new_tile()
    ImageDraw.Draw(disc).ellipse((cx - r, cy - r, cx + r, cy + r), fill=colour)
    bite = Image.new("L", tile.size, 0)
    ImageDraw.Draw(bite).ellipse(
        (cx - r // 3, cy - int(r * 1.4), cx + int(r * 1.9), cy + int(r * 1.0)), fill=255
    )
    # Where the bite mask is set the disc's alpha goes to zero: a crescent is
    # a disc with a bite composited out of it, not a drawn shape.
    disc.putalpha(Image.composite(Image.new("L", tile.size, 0), disc.getchannel("A"), bite))
    tile.alpha_composite(disc)


def _cloud(tile: Image.Image, cx: int, cy: int, s: int, colour=_COOL) -> None:
    d = ImageDraw.Draw(tile)
    d.ellipse((cx - s, cy - s * 0.55, cx + s * 0.1, cy + s * 0.55), fill=colour)
    d.ellipse((cx - s * 0.45, cy - s, cx + s * 0.55, cy), fill=colour)
    d.ellipse((cx, cy - s * 0.45, cx + s, cy + s * 0.55), fill=colour)
    d.rectangle((cx - s * 0.6, cy, cx + s * 0.7, cy + s * 0.55), fill=colour)


def _drops(tile: Image.Image, cy: int, colour=_RAIN) -> None:
    d = ImageDraw.Draw(tile)
    for x in (96, 128, 160):
        d.line((x + 6, cy, x - 4, cy + 40), fill=colour, width=12)


def _flakes(tile: Image.Image, cy: int) -> None:
    d = ImageDraw.Draw(tile)
    for x in (96, 128, 160):
        d.line((x - 10, cy + 10, x + 10, cy + 30), fill=_COOL, width=8)
        d.line((x - 10, cy + 30, x + 10, cy + 10), fill=_COOL, width=8)
        d.line((x, cy, x, cy + 40), fill=_COOL, width=8)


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
        fill=_BOLT,
    )


def _fog(tile: Image.Image, cy: int) -> None:
    d = ImageDraw.Draw(tile)
    for i, y in enumerate((cy, cy + 26, cy + 52)):
        d.rounded_rectangle((70 + i * 12, y, 186 - i * 12, y + 14), radius=7, fill=_COOL)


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
