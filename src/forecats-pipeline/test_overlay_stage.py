"""The chip states the forecast, so it must state the forecast's numbers."""

import os
import struct
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path

import pytest
from day_context import WeatherCondition
from PIL import Image, ImageChops, ImageFont

from forecats_pipeline import overlay_stage
from forecats_pipeline.contracts import WeatherToday, weather_words
from forecats_pipeline.overlay_stage import (
    _INK,
    _PARCHMENT,
    chip_rect,
    fit_to_width,
    glyph_tile,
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
        is_daylight_at_panel_time=True,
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
    return max((weather_words(c) for c in WeatherCondition), key=len)


def chip_bbox(image: Image.Image, base: tuple[int, ...] | None = None) -> tuple[int, int, int, int]:
    """The drawn chip as (x, y, chip_w, chip_h)."""
    left, top, right, bottom = chip_pixels(image, base).getbbox()
    return left, top, right - left, bottom - top


# ---------------------------------------------------------------- glyphs


@pytest.mark.parametrize("condition", list(WeatherCondition))
def test_every_condition_selects_a_glyph_with_ink(condition):
    for daylight in (True, False):
        tile = glyph_tile(condition, daylight)
        assert tile.size == (256, 256)
        assert tile.getchannel("A").getbbox() is not None


def test_the_glyphs_shared_by_design_are_exactly_those_pairs():
    """Drizzle with rain and snow with freezing rain each draw one glyph; no others do."""
    for daylight in (True, False):
        conditions = list(WeatherCondition)
        tiles = {c: glyph_tile(c, daylight).tobytes() for c in conditions}
        shared = [
            (a, b)
            for i, a in enumerate(conditions)
            for b in conditions[i + 1 :]
            if tiles[a] == tiles[b]
        ]
        assert shared == [
            (WeatherCondition.DRIZZLE, WeatherCondition.RAIN),
            (WeatherCondition.FREEZING_PRECIPITATION, WeatherCondition.SNOW),
        ]


@pytest.mark.parametrize(
    "condition",
    [WeatherCondition.CLEAR, WeatherCondition.MAINLY_CLEAR, WeatherCondition.PARTLY_CLOUDY],
)
def test_the_celestial_glyph_swaps_between_day_and_night(condition):
    assert glyph_tile(condition, True).tobytes() != glyph_tile(condition, False).tobytes()


def test_the_undescibed_condition_draws_the_plain_cloud():
    """The enum's own `unknown` member is the plain cloud. A bare string never
    reaches the glyph: a caller holding a label maps it to the enum at its own
    boundary, where a misspelt label fails instead of drawing the unknown sky."""
    assert glyph_tile(WeatherCondition.UNKNOWN, True).getchannel("A").getbbox() is not None


# ---------------------------------------------------------------- fit-to-width


def test_a_line_wider_than_its_limit_shrinks_instead_of_overflowing():
    longest = longest_words()
    tight = fit_to_width(longest, FONT, 60, 120)

    assert tight.size < 60
    assert tight.getlength(longest) <= 120


def test_a_line_that_already_fits_keeps_its_size():
    assert fit_to_width("HI 9° · LO 1°", FONT, 40, 400).size == 40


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
def test_no_condition_wording_is_squeezed_to_fit(monkeypatch, tmp_path, width, height):
    """The longest wording the one mapping carries is drawn at the chip's type
    size, never shrunk, at every panel size the pipeline renders."""
    panel = flat_panel(tmp_path, width, height)

    for condition in WeatherCondition:
        words = weather_words(condition)
        drawn = [line for line in _fitted_lines(monkeypatch, weather(condition=condition), panel) if line[0] == words]

        assert len(drawn) == 1, f"{words!r} was drawn {len(drawn)} times"
        text, size, room = drawn[0]
        assert size == overlay_stage._FONT_PX, f"{text!r} was drawn at {size} in {room:.0f}px"
        assert fit_to_width(text, FONT, size, room).getlength(text) <= room


@pytest.mark.parametrize("width, height", SIZES)
def test_the_chip_fits_the_panel_at_the_widest_condition(width, height):
    """Auto-sizing keeps the longest wording whole: the chip it grows to still
    sits inside the panel at every rendered size."""
    font = ImageFont.truetype(str(FONT), overlay_stage._FONT_PX)
    numbers_w = font.getlength("HI -100° · LO 100°")
    words_w = font.getlength(longest_words())

    x, y, chip_w, _ = chip_rect(width, height, numbers_w=numbers_w, words_w=words_w)

    assert 0 <= x and x + chip_w <= width
    assert y >= 0


def test_the_widest_bounded_numbers_line_keeps_the_chips_type_size():
    """Both bounds at the extremes `WeatherToday` admits: even that line keeps
    the chip's type size in the room the widest panel leaves."""
    budget = 1440 - 2 * overlay_stage._PAD_PX - overlay_stage._GLYPH_H_PX - 3 * overlay_stage._GAP_PX
    line = "HI -100° · LO 100°"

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


def _words_line(monkeypatch, subject: WeatherToday) -> str:
    """The one words line the chip draws — the line that is not a number."""
    words = [text for text, _, _ in _fitted_lines(monkeypatch, subject) if "°" not in text]
    assert len(words) == 1, f"the chip drew {len(words)} words lines"
    return words[0]


@pytest.mark.parametrize("condition", list(WeatherCondition))
def test_the_words_are_the_shared_mapping_of_the_days_condition(monkeypatch, condition):
    """The chip and the published page phrase a sky through the one mapping,
    and the chip passes the day's condition."""
    subject = weather(condition=condition)

    assert _words_line(monkeypatch, subject) == weather_words(condition)


@pytest.mark.parametrize("daily", list(WeatherCondition))
def test_the_glyph_is_the_days_condition_in_the_day_variant(monkeypatch, daily):
    """The composite happens at ~03:00 and the chip describes the day, not the
    hour it was drawn at, so the glyph the chip asks for is the day variant."""
    glyphs: list[tuple[WeatherCondition, bool]] = []
    real_glyph = overlay_stage.glyph_tile

    def spy(condition, daylight):
        glyphs.append((condition, daylight))
        return real_glyph(condition, daylight)

    monkeypatch.setattr(overlay_stage, "glyph_tile", spy)
    overlay_forecast(VENDORED_PANEL, weather(condition=daily), font_path=FONT)

    assert glyphs == [(daily, True)]


def test_the_days_bounds_are_the_only_numbers_the_chip_draws(monkeypatch):
    """The chip is day-scale: two numbers, the day's own, and no reading of
    now beside them."""
    subject = weather(
        condition=WeatherCondition.SNOW, temperature_high_c=3.0, temperature_low_c=-2.0
    )

    assert [text for text, _, _ in _fitted_lines(monkeypatch, subject)] == [
        "HI 3° · LO -2°",
        weather_words(subject.condition),
    ]


@pytest.mark.parametrize("daylight", [True, False], ids=["day", "night"])
def test_the_chip_does_not_move_when_the_hour_moves(daylight):
    """The chip is drawn once after the nightly and held all day, so nothing it
    reads may change with the hour: the panel time leaking in makes the wall's
    picture change underneath the day, which is what the chip replaced."""
    hour_to_hour = weather(condition=WeatherCondition.SNOW, is_daylight_at_panel_time=daylight)

    assert overlay_forecast(VENDORED_PANEL, hour_to_hour, font_path=FONT) == overlay_forecast(
        VENDORED_PANEL, weather(condition=WeatherCondition.SNOW), font_path=FONT
    )