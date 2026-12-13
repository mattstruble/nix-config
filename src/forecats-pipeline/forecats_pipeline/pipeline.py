"""One entry point: today's panel, or the reason there isn't one.

Running this twice for the same date is not a bug and not a re-render: the second
run stops at the panel the date is already named by, and a day whose panel was not
drawn is refused rather than published flat. Both costs are stated where they are
paid — `publish_stage.existing_panel`, `publish_stage._panel_of`.

Everything that touches the outside world is constructed here and nowhere
else: the providers, the fetcher, the renderer, the calendar feed URL. The
stages take their collaborators, so the chain runs end to end in a test with a
stub feed and a fake renderer and no GPU in sight.
"""

import argparse
import os
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from io import BytesIO
from pathlib import Path

from day_context import CalendarProvider, HttpFetcher, Location, UrllibFetcher, WeatherProvider
from day_context import WeatherCondition
from day_context.weather_open_meteo import OpenMeteoWeatherProvider

from PIL import Image

from forecats_pipeline.activity_stage import BRIEF_OCCASIONS, ActivityGenerator
from forecats_pipeline.calendar_feeds import MultiFeedCalendarProvider, upcoming_occasions
from forecats_pipeline.caption_stage import draft_caption, table_scene
from forecats_pipeline.contracts import (
    PANEL,
    RENDITIONS,
    Caption,
    Household,
    PipelineRefusal,
    Published,
    Rendered,
    SceneOrigin,
    day_seed,
)
from forecats_pipeline.day_context_stage import (
    CachingFetcher,
    PayloadLog,
    RecordingFetcher,
    build_day_context,
    fetch_weather,
)
from forecats_pipeline.fixed_weather import FixedWeatherProvider
from forecats_pipeline.gateway import MODEL_CALL_TIMEOUT_SECONDS
from forecats_pipeline.household import load_household
from forecats_pipeline.occasion_research import OccasionResearcher
from forecats_pipeline.overlay_stage import overlay_forecast
from forecats_pipeline.publish_stage import (
    FRESHNESS_NAME,
    _write_gallery,
    _write_json,
    _write_staged,
    device_file_name,
    existing_panel,
    panel_name,
    publish_panel,
    weather_name,
    weather_record_name,
)
from forecats_pipeline.render_stage import (
    MODEL_DIRECTORY_ENV,
    REPORT_ADDRESS_ENV,
    FakeRenderer,
    Renderer,
    SdCliRenderer,
    SdCliSettings,
    TerminalRenderRefusal,
    draw_placeholder,
)

from image_processing import SPECTRA6, recolor_image

__all__ = [
    "CALENDAR_FEEDS_ENV",
    "HOUSEHOLD_FILE_ENV",
    "ConfigurationError",
    "Skipped",
    "UsageError",
    "WeatherRefreshed",
    "WeatherRefreshSkipped",
    "main",
    "refresh_weather_card",
    "run_nightly",
]

# The calendars the panel reads, as `label=url` pairs. Required on the nightly
# path, and never at import: a suite that imports the package must not need a
# calendar. Labels rather than bare URLs because a URL is a credential and a
# refusal that quotes one would publish it.
CALENDAR_FEEDS_ENV = "FORECATS_CALENDAR_FEEDS"

# The day a run is for, exported by the run script beside the card: today for a
# nightly, an earlier date for a backfill. Read where --day is absent, so the
# flag keeps authority and the two callers share one code path.
FOR_DAY_ENV = "FORECATS_FOR_DAY"

# How the reference photos are processed, from the chart values: empty keeps
# the model preset, pass_to_dit=false keeps the photos identity-only.
REF_IMAGE_ARGS_ENV = "FORECATS_REF_IMAGE_ARGS"

# Where the cats are described. Not a secret, so a plain file rather than a
# decrypted unit; the secret half of the configuration is the feed addresses.
HOUSEHOLD_FILE_ENV = "FORECATS_HOUSEHOLD_FILE"

# The gateway key, which is what lets the pipeline ask a local model what a
# calendar entry looks like. Absent it, the panel still renders — it just cannot
# say what Diwali looks like, and says so by saying less rather than guessing.
GATEWAY_KEY_ENV = "LITELLM_API_KEY"
RESEARCH_MODEL_ENV = "FORECATS_RESEARCH_MODEL"

# Where to ask. Through the gateway this needs the key above; pointed straight
# at a llama-server pod it needs nothing, which is how a one-off render can be
# tested without minting a credential. Either one turns research on; neither
# turns it off more decisively than the other.
RESEARCH_ENDPOINT_ENV = "FORECATS_RESEARCH_ENDPOINT"
DEFAULT_GATEWAY_ENDPOINT = "http://mjolnir:8000/v1/chat/completions"

# The font the forecast box is drawn in, resolved by nix rather than by a path
# that happens to exist outside the store.
PANEL_FONT_ENV = "FORECATS_PANEL_FONT"

