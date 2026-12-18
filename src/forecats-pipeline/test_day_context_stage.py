"""Stage 1 must not be able to hand the renderer a silently empty day.

The weather providers and the ICS expander have their own suites; what is
tested here is the translation between them and `DayContext`, which is where a
provider failure could turn into an empty field.
"""

from datetime import UTC, date, datetime

import pytest

from conftest import (
    DAY,
    DAY_ICS,
    FEED_URL,
    MORNING,
    StubFeed,
    StubWeatherProvider,
    hourly_shape,
)
from day_context import (
    Fetched,
    FailureKind,
    Location,
    PrecipitationPhase,
    ProviderFailure,
    WeatherCondition,
    WeatherDay,
    WeatherHour,
)
from day_context.http_transport import TransportError
from day_context.schedule_ics import IcsCalendarProvider
from forecats_pipeline.contracts import PipelineRefusal
from forecats_pipeline.day_context_stage import PayloadLog, RecordingFetcher, build_day_context


def ics_provider() -> IcsCalendarProvider:
    return IcsCalendarProvider(StubFeed(text=DAY_ICS.read_text(encoding="utf-8")), FEED_URL)


def failing_ics_provider() -> IcsCalendarProvider:
    return IcsCalendarProvider(
        StubFeed(error=TransportError(FEED_URL, "no usable response: [Errno 61] Connection refused")),
        FEED_URL,
    )


def fetched_weather(
    source: str = "open-meteo",
    *,
    condition: WeatherCondition = WeatherCondition.RAIN,
    precipitation_mm: float | None = 12.0,
    precipitation_probability_pct: int | None = 90,
    hourly: tuple[WeatherHour, ...] | None = None,
) -> Fetched[WeatherDay]:
    return Fetched(
        value=WeatherDay(
            day=DAY,
            condition=condition,
            temperature_min_c=1.0,
            temperature_max_c=7.5,
            precipitation_mm=precipitation_mm,
            precipitation_probability_pct=precipitation_probability_pct,
            hourly=(
                hourly_shape(
                    DAY,
                    condition=condition,
                    precipitation_mm=precipitation_mm or 0.0,
                    precipitation_probability_pct=precipitation_probability_pct or 0,
                )
                if hourly is None
                else hourly
            ),
        ),
        source=source,
        fetched_at=MORNING,
    )


def sky(source: str = "open-meteo", **over) -> StubWeatherProvider:
    return StubWeatherProvider(source, fetched_weather(source, **over))


def blank_hours(*, condition: WeatherCondition = WeatherCondition.RAIN) -> tuple[WeatherHour, ...]:
    """One row per hour with both precipitation fields left blank — the shape a
    response with no precipitation column produces: the hour's time and sky are
    there, the amounts are `None`, the source's silence rather than a "none"."""
    return tuple(
        WeatherHour(
            at=datetime(DAY.year, DAY.month, DAY.day, hour, tzinfo=UTC),
            condition=condition,
            precipitation_mm=None,
            precipitation_probability_pct=None,
        )
        for hour in range(24)
    )


def unhumane_sky(source: str = "open-meteo") -> StubWeatherProvider:
    """A provider whose answer carries an impossible high."""
    return StubWeatherProvider(
        source,
        Fetched(
            value=WeatherDay(
                day=DAY,
                condition=WeatherCondition.RAIN,
                temperature_min_c=1.0,
                temperature_max_c=400.0,
                precipitation_mm=12.0,
                precipitation_probability_pct=90,
                hourly=hourly_shape(DAY, precipitation_mm=12.0, precipitation_probability_pct=90),
            ),
            source=source,
            fetched_at=MORNING,
        ),
    )


def down(source: str, kind: FailureKind, reason: str) -> StubWeatherProvider:
    return StubWeatherProvider(source, ProviderFailure(source, kind, reason))


