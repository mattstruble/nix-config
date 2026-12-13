"""The card states the forecast, so it must state the forecast's numbers."""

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
    _text_bounds,
    card_rect,
    fit_to_width,
    glyph_tile,
    overlay_forecast,
)

MORNING = datetime(2026, 11, 18, 7, 30, tzinfo=UTC)
HERE = Path(__file__).parent
# The panel the layout was approved against, vendored beside the pipeline.
VENDORED_PANEL = HERE / "reference" / "panel-2026-12-12.png"
FONT = Path(os.environ["FORECATS_PANEL_FONT"])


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


def outside_the_card(image: Image.Image) -> list[Image.Image]:
    """The strips of the panel the card must never touch."""
    width, height = image.size
    x0, y0, card_w, card_h, _ = card_rect(width, height)
    return [
        image.crop((0, 0, width, y0)),
        image.crop((0, y0 + card_h, width, height)),
        image.crop((0, y0, x0, y0 + card_h)),
        image.crop((x0 + card_w, y0, width, y0 + card_h)),
    ]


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
    assert fit_to_width("Hi 9°", FONT, 40, 400).size == 40


def test_the_longest_condition_wording_fits_the_smallest_card():
    """The worst wording the one mapping carries fits the smallest card without
    reaching the shrink floor.

    Every card line is fitted to the one `available` width the layout derives,
    and with `WeatherToday` refusing temperatures outside the humane physical
    range the content of every drawn line is bounded: this is the longest of
    them, and it fits with the floor still in hand.
    """
    _, _, card_w, card_h, _ = card_rect(640, 480)
    _, available = _text_bounds(card_w)

    longest = max((weather_words(c) for c in WeatherCondition), key=len)
    fitted = fit_to_width(longest, FONT, int(card_h * 0.125), available)

    assert fitted.size > 8
    assert fitted.getlength(longest) <= available


# ---------------------------------------------------------------- the card


def test_the_card_sits_fully_inside_the_panel():
    for width, height in ((800, 480), (640, 480), (1440, 864)):
        x0, y0, card_w, card_h, _ = card_rect(width, height)
        assert 0 <= x0 and x0 + card_w <= width
        assert 0 <= y0 and y0 + card_h <= height


def test_nothing_is_drawn_outside_the_card_even_for_a_two_digit_temperature_and_a_long_word():
    """The worst case the card can be handed, rendered over the approved panel."""
    with Image.open(VENDORED_PANEL) as source:
        before = source.convert("RGBA")

    out = overlay_forecast(
        VENDORED_PANEL,
        weather(
            current_condition=WeatherCondition.FREEZING_PRECIPITATION,
            temperature_high_c=96.0,
            temperature_low_c=24.0,
        ),
        font_path=FONT,
    )

    with Image.open(BytesIO(out)) as rendered:
        assert rendered.size == before.size
        assert rendered.convert("RGBA").tobytes() != before.tobytes(), "the card was drawn"
        for strip_before, strip_after in zip(
            outside_the_card(before), outside_the_card(rendered.convert("RGBA"))
        ):
            assert strip_after.tobytes() == strip_before.tobytes()


def test_with_no_font_nothing_is_drawn(tmp_path):
    """No font in, the base render's own bytes back out: nothing is drawn."""
    source = flat_panel(tmp_path)
    before = source.read_bytes()

    out = overlay_forecast(source, weather())

    assert out == before


def test_the_cards_big_number_is_the_current_reading_and_not_the_high(monkeypatch):
    """The big number is the live temperature; the high survives only as Hi."""
    subject = weather(current_temperature_c=5.0, temperature_high_c=96.0, temperature_low_c=24.0)
    drawn: list[tuple[str, int]] = []
    real_fit = overlay_stage.fit_to_width

    def spy(text, font_path, size, max_width):
        drawn.append((text, size))
        return real_fit(text, font_path, size, max_width)

    monkeypatch.setattr(overlay_stage, "fit_to_width", spy)
    overlay_forecast(VENDORED_PANEL, subject, font_path=FONT)

    biggest = max(drawn, key=lambda call: call[1])
    assert biggest[0] == "5°", "the big number is not the current reading"