# The place the hourly refresh asks about, from the environment: the same three
# variables the render pod's Secret carries and the nightly's run script asks the
# clock of. The refresh runs from a schedule beside the nightly, not through the
# claim, and the place is the one fact about it that is not its day.
PLACE_TIMEZONE_ENV = "FORECATS_PLACE_TIMEZONE"
PLACE_LATITUDE_ENV = "FORECATS_PLACE_LATITUDE"
PLACE_LONGITUDE_ENV = "FORECATS_PLACE_LONGITUDE"


@dataclass(frozen=True)
class Skipped:
    """The panel for this date already exists, so nothing was drawn."""

    for_day: date
    panel_path: str
    reason: str


class ConfigurationError(ValueError):
    """A setting the operator has to change, worded for them.

    The text reaches the operator as written, so it may name a configured
    variable and nothing else about it: a calendar feed address is a credential,
    and repeating the value that failed to parse is how a refusal publishes it.
    Held apart from an unhandled exception so a refusal says whether the fix is
    in the configuration or in this program.
    """

    stage = "config"


class UsageError(ConfigurationError):
    """A flag was mistyped; the text names the flag, never the Python behind it."""

    stage = "usage"


def run_nightly(
    day: date,
    location: Location,
    *,
    weather_providers: Sequence[WeatherProvider],
    calendar_provider: CalendarProvider,
    renderer: Renderer,
    output_dir: Path,
    household: Household,
    report_address: str,
    overlay_font: Path | None = None,
    researcher: OccasionResearcher | None = None,
    generator: ActivityGenerator | None = None,
    lookahead_days: int = 0,
    payloads: PayloadLog | None = None,
    published_at: datetime | None = None,
) -> Published | Skipped | PipelineRefusal:
    """Gather the day, draw it, publish it — or stop and say why."""
    # The renderer writes into this directory, so it has to exist before anything
    # is drawn; a first run on a fresh host otherwise spends two minutes on a
    # render and then loses it to a missing directory.
    output_dir.mkdir(parents=True, exist_ok=True)

    already = existing_panel(day, output_dir)
    if already is not None:
        return Skipped(
            for_day=day,
            panel_path=str(already),
            reason=(
                f"{already.name} is already published for {day}; a second render would "
                "overwrite the only panel that date has"
            ),
        )

    context = build_day_context(
        day,
        location,
        weather_providers=weather_providers,
        calendar_provider=calendar_provider,
        assembled_at=published_at,
    )
    if isinstance(context, PipelineRefusal):
        return context

    if researcher is not None:
        # A calendar title is not an image. This is the only place a festival's
        # appearance enters the pipeline, and it is optional: no researcher
        # means an honest plain panel, not an invented one.
        #
        # Only the occasions a prompt can name are worth a model call each, so
        # the ask is capped at `BRIEF_OCCASIONS`. Occasions past the cap keep
        # their titles and still reach the published record, which names the
        # first of them; they are the ones that go undescribed.
        researched = tuple(
            researcher.research(occasion, day)
            for occasion in context.occasions[:BRIEF_OCCASIONS]
        )
        context = replace(
            context,
            occasions=(*researched, *context.occasions[BRIEF_OCCASIONS:]),
        )

    upcoming = (
        upcoming_occasions(calendar_provider, location, day, lookahead_days)
        if lookahead_days > 0
        else ()
    )

    # The day's body pose goes into the brief before the activity exists, so the
    # activity is invented to fit the pose rather than fight it: "standing on
    # hind legs, paws raised" and "building a fort" agree, while the pose
    # arriving after the activity was the sitting-cat failure.
    scene = (
        generator.scene_for(context, household, upcoming=upcoming)
        if generator
        else None
    )
    if scene is None:
        # A fallback panel is honest about itself: the printed line names it, and
        # so does the sidecar. The line is the less durable of the two — the pod
        # that prints it is deleted once the Job reports its verdict — so two
        # identical panels still read as "the table answered, because X" from the
        # panels volume alone.
        why = "no model is configured" if generator is None else (
            "the model call failed or timed out"
        )
        print(f"scene: table fallback ({why})")
        scene = table_scene(context, household)
        scene_origin = SceneOrigin(source="table-fallback", why=why)
    else:
        scene_origin = SceneOrigin(source="model")
    # The seed is the date: re-running a date would reproduce the same picture,
    # and a provenance file that names a seed names the day it belongs to. The
    # day's art style comes from the same number, so a re-render reproduces the
    # style its sidecar names too. It is one number for both surfaces, and the
    # only thing the two drawings are promised to have in common: a diffusion
    # model draws one seed at one aspect ratio and cannot redraw it wider.
    seed = day_seed(day)
    # Derived from the pets, not passed separately: the prompt numbers the
    # reference images by position, so a list that could be reordered apart
    # from the caption would point `<Picture 1>` at the wrong animal.
    reference_photos = [pet.reference_photo for pet in household.pets]
    # One scene brief, one caption per surface: the composition clause is the only
    # line a rendition changes, and it is the line that names the shape to draw.
    captions = {
        rendition.name: draft_caption(
            context, household, scene, location=location.name, rendition=rendition
        )
        for rendition in RENDITIONS
    }
    drawn = _draw_day(
        renderer,
        captions,
        for_day=day,
        seed=seed,
        reference_photos=reference_photos,
        output_dir=output_dir,
    )
    if isinstance(drawn, PipelineRefusal):
        # `_draw_day` took this run's bytes back on the way out, so there is nothing
        # here to unwrite: the panel it did draw is the file that would have made the
        # next attempt impossible, and it is already gone.
        return retryable_day_refusal(day, drawn.reason)

    panel = drawn[PANEL.name]
    if panel.placeholder_reason is not None:
        # The two renditions are not alike: the banner hangs beside the day, the panel
        # is the day, and a flat one is refused here for the cost
        # `publish_stage._panel_of` states. Every byte this run drew goes with the
        # refusal: a flat colour in the published directory is a file a hand may hang.
        _discard(drawn)
        return placeholder_day_refusal(
            day,
            [
                reason
                for entry in drawn.values()
                if (reason := entry.placeholder_reason) is not None
            ],
        )

    # The weather card is composited onto the base render as drawn, never onto
    # it: the composite is published beside the panel as the weather variant, and
    # the e-ink derivative is dithered from the composite, so the picture the
    # hardware inks is the one carrying the numbers. The composite is a pure
    # function of the base render and the forecast, so the hourly refresh path
    # reuses this same step.
    #
    # The card is drawn on the panel alone: the plate is the wall's, and a banner
    # carrying a second copy of the same numbers would be two plates to keep
    # legible.
    #
    # Nothing here asks whether the panel was drawn: the refusal above is what makes a
    # panel that reaches this line a drawing, and a plate is a forecast stated as fact
    # over a picture.
    weather_card: bytes | None = None
    if overlay_font is not None and context.weather is not None:
        weather_card = overlay_forecast(
            panel.image_path,
            context.weather,
            font_path=overlay_font,
        )

    published = publish_panel(
        context,
        captions[PANEL.name],
        drawn,
        payloads.bodies() if payloads else {},
        # The scene the caption was written from, passed on because the published
        # prompt artefact names the activity: the words a viewer reads beside the
        # picture are the words this run actually sent, not a paraphrase of them.
        scene=scene,
        # And who invented it, which is the sidecar's half of the same line.
        scene_origin=scene_origin,
        weather_card=weather_card,
        output_dir=output_dir,
        report_address=report_address,
        published_at=published_at,
    )
    if isinstance(published, PipelineRefusal):
        # The publish refused the day before it wrote a byte of it, and the bytes it
        # refused are still under the scratch names this run drew them at: the same
        # half-day a refusal may never leave behind, taken back the way the render
        # refusals above take it back.
        _discard(drawn)
        return published
    return published


