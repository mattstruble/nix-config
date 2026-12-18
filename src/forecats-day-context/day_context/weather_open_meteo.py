"""Open-Meteo as the weather source: answers for 16 days ahead with no
credential, and costs zero packages beyond the standard library.
"""

from datetime import date, datetime
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from .contracts import FailureKind, Fetched, Location, ProviderFailure
from .http_transport import HttpError, HttpFetcher, as_failure, as_malformed_failure
from .weather import WeatherDay, WeatherHour, weather_condition_from_wmo

__all__ = ["OpenMeteoWeatherProvider"]

_FORECAST_VARIABLES = (
    "weather_code",
    "temperature_2m_max",
    "temperature_2m_min",
    "precipitation_sum",
    "precipitation_probability_max",
    "uv_index_max",
    "sunrise",
    "sunset",
)

# The variables a day's shape is drawn from. `precipitation_hours` is not among
# them: the rows below answer it, and a second field for one fact is two things
# that can disagree.
_HOURLY_VARIABLES = (
    "weather_code",
    "precipitation_probability",
    "precipitation",
)

# Open-Meteo answers a start_date outside [today - 92 days, today + 16 days]
# with HTTP 400 and a `reason`, so a day outside the window is a failure the
# provider surfaces rather than a day it agrees to describe.


class OpenMeteoWeatherProvider:
    """Weather from api.open-meteo.com. No key, no account, no scope."""

    name = "open-meteo"

    def __init__(
        self,
        fetcher: HttpFetcher,
        endpoint: str = "https://api.open-meteo.com/v1/forecast",
    ) -> None:
        self._fetcher = fetcher
        self._endpoint = endpoint

    def fetch_weather(self, location: Location, day: date) -> Fetched | ProviderFailure:
        url = f"{self._endpoint}?{self._query(location, day)}"
        try:
            payload = self._fetcher.get_json(url)
        except HttpError as error:
            return as_failure(self.name, error)

        daily = payload.get("daily")
        if not isinstance(daily, dict):
            return as_malformed_failure(self.name, "response carries no `daily` block")

        times = daily.get("time")
        if not isinstance(times, list):
            return as_malformed_failure(self.name, "`daily.time` is not a list")

        # Absent row is a failure, never an empty day. Open-Meteo answers a
        # day it covers with 0.0 for "dry" and has no value it uses for "I do
        # not know", so a missing row silently indexed as 0.0 becomes a
        # forecast of a dry sky.
        label = day.isoformat()
        if label not in times:
            return ProviderFailure(
                self.name,
                FailureKind.NO_DATA,
                f"the response covers {len(times)} days and none of them is {label}",
            )
        index = times.index(label)

        def daily_value(field: str) -> object:
            values = daily.get(field)
            if not isinstance(values, list) or index >= len(values):
                return None
            return values[index]

        def number(field: str) -> float | None:
            value = daily_value(field)
            return float(value) if isinstance(value, (int, float)) else None

        def whole(field: str) -> int | None:
            value = daily_value(field)
            return int(value) if isinstance(value, (int, float)) else None

        def moment(field: str) -> datetime | None:
            value = daily_value(field)
            if not isinstance(value, str):
                return None
            local = datetime.fromisoformat(value)
            return local.replace(tzinfo=location.zone) if local.tzinfo is None else local

        # A corrupt hourly value — a stamp that names this day but will not parse,
        # or a number beyond float's range — fails here instead of crashing the
        # provider or laundering into an empty series for the pipeline to
        # second-guess.
        # The exception text stays out of the reason: a parse error quotes the
        # upstream string that failed, and this reason is published beside the panel.
        try:
            hourly = _hourly_rows(payload, label, location.zone)
        except (ValueError, OverflowError):
            return as_malformed_failure(
                self.name, f"the hourly rows for {label} cannot be read"
            )

        # The conversions live inside the guard because a numeric literal beyond
        # float's range raises OverflowError, not ValueError — JSON integers have
        # arbitrary precision, so 10**400 passes isinstance but overflows float().
        try:
            minimum = number("temperature_2m_min")
            maximum = number("temperature_2m_max")
            if minimum is None or maximum is None:
                return ProviderFailure(
                    self.name,
                    FailureKind.NO_DATA,
                    f"{label} arrived without a temperature range, so the day is not known",
                )

            report = WeatherDay(
                day=day,
                condition=weather_condition_from_wmo(whole("weather_code")),
                temperature_min_c=minimum,
                temperature_max_c=maximum,
                precipitation_mm=number("precipitation_sum"),
                precipitation_probability_pct=whole("precipitation_probability_max"),
                uv_index_max=number("uv_index_max"),
                sunrise=moment("sunrise"),
                sunset=moment("sunset"),
                hourly=hourly,
            )
        # As above: a parse or range error can quote the upstream literal that
        # failed, and this reason is published beside the panel.
        except (ValueError, OverflowError):
            return as_malformed_failure(self.name, f"the {label} row cannot be read")
        return Fetched(report, self.name, datetime.now().astimezone())

    def _query(self, location: Location, day: date) -> str:
        return urlencode(
            {
                "latitude": location.latitude,
                "longitude": location.longitude,
                "timezone": location.timezone,
                "start_date": day.isoformat(),
                "end_date": day.isoformat(),
                "daily": ",".join(_FORECAST_VARIABLES),
                "hourly": ",".join(_HOURLY_VARIABLES),
            }
        )


