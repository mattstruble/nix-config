"""The derived major weather and the day's precipitating phases.

Every rule the derivation states has a test here, including the two cases the
first draft of the design left undefined: a dry series has no phases, and a
day below the coverage floor has phases but a sky major weather.
"""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from day_context import (
    CONDITION_SEVERITY,
    PRECIPITATION_COVERAGE_FLOOR_HOURS,
    WeatherCondition,
    WeatherHour,
    derive_major_weather,
)

NEW_YORK = ZoneInfo("America/New_York")


def stamp(hour: int, condition: WeatherCondition, mm: float | None, pct: int | None) -> WeatherHour:
    return WeatherHour(
        at=datetime(2026, 12, 16, hour, 0, tzinfo=NEW_YORK),
        condition=condition,
        precipitation_mm=mm,
        precipitation_probability_pct=pct,
    )


def dry_day(condition: WeatherCondition = WeatherCondition.OVERCAST) -> tuple[WeatherHour, ...]:
    return tuple(stamp(hour, condition, 0.0, 25) for hour in range(24))


def wet_day(precipitating: WeatherCondition, hours: int) -> tuple[WeatherHour, ...]:
    """`hours` precipitating hours at the front of an otherwise dry day."""
    wet = [stamp(hour, precipitating, 1.0, 70) for hour in range(hours)]
    return tuple(wet) + dry_day()[hours:]


@pytest.mark.parametrize(
    ("harsher", "milder"),
    [
        (WeatherCondition.THUNDERSTORM, WeatherCondition.SNOW),
        (WeatherCondition.THUNDERSTORM, WeatherCondition.FREEZING_PRECIPITATION),
        (WeatherCondition.THUNDERSTORM, WeatherCondition.RAIN),
        (WeatherCondition.THUNDERSTORM, WeatherCondition.DRIZZLE),
        (WeatherCondition.SNOW, WeatherCondition.RAIN),
        (WeatherCondition.SNOW, WeatherCondition.DRIZZLE),
        (WeatherCondition.FREEZING_PRECIPITATION, WeatherCondition.RAIN),
        (WeatherCondition.FREEZING_PRECIPITATION, WeatherCondition.DRIZZLE),
        (WeatherCondition.RAIN, WeatherCondition.DRIZZLE),
    ],
)
def test_a_harsher_precipitating_condition_outvotes_a_milder_one(harsher, milder):
    series = wet_day(harsher, 3) + wet_day(milder, 3)[:3] + dry_day()[6:]

    assert derive_major_weather(series).condition is harsher


def test_the_coverage_floor_passes_exactly_at_its_integer_count():
    assert isinstance(PRECIPITATION_COVERAGE_FLOOR_HOURS, int)

    assert derive_major_weather(wet_day(WeatherCondition.RAIN, 5)).condition is WeatherCondition.RAIN

    below = derive_major_weather(wet_day(WeatherCondition.RAIN, 4))
    assert below.condition is WeatherCondition.OVERCAST


def test_a_dry_day_has_no_phases_and_its_sky_is_the_major_weather():
    derived = derive_major_weather(dry_day())

    assert derived.phases == ()
    assert derived.condition is WeatherCondition.OVERCAST


def test_a_day_below_the_floor_keeps_its_phases_under_a_sky_major_weather():
    derived = derive_major_weather(wet_day(WeatherCondition.RAIN, 4))

    assert derived.condition is WeatherCondition.OVERCAST
    assert len(derived.phases) == 1
    assert derived.phases[0].condition is WeatherCondition.RAIN


def test_the_dominant_sky_is_the_condition_covering_most_hours():
    series = tuple(stamp(hour, WeatherCondition.OVERCAST, 0.0, 25) for hour in range(20))
    series += tuple(stamp(hour, WeatherCondition.RAIN, 0.5, 60) for hour in range(20, 24))

    derived = derive_major_weather(series)

    assert derived.condition is WeatherCondition.OVERCAST
    assert len(derived.phases) == 1


def test_a_tie_in_the_dominant_sky_goes_to_the_condition_shown_first():
    series = tuple(stamp(hour, WeatherCondition.PARTLY_CLOUDY, 0.0, 15) for hour in range(12))
    series += tuple(stamp(hour, WeatherCondition.OVERCAST, 0.0, 25) for hour in range(12, 24))

    assert derive_major_weather(series).condition is WeatherCondition.PARTLY_CLOUDY