@dataclass(frozen=True)
class WeatherRefreshed:
    """An hourly refresh that replaced the day's weather renditions, by name.

    The three files are the weather variant, the device file dithered from it and
    the record beside them — the after-the-fact account of which fetch produced
    the served card. The base render is not among them: it is read and never
    written over.
    """

    for_day: date
    weather_path: str
    device_path: str
    record_path: str


@dataclass(frozen=True)
class WeatherRefreshSkipped:
    """An hourly refresh that changed no published file, and the reason it did not need to.

    Both ways a refresh can decline are ways the wall is already right or still
    settling: no base render yet is the midnight-to-nightly window, and a failed
    fetch leaves the previous composite standing. Neither is a fault, so the run
    exits 0 and the next hour tries again.
    """

    for_day: date
    reason: str


def refresh_weather_card(
    day: date,
    location: Location,
    *,
    weather_providers: Sequence[WeatherProvider],
    output_dir: Path,
    overlay_font: Path,
    payloads: PayloadLog | None = None,
) -> WeatherRefreshed | WeatherRefreshSkipped:
    """Refresh the published weather card for one day, or leave the wall alone.

    The base render is read and never written over — the composite is the pure
    function of it and the forecast that the nightly composites with — and the
    two replacements and the record beside them are the same staged writes the
    nightly publishes with: a reader lands on the previous whole file or the new
    whole one, at the mode the viewer's uid reads.

    Nothing here draws, claims a card or reads a model file: the refresh is the
    one path that needs no GPU, and the whole of it is a fetch, a composite, a
    dither, three renames and the gallery rebuilt from the volume — without the
    rebuild a card the fetch just landed is invisible to the viewer until the
    next nightly, whose publish lists it.
    """
    base = output_dir / panel_name(day)
    if not base.is_file():
        return WeatherRefreshSkipped(
            for_day=day,
            reason=(
                f"{base.name} is not published for {day} yet; the midnight-to-nightly "
                "window has no base for the new day, and the nightly composites the "
                "card when it draws the day"
            ),
        )

    weather, refusals = fetch_weather(day, location, weather_providers=weather_providers)
    if weather is None:
        return WeatherRefreshSkipped(
            for_day=day,
            reason=(
                "the sky could not be fetched and the previous composite stands: "
                + ("; ".join(refusals) or "no weather provider was consulted")
            ),
        )

    # Every byte is in memory before the first replacement, so a dither that cannot
    # be run leaves the wall exactly as the last good fetch composed it.
    composite = overlay_forecast(base, weather, font_path=overlay_font)
    with Image.open(BytesIO(composite)) as picture:
        buffer = BytesIO()
        recolor_image(picture, SPECTRA6).save(buffer, format="PNG")
        device = buffer.getvalue()

    # Every destination is read out before the first replacement, as `publish_panel` reads
    # its rendition files out: `device_file_name` refuses a manifest classifying a second
    # device variant, and a refusal raised as an argument after the card landed would leave
    # the wall split and nothing naming the split.
    weather_path = output_dir / weather_name(day)
    device_path = output_dir / device_file_name(day)
    record_path = output_dir / weather_record_name(day)

    # Two renames, each whole on its own and the pair not a transaction: a write failing
    # between them leaves the new card beside a device file one fetch behind, and no
    # rollback here reaches back over a rename that already succeeded. Only a later refresh
    # of the same day recomposites both; a nightly stops at the panel that is already
    # published, so it does not republish this day.
    _write_staged(weather_path, lambda scratch: scratch.write_bytes(composite))
    _write_staged(device_path, lambda scratch: scratch.write_bytes(device))
    # The record is written last: it is the after-the-fact account of which fetch
    # produced the served card, and a record that landed before the files it
    # names would be a claim about a replacement that may not have happened.
    _write_json(
        record_path,
        {
            "for_day": day.isoformat(),
            "source": weather.source,
            "fetched_at": weather.fetched_at.isoformat(),
            "payloads": payloads.bodies() if payloads else {},
        },
    )
    # Rebuilt after the renames, not before: the gallery lists a variant only
    # when its file is on the volume, so this is what makes a weather variant
    # the nightly could not publish visible without waiting for the next one.
    _write_gallery(output_dir, generated_at=datetime.now(UTC))
    return WeatherRefreshed(
        for_day=day,
        weather_path=str(weather_path),
        device_path=str(device_path),
        record_path=str(record_path),
    )


