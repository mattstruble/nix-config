"""The chip states the forecast, so it must state the forecast's numbers."""

import os
import struct
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path

import pytest
from day_context import (
    MajorWeather,
    PrecipitationPhase,
    WeatherCondition,
)
from PIL import Image, ImageChops, ImageDraw, ImageFont

from forecats_pipeline import overlay_stage
from forecats_pipeline.chip import CERTAINTY_PCT, compose_chip_lines
from forecats_pipeline.contracts import WeatherToday
from forecats_pipeline.overlay_stage import (
    _INK,
    _PARCHMENT,
    chip_rect,
    fit_to_width,
    overlay_forecast,
)

MORNING = datetime(2026, 11, 18, 7, 30, tzinfo=UTC)
HERE = Path(__file__).parent
# A real panel, so the chip is drawn over art and not over a flat field.
VENDORED_PANEL = HERE / "reference" / "panel-2026-12-12.png"
FONT = Path(os.environ["FORECATS_PANEL_FONT"])
SIZES = [(800, 480), (640, 480), (1440, 864)]
# A flat field in a colour neither chip tone takes, so any chip pixel differs.
FLAT = (210, 180, 120)


def weather(**over) -> WeatherToday:
    base = dict(
        condition=WeatherCondition.RAIN,
        temperature_high_c=7.5,
        temperature_low_c=1.5,
        precipitation_mm=12.0,
        precipitation_probability_pct=90,
        chip_lines=("Rain", "Clearing by afternoon"),
        phases=(),
        source="open-meteo",
        fetched_at=MORNING,
    )
    return WeatherToday(**{**base, **over})


def flat_panel(tmp_path, width=640, height=480) -> Path:
    path = tmp_path / "render.png"
    Image.new("RGB", (width, height), FLAT).save(path)
    return path


def chip_pixels(image: Image.Image, base: tuple[int, ...] | None = None) -> Image.Image:
    """A mask of the pixels the chip paints: one of its two tones.

    On a flat field in a colour neither tone takes, every masked pixel is the
    chip; on art it marks where the chip's fill, outline and glyphs are opaque.
    """
    rgb = image.convert("RGB")
    tones = {_INK, _PARCHMENT}
    if base is not None:
        tones.discard(base)
    mask = Image.new("1", rgb.size, 0)
    for tone in tones:
        diff = ImageChops.difference(rgb, Image.new("RGB", rgb.size, tone))
        mask = ImageChops.lighter(mask, diff.convert("L").point(lambda v: 255 if v == 0 else 0))
    return mask


def drawn_chip(weather_today: WeatherToday, panel: Path) -> Image.Image:
    out = overlay_forecast(panel, weather_today, font_path=FONT)
    with Image.open(BytesIO(out)) as rendered:
        return rendered.convert("RGB")


def longest_words() -> str:
    """The widest clause the composer hands the chip: every condition over a day
    that rained its whole length, one rung under the certainty word, because the
    hedged noun is the widest form the composer writes."""
    day = [datetime(2026, 11, 18, hour, tzinfo=UTC) for hour in range(24)]
    return max(_clause(condition, day[0], day[-1]) for condition in WeatherCondition)


def _clause(condition: WeatherCondition, starts_at: datetime, ends_at: datetime) -> str:
    return compose_chip_lines(
        MajorWeather(
            condition,
            (
                PrecipitationPhase(
                    condition=condition,
                    starts_at=starts_at,
                    ends_at=ends_at,
                    precipitation_mm=12.0,
                    precipitation_probability_pct=CERTAINTY_PCT - 1,
                ),
            ),
        )
    )[0]


def chip_bbox(image: Image.Image, base: tuple[int, ...] | None = None) -> tuple[int, int, int, int]:
    """The drawn chip as (x, y, chip_w, chip_h)."""
    left, top, right, bottom = chip_pixels(image, base).getbbox()
    return left, top, right - left, bottom - top


# ---------------------------------------------------------------- fit-to-width


def test_a_line_wider_than_its_limit_shrinks_instead_of_overflowing():
    longest = longest_words()
    tight = fit_to_width(longest, FONT, 60, 120)

    assert tight.size < 60
    assert tight.getlength(longest) <= 120


def test_a_line_that_already_fits_keeps_its_size():
    assert fit_to_width("HI 9°", FONT, 40, 400).size == 40


