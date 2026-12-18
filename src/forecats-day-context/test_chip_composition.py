"""The chip's two lines, composed from the derived major weather.

Every rule the composer states has a test here: the two-phase cap, the certainty
rung, the dry-day case, the below-floor case, the invariant that line one names
the day's major weather, and the tail's never-empty guarantee.
"""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from day_context import (
    CERTAINTY_PCT,
    MajorWeather,
    PrecipitationPhase,
    WeatherCondition,
    compose_chip_lines,
)

NYC = ZoneInfo("America/New_York")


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


class TestDryDay:
    """No phases: line one is the dominant sky."""

    @pytest.mark.parametrize(
        ("condition", "expected"),
        [
            (WeatherCondition.CLEAR, "Clear"),
            (WeatherCondition.MAINLY_CLEAR, "Mainly clear"),
            (WeatherCondition.PARTLY_CLOUDY, "Partly cloudy"),
            (WeatherCondition.OVERCAST, "Overcast"),
            (WeatherCondition.FOG, "Fog"),
            (WeatherCondition.UNKNOWN, "Uncertain"),
        ],
    )
    def test_event_clause_is_the_dominant_sky(self, condition, expected):
        line_one, _ = compose_chip_lines(major(condition))
        assert line_one == expected

    def test_tail_is_dry_throughout(self):
        _, line_two = compose_chip_lines(major(WeatherCondition.OVERCAST))
        assert line_two == "Dry throughout"

    def test_dry_day_tail_is_never_empty(self):
        for condition in WeatherCondition:
            _, line_two = compose_chip_lines(major(condition))
            assert line_two != ""


class TestBelowCoverageFloor:
    """Phases exist but the major weather is the sky: the sky is named too."""

    def test_sky_is_named_alongside_phases(self):
        result = major(
            WeatherCondition.OVERCAST,
            phase(WeatherCondition.RAIN, 10, 12, pct=40),
        )
        line_one, _ = compose_chip_lines(result)
        assert line_one == "Overcast then chance of rain"

    def test_sky_prefix_counts_against_the_two_phase_cap(self):
        """A prefixed clause names at most two conditions: the sky plus the one
        most consequential phase. Two phases beside a sky prefix measure wider
        than any stated budget."""
        result = major(
            WeatherCondition.OVERCAST,
            phase(WeatherCondition.RAIN, 8, 10, pct=70),
            phase(WeatherCondition.SNOW, 14, 16, pct=40),
        )
        line_one, _ = compose_chip_lines(result)
        # Snow is the more consequential phase; the rain drops.
        assert line_one == "Overcast then chance of snow"

    def test_fog_sky_with_phase(self):
        result = major(
            WeatherCondition.FOG,
            phase(WeatherCondition.DRIZZLE, 6, 9, pct=80),
        )
        line_one, _ = compose_chip_lines(result)
        assert line_one == "Fog then drizzle"


class TestNoSkyPrefixWhenPhasesCoverTheMajorWeather:
    """When the dominant condition appears in the capped phases, no separate sky
    prefix is added — the phase already names it."""

    def test_rain_major_with_rain_phase(self):
        result = major(
            WeatherCondition.RAIN,
            phase(WeatherCondition.RAIN, 8, 12, pct=70),
        )
        line_one, _ = compose_chip_lines(result)
        assert line_one == "Rain"

    def test_a_non_precipitating_phase_condition_is_not_named_twice(self):
        """A phase can carry a sky condition — the provider's weather_code and
        precipitation are independent fields — and the clause must not name the
        sky twice."""
        result = major(
            WeatherCondition.OVERCAST,
            phase(WeatherCondition.OVERCAST, 8, 12, pct=70),
        )
        line_one, _ = compose_chip_lines(result)
        assert line_one == "Overcast"

    def test_a_hedged_sky_condition_phase_hedges_once(self):
        result = major(
            WeatherCondition.FOG,
            phase(WeatherCondition.FOG, 8, 12, pct=40),
        )
        line_one, _ = compose_chip_lines(result)
        assert line_one == "Chance of fog"

    def test_snow_major_with_snow_phase(self):
        result = major(
            WeatherCondition.SNOW,
            phase(WeatherCondition.SNOW, 10, 14, pct=80),
        )
        line_one, _ = compose_chip_lines(result)
        assert line_one == "Snow"

    def test_thunderstorm_major_with_thunderstorm_and_rain(self):
        result = major(
            WeatherCondition.THUNDERSTORM,
            phase(WeatherCondition.THUNDERSTORM, 8, 10, pct=70),
            phase(WeatherCondition.RAIN, 14, 16, pct=40),
        )
        line_one, _ = compose_chip_lines(result)
        assert line_one == "Thunderstorm then chance of rain"


