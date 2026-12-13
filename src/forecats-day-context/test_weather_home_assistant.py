"""Home Assistant as the weather source.

The fixtures here are written from Home Assistant's documented `weather`
entity shape, not captured from a running instance — no token was used to
produce this suite. They prove the provider reads the documented contract and
refuses where the contract is silent; they do not prove any particular
instance serves that shape. See A-B-PROVIDERS.md.
"""

from datetime import date

import pytest

from day_context import (
    FailureKind,
    Fetched,
    HomeAssistantWeatherProvider,
    WeatherCondition,
)
from day_context.http_transport import TransportError

DAY = date(2026, 3, 8)


@pytest.fixture
def provider(stub_fetcher, fixture_json) -> HomeAssistantWeatherProvider:
    return HomeAssistantWeatherProvider(
        stub_fetcher(payload=fixture_json("home-assistant-weather-state.json")),
        base_url="http://homeassistant.local:8123",
        token="a-token-that-is-not-a-real-one",
    )


def report(provider, location, day=DAY):
    return provider.fetch_weather(location, day).value


def test_the_documented_entity_shape_reads_as_one_day(provider, new_york):
    day = report(provider, new_york)

    assert (day.temperature_min_c, day.temperature_max_c) == (2.6, 11.4)
    assert day.condition is WeatherCondition.RAIN
    assert day.precipitation_mm == 6.4
    assert day.precipitation_probability_pct == 75
    assert day.uv_index_max == 2.1


def test_the_entities_own_state_is_the_reading_of_now(provider, new_york):
    day = report(provider, new_york)

    # The documented shape carries the current condition in the entity's
    # top-level `state`, not in the attributes; the forecast entry's own
    # condition is the day's.
    assert day.current_temperature_c == 8.4
    assert day.current_condition is WeatherCondition.OVERCAST


def test_a_sunny_entity_state_reads_as_clear_now(stub_fetcher, fixture_json, new_york):
    provider = HomeAssistantWeatherProvider(
        stub_fetcher(payload=fixture_json("home-assistant-weather-sunny.json")),
        base_url="http://homeassistant.local:8123",
        token="a-token",
    )

    day = report(provider, new_york)

    assert day.current_condition is WeatherCondition.CLEAR


def test_an_entity_without_a_current_temperature_fails_rather_than_answering_half(
    stub_fetcher, new_york, fixture_json
):
    state = fixture_json("home-assistant-weather-state.json")
    del state["attributes"]["temperature"]
    provider = HomeAssistantWeatherProvider(
        stub_fetcher(payload=state),
        base_url="http://ha.local:8123",
        token="a-token",
    )

    outcome = provider.fetch_weather(new_york, DAY)

    assert not isinstance(outcome, Fetched)
    assert outcome.kind is FailureKind.NO_DATA
    assert "current temperature" in outcome.reason


def test_a_current_temperature_that_is_not_a_number_is_a_failed_fetch(
    stub_fetcher, new_york, fixture_json
):
    state = fixture_json("home-assistant-weather-state.json")
    state["attributes"]["temperature"] = float("nan")
    provider = HomeAssistantWeatherProvider(
        stub_fetcher(payload=state),
        base_url="http://ha.local:8123",
        token="a-token",
    )

    outcome = provider.fetch_weather(new_york, DAY)

    assert not isinstance(outcome, Fetched)
    assert outcome.kind is FailureKind.MALFORMED


def test_a_forecast_entry_omitting_precipitation_is_not_read_as_dry(provider, new_york):
    # The 9 March entry in the fixture carries a probability and no amount.
    # Home Assistant distinguishes the two by presence, and so does this.
    day = report(provider, new_york, date(2026, 3, 9))

    assert day.precipitation_mm is None
    assert not day.precipitation_forecast_dry
    assert day.precipitation_probability_pct == 12


def test_a_forecast_entry_that_says_zero_does_say_dry(provider, new_york):
    assert report(provider, new_york, date(2026, 3, 7)).precipitation_forecast_dry


def test_an_entity_that_publishes_no_forecast_fails_rather_than_returning_an_empty_day(
    stub_fetcher, fixture_json, new_york
):
    provider = HomeAssistantWeatherProvider(
        stub_fetcher(payload=fixture_json("home-assistant-weather-no-forecast.json")),
        base_url="http://homeassistant.local:8123",
        token="a-token",
    )

    outcome = provider.fetch_weather(new_york, DAY)

    assert not isinstance(outcome, Fetched)
    assert outcome.kind is FailureKind.UNSUPPORTED
    assert "no forecast attribute" in outcome.reason


