"""What the sky did on one day, at one place."""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum

__all__ = [
    "CONDITION_SEVERITY",
    "PRECIPITATION_COVERAGE_FLOOR_HOURS",
    "MajorWeather",
    "PrecipitationPhase",
    "WeatherCondition",
    "WeatherDay",
    "WeatherHour",
    "derive_major_weather",
    "weather_condition_from_wmo",
]


class WeatherCondition(StrEnum):
    """Coarse sky condition. Deliberately not a free-text string: the caller
    has to be able to branch on it, and every provider has to agree on the set."""

    CLEAR = "clear"
    MAINLY_CLEAR = "mainly-clear"
    PARTLY_CLOUDY = "partly-cloudy"
    OVERCAST = "overcast"
    FOG = "fog"
    DRIZZLE = "drizzle"
    RAIN = "rain"
    FREEZING_PRECIPITATION = "freezing-precipitation"
    SNOW = "snow"
    THUNDERSTORM = "thunderstorm"
    UNKNOWN = "unknown"


# WMO Interpretation Code No. 4677, as Open-Meteo's `weather_code` field reports
# it. The grouping into WeatherCondition is ours; the code numbers are theirs.
_WMO_CONDITIONS: dict[int, WeatherCondition] = {
    0: WeatherCondition.CLEAR,
    1: WeatherCondition.MAINLY_CLEAR,
    2: WeatherCondition.PARTLY_CLOUDY,
    3: WeatherCondition.OVERCAST,
    45: WeatherCondition.FOG,
    48: WeatherCondition.FOG,
    51: WeatherCondition.DRIZZLE,
    53: WeatherCondition.DRIZZLE,
    55: WeatherCondition.DRIZZLE,
    56: WeatherCondition.FREEZING_PRECIPITATION,
    57: WeatherCondition.FREEZING_PRECIPITATION,
    61: WeatherCondition.RAIN,
    63: WeatherCondition.RAIN,
    65: WeatherCondition.RAIN,
    66: WeatherCondition.FREEZING_PRECIPITATION,
    67: WeatherCondition.FREEZING_PRECIPITATION,
    71: WeatherCondition.SNOW,
    73: WeatherCondition.SNOW,
    75: WeatherCondition.SNOW,
    77: WeatherCondition.SNOW,
    80: WeatherCondition.RAIN,
    81: WeatherCondition.RAIN,
    82: WeatherCondition.RAIN,
    85: WeatherCondition.SNOW,
    86: WeatherCondition.SNOW,
    95: WeatherCondition.THUNDERSTORM,
    96: WeatherCondition.THUNDERSTORM,
    99: WeatherCondition.THUNDERSTORM,
}


# The severity order the derived major weather is picked by: thunderstorm
# above snow and freezing rain, above rain, above drizzle. Non-precipitating
# conditions and UNKNOWN score 0, so an hour that reports precipitation under
# an unnamed sky cannot outvote a real precipitating one. Public because the
# pipeline composes the day's phrases from these phases and ranks them by the
# same order, and two orderings of one fact would disagree silently.
CONDITION_SEVERITY: dict[WeatherCondition, int] = {
    WeatherCondition.THUNDERSTORM: 4,
    WeatherCondition.SNOW: 3,
    WeatherCondition.FREEZING_PRECIPITATION: 3,
    WeatherCondition.RAIN: 2,
    WeatherCondition.DRIZZLE: 1,
    WeatherCondition.CLEAR: 0,
    WeatherCondition.MAINLY_CLEAR: 0,
    WeatherCondition.PARTLY_CLOUDY: 0,
    WeatherCondition.OVERCAST: 0,
    WeatherCondition.FOG: 0,
    WeatherCondition.UNKNOWN: 0,
}

# Below this many precipitating hours a short event would outvote the day's
# sky. Whole hours, not "a fifth of the day": over 24 hours a fraction is
# 4.8, and four integer readings of it disagree at exactly one testable case.
PRECIPITATION_COVERAGE_FLOOR_HOURS = 5


