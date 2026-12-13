"""The refusal and staleness types have to be honest or the pipeline is."""

from datetime import UTC, datetime

import pytest

from day_context import WeatherCondition
from forecats_pipeline.contracts import PipelineRefusal, Staleness


def test_a_refusal_must_name_its_cause():
    with pytest.raises(ValueError, match="must name its cause"):
        PipelineRefusal(stage="weather", reason="   ")


def test_staleness_needs_a_zone_so_ages_are_comparable():
    with pytest.raises(ValueError, match="timezone-aware"):
        Staleness(rendered_at=datetime(2026, 11, 18, 3, 0), age_hours=1.0)


def test_staleness_cannot_be_negative():
    with pytest.raises(ValueError, match="cannot be negative"):
        Staleness(rendered_at=datetime(2026, 11, 18, 3, 0, tzinfo=UTC), age_hours=-1.0)


def _weather(**over):
    from forecats_pipeline.contracts import WeatherToday

    base = dict(
        condition=WeatherCondition.OVERCAST,
        current_temperature_c=1.0,
        current_condition=WeatherCondition.OVERCAST,
        temperature_high_c=4.0,
        temperature_low_c=-2.0,
        precipitation_mm=0.0,
        precipitation_probability_pct=10,
        is_daylight_at_panel_time=True,
        source="open-meteo",
        fetched_at=datetime(2026, 11, 18, 3, 0, tzinfo=UTC),
    )
    return WeatherToday(**{**base, **over})


def test_weather_must_say_when_it_was_measured():
    with pytest.raises(ValueError, match="freshness proof"):
        _weather(fetched_at=datetime(2026, 11, 18, 3, 0))


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_a_weather_temperature_must_be_a_number(value):
    """NaN fails the low/high comparison instead of breaking it, and an infinite
    bound survives it only to be refused by the overlay's round(); both are
    refused at the boundary that owns the numbers."""
    with pytest.raises(ValueError, match="finite"):
        _weather(temperature_high_c=value)
    with pytest.raises(ValueError, match="finite"):
        _weather(temperature_low_c=value)
    with pytest.raises(ValueError, match="finite"):
        _weather(current_temperature_c=value)


@pytest.mark.parametrize(
    "value", [101.0, 1000.0, -100.5, -1000.0],
    ids=["above", "far-above", "below", "far-below"],
)
def test_a_temperature_outside_the_humane_range_is_malformed(value):
    """No sky produces this number, so the fetch boundary refuses it rather than
    the overlay discovering an overflow at the shrink floor."""
    with pytest.raises(ValueError, match="humane physical range"):
        _weather(temperature_high_c=value)
    with pytest.raises(ValueError, match="humane physical range"):
        _weather(temperature_low_c=value)
    with pytest.raises(ValueError, match="humane physical range"):
        _weather(current_temperature_c=value)


def test_a_hundred_digit_temperature_is_refused_at_the_finite_check():
    """The exact shape the shrink-floor worry had: finite to JSON, so large it
    overflows a float on the way in — refused as the non-number it becomes."""
    with pytest.raises(ValueError, match="finite"):
        _weather(current_temperature_c=float("9" * 400))


def test_the_humane_range_edges_are_weather():
    assert _weather(temperature_high_c=100.0, temperature_low_c=-100.0)


def test_dry_means_the_source_said_so_not_that_data_is_missing():
    assert _weather(precipitation_mm=0.0).is_dry is True
    assert _weather(precipitation_mm=0.3).is_dry is False


def test_the_weather_word_mapping_covers_every_condition():
    """The one mapping is total over the enum: no sky reaches a fallback guess."""
    from forecats_pipeline import contracts

    assert set(contracts._WEATHER_WORDS) == {condition.value for condition in WeatherCondition}
    words = [_weather(condition=condition).forecast_words for condition in WeatherCondition]
    assert len(set(words)) == len(WeatherCondition), "two skies reading the same words"


def test_summary_is_the_condition_and_not_a_second_field():
    """One fact, one representation: `summary` derives from `condition` and can
    never disagree with it."""
    for condition in WeatherCondition:
        assert _weather(condition=condition).summary == condition.value


def test_the_days_words_and_the_shared_mapping_agree():
    """The page's words are the one mapping read with the day's condition."""
    from forecats_pipeline.contracts import weather_words

    for condition in WeatherCondition:
        assert _weather(condition=condition).forecast_words == weather_words(condition)


def test_the_live_words_are_the_shared_mapping_read_with_the_live_condition():
    """The card phrases the live sky through the same function the page uses."""
    from forecats_pipeline.contracts import weather_words

    subject = _weather(
        condition=WeatherCondition.SNOW, current_condition=WeatherCondition.THUNDERSTORM
    )

    assert subject.forecast_words == weather_words(WeatherCondition.SNOW)
    assert weather_words(WeatherCondition.THUNDERSTORM) != subject.forecast_words


def test_a_day_cannot_have_silently_lost_its_weather():
    """The sunny-picture-on-a-rainy-day guard, enforced at construction."""
    from datetime import date

    from forecats_pipeline.contracts import DayContext

    with pytest.raises(ValueError, match="stale sky gets rendered silently"):
        DayContext(for_day=date(2026, 11, 18), timezone="America/New_York", weather=None)

    ok = DayContext(
        for_day=date(2026, 11, 18),
        timezone="America/New_York",
        weather=None,
        weather_refusals=("open-meteo: no route to host",),
    )
    assert ok.weather_refusals


def test_a_day_cannot_show_a_schedule_it_failed_to_read():
    """The calendar half of the same guard: a dead feed is never an empty day."""
    from datetime import date

    from forecats_pipeline.contracts import DayContext, Occasion

    with pytest.raises(ValueError, match="could not be read has no occasions"):
        DayContext(
            for_day=date(2026, 11, 18),
            timezone="America/New_York",
            weather=None,
            occasions=(Occasion("Standup", all_day=False),),
            weather_refusals=("open-meteo: unreachable: down",),
            calendar_refusals=("ics-feed: unreachable: down",),
        )


def test_an_occasion_cannot_be_built_holding_an_escape():
    """The boundary is this constructor, not the stage that thought of it.

    Which stages scrub depends on which stages run, and the research stage is
    absent whenever no gateway key is configured; a value whose own constructor
    refuses to hold a control character is the truth that does not depend on the
    run's configuration.
    """
    from forecats_pipeline.contracts import Occasion

    occasion = Occasion("Diwali\x1b[2JDeepavali", all_day=True, described_as="oil\x00lamps")

    assert occasion.title == "Diwali [2JDeepavali"
    assert occasion.described_as == "oil lamps"


def test_a_scene_cannot_be_built_holding_an_escape():
    """A model's answer is whatever the model emitted, and these fields are published."""
    from forecats_pipeline.contracts import Scene

    scene = Scene(
        activity="building a snow cat\x1b[2J",
        foreground="two cats\x00packing snow",
        background="a front garden\x1b[0m",
        pose="Milo stands, Mochi crouches\x07",
        composition="a low angle from the floor\x1b",
    )

    fields = (scene.activity, scene.foreground, scene.background, scene.pose, scene.composition)
    assert [text for text in fields if not text.isprintable()] == []
    assert scene.foreground == "two cats packing snow"