def test_a_phase_carries_its_window_sum_and_peak_chance():
    day = list(dry_day())
    day[10] = stamp(10, WeatherCondition.RAIN, 2.0, 40)
    day[11] = stamp(11, WeatherCondition.RAIN, 3.0, 90)

    (phase,) = derive_major_weather(tuple(day)).phases

    assert phase.condition is WeatherCondition.RAIN
    assert phase.starts_at.hour == 10
    assert phase.ends_at.hour == 11
    assert phase.precipitation_mm == 5.0
    assert phase.precipitation_probability_pct == 90


def test_a_phase_takes_its_peak_chance_over_its_own_hours_not_the_days():
    """The shape of 2026-12-16: the day's 88% maximum falls with 0.00mm at an
    hour that is in no phase, so the snow phase peaks at 40, not 88."""
    rows = [
        stamp(0, WeatherCondition.RAIN, 2.5, 60),
        stamp(1, WeatherCondition.OVERCAST, 0.0, 88),
        stamp(2, WeatherCondition.DRIZZLE, 0.4, 76),
        stamp(10, WeatherCondition.SNOW, 1.2, 40),
        stamp(11, WeatherCondition.SNOW, 1.0, 35),
        stamp(12, WeatherCondition.SNOW, 1.0, 30),
    ]
    day = list(dry_day())
    for row in rows:
        day[row.at.hour] = row

    derived = derive_major_weather(tuple(day))

    assert derived.condition is WeatherCondition.SNOW
    (snow,) = [phase for phase in derived.phases if phase.condition is WeatherCondition.SNOW]
    assert snow.precipitation_probability_pct == 40
    (rain,) = [phase for phase in derived.phases if phase.condition is WeatherCondition.RAIN]
    assert rain.precipitation_probability_pct == 60


def test_phases_are_contiguous_runs_in_chronological_order():
    rows = list(dry_day())
    rows[2] = stamp(2, WeatherCondition.RAIN, 1.0, 60)
    rows[3] = stamp(3, WeatherCondition.RAIN, 1.0, 60)
    rows[8] = stamp(8, WeatherCondition.SNOW, 1.0, 40)
    rows[15] = stamp(15, WeatherCondition.DRIZZLE, 0.5, 55)

    derived = derive_major_weather(tuple(rows))

    assert [
        (phase.condition, phase.starts_at.hour, phase.ends_at.hour) for phase in derived.phases
    ] == [
        (WeatherCondition.RAIN, 2, 3),
        (WeatherCondition.SNOW, 8, 8),
        (WeatherCondition.DRIZZLE, 15, 15),
    ]


def test_adjacent_hours_of_different_conditions_are_one_phase_of_the_harsher():
    rows = list(dry_day())
    rows[10] = stamp(10, WeatherCondition.RAIN, 1.0, 60)
    rows[11] = stamp(11, WeatherCondition.SNOW, 1.0, 40)

    (phase,) = derive_major_weather(tuple(rows)).phases

    assert phase.condition is WeatherCondition.SNOW
    assert (phase.starts_at.hour, phase.ends_at.hour) == (10, 11)


def test_an_hour_the_source_left_blank_is_not_a_precipitating_hour():
    rows = tuple(stamp(hour, WeatherCondition.THUNDERSTORM, None, 80) for hour in range(24))

    derived = derive_major_weather(rows)

    assert derived.phases == ()
    assert derived.condition is WeatherCondition.THUNDERSTORM


def test_a_phase_whose_hours_answered_no_chance_carries_no_peak():
    rows = list(dry_day())
    rows[10] = stamp(10, WeatherCondition.RAIN, 1.0, None)

    (phase,) = derive_major_weather(tuple(rows)).phases

    assert phase.precipitation_probability_pct is None


def test_hours_out_of_order_are_derived_in_chronological_order():
    rows = list(dry_day())
    rows[15] = stamp(15, WeatherCondition.DRIZZLE, 0.5, 55)
    rows[2] = stamp(2, WeatherCondition.RAIN, 1.0, 60)

    derived = derive_major_weather(tuple(reversed(rows)))

    assert [phase.starts_at.hour for phase in derived.phases] == [2, 15]


def test_a_day_with_no_series_is_refused_not_derived():
    with pytest.raises(ValueError, match="no hourly series"):
        derive_major_weather(())


def test_every_condition_has_a_severity():
    """A new condition missing from the severity table would surface as a
    KeyError inside derive_major_weather rather than as a failure naming the
    table."""
    assert set(CONDITION_SEVERITY) == set(WeatherCondition)