def weather_condition_from_wmo(code: int | None) -> WeatherCondition:
    """Map a WMO 4677 code, or report that the source did not say.

    `None` and an unmapped code both become UNKNOWN rather than CLEAR: a
    missing code is not evidence of a clear sky.
    """
    if code is None:
        return WeatherCondition.UNKNOWN
    return _WMO_CONDITIONS.get(code, WeatherCondition.UNKNOWN)


@dataclass(frozen=True)
class WeatherHour:
    """One hour inside a day, as the hourly forecast answers it.

    The same reading of a blank as on a day: `None` is a quantity the source
    did not answer and `0.0` is one it answered "none".
    """

    at: datetime
    condition: WeatherCondition
    precipitation_mm: float | None = None
    precipitation_probability_pct: int | None = None

    def __post_init__(self) -> None:
        # An amount that is not a number is refused as itself rather than left
        # to the comparisons below: NaN answers neither, so it would read as an
        # hour that did not fall, and an infinity would sum into a phase's total
        # and reach the sidecar as a bare `Infinity` token.
        if self.precipitation_mm is not None and not math.isfinite(self.precipitation_mm):
            raise ValueError(
                f"precipitation_mm must be a finite number, got {self.precipitation_mm}"
            )
        if self.precipitation_mm is not None and self.precipitation_mm < 0:
            raise ValueError(f"precipitation_mm cannot be negative, got {self.precipitation_mm}")
        if (
            self.precipitation_probability_pct is not None
            and not 0 <= self.precipitation_probability_pct <= 100
        ):
            raise ValueError(
                f"precipitation_probability_pct must be within [0, 100], "
                f"got {self.precipitation_probability_pct}"
            )


@dataclass(frozen=True)
class WeatherDay:
    """One day of weather.

    A `None` quantity means the source did not answer it. `0.0` means the
    source answered "none" — for precipitation those are different facts, and
    collapsing them is the failure this module exists to prevent.
    """

    day: date
    condition: WeatherCondition
    temperature_min_c: float
    temperature_max_c: float
    precipitation_mm: float | None = None
    precipitation_probability_pct: int | None = None
    uv_index_max: float | None = None
    sunrise: datetime | None = None
    sunset: datetime | None = None
    # An empty tuple is "this source gave no series", and it is the pipeline
    # that refuses one: a provider that has no series to give still has to be
    # able to hold a day, so the refusal lives where a day is judged usable.
    hourly: tuple[WeatherHour, ...] = ()

    def __post_init__(self) -> None:
        # NaN fails every comparison below, and an infinite bound compares
        # ordered but is not a temperature; both are refused here so neither
        # reaches a renderer that would round it.
        for name, temperature in (
            ("temperature_min_c", self.temperature_min_c),
            ("temperature_max_c", self.temperature_max_c),
        ):
            if temperature is None:
                continue
            if not math.isfinite(temperature):
                raise ValueError(f"{name} must be a finite number, got {temperature}")
        if self.temperature_min_c > self.temperature_max_c:
            raise ValueError(
                f"temperature_min_c {self.temperature_min_c} exceeds "
                f"temperature_max_c {self.temperature_max_c}"
            )
        # As on an hour: an amount that is not a number is refused as itself,
        # not left to the comparison below to notice.
        if self.precipitation_mm is not None and not math.isfinite(self.precipitation_mm):
            raise ValueError(
                f"precipitation_mm must be a finite number, got {self.precipitation_mm}"
            )
        if self.precipitation_mm is not None and self.precipitation_mm < 0:
            raise ValueError(f"precipitation_mm cannot be negative, got {self.precipitation_mm}")
        if (
            self.precipitation_probability_pct is not None
            and not 0 <= (self.precipitation_probability_pct) <= 100
        ):
            raise ValueError(
                f"precipitation_probability_pct must be within [0, 100], "
                f"got {self.precipitation_probability_pct}"
            )
        if self.sunrise and self.sunset and self.sunrise > self.sunset:
            raise ValueError("sunrise must not follow sunset")

    @property
    def precipitation_forecast_dry(self) -> bool:
        """True only when the source positively said nothing will fall."""
        return self.precipitation_mm == 0.0