def _fitted_lines(
    monkeypatch, subject: WeatherToday, panel: Path = VENDORED_PANEL
) -> list[tuple[str, int, float]]:
    """Every line the chip draws, as (text, the size it was drawn at, its room)."""
    fitted: list[tuple[str, int, float]] = []
    real_fit = overlay_stage.fit_to_width

    def spy(text, font_path, size, max_width):
        fitted.append((text, size, max_width))
        return real_fit(text, font_path, size, max_width)

    monkeypatch.setattr(overlay_stage, "fit_to_width", spy)
    overlay_forecast(panel, subject, font_path=FONT)
    return fitted


@pytest.mark.parametrize("width, height", SIZES)
def test_no_composed_clause_is_squeezed_to_fit(monkeypatch, tmp_path, width, height):
    """The widest clause the composer writes is drawn at the chip's type size,
    never shrunk, at every panel size the pipeline renders."""
    panel = flat_panel(tmp_path, width, height)

    for condition in WeatherCondition:
        day = [datetime(2026, 11, 18, hour, tzinfo=UTC) for hour in range(24)]
        clause = _clause(condition, day[0], day[-1])
        subject = weather(chip_lines=(clause, "Clearing by afternoon"))
        drawn = [line for line in _fitted_lines(monkeypatch, subject, panel) if line[0] == clause]

        assert len(drawn) == 1, f"{clause!r} was drawn {len(drawn)} times"
        text, size, room = drawn[0]
        assert size == overlay_stage._FONT_PX, f"{text!r} was drawn at {size} in {room:.0f}px"
        assert fit_to_width(text, FONT, size, room).getlength(text) <= room


@pytest.mark.parametrize("width, height", SIZES)
def test_the_chip_fits_the_panel_at_the_widest_condition(width, height):
    """Auto-sizing keeps the longest wording whole: the chip it grows to still
    sits inside the panel at every rendered size."""
    font = ImageFont.truetype(str(FONT), overlay_stage._FONT_PX)
    numbers_w = font.getlength("HI -148°")
    words_w = font.getlength(longest_words())

    x, y, chip_w, _ = chip_rect(width, height, numbers_w=numbers_w, words_w=words_w)

    assert 0 <= x and x + chip_w <= width
    assert y >= 0


def test_the_two_fitted_columns_sum_inside_the_narrowest_panel(monkeypatch, tmp_path):
    """The columns share one budget: at the narrowest size the suite renders,
    the widths the renderer actually measures sum inside the room the panel
    leaves, so chip_rect's x0 cannot go negative."""
    width, height = min(SIZES, key=lambda size: size[0])
    panel = flat_panel(tmp_path, width, height)
    subject = weather(
        temperature_high_c=-100.0,
        temperature_low_c=-100.0,
        chip_lines=(longest_words(), "Clearing by afternoon"),
    )

    budgets: dict[str, float] = {}
    measured: dict[str, float] = {}
    real_fit = overlay_stage.fit_to_width

    def spy(text, font_path, size, max_width):
        font = real_fit(text, font_path, size, max_width)
        budgets[text] = max_width
        measured[text] = font.getlength(text)
        return font

    monkeypatch.setattr(overlay_stage, "fit_to_width", spy)
    overlay_forecast(panel, subject, font_path=FONT)

    hi, lo = "HI -148°", "LO -148°"
    # The numbers column is one font fitted against the wider row, and its
    # width is the max of the two full rows under that font; at this width
    # both rows fit at the type size, so the max of the two fits is it.
    numbers_room = width - overlay_stage._FIXED_PX
    numbers_w = max(
        fit_to_width(line, FONT, overlay_stage._FONT_PX, numbers_room).getlength(line)
        for line in (hi, lo)
    )
    words_w = max(measured[line] for line in subject.chip_lines)

    # The words lines are fitted against the whole budget less the numbers
    # column's measured width — one shared budget, not two whole ones.
    assert budgets[subject.chip_lines[0]] == numbers_room - numbers_w
    assert numbers_w + words_w <= numbers_room
    x0, _, chip_w, _ = chip_rect(width, height, numbers_w=numbers_w, words_w=words_w)
    assert x0 >= 0 and x0 + chip_w <= width


