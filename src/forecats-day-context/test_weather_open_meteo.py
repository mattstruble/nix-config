"""Open-Meteo as the weather source.

`fixtures/open-meteo-new-york.json` is a response captured from the live API
on 2026-11-16 for the coordinates this suite calls New York. It is used as
returned, so the shape under test is the shape that arrives.
"""

from datetime import date, datetime
from urllib.parse import parse_qs, urlparse

import pytest

from day_context import (
    FailureKind,
    Fetched,
    Location,
    OpenMeteoWeatherProvider,
    WeatherCondition,
    WeatherDay,
)
from day_context.http_transport import TransportError

CAPTURED_FIRST_DAY = date(2026, 11, 16)
CAPTURED_DAYS = ("2026-11-16", "2026-11-17", "2026-11-18")


@pytest.fixture
def provider(stub_fetcher, fixture_json) -> OpenMeteoWeatherProvider:
    return OpenMeteoWeatherProvider(stub_fetcher(payload=fixture_json("open-meteo-new-york.json")))


def report(provider, location) -> WeatherDay:
    return provider.fetch_weather(location, CAPTURED_FIRST_DAY).value


def test_the_captured_response_reads_as_one_day(provider, new_york):
    day = report(provider, new_york)

    assert day.day == CAPTURED_FIRST_DAY
    assert (day.temperature_min_c, day.temperature_max_c) == (2.1, 14.0)
    assert day.condition is WeatherCondition.OVERCAST
    assert (day.sunrise.hour, day.sunrise.minute) == (6, 44)
    assert day.sunrise.tzinfo is not None


def test_a_zero_from_the_api_means_dry_rather_than_unknown(provider, new_york):
    day = report(provider, new_york)

    # Open-Meteo answers a dry day with 0.0 and has been observed never to
    # answer with null, so "dry" and "unanswered" are only separable if a
    # missing row is refused rather than defaulted.
    assert day.precipitation_mm == 0.0
    assert day.precipitation_forecast_dry
    assert day.precipitation_probability_pct == 1


def test_the_answer_carries_the_source_and_the_moment_it_was_read(provider, new_york):
    outcome = provider.fetch_weather(new_york, CAPTURED_FIRST_DAY)

    assert isinstance(outcome, Fetched)
    assert outcome.source == "open-meteo"
    assert outcome.fetched_at.tzinfo is not None


@pytest.mark.parametrize("day", CAPTURED_DAYS)
def test_every_captured_day_is_addressable(provider, new_york, day):
    assert provider.fetch_weather(
        new_york, date.fromisoformat(day)
    ).value.day == date.fromisoformat(day)


def test_a_day_the_response_does_not_contain_fails_rather_than_reading_as_dry(provider, new_york):
    outcome = provider.fetch_weather(new_york, date(2026, 11, 20))

    assert not isinstance(outcome, Fetched)
    assert outcome.kind is FailureKind.NO_DATA
    assert "2026-11-20" in outcome.reason


def test_a_response_with_no_daily_block_fails_rather_than_reading_as_empty(
    stub_fetcher, new_york, fixture_json
):
    provider = OpenMeteoWeatherProvider(
        stub_fetcher(payload=fixture_json("open-meteo-bad-request.json"))
    )

    outcome = provider.fetch_weather(new_york, CAPTURED_FIRST_DAY)

    assert outcome.kind is FailureKind.MALFORMED


def test_a_refused_connection_is_a_failure_with_the_reason(
    stub_fetcher, new_york, connection_refused
):
    provider = OpenMeteoWeatherProvider(stub_fetcher(error=connection_refused))

    outcome = provider.fetch_weather(new_york, CAPTURED_FIRST_DAY)

    assert outcome.kind is FailureKind.UNREACHABLE
    assert "Connection refused" in outcome.reason


def test_a_rejected_request_carries_the_servers_reason(stub_fetcher, new_york):
    provider = OpenMeteoWeatherProvider(
        stub_fetcher(
            error=TransportError(
                "https://api.open-meteo.com/v1/forecast",
                "Forecast days is invalid. Allowed range 0 to 16. Given 17.",
                400,
            )
        )
    )

    outcome = provider.fetch_weather(new_york, CAPTURED_FIRST_DAY)

    assert outcome.kind is FailureKind.REJECTED
    assert outcome.reason.startswith("Forecast days is invalid")


def test_a_day_outside_the_api_window_is_refused_with_the_servers_reason(
    stub_fetcher, fixture_json, new_york
):
    """Captured live: asking past the 16-day horizon is a 400 that names the
    window, not a response with nothing in it."""
    feed = stub_fetcher(
        error=TransportError(
            "https://api.open-meteo.com/v1/forecast",
            fixture_json("open-meteo-window-past-horizon.json")["reason"],
            400,
        )
    )

    outcome = OpenMeteoWeatherProvider(feed).fetch_weather(new_york, date(2027, 6, 1))

    assert outcome.kind is FailureKind.REJECTED
    assert "out of allowed range" in outcome.reason


