"""The chip's two lines measured at the font and size the chip renders at.

Two budgets, both stated by the design:

- The ticket's per-line budget: 60% of the 800px panel at the worst-case
  numbers column, 376px. Every line the composer can produce fits it except
  the widest unprefixed two-phase clause.
- The design doc's clause budget: the worst realistic two-phase clause
  measures 481px, "the budget exactly". The widest unprefixed clause the
  composer can produce — two phases both below the certainty rung — measures
  449.7px, under it. The composer's cap names at most two conditions, so no
  input reaches past these numbers.

The font is `pkgs.dejavu_fonts` and the test reads it from
`FORECATS_PANEL_FONT`. These tests assert the widest string each rule can
produce, so a vocabulary change cannot silently blow a budget.
"""

import os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from PIL import ImageFont

from day_context import (
    MajorWeather,
    PrecipitationPhase,
    WeatherCondition,
)

from forecats_pipeline.chip import CERTAINTY_PCT, compose_chip_lines
from forecats_pipeline.overlay_stage import _FONT_PX

NYC = ZoneInfo("America/New_York")
FONT = Path(os.environ["FORECATS_PANEL_FONT"])
FONT_PX = _FONT_PX
LINE_BUDGET_PX = 376.0
CLAUSE_BUDGET_PX = 481.0


def font() -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(FONT), FONT_PX)


def width(text: str) -> float:
    return font().getlength(text)


def phase(
    condition: WeatherCondition,
    start_hour: int,
    end_hour: int,
    pct: int | None = 70,
) -> PrecipitationPhase:
    return PrecipitationPhase(
        condition=condition,
        starts_at=datetime(2026, 12, 16, start_hour, 0, tzinfo=NYC),
        ends_at=datetime(2026, 12, 16, end_hour, 0, tzinfo=NYC),
        precipitation_mm=1.0,
        precipitation_probability_pct=pct,
    )


def major(
    condition: WeatherCondition,
    *phases: PrecipitationPhase,
) -> MajorWeather:
    return MajorWeather(condition=condition, phases=phases)


# ---------------------------------------------------------------- event clause


def test_widest_unprefixed_clause_fits_the_design_budget():
    """The widest clause the two-phase cap can produce: two phases, both below
    the certainty rung, the widest precipitating nouns. 449.7px, under the
    design doc's 481px."""
    result = major(
        WeatherCondition.THUNDERSTORM,
        phase(WeatherCondition.FREEZING_PRECIPITATION, 8, 10, pct=40),
        phase(WeatherCondition.THUNDERSTORM, 14, 16, pct=CERTAINTY_PCT - 1),
    )
    line_one, _ = compose_chip_lines(result)

    assert line_one == "Chance of freezing rain then chance of thunderstorm"
    assert width(line_one) <= CLAUSE_BUDGET_PX


@pytest.mark.parametrize(
    ("sky", "noun"),
    [
        (WeatherCondition.CLEAR, "Clear"),
        (WeatherCondition.MAINLY_CLEAR, "Mainly clear"),
        (WeatherCondition.PARTLY_CLOUDY, "Partly cloudy"),
        (WeatherCondition.OVERCAST, "Overcast"),
        (WeatherCondition.FOG, "Fog"),
        (WeatherCondition.UNKNOWN, "Uncertain"),
    ],
)
def test_widest_sky_prefixed_clause_fits_the_ticket_budget(sky, noun):
    """A prefixed clause names the sky plus the one most consequential phase,
    both at their widest: every sky noun against a hedged thunderstorm. The
    cap exists because sky plus two hedged phases measures 572px."""
    result = major(
        sky,
        phase(WeatherCondition.DRIZZLE, 6, 7, pct=CERTAINTY_PCT - 1),
        phase(WeatherCondition.THUNDERSTORM, 14, 16, pct=CERTAINTY_PCT - 1),
    )
    line_one, _ = compose_chip_lines(result)

    assert line_one == f"{noun} then chance of thunderstorm"
    assert width(line_one) <= LINE_BUDGET_PX


def test_two_hedged_phases_under_a_sky_prefix_fit_the_ticket_budget():
    """The case the reviewer's failure path found: an overcast-dominant day
    with two separate below-floor phases. Before the one-phase prefix cap
    this composed 'Overcast then chance of freezing rain then chance of
    thunderstorm' at 571.9px."""
    result = major(
        WeatherCondition.OVERCAST,
        phase(WeatherCondition.FREEZING_PRECIPITATION, 8, 10, pct=30),
        phase(WeatherCondition.THUNDERSTORM, 14, 16, pct=40),
    )
    line_one, _ = compose_chip_lines(result)

    assert line_one == "Overcast then chance of thunderstorm"
    assert width(line_one) <= LINE_BUDGET_PX