@dataclass(frozen=True)
class PrecipitationPhase:
    """A contiguous run of hours that received precipitation.

    `precipitation_probability_pct` is the peak over the phase's own hours,
    never the day's maximum: an hour with 0.00mm falling carries a chance the
    phase did not have.
    """

    condition: WeatherCondition
    starts_at: datetime
    ends_at: datetime
    precipitation_mm: float
    precipitation_probability_pct: int | None

    def __post_init__(self) -> None:
        if self.starts_at > self.ends_at:
            raise ValueError(f"a phase cannot start after it ends: {self.starts_at} > {self.ends_at}")


@dataclass(frozen=True)
class MajorWeather:
    """The day's major weather and its precipitating phases.

    On a day below the coverage floor `condition` is the dominant sky while
    `phases` is not empty, so a caller that names only the phases never names
    the major weather.
    """

    condition: WeatherCondition
    phases: tuple[PrecipitationPhase, ...]


def derive_major_weather(hourly: Sequence[WeatherHour]) -> MajorWeather:
    """The day's major weather and precipitating phases, from its hourly rows.

    The major weather is the most severe condition among the hours that
    received precipitation, when those hours reach the coverage floor, and
    the dominant sky otherwise. A day with no series is refused, not derived:
    the pipeline judges an absent series unusable before this is reached.
    """
    if not hourly:
        raise ValueError("a day with no hourly series has no derivable major weather")
    ordered = sorted(hourly, key=lambda hour: hour.at)
    phases = _phases(ordered)
    precipitating = [hour for hour in ordered if _precipitated(hour)]
    if len(precipitating) >= PRECIPITATION_COVERAGE_FLOOR_HOURS:
        return MajorWeather(_most_severe(precipitating), phases)
    return MajorWeather(_dominant_condition(ordered), phases)


def _precipitated(hour: WeatherHour) -> bool:
    # None is the source's silence, not an answer of "nothing fell".
    return hour.precipitation_mm is not None and hour.precipitation_mm > 0.0


def _phases(ordered: Sequence[WeatherHour]) -> tuple[PrecipitationPhase, ...]:
    phases: list[PrecipitationPhase] = []
    run: list[WeatherHour] = []
    for hour in ordered:
        if _precipitated(hour):
            run.append(hour)
        elif run:
            phases.append(_phase(run))
            run = []
    if run:
        phases.append(_phase(run))
    return tuple(phases)


def _phase(run: list[WeatherHour]) -> PrecipitationPhase:
    chances = [
        hour.precipitation_probability_pct
        for hour in run
        if hour.precipitation_probability_pct is not None
    ]
    return PrecipitationPhase(
        condition=_most_severe(run),
        starts_at=run[0].at,
        ends_at=run[-1].at,
        precipitation_mm=sum(hour.precipitation_mm or 0.0 for hour in run),
        precipitation_probability_pct=max(chances) if chances else None,
    )


def _most_severe(hours: Sequence[WeatherHour]) -> WeatherCondition:
    # Strictly greater keeps the earlier condition when two tie on severity.
    best = hours[0].condition
    for hour in hours[1:]:
        if CONDITION_SEVERITY[hour.condition] > CONDITION_SEVERITY[best]:
            best = hour.condition
    return best


def _dominant_condition(hours: Sequence[WeatherHour]) -> WeatherCondition:
    counts: dict[WeatherCondition, int] = {}
    for hour in hours:
        counts[hour.condition] = counts.get(hour.condition, 0) + 1
    # `max` returns the first maximum in insertion order, so a tie goes to the
    # condition the day showed first.
    return max(counts, key=lambda condition: counts[condition])