def test_the_request_asks_for_the_day_and_the_clock_it_is_in(stub_fetcher, new_york, fixture_json):
    feed = stub_fetcher(payload=fixture_json("open-meteo-new-york.json"))
    OpenMeteoWeatherProvider(feed).fetch_weather(new_york, CAPTURED_FIRST_DAY)

    query = parse_qs(urlparse(feed.requests[-1][0]).query)
    assert query["timezone"] == ["America/New_York"]
    assert query["start_date"] == ["2026-11-16"]
    assert query["end_date"] == ["2026-11-16"]


def test_a_day_that_arrives_without_a_temperature_is_not_a_day_of_unknown_warmth(
    stub_fetcher, new_york
):
    temperatureless = {
        "daily": {
            "time": ["2026-11-16"],
            "temperature_2m_max": [None],
            "temperature_2m_min": [None],
            "precipitation_sum": [0.0],
        },
    }
    provider = OpenMeteoWeatherProvider(stub_fetcher(payload=temperatureless))

    outcome = provider.fetch_weather(new_york, CAPTURED_FIRST_DAY)

    assert outcome.kind is FailureKind.NO_DATA


def _payload(**daily: object) -> dict:
    """A readable answer with one row of the day, overridable field by field."""
    block = {
        "time": [CAPTURED_FIRST_DAY.isoformat()],
        "temperature_2m_min": [2.1],
        "temperature_2m_max": [14.0],
        "precipitation_sum": [0.0],
        "sunrise": ["2026-11-16T06:44"],
        "sunset": ["2026-11-16T16:44"],
    }
    block.update(daily)
    return {"daily": block}


def _payload_with_hours(**hourly: object) -> dict:
    """A readable answer carrying an hourly block for the same day.

    Synthetic rather than captured: the fixture this suite reads was captured
    before the hourly variables were asked for, so the shape under test here is
    written down rather than observed.
    """
    hours = {
        "time": [f"{CAPTURED_FIRST_DAY.isoformat()}T{hour:02d}:00" for hour in range(24)],
        "weather_code": [3] * 24,
        "precipitation_probability": [1] * 24,
        "precipitation": [0.0] * 24,
    }
    hours.update(hourly)
    return {**_payload(), "hourly": hours}


def test_the_day_arrives_with_the_hours_that_shape_it(stub_fetcher, new_york):
    day = OpenMeteoWeatherProvider(
        stub_fetcher(payload=_payload_with_hours())
    ).fetch_weather(new_york, CAPTURED_FIRST_DAY).value

    assert len(day.hourly) == 24
    assert day.hourly[0].at == datetime(2026, 11, 16, 0, 0, tzinfo=new_york.zone)
    assert day.hourly[-1].at.hour == 23
    assert all(row.condition is WeatherCondition.OVERCAST for row in day.hourly)
    # 0.0 per row is the source answering "dry" for the hour, not silence.
    assert all(row.precipitation_mm == 0.0 for row in day.hourly)


def test_an_hour_the_source_did_not_answer_is_not_an_hour_of_nothing(stub_fetcher, new_york):
    hours = _payload_with_hours(precipitation=[None, 0.0] + [0.0] * 22)
    day = OpenMeteoWeatherProvider(stub_fetcher(payload=hours)).fetch_weather(
        new_york, CAPTURED_FIRST_DAY
    ).value

    assert day.hourly[0].precipitation_mm is None
    assert day.hourly[1].precipitation_mm == 0.0


def test_an_hourly_stamp_for_the_day_that_will_not_parse_fails_rather_than_crashing(
    stub_fetcher, new_york
):
    """A corrupt stamp for this day is a malformed answer, not a row to drop and
    not a crash: it comes back as a failure the chain can move past."""
    hours = _payload_with_hours(time=["2026-11-16T99:99"] + [f"{CAPTURED_FIRST_DAY.isoformat()}T{hour:02d}:00" for hour in range(1, 24)])

    outcome = OpenMeteoWeatherProvider(stub_fetcher(payload=hours)).fetch_weather(
        new_york, CAPTURED_FIRST_DAY
    )

    assert outcome.kind is FailureKind.MALFORMED
    assert "hourly rows" in outcome.reason
    # The parse error quotes the offending literal, and the reason is published
    # beside the panel; the shape of the failure is named, not the string that
    # caused it.
    assert "2026-11-16T99:99" not in outcome.reason


def test_the_hours_of_a_neighbouring_day_are_not_carried(stub_fetcher, new_york):
    hours = _payload_with_hours(
        time=["2026-11-15T23:00"] + [f"{CAPTURED_FIRST_DAY.isoformat()}T{hour:02d}:00" for hour in range(24)],
        weather_code=[0] + [3] * 24,
        precipitation_probability=[0] * 25,
        precipitation=[0.0] * 25,
    )
    day = OpenMeteoWeatherProvider(stub_fetcher(payload=hours)).fetch_weather(
        new_york, CAPTURED_FIRST_DAY
    ).value

    assert len(day.hourly) == 24
    assert all(row.condition is WeatherCondition.OVERCAST for row in day.hourly)