def _draw_day(
    renderer: Renderer,
    captions: Mapping[str, Caption],
    *,
    for_day: date,
    seed: int,
    reference_photos: Sequence[Path],
    output_dir: Path,
) -> dict[str, Rendered] | PipelineRefusal:
    """Draw every rendition of the day, one render call each, and never stop at one.

    A refusal that names a cause a second attempt could change ends the day here, and
    takes back every byte this run drew: the nightly's retry is what the run's deadline
    was raised to buy, and a published flat banner is the one outcome that retry cannot
    undo. Only a `TerminalRenderRefusal` becomes a placeholder, and the caller decides
    what a placeholder means for the day, because the two renditions do not have the
    same answer: a flat banner is published beside the panel that arrived, a flat panel
    refuses the day. Nothing else is decided here, and no rendition is skipped because
    of what another one did.

    The reason is printed and travels into the sidecar, because a flat band that
    reads as a picture is the one failure this stage must not leave unmarked.

    The scratch name is per rendition. Two renders of one date sharing one name
    would write over each other before either was published, and the second would
    be published as the first.
    """
    drawn: dict[str, Rendered] = {}
    for rendition in RENDITIONS:
        caption = captions[rendition.name]
        destination = output_dir / f"render-{for_day.isoformat()}-{rendition.name}.png"
        outcome = renderer.render(
            caption,
            rendition=rendition,
            seed=seed,
            reference_photos=reference_photos,
            destination=destination,
        )
        if isinstance(outcome, PipelineRefusal):
            if not isinstance(outcome, TerminalRenderRefusal):
                _discard(drawn)
                # A child that refused after this point may have left a partial file at
                # the name it was told to write, and the retry is told to write it too.
                destination.unlink(missing_ok=True)
                return outcome
            print(f"render: {rendition.name} is a placeholder ({outcome.reason})")
            outcome = draw_placeholder(
                rendition,
                caption,
                seed=seed,
                destination=destination,
                renderer=renderer.name,
                reason=outcome.reason,
            )
        drawn[rendition.name] = outcome
    return drawn


@dataclass(frozen=True)
class RetryableDayRefusal(PipelineRefusal):
    """A refused day whose cause is one the claimer's next attempt may answer.

    The kind is the decision `_draw_day` made by type, so whether the night's retry is
    worth spending never turns on reading the sentence an operator is shown.
    """


@dataclass(frozen=True)
class PlaceholderDayRefusal(PipelineRefusal):
    """A refused day whose panel came back a placeholder.

    Only a `TerminalRenderRefusal` draws a placeholder, so a second attempt answers
    this cause word for word and the night keeps its retry; the day is refused because
    the panel's name is the file every later run stops at.
    """