def test_the_words_room_is_clamped_when_the_numbers_column_takes_it_all(monkeypatch, tmp_path):
    """A panel narrower than the numbers column at the shrink floor, where the
    budget left over is negative: the room the words column is fitted against is
    zero rather than negative, and the chip still sits inside the panel."""
    width, height = 76, 480
    panel = flat_panel(tmp_path, width, height)
    subject = weather(
        temperature_high_c=-100.0,
        temperature_low_c=-100.0,
        chip_lines=(longest_words(), "Clearing by afternoon"),
    )

    budgets: dict[str, float] = {}
    measured: dict[str, float] = {}
    real_fit = overlay_stage.fit_to_width

    def spy(text, font_path, size, max_width):
        font = real_fit(text, font_path, size, max_width)
        budgets[text] = max_width
        measured[text] = font.getlength(text)
        return font

    monkeypatch.setattr(overlay_stage, "fit_to_width", spy)
    overlay_forecast(panel, subject, font_path=FONT)

    hi, lo = "HI -148°", "LO -148°"
    # Both rows come back at the shrink floor here, so the max of the two
    # fits is the width the renderer's one fitted font measures them at.
    numbers_w = max(
        fit_to_width(
            line, FONT, overlay_stage._FONT_PX, width - overlay_stage._FIXED_PX
        ).getlength(line)
        for line in (hi, lo)
    )
    words_w = max(measured[line] for line in subject.chip_lines)

    # The case that used to hand the words lines a negative room: the numbers
    # column, returned at the floor, is wider than the room the panel leaves.
    assert numbers_w > width - overlay_stage._FIXED_PX
    assert budgets[subject.chip_lines[0]] == 0
    assert budgets[subject.chip_lines[1]] == 0

    x0, _, chip_w, _ = chip_rect(width, height, numbers_w=numbers_w, words_w=words_w)
    assert x0 >= 0 and x0 + chip_w <= width