def test_a_response_with_no_hourly_block_answers_a_day_without_a_series(stub_fetcher, new_york):
    """The provider reports what arrived; refusing the day is the pipeline's
    job, so a blank here is an empty series and not a failed fetch."""
    outcome = OpenMeteoWeatherProvider(stub_fetcher(payload=_payload())).fetch_weather(
        new_york, CAPTURED_FIRST_DAY
    )

    assert isinstance(outcome, Fetched)
    assert outcome.value.hourly == ()


def test_the_hourly_variables_ride_the_same_request_as_the_day(stub_fetcher, new_york):
    """One request: a second fetch would be a second chance to disagree."""
    feed = stub_fetcher(payload=_payload_with_hours())
    OpenMeteoWeatherProvider(feed).fetch_weather(new_york, CAPTURED_FIRST_DAY)

    query = parse_qs(urlparse(feed.requests[-1][0]).query)
    assert set(query["hourly"][0].split(",")) == {
        "weather_code",
        "precipitation_probability",
        "precipitation",
    }
    assert len(feed.requests) == 1


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"sunrise": ["not-a-time"]}, id="invalid-sunrise"),
        pytest.param({"temperature_2m_min": [float("nan")]}, id="nan-minimum"),
        pytest.param({"temperature_2m_max": [float("inf")]}, id="infinite-maximum"),
        pytest.param(
            {"temperature_2m_min": [14.0], "temperature_2m_max": [2.1]}, id="reversed-bounds"
        ),
        pytest.param({"precipitation_sum": [-1.0]}, id="negative-precipitation"),
        pytest.param({"precipitation_sum": [float("nan")]}, id="nan-precipitation"),
        pytest.param({"precipitation_sum": [float("inf")]}, id="infinite-precipitation"),
        pytest.param(
            {"sunrise": ["2026-11-16T16:44"], "sunset": ["2026-11-16T06:44"]},
            id="sunrise-after-sunset",
        ),
    ],
)
def test_an_answer_that_cannot_be_read_is_a_failed_fetch(stub_fetcher, new_york, overrides):
    """A malformed row must not raise: an escaping exception would bypass the
    refusal chain and the fallback to the next provider in the pipeline's
    `_ask_weather`, and a failed fetch instead refuses the whole day."""
    provider = OpenMeteoWeatherProvider(stub_fetcher(payload=_payload(**overrides)))

    outcome = provider.fetch_weather(new_york, CAPTURED_FIRST_DAY)

    assert not isinstance(outcome, Fetched)
    assert outcome.kind is FailureKind.MALFORMED
    assert CAPTURED_FIRST_DAY.isoformat() in outcome.reason


@pytest.mark.parametrize(
    "column,length",
    [
        pytest.param("precipitation", 23, id="short-precipitation"),
        pytest.param("precipitation", 25, id="long-precipitation"),
        pytest.param("precipitation_probability", 23, id="short-probability"),
        pytest.param("precipitation_probability", 25, id="long-probability"),
        pytest.param("weather_code", 23, id="short-weather-code"),
        pytest.param("weather_code", 25, id="long-weather-code"),
    ],
)
def test_an_hourly_column_whose_length_disagrees_with_time_is_refused(
    stub_fetcher, new_york, column, length
):
    """A column sent at a different length than `time` is malformed: the rows
    would carry hour labels from one array and readings from another."""
    hours = _payload_with_hours(**{column: [3] * length})
    outcome = OpenMeteoWeatherProvider(stub_fetcher(payload=hours)).fetch_weather(
        new_york, CAPTURED_FIRST_DAY
    )

    assert outcome.kind is FailureKind.MALFORMED
    assert "hourly rows" in outcome.reason


def test_a_column_the_source_never_sent_stays_distinct_from_one_at_the_wrong_length(
    stub_fetcher, new_york
):
    """A missing column is the source not answering — `None` readings, not a
    malformed response. A column at the wrong length is refused."""
    hours = _payload_with_hours()
    del hours["hourly"]["precipitation"]
    day = OpenMeteoWeatherProvider(stub_fetcher(payload=hours)).fetch_weather(
        new_york, CAPTURED_FIRST_DAY
    ).value

    assert all(row.precipitation_mm is None for row in day.hourly)

    hours = _payload_with_hours(precipitation=[0.0] * 23)
    outcome = OpenMeteoWeatherProvider(stub_fetcher(payload=hours)).fetch_weather(
        new_york, CAPTURED_FIRST_DAY
    )

    assert outcome.kind is FailureKind.MALFORMED


def test_the_coordinates_asked_for_are_the_ones_the_place_carries(stub_fetcher, fixture_json):
    feed = stub_fetcher(payload=fixture_json("open-meteo-new-york.json"))
    tokyo = Location("Tokyo", 35.6895, 139.6917, "Asia/Tokyo")

    OpenMeteoWeatherProvider(feed).fetch_weather(tokyo, CAPTURED_FIRST_DAY)

    query = parse_qs(urlparse(feed.requests[-1][0]).query)
    assert (query["latitude"], query["longitude"]) == (["35.6895"], ["139.6917"])