def retryable_day_refusal(day: date, cause: str) -> RetryableDayRefusal:
    """The refusal of a day a second attempt may yet draw.

    A nightly's whole output is the one line it leaves in a log, so the line names the
    cause the render answered with and the file nothing was written to — the panel's
    name, because that file is the one that would have ended the day.
    """
    return RetryableDayRefusal(
        stage="render",
        reason=(
            f"{day} was not drawn — {cause} — and the cause is one a second attempt "
            f"could answer differently; nothing is published as {panel_name(day)}, so "
            "the date is left for that attempt to draw"
        ),
    )


def placeholder_day_refusal(day: date, causes: Iterable[str]) -> PlaceholderDayRefusal:
    """The refusal of a day whose only drawable output was a placeholder for the panel.

    One copy of each cause: the two renders of one day usually fail for one cause — a
    diffusion CLI no host holds, a driver that will not start — and a nightly leaves one
    line in a log.
    """
    joined = "; ".join(dict.fromkeys(causes))
    return PlaceholderDayRefusal(
        stage="render",
        reason=(
            f"the {PANEL.name} for {day} was not drawn — {joined} — and a placeholder "
            f"published as {panel_name(day)} is a day no later run would redraw; the "
            "date is left unwritten, so a later run draws it"
        ),
    )


def _discard(drawn: Mapping[str, Rendered]) -> None:
    """Every picture this run wrote, taken back out of the output directory.

    A refusal that leaves the date redrawable has to leave it unwritten too: the
    scratch names are the render's own and nothing else reads them, so a file kept
    here is a half-day that no artefact names.
    """
    for source in drawn.values():
        source.image_path.unlink(missing_ok=True)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    output_dir = Path(args.output_dir)
    try:
        if args.refresh_weather:
            return _refresh_weather(args, output_dir)
        return _nightly(args, output_dir)
    except ConfigurationError as problem:
        # Written to be read as it stands: no type name, and no "unhandled",
        # which is what marks the line below as ours rather than the operator's.
        return _report(PipelineRefusal(stage=problem.stage, reason=str(problem)), output_dir)
    except Exception as problem:
        # A nightly's whole output is one line in a log, and a traceback puts the
        # exception under a screen of frames; the refusal keeps the type, which
        # is the part that says what to look at. `Exception` and not
        # `BaseException`: a Ctrl-C at a terminal is not a failed night, and
        # neither is the SystemExit argparse raises for a bad flag.
        return _report(
            PipelineRefusal(
                stage="pipeline",
                reason=f"unhandled {type(problem).__name__}: {problem}",
            ),
            output_dir,
        )


def _nightly(args: argparse.Namespace, output_dir: Path) -> int:
    """The run `main` reports on: the day, the panel, or the reason there is none."""
    location = _nightly_location(args)
    day = _resolve_day(args, location)

    feeds = _calendar_feeds()
    report_address = _report_address()
    # The font env says where a font is; only the flag says to use it. The
    # devShell exports the font unconditionally, so keying the card off the
    # environment would draw it on every manual run; the flag is what says this
    # run draws it.
    font = _overlay_font(args)
    try:
        household = load_household(Path(args.household_file))
    except (OSError, ValueError, KeyError) as problem:
        return _report(
            PipelineRefusal(stage="config", reason=f"{args.household_file}: {problem}"), output_dir
        )

    if not feeds:
        outcome: Published | Skipped | PipelineRefusal = PipelineRefusal(
            stage="config",
            reason=(
                f"{CALENDAR_FEEDS_ENV} is not set; it holds comma-separated label=url pairs, "
                "is required on the nightly path, and is read from the environment, never "
                "from a file in this repository"
            ),
        )
    else:
        outcome = run_nightly(
            day,
            location,
            **_nightly_collaborators(args, feeds, report_address),
            output_dir=output_dir,
            household=household,
            report_address=report_address,
            overlay_font=font,
            researcher=_researcher(output_dir),
            generator=_generator(output_dir),
            lookahead_days=args.lookahead_days,
            published_at=datetime.now(UTC),
        )

    return _report(outcome, output_dir)


def _report(outcome: Published | Skipped | PipelineRefusal, output_dir: Path) -> int:
    if isinstance(outcome, PipelineRefusal):
        print(f"refused at {outcome.stage}: {outcome.reason}")
        return 1
    if isinstance(outcome, Skipped):
        print(f"skipped {outcome.for_day}: {outcome.reason}")
        return 0
    print(
        f"published {outcome.panel_path} "
        f"(provenance {outcome.provenance_path}, freshness {output_dir / FRESHNESS_NAME})"
    )
    return 0


def _report_address() -> str:
    """Where a viewer reports a suspected violation, read from the environment.

    No default of this program's own, and no flag for it either: the address is
    personal data, it is the owner's rather than this repository's, and the
    obligation the grant places on the owner is met by an inbox they monitor, not
    by one a pipeline invented. `services.k3s.forecats.reportAddress` in nix is the
    source, and whatever starts the render passes what that option holds.
    """
    address = os.environ.get(REPORT_ADDRESS_ENV, "").strip()
    if not address:
        raise ConfigurationError(
            f"no report address: {REPORT_ADDRESS_ENV} is not set; the grant that permits a "
            "render obliges the owner to keep a way to report a suspected violation of it "
            "reachable from the panel, and no panel is published until one is named"
        )
    return address


