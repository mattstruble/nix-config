"""The chip's two lines, composed from the day's major weather.

The chip's vocabulary lives here because the chip is drawn and measured here:
the pixel budgets the composer's rules hold to are asserted beside the font in
`test_chip_composition.py`, and a wording rule whose width bound lives in another
tree can be right for one font and wrong for another with nothing to notice.
`day_context` answers what the sky did; how the answer is worded onto the panel
is this pipeline's, and the day-context module hygiene test refuses the word back.
"""

from day_context import (
    CONDITION_SEVERITY,
    MajorWeather,
    PrecipitationPhase,
    WeatherCondition,
)

__all__ = ["CERTAINTY_PCT", "compose_chip_lines"]

# A phase's peak chance at or above this rung is stated flat, below it "chance
# of"; unvalidated until a sample of recent dates has been run through it.
CERTAINTY_PCT = 60

# Terse nouns for the event clause. One noun per condition, used nowhere else:
# the published page's `_WEATHER_WORDS` are phrases written for a sentence and
# do not compose into an event clause. `snow` and "Snow falling" are one fact at
# two lengths, so a terse noun cannot contradict the page.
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
    # The budget it is held to is measured in test_chip_composition.py, in the
    # devshell that has the font.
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
        key=lambda phase: (-CONDITION_SEVERITY[phase.condition], phase.starts_at),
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
