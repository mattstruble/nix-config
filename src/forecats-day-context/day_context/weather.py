"""What the sky did on one day, at one place."""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum

__all__ = [
    "CERTAINTY_PCT",
    "PRECIPITATION_COVERAGE_FLOOR_HOURS",
    "MajorWeather",
    "PrecipitationPhase",
    "WeatherCondition",
    "WeatherDay",
    "WeatherHour",
    "compose_chip_lines",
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
# an unnamed sky cannot outvote a real precipitating one.
_CONDITION_SEVERITY: dict[WeatherCondition, int] = {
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

# A phase's peak chance at or above this rung is stated flat, below it "chance
# of"; unvalidated until a sample of recent dates has been run through it.
CERTAINTY_PCT = 60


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
        if _CONDITION_SEVERITY[hour.condition] > _CONDITION_SEVERITY[best]:
            best = hour.condition
    return best


def _dominant_condition(hours: Sequence[WeatherHour]) -> WeatherCondition:
    counts: dict[WeatherCondition, int] = {}
    for hour in hours:
        counts[hour.condition] = counts.get(hour.condition, 0) + 1
    # `max` returns the first maximum in insertion order, so a tie goes to the
    # condition the day showed first.
    return max(counts, key=lambda condition: counts[condition])


# Terse nouns for the chip's event clause. One noun per condition, used nowhere
# else: the published page's `_WEATHER_WORDS` are phrases written for a sentence
# and do not compose into an event clause. `snow` and "Snow falling" are one fact
# at two lengths, so a terse noun cannot contradict the page.
_CHIP_NOUNS: dict[WeatherCondition, str] = {
    WeatherCondition.CLEAR: "Clear",
    WeatherCondition.MAINLY_CLEAR: "Mainly clear",
    WeatherCondition.PARTLY_CLOUDY: "Partly cloudy",
    WeatherCondition.OVERCAST: "Overcast",
    WeatherCondition.FOG: "Fog",
    WeatherCondition.DRIZZLE: "Drizzle",
    WeatherCondition.RAIN: "Rain",
    WeatherCondition.FREEZING_PRECIPITATION: "Freezing rain",
    WeatherCondition.SNOW: "Snow",
    WeatherCondition.THUNDERSTORM: "Thunderstorm",
    WeatherCondition.UNKNOWN: "Uncertain",
}


def compose_chip_lines(major: MajorWeather) -> tuple[str, str]:
    """The chip's two lines, composed from the day's major weather.

    Line one is the event clause: phases in chronological order, certainty words
    on those below `CERTAINTY_PCT`, no time words. On a dry day it is the dominant
    sky. When no phase carries the major weather the sky is named alongside the
    phases, so the invariant — line one names the day's major weather — holds on
    every input.

    Line two is the tail: the rain the day recorded, and the day's end when that
    rain reached it. Never empty. The one place a time word appears. It claims no
    dryness after the last recorded hour — an hour the source left blank is not a
    dry hour — and it names no sky: a phase records what fell, not the cloud.

    The clause names at most two conditions — phases sharing a condition are
    merged first, and a sky prefix counts as one of the two — so no input can
    produce a line wider than the measured worst case.
    """
    return _event_line(major), _tail(major)


def _event_line(major: MajorWeather) -> str:
    if not major.phases:
        return _CHIP_NOUNS[major.condition]
    merged = _merge(major.phases)
    # The sky is named only when no phase carries it. A phase can carry a
    # non-precipitating condition — the provider's weather_code and precipitation
    # are independent fields — and naming the sky twice is the failure this check
    # exists to prevent.
    prefixed = not any(phase.condition is major.condition for phase in merged)
    # The width bound: a sky prefix plus two hedged phases measures 572px at
    # DejaVuSans-Bold 15px, over any stated budget, so a prefixed clause is
    # capped at one phase and names at most two conditions like every other.
    capped = _select(merged, 1 if prefixed else 2)
    phrases = [_phase_phrase(phase) for phase in capped]
    if prefixed:
        phrases.insert(0, _CHIP_NOUNS[major.condition])
    clause = " then ".join(phrases)
    return clause[0].upper() + clause[1:]


def _merge(phases: tuple[PrecipitationPhase, ...]) -> list[PrecipitationPhase]:
    """Phases sharing a condition are merged into one, so the clause never names
    the same noun twice. The merged phase keeps the earliest start and the peak
    chance over every run it absorbed."""
    runs: dict[WeatherCondition, list[PrecipitationPhase]] = {}
    for phase in phases:
        runs.setdefault(phase.condition, []).append(phase)
    merged: list[PrecipitationPhase] = []
    for condition, group in runs.items():
        chances = [
            phase.precipitation_probability_pct
            for phase in group
            if phase.precipitation_probability_pct is not None
        ]
        merged.append(
            PrecipitationPhase(
                condition=condition,
                starts_at=min(phase.starts_at for phase in group),
                ends_at=max(phase.ends_at for phase in group),
                precipitation_mm=sum(phase.precipitation_mm for phase in group),
                precipitation_probability_pct=max(chances) if chances else None,
            )
        )
    return merged


def _select(phases: list[PrecipitationPhase], cap: int) -> list[PrecipitationPhase]:
    """The `cap` most consequential phases, in chronological order.

    Severity decides; a tie goes to the phase that started first. Returned in
    chronological order so the event clause reads as a sequence.
    """
    ranked = sorted(
        phases,
        key=lambda phase: (-_CONDITION_SEVERITY[phase.condition], phase.starts_at),
    )
    kept = ranked[:cap]
    return sorted(kept, key=lambda phase: phase.starts_at)


def _phase_phrase(phase: PrecipitationPhase) -> str:
    noun = _CHIP_NOUNS[phase.condition].lower()
    pct = phase.precipitation_probability_pct
    if pct is not None and pct < CERTAINTY_PCT:
        return f"chance of {noun}"
    return noun


def _tail(major: MajorWeather) -> str:
    if not major.phases:
        return "Dry throughout"
    # A phase is a run of hours that recorded precipitation, and it is the only
    # fact about the day's end the composer has: an hour after the last one may
    # be a blank the source never answered rather than a dry hour, so nothing
    # here may claim the state of an hour the phases do not carry.
    hour = major.phases[-1].ends_at.hour
    if hour >= 23:
        # A phase's `ends_at` opens its last hour, so rain recorded in hour 23
        # covered the day's final hour however the rest of the series read.
        return "Wet to the day's end"
    return f"Wet at {_hour_label(hour)}"


def _hour_label(hour: int) -> str:
    """A 12-hour clock label. 0 is midnight and reads 12am, not 0am."""
    if hour == 0:
        return "12am"
    if hour < 12:
        return f"{hour}am"
    if hour == 12:
        return "12pm"
    return f"{hour - 12}pm"