def test_a_day_is_the_sky_plus_whatever_the_feed_shows(new_york: Location):
    context = build_day_context(
        DAY,
        new_york,
        weather_providers=[sky()],
        calendar_provider=ics_provider(),
        assembled_at=MORNING,
    )

    assert context.weather is not None
    assert context.weather.summary == "rain"
    assert context.weather.condition == WeatherCondition.RAIN
    assert context.weather.forecast_words == "Rain · Wet to the day's end"
    assert context.weather.temperature_high_c == 7.5
    marked = {occasion.title: occasion.all_day for occasion in context.occasions}
    assert marked["Overlap A"] is False
    assert marked["Weekly Sunday call"] is False
    assert marked["Two day all day trip"] is True


def test_the_major_weather_is_derived_from_the_hours_and_the_lines_come_with_it(
    new_york: Location,
):
    """The provider's daily code is the most severe hour of the day, so a
    three-hour snow window became a whole day's identity on an 11°C day; the day
    the pipeline draws is derived from the hours, and the chip's words are
    composed from that same derivation."""
    raining = hourly_shape(
        DAY,
        condition=WeatherCondition.RAIN,
        precipitation_mm=12.0,
        precipitation_probability_pct=90,
    )

    context = build_day_context(
        DAY,
        new_york,
        weather_providers=[sky(condition=WeatherCondition.SNOW, hourly=raining)],
        calendar_provider=ics_provider(),
        assembled_at=MORNING,
    )

    weather_today = context.weather
    assert weather_today is not None
    assert weather_today.condition == WeatherCondition.RAIN
    assert weather_today.chip_lines == ("Rain", "Wet to the day's end")
    assert weather_today.phases == (
        PrecipitationPhase(
            condition=WeatherCondition.RAIN,
            starts_at=datetime(2026, 3, 8, 0, tzinfo=UTC),
            ends_at=datetime(2026, 3, 8, 23, tzinfo=UTC),
            precipitation_mm=12.0,
            precipitation_probability_pct=90,
        ),
    )


def test_the_fallback_sky_answers_and_the_primary_failure_stays_recorded(new_york: Location):
    context = build_day_context(
        DAY,
        new_york,
        weather_providers=[
            down("open-meteo", FailureKind.UNREACHABLE, "no route to host"),
            sky("hourly-fallback"),
        ],
        calendar_provider=ics_provider(),
        assembled_at=MORNING,
    )

    assert context.weather is not None
    assert context.weather.source == "hourly-fallback"
    assert context.weather_refusals == ("open-meteo: unreachable: no route to host",)


def test_both_skies_down_refuses_and_names_every_cause(new_york: Location):
    refusal = build_day_context(
        DAY,
        new_york,
        weather_providers=[
            down("open-meteo", FailureKind.UNREACHABLE, "no route to host"),
            down("hourly-fallback", FailureKind.UNAUTHORIZED, "token expired"),
        ],
        calendar_provider=ics_provider(),
        assembled_at=MORNING,
    )

    assert isinstance(refusal, PipelineRefusal)
    assert refusal.stage == "weather"
    assert "open-meteo: unreachable: no route to host" in refusal.reason
    assert "hourly-fallback: unauthorized: token expired" in refusal.reason


def test_a_sky_that_did_not_report_precipitation_is_refused_not_dried_out(new_york: Location):
    """A quantity the source left blank must not reach the renderer as zero."""
    refusal = build_day_context(
        DAY,
        new_york,
        weather_providers=[sky(precipitation_mm=None, precipitation_probability_pct=None)],
        calendar_provider=ics_provider(),
        assembled_at=MORNING,
    )

    assert isinstance(refusal, PipelineRefusal)
    assert "open-meteo: no_data:" in refusal.reason
    assert "precipitation amount" in refusal.reason