def _overlay_font(args: argparse.Namespace) -> Path | None:
    """The font the forecast box is drawn in, or None when the plate is off.

    Raises:
        ConfigurationError: when the flag asks for the plate and the variable is
            unset. A bare `KeyError` is the one refusal in this file the operator
            is left to decode, and the fix — the nix option that resolves the
            font into a store path and exports it — is not in a traceback.
    """
    if not args.draw_forecast_plate:
        return None
    font = os.environ.get(PANEL_FONT_ENV, "").strip()
    if not font:
        raise ConfigurationError(
            f"no forecast plate: --draw-forecast-plate is given and {PANEL_FONT_ENV} is not "
            "set; the package wrapper exports the font the nix module resolves, so run "
            "through forecats-pipeline or export the store path the plate is drawn in"
        )
    return Path(font)


def _nightly_location(args: argparse.Namespace) -> Location:
    """The place the nightly is told on the command line.

    The three flags are not `required=True` in the parser because the hourly
    refresh reads the place from the environment instead, and a flag the parser
    requires is one every entry point must carry; the nightly path is still told
    its place, and is refused by name when it is not.
    """
    missing = [
        flag
        for flag, value in (
            ("--timezone", args.timezone),
            ("--latitude", args.latitude),
            ("--longitude", args.longitude),
        )
        if value is None
    ]
    if missing:
        raise UsageError(
            f"the nightly path is told its place on the command line, and "
            f"{', '.join(missing)} is not given"
        )
    return Location(
        name=args.location,
        latitude=args.latitude,
        longitude=args.longitude,
        timezone=args.timezone,
    )


def _resolve_day(args: argparse.Namespace, location: Location) -> date:
    """The day a run is for, from the first of the three places it can be said.

    --day on the command line, the environment the run script exports beside the
    card (FOR_DAY_ENV — a nightly exports today, a backfill exports the day it
    is for), and the zone clock. The order is the authority order: a flag beats
    an environment beats a clock, and an unparsable date is refused no matter
    which of them said it, because a render for the wrong day publishes under
    the wrong name.
    """
    try:
        stated = None
        if args.day:
            stated = args.day
            return date.fromisoformat(args.day)
        if os.environ.get(FOR_DAY_ENV, ""):
            stated = os.environ[FOR_DAY_ENV]
            return date.fromisoformat(stated)
        return datetime.now(location.zone).date()
    except ValueError:
        # The value is named wherever it came from: a bad export reads exactly
        # like a bad flag, because both are a date somebody wrote down.
        raise UsageError(f"--day wants an ISO date such as 2026-03-08, got {stated!r}") from None


def _place(args: argparse.Namespace) -> Location:
    """The place the hourly refresh asks about, from the environment.

    The flags the nightly is told its place with are not read here: a refresh
    runs from a schedule beside the nightly, not through the claim, and the
    variables are the ones the render pod's Secret already carries. A coordinate
    the environment does not hold is a configuration to fix, and named as one:
    a bare `float()` or `ZoneInfo` failure reaches the log as a Python detail.
    """
    timezone = os.environ.get(PLACE_TIMEZONE_ENV, "").strip()
    latitude = os.environ.get(PLACE_LATITUDE_ENV, "").strip()
    longitude = os.environ.get(PLACE_LONGITUDE_ENV, "").strip()
    if not (timezone and latitude and longitude):
        raise ConfigurationError(
            "no place: the hourly refresh reads it from "
            f"{PLACE_TIMEZONE_ENV}, {PLACE_LATITUDE_ENV} and {PLACE_LONGITUDE_ENV}, "
            "and one of the three is not set"
        )
    try:
        return Location(
            name=args.location,
            latitude=float(latitude),
            longitude=float(longitude),
            timezone=timezone,
        )
    except ValueError as problem:
        raise ConfigurationError(
            f"the place the hourly refresh reads from the environment is not a place: {problem}"
        ) from None


def _weather_providers(args: argparse.Namespace, fetcher: HttpFetcher) -> list[WeatherProvider]:
    """The sky the run asks about, wired the same way on the nightly and the refresh.

    Home Assistant is the named fallback where an instance already runs one;
    this host has no credentials for it, so both paths ask Open-Meteo alone
    rather than pretending to have a second opinion. `--weather` replaces the
    question entirely, which is the only way to draw a season outside the
    92-days-back / 16-days-ahead window.
    """
    if args.weather:
        return [
            FixedWeatherProvider(
                args.weather, temperature_high_c=args.high, temperature_low_c=args.low
            )
        ]
    return [OpenMeteoWeatherProvider(fetcher)]