def test_no_word_is_drawn_when_the_numbers_column_takes_the_budget(tmp_path):
    """At the width where the numbers column alone consumes the budget the
    words column is refused, not squeezed in: the chip is one flat opaque
    rectangle, so a word cut to the chip would leave half a glyph on the fill.
    What renders is the numbers column on flat parchment, and nothing at all
    in the room the words column would have taken."""
    width, height = 76, 480
    panel = flat_panel(tmp_path, width, height)
    subject = weather(
        temperature_high_c=-100.0,
        temperature_low_c=-100.0,
        chip_lines=(longest_words(), "Clearing by afternoon"),
    )
    rendered = drawn_chip(subject, panel)

    # The same measurements the renderer makes at this width, so the band the
    # test reads is the words column's room and not a guess at it.
    numbers_room = width - overlay_stage._FIXED_PX
    numbers_w = max(
        fit_to_width(line, FONT, overlay_stage._FONT_PX, numbers_room).getlength(line)
        for line in ("HI -148°", "LO -148°")
    )
    words_w = max(
        fit_to_width(line, FONT, overlay_stage._FONT_PX, 0).getlength(line)
        for line in subject.chip_lines
    )
    x0, y0, chip_w, _ = chip_rect(width, height, numbers_w=numbers_w, words_w=words_w)

    pad, line_h = overlay_stage._PAD_PX, overlay_stage._LINE_H_PX
    words_x = x0 + pad + int(numbers_w) + overlay_stage._WORD_GAP_PX
    # The words column's room, in the two text rows and clear of the outline:
    # every pixel is the flat fill, so no glyph — whole or half — was drawn.
    for line_center in (pad + line_h // 2, pad + line_h + line_h // 2):
        for x in range(words_x, x0 + chip_w - overlay_stage._OUTLINE_PX):
            for dy in range(-8, 9):
                assert rendered.getpixel((x, y0 + line_center + dy)) == _PARCHMENT, (
                    f"a word was drawn at {(x, y0 + line_center + dy)}"
                )


def test_the_widest_bounded_numbers_line_keeps_the_chips_type_size():
    """Both bounds at the extremes `WeatherToday` admits: even that line keeps
    the chip's type size in the room the widest panel leaves."""
    budget = 1440 - overlay_stage._FIXED_PX
    line = "HI -148°"

    font = fit_to_width(line, FONT, overlay_stage._FONT_PX, budget)

    assert font.size == overlay_stage._FONT_PX
    assert font.getlength(line) <= budget


# ---------------------------------------------------------------- the chip


@pytest.mark.parametrize("width, height", SIZES)
def test_the_chip_is_centered_with_its_bottom_edge_above_the_panel_bottom(width, height):
    """Not a band: one chip, centred horizontally, its bottom edge
    _MARGIN_PX clear of the panel's bottom."""
    x, y, chip_w, chip_h = chip_rect(width, height, numbers_w=100.0, words_w=140.0)

    assert abs(x + chip_w // 2 - width // 2) <= 1
    assert y + chip_h == height - overlay_stage._MARGIN_PX


def test_the_drawn_chip_is_a_small_centred_chip(tmp_path):
    """The pixels tell the same story: a compact chip, centred, its bottom
    outline _MARGIN_PX above the panel's bottom edge — and no full-width bar."""
    panel = flat_panel(tmp_path, 640, 480)
    image = drawn_chip(weather(), panel)
    width, height = image.size

    box = chip_pixels(image, base=FLAT).getbbox()

    assert box is not None
    assert abs(box[0] + box[2] - width) <= 1, f"the chip is not centred: {box}"
    assert box[3] == height - overlay_stage._MARGIN_PX, "the bottom margin is wrong"
    assert box[2] - box[0] < width // 2, "the chip has grown into a band"


def test_the_chip_corners_reveal_the_art(tmp_path):
    """Rounded corners cut the fill away so the art shows through — the corners
    are not blended, they are absent."""
    panel = flat_panel(tmp_path, 640, 480)
    image = drawn_chip(weather(), panel)

    x, y, _, _ = chip_pixels(image, base=FLAT).getbbox()

    assert image.getpixel((x, y)) == FLAT, "the corner is filled, not rounded"


def test_the_ink_outline_runs_around_the_whole_chip(tmp_path):
    """The outline goes around the chip, not along one edge: ink on top, on the
    bottom and on both sides, two pixels deep, with the flat fill just inside."""
    panel = flat_panel(tmp_path, 640, 480)
    image = drawn_chip(weather(), panel)
    x0, y0, chip_w, chip_h = chip_bbox(image, FLAT)
    mid_x, mid_y = x0 + chip_w // 2, y0 + chip_h // 2

    assert image.getpixel((mid_x, y0)) == _INK, "no outline on top"
    assert image.getpixel((mid_x, y0 + chip_h - 1)) == _INK, "no outline on the bottom"
    assert image.getpixel((x0, mid_y)) == _INK and image.getpixel((x0 + 1, mid_y)) == _INK
    assert image.getpixel((x0 + chip_w - 1, mid_y)) == _INK, "no outline on the right"
    assert image.getpixel((x0 + 2, mid_y)) == _PARCHMENT, "the outline is wider than 2px"


def test_the_chip_fill_is_one_flat_opaque_tone_over_the_art(tmp_path):
    """The fill the dither can render: one colour inside the chip, with no art
    showing through. Read in a band below the type, where nothing is drawn over
    it, and clear of the rounded corners."""
    with Image.open(VENDORED_PANEL) as art:
        art = art.convert("RGB")
    # The same weather on a flat field pins the chip's rect exactly.
    flat = flat_panel(tmp_path, *art.size)
    x0, y0, chip_w, chip_h = chip_bbox(drawn_chip(weather(), flat), FLAT)

    image = drawn_chip(weather(), VENDORED_PANEL)
    radius = overlay_stage._RADIUS_PX
    # Rows between the type's descenders and the bottom outline.
    band = [
        image.getpixel((x, y))
        for y in range(y0 + chip_h - 10, y0 + chip_h - 6)
        for x in range(x0 + radius, x0 + chip_w - radius)
    ]

    assert set(band) == {_PARCHMENT}, "the fill is not one flat tone"
    under = art.crop((x0 + radius, y0 + chip_h - 10, x0 + chip_w - radius, y0 + chip_h - 6))
    assert len(set(under.getdata())) > 1, "the panel under the chip was already flat parchment"


def test_the_composite_moves_only_the_chip(tmp_path):
    """Everything outside the chip's bounding box is the flat field's own
    pixels: nothing above it, beside it or below the margin is touched."""
    panel = flat_panel(tmp_path, 640, 480)
    image = drawn_chip(weather(), panel)

    x0, y0, chip_w, chip_h = chip_bbox(image, FLAT)
    width, height = image.size
    for region in (
        (0, 0, width, y0),
        (0, y0, x0, y0 + chip_h),
        (x0 + chip_w, y0, width, y0 + chip_h),
        (0, y0 + chip_h, width, height),
    ):
        assert set(image.crop(region).getdata()) == {FLAT}, f"the chip touched {region}"


def test_nothing_is_drawn_outside_the_chip_even_for_extreme_bounds():
    """The worst case the chip can be handed, rendered over a real panel: the
    composite changes the panel, and only within a compact region at the bottom
    middle where the chip sits."""
    with Image.open(VENDORED_PANEL) as source:
        before = source.convert("RGB")

    out = overlay_forecast(
        VENDORED_PANEL,
        weather(
            condition=WeatherCondition.FREEZING_PRECIPITATION,
            temperature_high_c=96.0,
            temperature_low_c=24.0,
        ),
        font_path=FONT,
    )
    assert out[:8] == b"\x89PNG\r\n\x1a\n"

    with Image.open(BytesIO(out)) as rendered:
        after = rendered.convert("RGB")
        assert after.size == before.size

    width, height = after.size
    moved = ImageChops.difference(after, before).convert("L").point(lambda v: 255 if v else 0)
    box = moved.getbbox()

    assert box is not None, "the chip was drawn"
    assert box[2] - box[0] < width // 2, "the composite reached beyond the chip"
    assert box[3] >= height - overlay_stage._MARGIN_PX - 2, "the composite is not at the bottom"


def test_with_no_font_nothing_is_drawn(tmp_path):
    """No font in, the base render's own bytes back out: nothing is drawn."""
    source = flat_panel(tmp_path)
    before = source.read_bytes()

    out = overlay_forecast(source, weather())

    assert out == before


def test_with_a_font_the_overlay_draws_and_keeps_the_panel_size(tmp_path):
    source = flat_panel(tmp_path)
    before = source.read_bytes()

    out = overlay_forecast(source, weather(), font_path=FONT)

    assert out[:8] == b"\x89PNG\r\n\x1a\n"
    assert out != before, "a chip over a flat field still changes pixels"
    assert struct.unpack(">II", out[16:24]) == (640, 480), "the panel keeps its size"
    assert source.read_bytes() == before, "the stage returns bytes and writes nothing"


# ---------------------------------------------------------------- what the chip says


def test_the_chip_draws_both_composed_lines(monkeypatch):
    """The chip draws both composed lines: the event clause and the tail."""
    subject = weather(chip_lines=("Rain then chance of snow", "Clearing by 2pm"))

    words = [text for text, _, _ in _fitted_lines(monkeypatch, subject) if "°" not in text]
    assert "Rain then chance of snow" in words
    assert "Clearing by 2pm" in words


def test_the_days_bounds_are_the_only_numbers_the_chip_draws(monkeypatch):
    """The chip is day-scale: two numbers, the day's own, and no reading of
    now beside them — and both rows in one font, which is what lets the two
    values share one right edge."""
    subject = weather(
        condition=WeatherCondition.SNOW, temperature_high_c=3.0, temperature_low_c=-2.0
    )

    drawn: dict[str, int] = {}
    real_text = ImageDraw.ImageDraw.text

    def spy(self, xy, text, *args, font=None, **kwargs):
        drawn[text] = font.size if font is not None else 0
        return real_text(self, xy, text, *args, font=font, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", spy)
    drawn_chip(subject, VENDORED_PANEL)

    numbers = {text: size for text, size in drawn.items() if text in ("HI", "LO") or "°" in text}
    assert numbers == {
        "HI": overlay_stage._FONT_PX,
        "LO": overlay_stage._FONT_PX,
        "37°": overlay_stage._FONT_PX,
        "28°": overlay_stage._FONT_PX,
    }


def test_the_two_values_share_a_right_edge(tmp_path):
    """The HI/LO words are flush to the column's left edge and the values
    flush to its right edge: the two values end on the same column edge,
    however the words and the digits differ in width."""
    subject = weather(temperature_high_c=7.5, temperature_low_c=1.5)
    panel = flat_panel(tmp_path, 640, 480)
    image = drawn_chip(subject, panel)

    x0, y0, _, _ = chip_bbox(image, FLAT)
    numbers_room = 640 - overlay_stage._FIXED_PX
    numbers_w = max(
        fit_to_width(line, FONT, overlay_stage._FONT_PX, numbers_room).getlength(line)
        for line in ("HI 46°", "LO 35°")
    )
    pad, line_h = overlay_stage._PAD_PX, overlay_stage._LINE_H_PX
    right_edge = x0 + pad + int(numbers_w)

    def value_right_edge(line_center: int) -> int:
        """The rightmost drawn pixel of the row's value, inside the column."""
        for x in range(right_edge - 1, x0 + pad - 1, -1):
            for dy in range(-8, 9):
                if image.getpixel((x, y0 + line_center + dy)) != _PARCHMENT:
                    return x
        raise AssertionError("the row drew no value in the numbers column")

    assert value_right_edge(pad + line_h // 2) == value_right_edge(pad + line_h + line_h // 2)


def test_the_chip_is_drawn_in_the_tones_it_is_given(tmp_path):
    """The fill and ink are parameters: the device file composites the same
    chip over its dither in the panel's own white and black."""
    white, black = (232, 232, 232), (25, 30, 33)
    panel = flat_panel(tmp_path, 640, 480)

    out = overlay_forecast(panel, weather(), font_path=FONT, fill=white, ink=black)
    with Image.open(BytesIO(out)) as rendered:
        image = rendered.convert("RGB")

    # The chip on a flat field in a colour neither tone takes: every pixel
    # that is not the field is the chip.
    diff = ImageChops.difference(image, Image.new("RGB", image.size, FLAT)).convert("L")
    left, top, right, bottom = diff.point(lambda v: 255 if v else 0).getbbox()

    # The fill, in a band below the type and clear of the corners: the flat
    # tone the chip was given, not the default parchment.
    band = {
        image.getpixel((x, y))
        for y in range(bottom - 10, bottom - 6)
        for x in range(left + overlay_stage._RADIUS_PX, right - overlay_stage._RADIUS_PX)
    }
    assert band == {white}, "the fill is not the tone the chip was given"
    # And the outline at the top edge mid-span: the ink tone it was given.
    assert image.getpixel((left + (right - left) // 2, top)) == black


def test_the_weather_variant_tones_are_the_published_parchment_and_ink():
    """The web weather variant's two tones, as the page's chip is drawn."""
    assert overlay_stage._PARCHMENT == (241, 232, 210)
    assert overlay_stage._INK == (36, 27, 18)


def test_the_exact_tones_snap_keeps_the_corners_rounded_over_the_base(tmp_path):
    """The device path: every pixel the chip painted lands as exactly its two
    tones, while the corner notches — where the chip layer never painted — keep
    the base render's bytes, so the rounded corners survive the snap."""
    white, black = (232, 232, 232), (25, 30, 33)
    panel = flat_panel(tmp_path, 640, 480)

    out = overlay_forecast(
        panel, weather(), font_path=FONT, fill=white, ink=black, exact_tones=True
    )
    with Image.open(BytesIO(out)) as rendered:
        image = rendered.convert("RGB")

    # The painted chip's rect: on the flat field every pixel that differs is chip.
    diff = ImageChops.difference(image, Image.new("RGB", image.size, FLAT)).convert("L")
    left, top, right, bottom = diff.point(lambda v: 255 if v else 0).getbbox()

    # The corners reveal the base: the notches inside the rect are the field's
    # own bytes, not snapped tones — a square chip would have painted them.
    for corner in ((left, top), (right - 1, top), (left, bottom - 1), (right - 1, bottom - 1)):
        assert image.getpixel(corner) == FLAT, f"the corner notch at {corner} was snapped"

    # Inside the rect nothing is off-tone: every pixel is the field, the exact
    # fill or the exact ink — the glyph edges and the outline's blends landed on
    # a tone, and no blend byte survives.
    tones = {white, black, FLAT}
    inside = {
        image.getpixel((x, y))
        for y in range(top, bottom)
        for x in range(left, right)
    }
    assert inside <= tones, f"the chip region carries off-tone bytes: {sorted(inside - tones)}"
    # And both tones are there: the flat fill below the type, the ink at the top
    # edge mid-span.
    band = {
        image.getpixel((x, y))
        for y in range(bottom - 10, bottom - 6)
        for x in range(left + overlay_stage._RADIUS_PX, right - overlay_stage._RADIUS_PX)
    }
    assert band == {white}, "the fill is not the exact tone the chip was given"
    assert image.getpixel((left + (right - left) // 2, top)) == black


def test_the_chip_height_is_constant_regardless_of_content():
    """The chip's height does not vary with the text: it is two lines plus
    padding, always the same, because the caption's bottom-clearance clause is
    written before anyone knows the forecast."""
    _, _, _, h1 = chip_rect(800, 480, numbers_w=50.0, words_w=200.0)
    _, _, _, h2 = chip_rect(800, 480, numbers_w=72.0, words_w=450.0)

    assert h1 == h2