def test_a_sky_that_arrived_without_a_series_is_refused_not_shaped_by_the_renderer(
    new_york: Location,
):
    """A day with no hourly rows is not a day: the stage refuses it and the
    chain moves on, the way it does for a precipitation amount the source
    never answered."""
    shapeless = StubWeatherProvider("open-meteo", fetched_weather(hourly=()))
    context = build_day_context(
        DAY,
        new_york,
        weather_providers=[shapeless, sky("hourly-fallback")],
        calendar_provider=ics_provider(),
        assembled_at=MORNING,
    )

    assert context.weather is not None
    assert context.weather.source == "hourly-fallback"
    assert context.weather_refusals == (
        "open-meteo: no_data: the source reported no hourly series for this day",
    )

    alone = build_day_context(
        DAY,
        new_york,
        weather_providers=[shapeless],
        calendar_provider=ics_provider(),
        assembled_at=MORNING,
    )
    assert isinstance(alone, PipelineRefusal)
    assert "hourly series" in alone.reason


def test_a_wet_day_whose_hours_answered_no_precipitation_is_refused_not_dried_out(
    new_york: Location,
):
    """The hourly block answered time rows with no precipitation column, so every
    hour's amount is blank; `derive_major_weather` finds no phase and the chip
    would read "Dry throughout" beside a wet daily total. The stage refuses the
    day and the chain moves on, instead of publishing the two skies."""
    blank = StubWeatherProvider(
        "open-meteo", fetched_weather(precipitation_mm=12.0, hourly=blank_hours())
    )

    with_fallback = build_day_context(
        DAY,
        new_york,
        weather_providers=[blank, sky("hourly-fallback")],
        calendar_provider=ics_provider(),
        assembled_at=MORNING,
    )
    assert with_fallback.weather is not None
    assert with_fallback.weather.source == "hourly-fallback"
    assert "open-meteo: no_data:" in with_fallback.weather_refusals[0]

    alone = build_day_context(
        DAY,
        new_york,
        weather_providers=[blank],
        calendar_provider=ics_provider(),
        assembled_at=MORNING,
    )
    assert isinstance(alone, PipelineRefusal)
    assert "no hourly precipitation amount" in alone.reason


def test_a_dry_day_whose_hours_report_rain_is_refused_not_labelled_raining(new_york: Location):
    """The daily total says 0.0mm but the hourly rows report precipitating hours;
    the stage refuses the day rather than label a dry day as raining."""
    raining = hourly_shape(
        DAY,
        condition=WeatherCondition.RAIN,
        precipitation_mm=12.0,
        precipitation_probability_pct=90,
    )
    contradictory = StubWeatherProvider(
        "open-meteo",
        fetched_weather(condition=WeatherCondition.CLEAR, precipitation_mm=0.0, hourly=raining),
    )

    with_fallback = build_day_context(
        DAY,
        new_york,
        weather_providers=[contradictory, sky("hourly-fallback")],
        calendar_provider=ics_provider(),
        assembled_at=MORNING,
    )
    assert with_fallback.weather is not None
    assert with_fallback.weather.source == "hourly-fallback"

    alone = build_day_context(
        DAY,
        new_york,
        weather_providers=[contradictory],
        calendar_provider=ics_provider(),
        assembled_at=MORNING,
    )
    assert isinstance(alone, PipelineRefusal)
    assert "reported the day as dry but its hourly rows report rain" in alone.reason
    assert "0.0mm daily against a 0.5mm peak in the hourly rows" in alone.reason


def test_a_wet_day_whose_hours_all_answered_dry_is_refused_not_dried_out(new_york: Location):
    """The daily total says 12.0mm but every hourly row answered 0.0, not
    silence; the stage refuses the day and names both numbers."""
    dry_hours = hourly_shape(DAY, condition=WeatherCondition.CLEAR, precipitation_mm=0.0)
    contradictory = StubWeatherProvider(
        "open-meteo",
        fetched_weather(condition=WeatherCondition.RAIN, precipitation_mm=12.0, hourly=dry_hours),
    )

    alone = build_day_context(
        DAY,
        new_york,
        weather_providers=[contradictory],
        calendar_provider=ics_provider(),
        assembled_at=MORNING,
    )
    assert isinstance(alone, PipelineRefusal)
    assert "none of its hourly rows reported rain" in alone.reason
    assert "12.0mm daily against a 0.0mm peak in the hourly rows" in alone.reason