class TestTwoPhaseCap:
    """The event clause names at most two conditions."""

    def test_non_contiguous_phases_of_one_condition_are_merged(self):
        """Two separate rain runs are one fact: the clause says it once."""
        result = major(
            WeatherCondition.RAIN,
            phase(WeatherCondition.RAIN, 8, 9, pct=70),
            phase(WeatherCondition.RAIN, 14, 15, pct=70),
        )
        line_one, _ = compose_chip_lines(result)
        assert line_one == "Rain"

    def test_merge_takes_the_peak_chance_over_the_merged_runs(self):
        """A merged run is stated flat when any of its runs reached the rung."""
        result = major(
            WeatherCondition.RAIN,
            phase(WeatherCondition.RAIN, 8, 9, pct=40),
            phase(WeatherCondition.RAIN, 14, 15, pct=80),
        )
        line_one, _ = compose_chip_lines(result)
        assert line_one == "Rain"
        assert "chance of" not in line_one.lower()

    def test_merge_frees_a_slot_for_the_second_condition(self):
        result = major(
            WeatherCondition.SNOW,
            phase(WeatherCondition.RAIN, 6, 7, pct=70),
            phase(WeatherCondition.SNOW, 8, 9, pct=70),
            phase(WeatherCondition.RAIN, 14, 15, pct=70),
        )
        line_one, _ = compose_chip_lines(result)
        assert line_one == "Rain then snow"

    def test_four_phases_are_capped_to_two(self):
        result = major(
            WeatherCondition.THUNDERSTORM,
            phase(WeatherCondition.DRIZZLE, 6, 7, pct=70),
            phase(WeatherCondition.RAIN, 8, 9, pct=70),
            phase(WeatherCondition.SNOW, 10, 11, pct=70),
            phase(WeatherCondition.THUNDERSTORM, 14, 15, pct=70),
        )
        line_one, _ = compose_chip_lines(result)
        lower = line_one.lower()
        # The two most severe: thunderstorm (4) and snow (3). Drizzle and rain drop.
        assert "drizzle" not in lower
        assert "rain" not in lower
        assert "snow" in lower
        assert "thunderstorm" in lower

    def test_two_phases_are_kept(self):
        result = major(
            WeatherCondition.RAIN,
            phase(WeatherCondition.RAIN, 8, 10, pct=70),
            phase(WeatherCondition.SNOW, 14, 16, pct=70),
        )
        line_one, _ = compose_chip_lines(result)
        assert line_one == "Rain then snow"

    def test_one_phase_is_kept(self):
        result = major(
            WeatherCondition.SNOW,
            phase(WeatherCondition.SNOW, 10, 14, pct=70),
        )
        line_one, _ = compose_chip_lines(result)
        assert line_one == "Snow"

    def test_cap_preserves_chronological_order(self):
        result = major(
            WeatherCondition.THUNDERSTORM,
            phase(WeatherCondition.SNOW, 8, 10, pct=70),
            phase(WeatherCondition.THUNDERSTORM, 14, 16, pct=70),
        )
        line_one, _ = compose_chip_lines(result)
        # Snow (8-10) comes before thunderstorm (14-16) chronologically.
        assert line_one == "Snow then thunderstorm"

    def test_severity_decides_which_two_are_kept(self):
        """Thunderstorm (4) and snow (3) outrank rain (2) and drizzle (1)."""
        result = major(
            WeatherCondition.THUNDERSTORM,
            phase(WeatherCondition.DRIZZLE, 6, 7, pct=70),
            phase(WeatherCondition.RAIN, 8, 9, pct=70),
            phase(WeatherCondition.SNOW, 10, 11, pct=70),
            phase(WeatherCondition.THUNDERSTORM, 14, 15, pct=70),
        )
        line_one, _ = compose_chip_lines(result)
        lower = line_one.lower()
        assert "thunderstorm" in lower
        assert "snow" in lower


