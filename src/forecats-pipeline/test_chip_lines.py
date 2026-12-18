"""The chip's two lines, composed from the derived major weather.

Every rule the composer states has a test here: the two-phase cap, the certainty
rung, the dry-day case, the below-floor case, the invariant that line one names
the day's major weather, and the tail's never-empty guarantee.
"""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from day_context import (
    MajorWeather,
    PrecipitationPhase,
    WeatherCondition,
    WeatherHour,
    derive_major_weather,
)

from forecats_pipeline.chip import CERTAINTY_PCT, _CHIP_NOUNS, compose_chip_lines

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
    """Line two says only what the phases recorded: the hour the day's rain was
    last seen in, or the day's end when that rain reached it. It claims no
    dryness for an hour the series did not answer. Never empty, and the one place
    a time word appears."""

    def test_dry_day(self):
        _, line_two = compose_chip_lines(major(WeatherCondition.OVERCAST))
        assert line_two == "Dry throughout"

    def test_morning_phase(self):
        result = major(
            WeatherCondition.RAIN,
            phase(WeatherCondition.RAIN, 6, 9, pct=70),
        )
        _, line_two = compose_chip_lines(result)
        assert line_two == "Wet at 9am"

    def test_noon_phase(self):
        result = major(
            WeatherCondition.RAIN,
            phase(WeatherCondition.RAIN, 10, 12, pct=70),
        )
        _, line_two = compose_chip_lines(result)
        assert line_two == "Wet at 12pm"

    def test_afternoon_phase(self):
        result = major(
            WeatherCondition.SNOW,
            phase(WeatherCondition.SNOW, 12, 15, pct=70),
        )
        _, line_two = compose_chip_lines(result)
        assert line_two == "Wet at 3pm"

    def test_evening_phase(self):
        """The rule this pins: the tail names the hour the day's rain was last
        recorded in. A phase ending at 19:00 records that hour as wet and
        nothing at all about the hours after it, so neither "continuing after
        dark" nor a start to the dry hours is a claim the phases carry."""
        result = major(
            WeatherCondition.SNOW,
            phase(WeatherCondition.SNOW, 16, 19, pct=70),
        )
        _, line_two = compose_chip_lines(result)
        assert line_two == "Wet at 7pm"

    def test_late_night_phase(self):
        """The rule this pins: rain recorded in hour 23 covers the day's final
        hour, so that is the one end of the day a phase states outright."""
        result = major(
            WeatherCondition.RAIN,
            phase(WeatherCondition.RAIN, 20, 23, pct=70),
        )
        _, line_two = compose_chip_lines(result)
        assert line_two == "Wet to the day's end"

    def test_rain_that_stopped_before_dark_is_not_said_to_continue(self):
        """A day whose last recorded rain was at 17:00 does not read as rain
        after dark, and does not read as dry after it either."""
        result = major(
            WeatherCondition.RAIN,
            phase(WeatherCondition.RAIN, 12, 17, pct=70),
        )
        _, line_two = compose_chip_lines(result)
        assert line_two == "Wet at 5pm"

    def test_a_two_hour_shower_is_not_said_to_continue(self):
        result = major(
            WeatherCondition.RAIN,
            phase(WeatherCondition.RAIN, 16, 17, pct=70),
        )
        _, line_two = compose_chip_lines(result)
        assert line_two == "Wet at 5pm"

    def test_the_tail_never_claims_the_sky_cleared(self):
        """An overcast day with one overnight shower did not clear: the phases
        record the water, not the cloud."""
        result = major(
            WeatherCondition.OVERCAST,
            phase(WeatherCondition.RAIN, 2, 3, pct=40),
        )
        _, line_two = compose_chip_lines(result)
        assert line_two == "Wet at 3am"
        assert "clear" not in line_two.lower()

    def test_a_wet_day_tail_claims_no_dryness(self):
        """The word "dry" is a claim about hours, and the phases carry the wet
        ones only. A wet day's tail therefore says nothing about dryness."""
        result = major(WeatherCondition.RAIN, phase(WeatherCondition.RAIN, 12, 17, pct=70))
        _, line_two = compose_chip_lines(result)
        assert "dry" not in line_two.lower()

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
            major(
                WeatherCondition.THUNDERSTORM,
                phase(WeatherCondition.DRIZZLE, 4, 5, pct=40),
                phase(WeatherCondition.RAIN, 8, 9, pct=40),
                phase(WeatherCondition.SNOW, 12, 13, pct=40),
                phase(WeatherCondition.THUNDERSTORM, 18, 19, pct=70),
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

    def test_tail_reads_the_last_phase_and_names_no_condition(self):
        """The tail is the last hour the day recorded rain in, so the earlier
        phase and every condition noun play no part in it."""
        result = major(
            WeatherCondition.RAIN,
            phase(WeatherCondition.RAIN, 8, 10, pct=70),
            phase(WeatherCondition.SNOW, 18, 21, pct=70),
        )
        _, line_two = compose_chip_lines(result)
        assert line_two == "Wet at 9pm"


class TestTailAgainstASeriesThatWentQuiet:
    """The composer's claim has to hold when the source stopped answering
    mid-day: a blank hourly amount is silence, not a dry hour."""

    def test_hours_after_the_rain_claims_nothing(self):
        """Rain to 17:00 and six unreported hours reads as the rain it recorded,
        never as a dry evening the source never described."""
        hourly = tuple(
            WeatherHour(
                at=datetime(2026, 12, 16, hour, 0, tzinfo=NYC),
                condition=WeatherCondition.RAIN if hour < 18 else WeatherCondition.OVERCAST,
                precipitation_mm=None if hour >= 18 else (1.0 if hour >= 12 else 0.0),
            )
            for hour in range(24)
        )
        _, line_two = compose_chip_lines(derive_major_weather(hourly))
        assert line_two == "Wet at 5pm"
        assert "dry" not in line_two.lower()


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


def test_every_condition_has_a_noun():
    """A new condition missing from the noun table would surface as a KeyError
    inside the composer rather than as a failure naming the table."""
    assert set(_CHIP_NOUNS) == set(WeatherCondition)