def test_a_day_the_source_left_blank_is_not_the_same_as_a_day_it_called_dry(new_york: Location):
    """`None` is the source's silence and `0.0` is its "none", and the two are not
    collapsed: a day whose hourly amounts were left blank is refused even beside a
    dry total, while a day the source answered dry is published."""
    blank = StubWeatherProvider(
        "open-meteo", fetched_weather(precipitation_mm=0.0, hourly=blank_hours())
    )
    blank_day = build_day_context(
        DAY,
        new_york,
        weather_providers=[blank],
        calendar_provider=ics_provider(),
        assembled_at=MORNING,
    )
    assert isinstance(blank_day, PipelineRefusal)
    assert "no hourly precipitation amount" in blank_day.reason

    dry = sky("open-meteo", condition=WeatherCondition.CLEAR, precipitation_mm=0.0)
    dry_day = build_day_context(
        DAY,
        new_york,
        weather_providers=[dry],
        calendar_provider=ics_provider(),
        assembled_at=MORNING,
    )
    assert not isinstance(dry_day, PipelineRefusal)
    assert dry_day.weather is not None
    assert dry_day.weather.is_dry


def test_a_sky_with_an_impossible_temperature_fails_the_fetch(new_york: Location):
    """A reading outside the humane physical range is a malformed answer, not
    weather: the stage refuses it and the provider chain moves on, instead of
    the overlay discovering an overflowing number at its shrink floor."""
    # With the good source behind it, the day answers; with only the bad one,
    # the day refuses and names the cause.
    with_fallback = build_day_context(
        DAY,
        new_york,
        weather_providers=[unhumane_sky(), sky()],
        calendar_provider=ics_provider(),
        assembled_at=MORNING,
    )
    assert with_fallback.weather is not None
    assert with_fallback.weather.source == "open-meteo"

    alone = build_day_context(
        DAY,
        new_york,
        weather_providers=[unhumane_sky()],
        calendar_provider=ics_provider(),
        assembled_at=MORNING,
    )
    assert isinstance(alone, PipelineRefusal)
    assert "open-meteo: malformed:" in alone.reason
    assert "humane physical range" in alone.reason


def test_a_dead_feed_leaves_the_day_renderable_and_names_the_feed_that_died(new_york: Location):
    context = build_day_context(
        DAY,
        new_york,
        weather_providers=[sky()],
        calendar_provider=failing_ics_provider(),
        assembled_at=MORNING,
    )

    assert context.occasions == ()
    assert context.calendar_refusals == (
        "ics-feed: unreachable: no usable response: [Errno 61] Connection refused",
    )


def test_a_calendar_title_is_scrubbed_with_no_researcher_to_scrub_it(new_york: Location):
    """The research stage is optional; a clean title is not.

    `pipeline._researcher` answers None when no gateway key is configured, and
    the `Occasion` constructor is then the only thing between a raw escape in a
    SUMMARY and the image prompt, the text drawn on the panel and the provenance
    sidecar; this is the day-context path into it.
    """
    escaped = DAY_ICS.read_text(encoding="utf-8").replace(
        "SUMMARY:Overlap A", "SUMMARY:Overlap\x1b[2JA"
    )

    context = build_day_context(
        DAY,
        new_york,
        weather_providers=[sky()],
        calendar_provider=IcsCalendarProvider(StubFeed(text=escaped), FEED_URL),
        assembled_at=MORNING,
    )

    titles = [occasion.title for occasion in context.occasions]
    assert "Overlap [2JA" in titles
    assert [title for title in titles if not title.isprintable()] == []