def test_the_glyph_follows_the_current_condition_not_the_days(monkeypatch):
    """The glyph keys off the reading of now; `condition` is the day's, for the
    published words."""
    subject = weather(
        condition=WeatherCondition.SNOW, current_condition=WeatherCondition.THUNDERSTORM
    )
    seen: list[tuple[WeatherCondition, bool]] = []
    real_glyph = overlay_stage.glyph_tile

    def spy(condition, daylight):
        seen.append((condition, daylight))
        return real_glyph(condition, daylight)

    monkeypatch.setattr(overlay_stage, "glyph_tile", spy)
    overlay_forecast(VENDORED_PANEL, subject, font_path=FONT)

    assert seen == [(WeatherCondition.THUNDERSTORM, True)]


def test_with_a_font_the_overlay_draws_and_keeps_the_panel_size(tmp_path):
    source = flat_panel(tmp_path)
    before = source.read_bytes()

    out = overlay_forecast(source, weather(), font_path=FONT)

    assert out[:8] == b"\x89PNG\r\n\x1a\n"
    assert out != before, "a card over a flat field still changes pixels"
    assert struct.unpack(">II", out[16:24]) == (640, 480), "the panel keeps its size"
    assert source.read_bytes() == before, "the stage returns bytes and writes nothing"


# ---------------------------------------------------------------- the words line


def _drawn_lines(monkeypatch, subject: WeatherToday) -> list[str]:
    """Every text line the card draws, read back through the fit spy."""
    drawn: list[str] = []
    real_fit = overlay_stage.fit_to_width

    def spy(text, font_path, size, max_width):
        drawn.append(text)
        return real_fit(text, font_path, size, max_width)

    monkeypatch.setattr(overlay_stage, "fit_to_width", spy)
    overlay_forecast(VENDORED_PANEL, subject, font_path=FONT)
    return drawn


def _drawn_words(monkeypatch, subject: WeatherToday) -> str:
    """The one words line the card draws — the line that is not a number."""
    lines = _drawn_lines(monkeypatch, subject)
    words = [line for line in lines if "°" not in line]
    assert len(words) == 1, f"the card drew {len(words)} words lines"
    return words[0]


@pytest.mark.parametrize("live", list(WeatherCondition))
def test_the_cards_words_are_the_shared_mapping_of_the_live_condition(monkeypatch, live):
    """The card and the published page phrase a sky through the one mapping; the
    card passes the live condition, the page the day's.

    The day is pinned to a condition the live one contradicts, so a card that
    drew the page's daily words would draw the wrong line here.
    """
    subject = weather(condition=WeatherCondition.SNOW, current_condition=live)

    assert _drawn_words(monkeypatch, subject) == weather_words(live)


@pytest.mark.parametrize(
    "daily, live",
    [
        pytest.param(WeatherCondition.SNOW, WeatherCondition.THUNDERSTORM, id="daily-colder"),
        pytest.param(WeatherCondition.THUNDERSTORM, WeatherCondition.SNOW, id="live-colder"),
        pytest.param(WeatherCondition.RAIN, WeatherCondition.CLEAR, id="sky-cleared"),
        pytest.param(WeatherCondition.CLEAR, WeatherCondition.RAIN, id="sky-turns"),
    ],
)
def test_the_cards_glyph_and_words_follow_one_live_condition(monkeypatch, daily, live):
    """The regression this guard exists for: a thunderstorm glyph beside
    "Snow falling". The card's two representations of the sky are the glyph
    and the words, and when the live and daily conditions differ both must
    be the live condition's.

    Both readings are pinned: the drawn words are the live condition's, and
    the glyph the card asked for is the live condition's. When they disagree
    the daily words are a different string, so the assertion also proves the
    card did not draw the page's line.
    """
    subject = weather(condition=daily, current_condition=live)

    assert _drawn_words(monkeypatch, subject) == weather_words(live)
    assert weather_words(live) != weather_words(daily), "the case no longer separates them"

    glyphs: list[WeatherCondition] = []
    real_glyph = overlay_stage.glyph_tile

    def spy(condition, daylight):
        glyphs.append(condition)
        return real_glyph(condition, daylight)

    monkeypatch.setattr(overlay_stage, "glyph_tile", spy)
    overlay_forecast(VENDORED_PANEL, subject, font_path=FONT)

    assert glyphs == [live]


def test_the_cards_hi_lo_stay_the_days_bounds_while_the_words_go_live(monkeypatch):
    """The bounds are the day's own; only the glyph and the words follow now."""
    subject = weather(
        condition=WeatherCondition.SNOW,
        current_condition=WeatherCondition.THUNDERSTORM,
        temperature_high_c=3.0,
        temperature_low_c=-2.0,
    )

    lines = _drawn_lines(monkeypatch, subject)

    assert "Hi 3°" in lines and "Lo -2°" in lines