def _hourly_rows(payload: dict, label: str, zone: ZoneInfo) -> tuple[WeatherHour, ...]:
    """The response's rows for one day, in the order they arrived.

    A response with no hourly block at all answers with no rows rather than
    failing here: the pipeline is where a day without a series is refused, and
    a provider that refused first would leave it no day to fall through.
    """
    block = payload.get("hourly")
    if not isinstance(block, dict):
        return ()
    times = block.get("time")
    if not isinstance(times, list):
        return ()

    codes = _column(block, "weather_code")
    probabilities = _column(block, "precipitation_probability")
    precipitation = _column(block, "precipitation")
    n = len(times)
    _check_hourly_column_length(block, "weather_code", n)
    _check_hourly_column_length(block, "precipitation_probability", n)
    _check_hourly_column_length(block, "precipitation", n)

    rows: list[WeatherHour] = []
    for index, stamp in enumerate(times):
        # A stamp that is not this day — another day, or not a timestamp at all —
        # is not a row of this day; a stamp that is this day but will not parse
        # raises here, and the caller turns it into a malformed failure.
        if not isinstance(stamp, str) or not stamp.startswith(label):
            continue
        local = datetime.fromisoformat(stamp)
        rows.append(
            WeatherHour(
                at=local.replace(tzinfo=zone) if local.tzinfo is None else local,
                condition=weather_condition_from_wmo(_whole(codes, index)),
                precipitation_probability_pct=_whole(probabilities, index),
                precipitation_mm=_number(precipitation, index),
            )
        )
    return tuple(rows)


def _column(block: dict, name: str) -> list:
    values = block.get(name)
    return values if isinstance(values, list) else []


def _check_hourly_column_length(block: dict, name: str, expected: int) -> None:
    """Refuse a column the source sent at a length that disagrees with `time`.

    A column the source never sent (key absent or not a list) becomes `[]` in
    `_column` and reads as silence — every hour blank, the source not
    answering. A column sent at the wrong length is a provider change or
    truncation that would shift readings to different hours; raising here
    turns it into `FailureKind.MALFORMED` and the provider chain moves on.
    """
    values = block.get(name)
    if not isinstance(values, list):
        return
    if len(values) != expected:
        raise ValueError(
            f"hourly column `{name}` has {len(values)} entries, "
            f"expected {expected} to match `time`"
        )


def _whole(values: list, index: int) -> int | None:
    """A count or a code, or the source's silence. A blank is never a zero."""
    if index >= len(values):
        return None
    value = values[index]
    return int(value) if isinstance(value, (int, float)) else None


def _number(values: list, index: int) -> float | None:
    if index >= len(values):
        return None
    value = values[index]
    return float(value) if isinstance(value, (int, float)) else None