def test_the_payload_log_holds_the_body_each_source_answered(new_york: Location):
    """Provenance records what was said, not what was understood from it."""
    log = PayloadLog({FEED_URL: "day feed"})
    feed = RecordingFetcher(StubFeed(text=DAY_ICS.read_text(encoding="utf-8")), log)

    IcsCalendarProvider(feed, FEED_URL).fetch_schedule(new_york, date(2026, 3, 8))

    assert log.bodies()["day feed"].startswith("BEGIN:VCALENDAR")


def test_no_payload_is_filed_under_the_address_it_was_fetched_from():
    """The log is published beside the panel; the address is the credential.

    A feed's token rides in its path, so a source with no configured label is
    named by its host — the one part of the address that opens no door.
    """
    log = PayloadLog()

    log.record("https://api.open-meteo.com/v1/forecast?latitude=40.7", {"daily": {}})
    log.record("https://cloud.example.invalid/dav/public-calendars/token-abc123?export", "ics")

    assert sorted(log.bodies()) == ["api.open-meteo.com", "cloud.example.invalid"]


@pytest.mark.parametrize(
    ("for_day", "sunrise_at", "sunset_at"),
    (
        # Three days across the year, each with the sun times a New York source
        # reports for it; the exact minutes are not the point, that sunrise
        # follows 01:00 is.
        (date(2026, 1, 15), (7, 13), (17, 4)),
        (date(2026, 6, 12), (5, 26), (20, 31)),
        (date(2026, 12, 12), (6, 57), (16, 35)),
    ),
)
def test_the_nightly_hour_is_night_in_every_month(
    new_york: Location, for_day: date, sunrise_at: tuple[int, int], sunset_at: tuple[int, int]
):
    """The nightly cron fires at 01:00 America/New_York and main() passes the
    real clock as the panel time, and 01:00 precedes sunrise year-round in New
    York — so every nightly reaches the night caption table, which is what the
    published 2026-12-12 prompt shows ("moonlight thinning through high cloud").
    """
    panel_time = datetime(for_day.year, for_day.month, for_day.day, 1, 0, tzinfo=new_york.zone)
    source_day = WeatherDay(
        day=for_day,
        condition=WeatherCondition.CLEAR,
        temperature_min_c=1.0,
        temperature_max_c=7.5,
        precipitation_mm=0.0,
        precipitation_probability_pct=0,
        hourly=hourly_shape(for_day, condition=WeatherCondition.CLEAR),
        sunrise=datetime(for_day.year, for_day.month, for_day.day, *sunrise_at, tzinfo=new_york.zone),
        sunset=datetime(for_day.year, for_day.month, for_day.day, *sunset_at, tzinfo=new_york.zone),
    )

    context = build_day_context(
        for_day,
        new_york,
        weather_providers=[
            StubWeatherProvider(
                "open-meteo", Fetched(value=source_day, source="open-meteo", fetched_at=panel_time)
            )
        ],
        calendar_provider=ics_provider(),
        assembled_at=panel_time.astimezone(UTC),
    )

    assert not isinstance(context, PipelineRefusal)
    assert context.weather.is_daylight_at_panel_time is False


def test_two_feeds_sharing_a_label_keep_their_own_bodies():
    """A second feed under a taken label takes another slot, never the first one's.

    Overwriting there would publish one feed's body as the other's, and say
    nothing about having done it.
    """
    family = "https://cloud.example.invalid/dav/public-calendars/token-abc123/basic.ics"
    work = "https://cloud.example.invalid/dav/public-calendars/token-def456/basic.ics"
    log = PayloadLog({family: "home", work: "home"})

    log.record(family, "the family feed")
    log.record(work, "the work feed")
    log.record(family, "the family feed, re-read")

    assert log.bodies() == {"home": "the family feed, re-read", "home#2": "the work feed"}