def test_a_forecast_that_does_not_reach_the_day_says_so(stub_fetcher, fixture_json, new_york):
    provider = HomeAssistantWeatherProvider(
        stub_fetcher(payload=fixture_json("home-assistant-weather-short-forecast.json")),
        base_url="http://homeassistant.local:8123",
        token="a-token",
    )

    outcome = provider.fetch_weather(new_york, DAY)

    assert outcome.kind is FailureKind.NO_DATA
    assert "does not reach 2026-03-08" in outcome.reason


def test_a_forecast_stamp_no_clock_here_can_represent_is_malformed(
    stub_fetcher, new_york, fixture_json
):
    """0001-01-01 at +14:00 converts to a date before year 1 in America/New_York,
    which raises OverflowError from astimezone. Like every unreadable row, it
    must answer MALFORMED rather than raise and abort the refresh."""
    state = fixture_json("home-assistant-weather-state.json")
    state["attributes"]["forecast"][1]["datetime"] = "0001-01-01T00:00:00+14:00"
    provider = HomeAssistantWeatherProvider(
        stub_fetcher(payload=state),
        base_url="http://ha.local:8123",
        token="a-token",
    )

    outcome = provider.fetch_weather(new_york, DAY)

    assert not isinstance(outcome, Fetched)
    assert outcome.kind is FailureKind.MALFORMED


def test_a_revoked_token_is_reported_as_a_credential_problem(stub_fetcher, new_york):
    provider = HomeAssistantWeatherProvider(
        stub_fetcher(error=TransportError("http://x/api/states/weather.h", "Unauthorized", 401)),
        base_url="http://homeassistant.local:8123",
        token="expired",
    )

    assert provider.fetch_weather(new_york, DAY).kind is FailureKind.UNAUTHORIZED


def test_the_token_travels_as_a_bearer_header(stub_fetcher, fixture_json, new_york):
    feed = stub_fetcher(payload=fixture_json("home-assistant-weather-state.json"))
    HomeAssistantWeatherProvider(feed, "http://ha.local:8123", "a-token").fetch_weather(
        new_york, DAY
    )

    assert feed.requests[-1][1] == {"Authorization": "Bearer a-token"}


def test_a_blank_token_is_refused_before_anything_is_asked_of_the_network(stub_fetcher):
    with pytest.raises(ValueError, match="token"):
        HomeAssistantWeatherProvider(stub_fetcher(), "http://ha.local:8123", "   ")


def test_an_entity_state_with_no_attributes_is_malformed_not_empty(stub_fetcher, new_york):
    provider = HomeAssistantWeatherProvider(
        stub_fetcher(payload={"entity_id": "weather.h", "state": "unknown"}),
        base_url="http://ha.local:8123",
        token="a-token",
    )

    assert provider.fetch_weather(new_york, DAY).kind is FailureKind.MALFORMED


@pytest.mark.parametrize(
    "entry",
    [
        pytest.param({"templow": 11.4, "temp_high": 2.6}, id="reversed-bounds"),
        pytest.param({"templow": float("nan"), "temp_high": 11.4}, id="nan-minimum"),
        pytest.param({"templow": 2.6, "temp_high": float("inf")}, id="infinite-maximum"),
        pytest.param({"precipitation": -1.0}, id="negative-precipitation"),
        # JSON allows integer literals of any magnitude; Python parses them as
        # ints, and float(10**400) raises OverflowError, not ValueError.
        pytest.param({"templow": 10**400}, id="minimum-beyond-float-range"),
        pytest.param({"temp_high": 10**400}, id="maximum-beyond-float-range"),
    ],
)
def test_a_forecast_entry_that_cannot_be_read_is_a_failed_fetch(
    stub_fetcher, new_york, fixture_json, entry
):
    """A malformed entry must not raise: the refresh treats every failed fetch
    the same way and keeps the card it has, and an exception would abort the run."""
    state = fixture_json("home-assistant-weather-state.json")
    forecast = state["attributes"]["forecast"]
    forecast[1].update(entry)
    provider = HomeAssistantWeatherProvider(
        stub_fetcher(payload=state),
        base_url="http://ha.local:8123",
        token="a-token",
    )

    outcome = provider.fetch_weather(new_york, DAY)

    assert not isinstance(outcome, Fetched)
    assert outcome.kind is FailureKind.MALFORMED