def test_widest_dry_day_event_clause_fits_budget():
    """The widest dominant-sky noun on a dry day."""
    result = major(WeatherCondition.PARTLY_CLOUDY)
    line_one, _ = compose_chip_lines(result)

    assert width(line_one) <= LINE_BUDGET_PX


def test_widest_unknown_event_clause_fits_budget():
    result = major(WeatherCondition.UNKNOWN)
    line_one, _ = compose_chip_lines(result)

    assert width(line_one) <= LINE_BUDGET_PX


# ---------------------------------------------------------------- tail


def test_widest_tail_fits_budget():
    """The widest tail the composer can produce. It names the day's end and no
    condition: a phase records the water, not the sky after it."""
    result = major(
        WeatherCondition.THUNDERSTORM,
        phase(WeatherCondition.THUNDERSTORM, 20, 23, pct=70),
    )
    _, line_two = compose_chip_lines(result)

    assert line_two == "Wet to the day's end"
    assert width(line_two) <= LINE_BUDGET_PX


def test_dry_throughout_fits_budget():
    _, line_two = compose_chip_lines(major(WeatherCondition.OVERCAST))

    assert width(line_two) <= LINE_BUDGET_PX


def test_last_rain_tail_fits_budget():
    result = major(
        WeatherCondition.SNOW,
        phase(WeatherCondition.SNOW, 12, 15, pct=70),
    )
    _, line_two = compose_chip_lines(result)

    assert line_two == "Wet at 3pm"
    assert width(line_two) <= LINE_BUDGET_PX


# ---------------------------------------------------------------- every condition


@pytest.mark.parametrize("condition", list(WeatherCondition))
def test_every_dry_day_line_fits_budget(condition):
    """No dominant-sky noun, however long, exceeds the budget."""
    line_one, line_two = compose_chip_lines(major(condition))

    assert width(line_one) <= LINE_BUDGET_PX
    assert width(line_two) <= LINE_BUDGET_PX


@pytest.mark.parametrize("condition", list(WeatherCondition))
def test_every_single_phase_line_fits_budget(condition):
    """No phase noun, however long, exceeds the budget as a single phase. The
    phase carries the major weather, so no sky prefix joins it."""
    result = major(condition, phase(condition, 10, 14, pct=70))
    line_one, line_two = compose_chip_lines(result)

    assert width(line_one) <= LINE_BUDGET_PX
    assert width(line_two) <= LINE_BUDGET_PX


# ---------------------------------------------------------------- certainty rung


def test_certainty_word_is_the_widest_addition_and_still_fits():
    """The certainty word is the widest thing the composer adds; the clause
    carrying it must still fit."""
    result = major(
        WeatherCondition.SNOW,
        phase(WeatherCondition.FREEZING_PRECIPITATION, 8, 10, pct=CERTAINTY_PCT - 1),
        phase(WeatherCondition.SNOW, 14, 16, pct=70),
    )
    line_one, _ = compose_chip_lines(result)

    assert "chance of" in line_one.lower()
    assert width(line_one) <= CLAUSE_BUDGET_PX


# ---------------------------------------------------------------- two-phase cap


def test_four_phase_day_cannot_exceed_the_two_phase_width():
    """A four-phase day is capped to two; the cap is what bounds the width."""
    result = major(
        WeatherCondition.THUNDERSTORM,
        phase(WeatherCondition.DRIZZLE, 4, 5, pct=40),
        phase(WeatherCondition.RAIN, 6, 7, pct=40),
        phase(WeatherCondition.SNOW, 8, 9, pct=40),
        phase(WeatherCondition.THUNDERSTORM, 10, 11, pct=70),
    )
    line_one, _ = compose_chip_lines(result)

    assert width(line_one) <= CLAUSE_BUDGET_PX
    # The two most severe: thunderstorm and snow.
    assert "thunderstorm" in line_one.lower()
    assert "snow" in line_one.lower()


def test_repeated_condition_does_not_widen_the_clause():
    """Two non-contiguous runs of one condition compose once, so the clause
    cannot grow by repeating a noun."""
    result = major(
        WeatherCondition.FREEZING_PRECIPITATION,
        phase(WeatherCondition.FREEZING_PRECIPITATION, 4, 6, pct=40),
        phase(WeatherCondition.FREEZING_PRECIPITATION, 10, 12, pct=40),
        phase(WeatherCondition.FREEZING_PRECIPITATION, 18, 20, pct=40),
    )
    line_one, _ = compose_chip_lines(result)

    assert line_one == "Chance of freezing rain"
    assert width(line_one) <= LINE_BUDGET_PX