class TestCertainty:
    """Certainty words appear on phases below the rung and nowhere else."""

    def test_at_or_above_rung_is_stated_flat(self):
        result = major(
            WeatherCondition.RAIN,
            phase(WeatherCondition.RAIN, 8, 12, pct=CERTAINTY_PCT),
        )
        line_one, _ = compose_chip_lines(result)
        assert line_one == "Rain"
        assert "chance of" not in line_one

    def test_above_rung_is_stated_flat(self):
        result = major(
            WeatherCondition.SNOW,
            phase(WeatherCondition.SNOW, 8, 12, pct=90),
        )
        line_one, _ = compose_chip_lines(result)
        assert line_one == "Snow"

    def test_below_rung_gets_chance_of(self):
        result = major(
            WeatherCondition.SNOW,
            phase(WeatherCondition.SNOW, 8, 12, pct=CERTAINTY_PCT - 1),
        )
        line_one, _ = compose_chip_lines(result)
        assert line_one == "Chance of snow"

    def test_no_percent_on_the_chip(self):
        """No bare percentage appears on either line."""
        result = major(
            WeatherCondition.RAIN,
            phase(WeatherCondition.RAIN, 8, 12, pct=45),
            phase(WeatherCondition.SNOW, 14, 16, pct=85),
        )
        line_one, line_two = compose_chip_lines(result)
        for line in (line_one, line_two):
            assert "%" not in line
            assert "45" not in line
            assert "85" not in line

    def test_none_probability_is_stated_flat(self):
        """A phase whose hours answered no chance is stated flat, not hedged."""
        result = major(
            WeatherCondition.RAIN,
            phase(WeatherCondition.RAIN, 8, 12, pct=None),
        )
        line_one, _ = compose_chip_lines(result)
        assert line_one == "Rain"
        assert "chance of" not in line_one


class TestInvariant:
    """Line one names the day's major weather on every input."""

    @pytest.mark.parametrize("condition", list(WeatherCondition))
    def test_dry_day_names_the_dominant_sky(self, condition):
        line_one, _ = compose_chip_lines(major(condition))
        assert line_one != ""

    def test_below_floor_names_sky_and_phases(self):
        """The picture draws the sky; the chip must not hedge it away."""
        result = major(
            WeatherCondition.OVERCAST,
            phase(WeatherCondition.RAIN, 10, 12, pct=40),
        )
        line_one, _ = compose_chip_lines(result)
        assert "overcast" in line_one.lower()
        assert "rain" in line_one.lower()

    def test_mixed_day_names_the_major_weather(self):
        """Thunderstorm is the major weather; it must appear on line one."""
        result = major(
            WeatherCondition.THUNDERSTORM,
            phase(WeatherCondition.RAIN, 8, 10, pct=70),
            phase(WeatherCondition.THUNDERSTORM, 14, 16, pct=50),
        )
        line_one, _ = compose_chip_lines(result)
        assert "thunderstorm" in line_one.lower()