def _refresh_weather(args: argparse.Namespace, output_dir: Path) -> int:
    """The run `main` reports on for the hourly weather refresh.

    The whole path is a fetch, a composite, a dither and three renames: no
    renderer is constructed, no card is claimed, and no weight file is read,
    because the picture on the volume already arrived and the refresh only
    replaces the card over it.
    """
    location = _place(args)
    day = _resolve_day(args, location)
    font = _overlay_font(args)
    if font is None:
        raise ConfigurationError(
            "no forecast plate: the hourly refresh exists to refresh the weather "
            "card, and the card is drawn only when --draw-forecast-plate is given "
            f"and {PANEL_FONT_ENV} is set; a refresh without the plate would "
            "replace the weather variant with a copy of the base render"
        )
    payloads = PayloadLog()
    outcome = refresh_weather_card(
        day,
        location,
        weather_providers=_weather_providers(args, RecordingFetcher(UrllibFetcher(), payloads)),
        output_dir=output_dir,
        overlay_font=font,
        payloads=payloads,
    )
    return _report_refresh(outcome)


def _report_refresh(outcome: WeatherRefreshed | WeatherRefreshSkipped) -> int:
    if isinstance(outcome, WeatherRefreshSkipped):
        print(f"weather refresh for {outcome.for_day} changed nothing: {outcome.reason}")
        return 0
    print(
        f"weather refresh for {outcome.for_day}: replaced {outcome.weather_path} and "
        f"{outcome.device_path}, and wrote the record {outcome.record_path}"
    )
    return 0


def _model_endpoint() -> tuple[str, str | None] | None:
    """Where to ask a model, and with what key — or None when nothing is configured.

    One reader for both stages that need a model, so "is a model available?" has
    exactly one answer in this file. The key is read here, at call time, never at
    import, so importing the pipeline does not require a credential.
    """
    key = os.environ.get(GATEWAY_KEY_ENV)
    endpoint = os.environ.get(RESEARCH_ENDPOINT_ENV, DEFAULT_GATEWAY_ENDPOINT if key else "")
    if not endpoint:
        return None
    return endpoint, key


def _researcher(output_dir: Path) -> OccasionResearcher | None:
    """The occasion researcher, or None when nothing was configured to ask.

    Optional by design: a panel that names the day plainly is honest, and only
    the props need a model.

    The cache sits beside the panels because the model and the image renderer
    want the same GPU: research once, then every later render of that day draws
    on the cached line without waking a second tenant onto the card.
    """
    configured = _model_endpoint()
    if configured is None:
        return None
    endpoint, key = configured
    return OccasionResearcher(
        endpoint=endpoint,
        api_key=key,
        model=os.environ.get(RESEARCH_MODEL_ENV, "gemma-4-26b-a4b"),
        cache_path=output_dir / "research-cache.json",
        # The wake budget is named on the constant in `gateway.py`, where the bound is
        # enforced, and what it costs the night is added there too: `render_budget.py`
        # sums the calls a gather may make — one brief plus `BRIEF_OCCASIONS` research
        # calls at this timeout — into the render pod's deadline, publishes the sum for
        # nix to render, and the chart refuses a deadline under it.
        timeout=MODEL_CALL_TIMEOUT_SECONDS,
    )


def _generator(output_dir: Path) -> ActivityGenerator | None:
    """The activity inventor, or None when no model is configured to ask.

    Without it the panel falls back to `table_scene`, which is a rotation of a
    few dozen ideas rather than an invention. That is a deliberate degradation: a
    panel with a recycled pose is worse than one with a plain one, but it is not
    a day with no panel.
    """
    configured = _model_endpoint()
    if configured is None:
        return None
    endpoint, key = configured
    return ActivityGenerator(
        endpoint=endpoint,
        api_key=key,
        model=os.environ.get(RESEARCH_MODEL_ENV, "gemma-4-26b-a4b"),
        history_path=output_dir / "activity-history.json",
        cache_path=output_dir / "activity-cache.json",
        # Same wake path, same reasoning: the brief may be the call that
        # pays the cold start when the research cache answered without one.
        timeout=MODEL_CALL_TIMEOUT_SECONDS,
    )


def _calendar_feeds() -> tuple[tuple[str, str], ...]:
    """`label=url,label=url` from the environment, or empty when it is unset.

    A malformed pair is reported by its position alone, because the pair is the
    credential-shaped thing: a bare feed address is exactly what this shape
    rejects, and it is the one thing the message must not repeat.
    """
    raw = os.environ.get(CALENDAR_FEEDS_ENV, "")
    feeds = []
    for position, pair in enumerate(raw.split(","), start=1):
        if not pair.strip():
            continue
        label, separator, url = pair.partition("=")
        if not separator or not url.strip():
            raise ConfigurationError(
                f"{CALENDAR_FEEDS_ENV} pair {position} is not one label=url pair; "
                "what it holds is not repeated here, because a feed url is a credential"
            )
        feeds.append((label.strip(), url.strip()))
    return tuple(feeds)


