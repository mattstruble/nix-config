"""The invented sky has to be a whole day, or nothing renders through it.

`--weather` replaces the question entirely and its provider is the only one on
the chain, so a day it answers without an hourly series is a day the pipeline
refuses — and every style example and the canonical day would refuse with it.
"""

from datetime import date

from day_context import Location, WeatherCondition, WeatherDay

from forecats_pipeline.fixed_weather import FixedWeatherProvider


def answered(condition: WeatherCondition, location: Location) -> WeatherDay:
    return FixedWeatherProvider(condition).fetch_weather(location, date(2026, 3, 8)).value


def test_the_invented_day_carries_the_shape_the_pipeline_will_not_refuse(
    new_york: Location,
):
    day = answered(WeatherCondition.RAIN, new_york)

    assert len(day.hourly) == 24


def test_the_condition_holds_for_every_hour_rather_than_at_one_of_them(
    new_york: Location,
):
    """A flat day, because a day invented here has no morning to have rain in."""
    day = answered(WeatherCondition.SNOW, new_york)

    assert all(row.condition is WeatherCondition.SNOW for row in day.hourly)
    assert [row.at.hour for row in day.hourly] == list(range(24))
    assert all(row.at.tzinfo is not None for row in day.hourly)


def test_the_days_precipitation_is_spread_over_the_hours_it_falls_in(new_york: Location):
    day = answered(WeatherCondition.RAIN, new_york)

    # 8.2mm over 24 hours: even, and no hour is singled out to look dramatic.
    assert {row.precipitation_mm for row in day.hourly} == {day.precipitation_mm / 24}


def test_a_dry_day_answers_hours_of_no_rain_rather_than_no_hours(new_york: Location):
    day = answered(WeatherCondition.CLEAR, new_york)

    assert all(row.precipitation_mm == 0.0 for row in day.hourly)
    assert all(row.precipitation_probability_pct == 0 for row in day.hourly)


def test_an_override_of_the_high_still_answers_a_whole_day(new_york: Location):
    day = FixedWeatherProvider(
        WeatherCondition.PARTLY_CLOUDY, temperature_high_c=30.0
    ).fetch_weather(new_york, date(2026, 3, 8)).value

    assert day.temperature_max_c == 30.0
    assert len(day.hourly) == 24
