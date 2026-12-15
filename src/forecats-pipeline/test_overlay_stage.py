"""The strip states the forecast, so it must state the forecast's numbers."""

import os
import struct
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path

import pytest
from day_context import WeatherCondition
from PIL import Image

from forecats_pipeline import overlay_stage
from forecats_pipeline.contracts import WeatherToday, weather_words
from forecats_pipeline.overlay_stage import (
    _strip_slots,
    fit_to_width,
    glyph_tile,
    overlay_forecast,
    strip_rect,
)

MORNING = datetime(2026, 11, 18, 7, 30, tzinfo=UTC)
HERE = Path(__file__).parent
# A real panel, so the strip is drawn over art and not over a flat field.
VENDORED_PANEL = HERE / "reference" / "panel-2026-12-12.png"
FONT = Path(os.environ["FORECATS_PANEL_FONT"])
SIZES = [(800, 480), (640, 480), (1440, 864)]


def weather(**over) -> WeatherToday:
    base = dict(
        condition=WeatherCondition.RAIN,
        current_temperature_c=5.0,
        current_condition=WeatherCondition.RAIN,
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
    Image.new("RGB", (width, height), (210, 180, 120)).save(path)
    return path


def above_the_strip(image: Image.Image) -> Image.Image:
    """The part of the panel the strip must never touch."""
    width, height = image.size
    return image.crop((0, 0, width, strip_rect(width, height)[1]))


def rows(image: Image.Image, top: int, count: int) -> list[list[tuple[int, ...]]]:
    """`count` full-width rows starting at `top`, as RGB tuples."""
    width, _ = image.size
    rgb = image.convert("RGB")
    return [[rgb.getpixel((x, y)) for x in range(width)] for y in range(top, top + count)]


def drawn_strip(weather_today: WeatherToday) -> Image.Image:
    out = overlay_forecast(VENDORED_PANEL, weather_today, font_path=FONT)
    with Image.open(BytesIO(out)) as rendered:
        return rendered.convert("RGB")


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
    longest = max((weather(condition=c).forecast_words for c in WeatherCondition), key=len)
    tight = fit_to_width(longest, FONT, 60, 120)

    assert tight.size < 60
    assert tight.getlength(longest) <= 120


def test_a_line_that_already_fits_keeps_its_size():
    assert fit_to_width("HI 9° · LO 1°", FONT, 40, 400).size == 40


def _fitted_lines(
    monkeypatch, subject: WeatherToday, panel: Path = VENDORED_PANEL
) -> list[tuple[str, int, float]]:
    """Every line the strip draws, as (text, the size it was drawn at, its column)."""
    fitted: list[tuple[str, int, float]] = []
    real_fit = overlay_stage.fit_to_width

    def spy(text, font_path, size, max_width):
        fitted.append((text, size, max_width))
        return real_fit(text, font_path, size, max_width)

    monkeypatch.setattr(overlay_stage, "fit_to_width", spy)
    overlay_forecast(panel, subject, font_path=FONT)
    return fitted


@pytest.mark.parametrize("width, height", SIZES)
def test_no_condition_wording_is_squeezed_to_fit_its_column(monkeypatch, tmp_path, width, height):
    """The longest wording the one mapping carries is drawn at the strip's type
    size, not shrunk into it, at every panel size."""
    panel = flat_panel(tmp_path, width, height)
    nominal = int(strip_rect(width, height)[3] * overlay_stage._TEXT_SIZE_FRACTION)

    for condition in WeatherCondition:
        subject = weather(condition=condition)
        words = weather_words(condition)
        drawn = [line for line in _fitted_lines(monkeypatch, subject, panel) if line[0] == words]

        assert len(drawn) == 1, f"{words!r} was drawn {len(drawn)} times"
        text, size, column = drawn[0]
        assert size == nominal, f"{text!r} was drawn at {size} in a {column:.0f}px column"
        assert fit_to_width(text, FONT, size, column).getlength(text) <= column


@pytest.mark.parametrize("width, height", SIZES)
def test_the_widest_bounded_numbers_line_stays_inside_its_column(width, height):
    """Both bounds at the extremes `WeatherToday` admits: the numbers shrink
    rather than run under the words."""
    band_h = strip_rect(width, height)[3]
    numbers_x, numbers_w, words_x, words_w = _strip_slots(width, band_h)[2:]

    line = "HI 100° · LO -100°"
    size = int(band_h * overlay_stage._TEXT_SIZE_FRACTION)

    assert numbers_x < words_x and numbers_x + numbers_w <= words_x, "the columns overlap"
    assert fit_to_width(line, FONT, size, numbers_w).getlength(line) <= numbers_w
    assert fit_to_width("Clear and bright", FONT, size, words_w).size == size


# ---------------------------------------------------------------- the strip


@pytest.mark.parametrize("width, height", SIZES)
def test_the_strip_is_full_width_along_the_bottom_of_the_panel(width, height):
    x, y, band_w, band_h = strip_rect(width, height)

    assert (x, y + band_h, band_w) == (0, height, width), "the strip is not full bleed"
    assert 0.16 <= band_h / height <= 0.18, band_h / height


def test_the_ink_rule_is_a_hairline_along_the_straps_top_edge():
    """A dark line where the art meets the strip, and not a dark band: the
    strip's own fill has to be the parchment."""
    image = drawn_strip(weather())
    _, y0, _, band_h = strip_rect(*image.size)

    dark = [
        len({colour for colour in row}) == 1 and sum(row[0]) / 3 < 96
        for row in rows(image, y0, band_h)
    ]
    ruled = next(index for index, is_ink in enumerate(dark) if not is_ink)

    assert 2 <= ruled <= 3, f"the rule is {ruled}px"


def test_the_strip_is_one_flat_opaque_tone_over_the_art():
    """The fill the dither can render: one colour down the whole strip, with no
    art showing through. Read below the type, where nothing is drawn over it."""
    with Image.open(VENDORED_PANEL) as source:
        art = source.convert("RGB")
    _, y0, _, band_h = strip_rect(*art.size)

    image = drawn_strip(weather())
    fill = rows(image, y0 + band_h - 6, 6)

    assert all(len({colour for colour in row}) == 1 for row in fill), "the fill is not flat"
    assert len({row[0] for row in fill}) == 1, "the fill varies down the strip"
    assert rows(art, y0 + band_h - 6, 6) != fill, "the strip is transparent"


@pytest.mark.parametrize("width, height", SIZES)
def test_nothing_is_drawn_outside_the_straps_columns(width, height):
    """The strip's three columns fit inside it, so no line can run off the edge."""
    band_h = strip_rect(width, height)[3]
    pad, glyph_h, numbers_x, numbers_w, words_x, words_w = _strip_slots(width, band_h)

    assert 0 < pad < glyph_h < band_h
    assert numbers_x + numbers_w <= words_x <= words_x + words_w <= width


def test_nothing_is_drawn_above_the_strip_even_for_extreme_bounds():
    """The worst case the strip can be handed, rendered over a real panel."""
    with Image.open(VENDORED_PANEL) as source:
        before = source.convert("RGBA")

    out = overlay_forecast(
        VENDORED_PANEL,
        weather(
            condition=WeatherCondition.FREEZING_PRECIPITATION,
            temperature_high_c=96.0,
            temperature_low_c=24.0,
        ),
        font_path=FONT,
    )

    with Image.open(BytesIO(out)) as rendered:
        after = rendered.convert("RGBA")
        assert after.size == before.size
        assert after.tobytes() != before.tobytes(), "the strip was drawn"
        assert above_the_strip(after).tobytes() == above_the_strip(before).tobytes()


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
    assert out != before, "a strip over a flat field still changes pixels"
    assert struct.unpack(">II", out[16:24]) == (640, 480), "the panel keeps its size"
    assert source.read_bytes() == before, "the stage returns bytes and writes nothing"


# ---------------------------------------------------------------- what the strip says


def _words_line(monkeypatch, subject: WeatherToday) -> str:
    """The one words line the strip draws — the line that is not a number."""
    words = [text for text, _, _ in _fitted_lines(monkeypatch, subject) if "°" not in text]
    assert len(words) == 1, f"the strip drew {len(words)} words lines"
    return words[0]


@pytest.mark.parametrize("live", list(WeatherCondition))
def test_the_words_are_the_shared_mapping_of_the_days_condition(monkeypatch, live):
    """The strip and the published page phrase a sky through the one mapping,
    and the strip passes the day's condition.

    The live condition is pinned to one the day contradicts, so a strip that
    drew the live sky's words would draw the wrong line here.
    """
    subject = weather(condition=live, current_condition=WeatherCondition.THUNDERSTORM)

    assert _words_line(monkeypatch, subject) == weather_words(live)


@pytest.mark.parametrize(
    "daily, live",
    [
        pytest.param(WeatherCondition.SNOW, WeatherCondition.THUNDERSTORM, id="daily-colder"),
        pytest.param(WeatherCondition.THUNDERSTORM, WeatherCondition.SNOW, id="live-colder"),
        pytest.param(WeatherCondition.RAIN, WeatherCondition.CLEAR, id="sky-cleared"),
        pytest.param(WeatherCondition.CLEAR, WeatherCondition.RAIN, id="sky-turns"),
    ],
)
def test_the_glyph_and_the_words_are_the_days_condition_together(monkeypatch, daily, live):
    """The regression this guard exists for: a thunderstorm glyph beside
    "Snow falling". Both of the strip's representations of the sky are the
    day's condition, in the day variant, so the two cannot disagree.

    Both readings are pinned: the drawn words are the day's, and the glyph the
    strip asked for is the day's.
    """
    subject = weather(condition=daily, current_condition=live)
    assert weather_words(daily) != weather_words(live), "the case no longer separates them"

    glyphs: list[tuple[WeatherCondition, bool]] = []
    real_glyph = overlay_stage.glyph_tile

    def spy(condition, daylight):
        glyphs.append((condition, daylight))
        return real_glyph(condition, daylight)

    monkeypatch.setattr(overlay_stage, "glyph_tile", spy)
    overlay_forecast(VENDORED_PANEL, subject, font_path=FONT)

    assert glyphs == [(daily, True)]
    assert _words_line(monkeypatch, subject) == weather_words(daily)


def test_the_days_bounds_are_the_only_numbers_the_strip_draws(monkeypatch):
    """The strip is day-scale: two numbers, the day's own, and no reading of
    now beside them."""
    subject = weather(
        condition=WeatherCondition.SNOW,
        current_temperature_c=-99.0,
        current_condition=WeatherCondition.THUNDERSTORM,
        temperature_high_c=3.0,
        temperature_low_c=-2.0,
    )

    assert [text for text, _, _ in _fitted_lines(monkeypatch, subject)] == [
        "HI 3° · LO -2°",
        weather_words(subject.condition),
    ]


@pytest.mark.parametrize(
    ("current", "daylight"),
    [(5.0, True), (96.0, False), (-40.0, True)],
    ids=["mild-day", "scorching-night", "deep-cold-day"],
)
def test_the_strip_does_not_move_when_the_hour_moves(current, daylight):
    """The strip is drawn once after the nightly and held all day, so nothing it
    reads may change with the hour: a live reading, a live condition, the panel
    time. Any of the three leaking in makes the wall's picture change underneath
    the day, which is what the strip replaced."""
    hour_to_hour = weather(
        condition=WeatherCondition.SNOW,
        current_temperature_c=current,
        current_condition=WeatherCondition.THUNDERSTORM,
        is_daylight_at_panel_time=daylight,
    )

    assert overlay_forecast(VENDORED_PANEL, hour_to_hour, font_path=FONT) == overlay_forecast(
        VENDORED_PANEL, weather(condition=WeatherCondition.SNOW), font_path=FONT
    )