def _nightly_collaborators(
    args: argparse.Namespace, feeds: tuple[tuple[str, str], ...], report_address: str
) -> dict[str, object]:
    # The labels are what the provenance sidecar names each payload by: the
    # addresses they stand for are credentials, and the sidecar is published.
    payloads = PayloadLog({url: label for label, url in feeds})
    fetcher = CachingFetcher(RecordingFetcher(UrllibFetcher(), payloads))
    renderer: Renderer = (
        FakeRenderer()
        if args.renderer == "fake"
        else SdCliRenderer(
            args.sd_cli_binary,
            SdCliSettings(
                _weights_directory(args),
                report_address=report_address,
                gpu_device=args.render_gpu,
                ref_image_args=args.ref_image_args,
            ),
        )
    )
    return {
        "weather_providers": _weather_providers(args, fetcher),
        "calendar_provider": MultiFeedCalendarProvider(fetcher, feeds),
        "renderer": renderer,
        "payloads": payloads,
    }


def _weights_directory(args: argparse.Namespace) -> str:
    """Where the weight files are: the flag, or the environment nix exports.

    No default of this program's own. The directory is the mount point of the
    weights volume, and the storage declaration that creates it is the source of
    the path; a default here would be a second answer, and the render would keep
    reading the directory a moved volume left behind.
    """
    directory = args.model_directory or os.environ.get(MODEL_DIRECTORY_ENV, "")
    if not directory.strip():
        raise ConfigurationError(
            f"no weights directory: --model-directory is not given and {MODEL_DIRECTORY_ENV} is "
            "not set; the storage declaration that mounts the weights volume names the "
            "directory, and the pipeline wrapper exports it"
        )
    return directory


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="forecats-pipeline",
        description="Gather today, draw it, publish it, or say why not.",
    )
    parser.add_argument(
        "--day",
        help=(
            f"ISO date to render; when neither it nor {FOR_DAY_ENV} is set, today "
            "where --timezone says"
        ),
    )
    parser.add_argument("--location", default="home")
    parser.add_argument(
        "--timezone",
        help=(
            "the place's zone; required on the nightly path, which the hourly "
            "weather refresh reads from the environment instead"
        ),
    )
    parser.add_argument(
        "--latitude",
        type=float,
        help=(
            "the place's latitude; required on the nightly path, read from "
            f"{PLACE_LATITUDE_ENV} by the hourly refresh"
        ),
    )
    parser.add_argument(
        "--longitude",
        type=float,
        help=(
            "the place's longitude; required on the nightly path, read from "
            f"{PLACE_LONGITUDE_ENV} by the hourly refresh"
        ),
    )
    parser.add_argument(
        "--refresh-weather",
        action="store_true",
        help=(
            "refresh the published day's weather card instead of drawing the day: "
            "fetch the sky, composite and dither it onto the base render already "
            "on the volume, and replace the weather variant, the device file and "
            "the weather record beside them. The place is read from "
            f"{PLACE_TIMEZONE_ENV}, {PLACE_LATITUDE_ENV} and {PLACE_LONGITUDE_ENV}"
        ),
    )
    parser.add_argument("--output-dir", required=True)
    parser.add_argument(
        "--household-file",
        default="src/forecats-pipeline/household.yaml",
        help="YAML naming the pets, their appearances, and the rules that keep them apart",
    )
    parser.add_argument(
        "--draw-forecast-plate",
        action="store_true",
        help=(
            "draw the forecast box with Pillow; nothing else puts numbers in "
            "the picture, and they are not part of the drawing either"
        ),
    )
    parser.add_argument("--renderer", choices=("fake", "sd-cli"), default="fake")
    # The reference channel's shape, verbatim into the CLI's --ref-image-args.
    # Empty keeps the model definition's preset. The environment carries it
    # rather than the flag because the flag's default is the deployment's
    # decision — the values file owns it the way it owns the scene model.
    parser.add_argument(
        "--ref-image-args",
        default=os.environ.get(REF_IMAGE_ARGS_ENV, ""),
        help="key-value args for how the reference photos are processed; empty = the model's preset",
    )
    parser.add_argument(
        "--render-gpu",
        help=(
            "pin the render to this card number; leave it unset to inherit the card this "
            "process was given, which is what a GPU pod is pinned by"
        ),
    )
    parser.add_argument(
        "--weather",
        choices=tuple(condition.value for condition in WeatherCondition),
        help="draw this sky instead of asking Open-Meteo, for days outside its window",
    )
    parser.add_argument("--high", type=float, help="override the high temperature --weather implies")
    parser.add_argument("--low", type=float, help="override the low temperature --weather implies")
    parser.add_argument(
        "--lookahead-days",
        type=int,
        default=5,
        help="how far ahead to look for an occasion, so the panel can prepare for it; 0 turns it off",
    )
    parser.add_argument(
        "--model-directory",
        help=(
            "read the weight files from this directory; the default is what "
            f"{MODEL_DIRECTORY_ENV} holds, which the render host exports from the storage "
            "declaration that mounts the weights volume"
        ),
    )
    parser.add_argument(
        "--sd-cli-binary",
        default="sd-cli",
        help=(
            "the diffusion CLI to run; the package closure carries none, so the "
            "render host supplies one — named here, or first on PATH"
        ),
    )
    return parser.parse_args(argv)