class TestTail:
    """Line two is never empty and carries the one time word."""

    def test_dry_day(self):
        _, line_two = compose_chip_lines(major(WeatherCondition.OVERCAST))
        assert line_two == "Dry throughout"

    def test_morning_phase(self):
        result = major(
            WeatherCondition.RAIN,
            phase(WeatherCondition.RAIN, 6, 9, pct=70),
        )
        _, line_two = compose_chip_lines(result)
        assert line_two == "Clearing by 9am"

    def test_noon_phase(self):
        result = major(
            WeatherCondition.RAIN,
            phase(WeatherCondition.RAIN, 10, 12, pct=70),
        )
        _, line_two = compose_chip_lines(result)
        assert line_two == "Clearing by afternoon"

    def test_afternoon_phase(self):
        result = major(
            WeatherCondition.SNOW,
            phase(WeatherCondition.SNOW, 12, 15, pct=70),
        )
        _, line_two = compose_chip_lines(result)
        assert line_two == "Clearing by afternoon"

    def test_evening_phase(self):
        result = major(
            WeatherCondition.SNOW,
            phase(WeatherCondition.SNOW, 16, 19, pct=70),
        )
        _, line_two = compose_chip_lines(result)
        assert line_two == "snow continuing after dark"

    def test_late_night_phase(self):
        result = major(
            WeatherCondition.RAIN,
            phase(WeatherCondition.RAIN, 20, 23, pct=70),
        )
        _, line_two = compose_chip_lines(result)
        assert line_two == "rain continuing after dark"

    def test_tail_is_never_empty_for_any_phase_configuration(self):
        """Every phase configuration produces a non-empty tail."""
        configurations = [
            major(WeatherCondition.CLEAR),
            major(WeatherCondition.OVERCAST),
            major(WeatherCondition.UNKNOWN),
            major(WeatherCondition.RAIN, phase(WeatherCondition.RAIN, 6, 9, pct=70)),
            major(WeatherCondition.SNOW, phase(WeatherCondition.SNOW, 12, 15, pct=40)),
            major(
                WeatherCondition.THUNDERSTORM,
                phase(WeatherCondition.THUNDERSTORM, 20, 23, pct=80),
            ),
        ]
        for result in configurations:
            _, line_two = compose_chip_lines(result)
            assert line_two != "", f"empty tail for {result}"

    def test_tail_has_the_time_word_for_morning(self):
        result = major(
            WeatherCondition.RAIN,
            phase(WeatherCondition.RAIN, 4, 7, pct=70),
        )
        _, line_two = compose_chip_lines(result)
        assert "7am" in line_two

    def test_tail_uses_last_phase_condition_for_evening(self):
        """The tail names the condition that is continuing, not the sky."""
        result = major(
            WeatherCondition.RAIN,
            phase(WeatherCondition.RAIN, 8, 10, pct=70),
            phase(WeatherCondition.SNOW, 18, 21, pct=70),
        )
        _, line_two = compose_chip_lines(result)
        assert line_two == "snow continuing after dark"


class TestNoTimeWordsOnEventClause:
    """Line one carries no time words."""

    @pytest.mark.parametrize(
        ("condition", "phases"),
        [
            (WeatherCondition.OVERCAST, ()),
            (WeatherCondition.RAIN, (phase(WeatherCondition.RAIN, 8, 12, pct=70),)),
            (
                WeatherCondition.SNOW,
                (
                    phase(WeatherCondition.RAIN, 6, 9, pct=40),
                    phase(WeatherCondition.SNOW, 14, 17, pct=70),
                ),
            ),
        ],
    )
    def test_no_clock_times_on_line_one(self, condition, phases):
        result = MajorWeather(condition=condition, phases=phases)
        line_one, _ = compose_chip_lines(result)
        for time_word in ("am", "pm", "o'clock", "morning", "afternoon", "evening", "night"):
            assert time_word not in line_one.lower(), f"{time_word!r} on line one: {line_one!r}"


class TestUnknown:
    """UNKNOWN composes to a definite string, never raises."""

    def test_unknown_dry_day(self):
        line_one, line_two = compose_chip_lines(major(WeatherCondition.UNKNOWN))
        assert line_one == "Uncertain"
        assert line_two == "Dry throughout"

    def test_unknown_never_raises(self):
        for condition in WeatherCondition:
            compose_chip_lines(major(condition))
