"""The chain end to end: one run publishes, the next one for the date does not.

The weather provider is a stub and the renderer is the fake; the calendar is
the real ICS provider over the real fixture. No test in this file needs a GPU,
a network route, or a credential.
"""

import errno
import json
import os
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import replace
from datetime import timedelta
from io import BytesIO
from pathlib import Path

import day_context
import forecats_pipeline
import pytest
from conftest import (
    DAY,
    DAY_ICS,
    EINK_ROOT,
    FEED_URL,
    MORNING,
    REPORT_INBOX,
    StubFeed,
    StubWeatherProvider,
    gradient_png,
    two_pets,
)
from day_context import (
    CalendarDay,
    CalendarEvent,
    FailureKind,
    Fetched,
    Location,
    ProviderFailure,
    WeatherCondition,
    WeatherDay,
)
from day_context.http_transport import TransportError
from forecats_pipeline import pipeline, publish_stage, render_stage
from forecats_pipeline.calendar_feeds import MultiFeedCalendarProvider
from forecats_pipeline.contracts import (
    BANNER,
    PANEL,
    RENDITIONS,
    Household,
    PipelineRefusal,
)
from forecats_pipeline.day_context_stage import PayloadLog, RecordingFetcher
from forecats_pipeline.contracts import Published, Scene
from forecats_pipeline.pipeline import (
    CALENDAR_FEEDS_ENV,
    FOR_DAY_ENV,
    PLACE_LATITUDE_ENV,
    PLACE_LONGITUDE_ENV,
    PLACE_TIMEZONE_ENV,
    PANEL_FONT_ENV,
    RESEARCH_ENDPOINT_ENV,
    PlaceholderDayRefusal,
    RetryableDayRefusal,
    Skipped,
    WeatherRefreshed,
    WeatherRefreshSkipped,
    main,
    refresh_weather_card,
    run_nightly,
)
from forecats_pipeline.publish_stage import (
    FRESHNESS_NAME,
    GALLERY_NAME,
    banner_name,
    device_file_name,
    panel_name,
    prompt_name,
    provenance_name,
    read_gallery,
    thumb_name,
    weather_name,
    weather_record_name,
)
from forecats_pipeline.render_stage import (
    MODEL_DIRECTORY_ENV,
    REPORT_ADDRESS_ENV,
    FakeRenderer,
    SdCliRenderer,
    SdCliSettings,
    TerminalRenderRefusal,
)
from PIL import Image

from image_processing import SPECTRA6, recolor_image

# The three source trees, as the interpreter running the suite found them: the
# subprocess tests below start the entry point the way the package's wrapper does,
# and the package imports the Spectra6 pass by name.
SOURCE_ROOTS = os.pathsep.join(
    [str(Path(module.__file__).parent.parent) for module in (day_context, forecats_pipeline)]
    + [EINK_ROOT]
)

# A stand-in for the diffusion CLI: it records what it was asked for and writes
# the picture it was promised. `sys.executable` rather than `/bin/sh` because a
# shebang has to name an interpreter that exists wherever the suite runs. It draws
# at the `-W` and `-H` it was handed instead of copying one fixed file off disk: the
# publish step reads the pixels of what a render left behind and refuses a rendition
# whose bytes are another shape than the render was told to draw, so a fake that
# ignored its own arguments is a CLI the nightly rightly refuses to publish.
#
# One line of JSON per invocation, appended: a nightly runs the CLI once per
# rendition, and a log the second call overwrote would hide the first.
FAKE_CLI = '''#!{interpreter}
import json, os, pathlib, sys
from io import BytesIO

from PIL import Image

argv = sys.argv[1:]
shape = (int(argv[argv.index("-W") + 1]), int(argv[argv.index("-H") + 1]))
buffer = BytesIO()
Image.linear_gradient("L").resize(shape).convert("RGB").save(buffer, format="PNG")
pathlib.Path(argv[argv.index("-o") + 1]).write_bytes(buffer.getvalue())
with open(os.environ["FAKE_CLI_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps({{
        "argv": argv,
        "cuda_visible_devices": os.environ.get("CUDA_VISIBLE_DEVICES"),
        "nvidia_visible_devices": os.environ.get("NVIDIA_VISIBLE_DEVICES"),
    }}) + "\\n")
'''

# Read by the pipeline from its environment, and absent from a render pod: no
# model to ask, no key, no SSH agent whose socket a stray `ssh` could find.
POD_REMOVED_ENV = (
    "LITELLM_API_KEY",
    "FORECATS_RESEARCH_ENDPOINT",
    "SSH_AUTH_SOCK",
    "SSH_CONNECTION",
    "SSH_KEY_PATH",
    "GIT_SSH_COMMAND",
)

# The label the one feed of `collaborators()` is configured under, and so the
# name its payload is published under.
FEED_LABEL = "day feed"


def collaborators() -> dict:
    log = PayloadLog({FEED_URL: FEED_LABEL})
    feed = RecordingFetcher(StubFeed(text=DAY_ICS.read_text(encoding="utf-8")), log)
    sky = StubWeatherProvider("open-meteo", _rain())
    return {
        "weather_providers": [sky],
        "calendar_provider": MultiFeedCalendarProvider(feed, ((FEED_LABEL, FEED_URL),)),
        "renderer": FakeRenderer(weights=("/refs/model.gguf",)),
        "payloads": log,
        "household": two_pets(),
    }


def _rain() -> Fetched[WeatherDay]:
    return Fetched(
        value=WeatherDay(
            day=DAY,
            condition=WeatherCondition.RAIN,
            temperature_min_c=1.0,
            temperature_max_c=7.5,
            current_temperature_c=5.0,
            current_condition=WeatherCondition.RAIN,
            precipitation_mm=12.0,
            precipitation_probability_pct=90,
        ),
        source="open-meteo",
        fetched_at=MORNING,
    )


def place() -> Location:
    return Location("New York", 40.7128, -74.006, "America/New_York")


class SelectiveRenderer:
    """A `Renderer` that refuses the renditions it was told to and draws the rest.

    `refuses` come back as a plain refusal — a cause the night's second attempt could
    answer differently — and `terminal_refuses` as one that says a redraw would change
    nothing, which is the only kind a placeholder is drawn for.
    """

    name = "selective"

    def __init__(
        self,
        refuses: Sequence[str] = (),
        terminal_refuses: Sequence[str] = (),
    ) -> None:
        self._refuses = set(refuses)
        self._terminal = set(terminal_refuses)
        self._draws = FakeRenderer(weights=("/refs/model.gguf",))

    def render(self, caption, *, rendition, seed, reference_photos, destination):
        if rendition.name in self._refuses:
            return PipelineRefusal(stage="render", reason=f"{rendition.name}: the card went away")
        if rendition.name in self._terminal:
            return TerminalRenderRefusal(
                stage="render", reason=f"{rendition.name}: no diffusion CLI on this host"
            )
        return self._draws.render(
            caption,
            rendition=rendition,
            seed=seed,
            reference_photos=reference_photos,
            destination=destination,
        )


class WrongShapePanelRenderer:
    """A `Renderer` whose panel bytes are another shape than the `Rendered` claims.

    `Rendered.width_px` echoes what the CLI was handed and never what it wrote, so a
    child that exits 0 having drawn something else is met at the publish — the way the
    entry point builds the renderer is what a test of that refusal has to reach.
    """

    name = "wrong-shape-panel"

    def __init__(self) -> None:
        self._draws = FakeRenderer(weights=("/refs/model.gguf",))

    def render(self, caption, *, rendition, seed, reference_photos, destination):
        drawn = self._draws.render(
            caption,
            rendition=rendition,
            seed=seed,
            reference_photos=reference_photos,
            destination=destination,
        )
        if rendition.name == PANEL.name:
            destination.write_bytes(gradient_png(64, 64))
        return drawn


class FourEventCalendar:
    """A `CalendarProvider` for a date busier than a prompt can hold.

    Two birthdays, a festival and a vet slot is what a family feed, a festival
    feed and a holiday feed return for one ordinary date.
    """

    name = "four-events"

    def __init__(self, summaries: Sequence[str]) -> None:
        self._summaries = tuple(summaries)

    def fetch_schedule(self, location: Location, day):
        events = tuple(
            CalendarEvent(
                summary=summary,
                starts_at=MORNING + timedelta(hours=offset),
                ends_at=MORNING + timedelta(hours=offset + 1),
            )
            for offset, summary in enumerate(self._summaries)
        )
        return Fetched(
            value=CalendarDay(day=day, timezone=location.timezone, events=events),
            source=self.name,
            fetched_at=MORNING,
        )


class RecordingResearcher:
    """An `OccasionResearcher` double that answers, and remembers what it was shown."""

    name = "occasion-research"

    def __init__(self, described: str = "paper lanterns, marigold garlands") -> None:
        self._described = described
        self.asked: list[str] = []

    def research(self, occasion, for_day):
        self.asked.append(occasion.title)
        return replace(occasion, described_as=self._described)


def image_size(path: Path) -> tuple[int, int]:
    """The shape a published file actually is, read off its own header."""
    with Image.open(path) as image:
        return image.size


def nightly_argv(output_dir: Path, day: str = DAY.isoformat()) -> list[str]:
    """The entry point's arguments for a run meant to stop before it renders."""
    return [
        "--day",
        day,
        "--timezone",
        "America/New_York",
        "--latitude",
        "40.7128",
        "--longitude",
        "-74.006",
        "--output-dir",
        str(output_dir),
    ]


# A feed address is a credential, so these two constants are what the refusal
# tests below are really about: nothing carrying the token may be printed.
PRIVATE_FEED_URL = "https://caldav.example.invalid/e/token-abc123/basic.ics"
FEED_TOKEN = "token-abc123"  # pragma: allowlist secret


def run(output_dir: Path, **over):
    parts = {"report_address": REPORT_INBOX, **collaborators(), **over}
    return run_nightly(DAY, place(), published_at=MORNING, output_dir=output_dir, **parts)


# A diffusion CLI that dies the way a render dies when the card is out of memory: it
# logs the cause and exits non-zero without writing the picture.
FAILING_CLI = """#!{interpreter}
import sys

print("ggml_cuda_init: CUDA out of memory on device 1", file=sys.stderr)
sys.exit(139)
"""

# A diffusion CLI that exits 0 having drawn the banner at a shape nobody handed it: the
# build that rounds to a latent grid, at the one rendition whose wrong bytes leave the
# day's own name free. The panel keeps the shape it was asked for, so the refusal the
# publish reaches is the banner's alone.
WRONG_SHAPE_BANNER_CLI = """#!{interpreter}
import pathlib
import sys
from io import BytesIO

from PIL import Image

argv = sys.argv[1:]
shape = (int(argv[argv.index("-W") + 1]), int(argv[argv.index("-H") + 1]))
if shape == (1536, 512):
    shape = (64, 64)
buffer = BytesIO()
Image.linear_gradient("L").resize(shape).convert("RGB").save(buffer, format="PNG")
pathlib.Path(argv[argv.index("-o") + 1]).write_bytes(buffer.getvalue())
"""

# The same build met on the panel instead: the day's own bytes, drawn at a shape nobody
# handed it, exiting 0. The publish is the only stage that sees it, and the refusal it
# answers with is the day's.
WRONG_SHAPE_PANEL_CLI = """#!{interpreter}
import pathlib
import sys
from io import BytesIO

from PIL import Image

argv = sys.argv[1:]
shape = (int(argv[argv.index("-W") + 1]), int(argv[argv.index("-H") + 1]))
if shape == (800, 480):
    shape = (64, 64)
buffer = BytesIO()
Image.linear_gradient("L").resize(shape).convert("RGB").save(buffer, format="PNG")
pathlib.Path(argv[argv.index("-o") + 1]).write_bytes(buffer.getvalue())
"""


def real_cli(tmp_path: Path, script: str | None) -> tuple[SdCliRenderer, Household]:
    """The real renderer, the files it reads created on disk, and a CLI that may be absent.

    The weight files and the reference photo exist because the renderer refuses an
    absent input before it spawns anything, and what these tests are about is what the
    child answers. `script=None` is the CLI the host does not hold.
    """
    host = tmp_path / "host"
    binary = host / "bin" / "sd-cli"
    binary.parent.mkdir(parents=True)
    if script is not None:
        binary.write_text(script.format(interpreter=sys.executable), encoding="utf-8")
        binary.chmod(0o755)
    settings = SdCliSettings(host / "weights", report_address=REPORT_INBOX, gpu_device="1")
    (host / "weights").mkdir()
    for name in settings.files:
        Path(name).write_bytes(b"the bytes of a weight")
    photo = host / "photos" / "milo.jpg"
    photo.parent.mkdir(parents=True)
    photo.write_bytes(b"\xff\xd8\xff\xe0")
    pet = replace(two_pets().pets[0], reference_photo=photo)
    return SdCliRenderer(str(binary), settings), replace(two_pets(), pets=(pet,))


def household_file(tmp_path: Path) -> Path:
    path = tmp_path / "household.yaml"
    path.write_text(
        "pets:\n  - name: Milo\n    reference_photo: /refs/milo.jpg\n"
        "    visual_description: a ginger tabby\n",
        encoding="utf-8",
    )
    return path


def run_entry_point(tmp_path: Path, monkeypatch, capsys, feeds: str) -> None:
    """One nightly through the entry point, or the line it refused with.

    Nothing here reaches the host: the feeds are `file:` URLs, the sky is
    `--weather`, and the model endpoint the developer's shell may have set is
    removed, as it is on a render pod.
    """
    monkeypatch.setenv(CALENDAR_FEEDS_ENV, feeds)
    monkeypatch.setenv(REPORT_ADDRESS_ENV, REPORT_INBOX)
    for name in POD_REMOVED_ENV:
        monkeypatch.delenv(name, raising=False)

    exit_code = main(
        nightly_argv(tmp_path / "panels")
        + ["--household-file", str(household_file(tmp_path)), "--weather", "rain"]
    )
    printed = capsys.readouterr().out
    assert exit_code == 0, printed


def sidecar(tmp_path: Path) -> dict:
    path = tmp_path / "panels" / provenance_name(DAY)
    return json.loads(path.read_text(encoding="utf-8"))


def one_event_ics(summary: str) -> str:
    """A calendar holding one all-day event, so two feeds' bodies differ."""
    return (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//x//x//EN\r\n"
        "BEGIN:VEVENT\r\n"
        f"UID:{summary.replace(' ', '-').lower()}@x\r\n"
        "DTSTART;VALUE=DATE:20260308\r\n"
        f"SUMMARY:{summary}\r\n"
        "END:VEVENT\r\nEND:VCALENDAR\r\n"
    )


def test_one_run_publishes_the_panel_the_sidecar_and_the_freshness_file(tmp_path: Path):
    published = run(tmp_path)

    assert (tmp_path / panel_name(DAY)).is_file()
    assert published.provenance_path.endswith(".provenance.json")
    assert Path(published.provenance_path).is_file()
    assert (tmp_path / FRESHNESS_NAME).is_file()


def test_one_run_publishes_the_banner_and_the_thumbnail_and_indexes_the_day(tmp_path: Path):
    run(tmp_path)

    for name in (banner_name(DAY), thumb_name(DAY), prompt_name(DAY), GALLERY_NAME):
        assert (tmp_path / name).is_file(), name

    entry = read_gallery(tmp_path)["days"][0]
    assert entry["day"] == DAY.isoformat()
    assert entry["variants"]["banner"] == banner_name(DAY)
    assert entry["prompt"] == prompt_name(DAY)


def test_one_run_draws_the_panel_and_the_banner_and_no_square(tmp_path: Path):
    """The night's whole output, at the shapes the two surfaces have.

    The 1024x1024 square is not deprecated but gone, so the assertion that matters
    is the negative one: nothing this run published is square, and the tile is the
    panel's 5:3 rather than a second drawing.
    """
    run(tmp_path)

    assert image_size(tmp_path / panel_name(DAY)) == (800, 480)
    assert image_size(tmp_path / banner_name(DAY)) == (1536, 512)
    assert image_size(tmp_path / thumb_name(DAY)) == (512, 307)
    assert [path.name for path in tmp_path.glob("*.png") if image_size(path) == (1024, 1024)] == []


def test_a_banner_that_refused_for_a_cause_a_retry_cannot_change_is_a_placeholder(
    tmp_path: Path,
):
    """One drawing down is a day with one drawing, not a day with no files.

    The banner hangs beside the day and the day is the panel, so the banner is the
    rendition a refusal may leave flat: the wall hangs what arrived, the flat band
    says which one did not, and the gallery tile and the device file are still cut
    from the panel's real bytes. Only a cause a second attempt cannot change reaches
    this state; a cause it could change refuses the night instead.
    """
    published = run(tmp_path, renderer=SelectiveRenderer(terminal_refuses=[BANNER.name]))

    assert isinstance(published, Published)
    assert image_size(tmp_path / panel_name(DAY)) == (800, 480)
    assert image_size(tmp_path / banner_name(DAY)) == (1536, 512)
    assert image_size(tmp_path / thumb_name(DAY)) == (512, 307)

    records = json.loads(Path(published.provenance_path).read_text(encoding="utf-8"))["renditions"]
    assert records[BANNER.name]["placeholder"] == f"{BANNER.name}: no diffusion CLI on this host"
    assert records[PANEL.name]["placeholder"] is None
    # The weights are the proof the panel is a drawing and not a second flat file: a
    # placeholder names none, because no render opened them.
    assert records[PANEL.name]["weights"] == ["/refs/model.gguf"]
    assert sorted(read_gallery(tmp_path)["days"][0]["variants"]) == [
        "banner",
        "eink",
        "full",
        "thumb",
    ]
    # The night is a half day in the one artefact the staleness surface reads: the
    # run exited 0, the CronJob succeeded and the timestamp is fresh, so nothing
    # else published from this run says a rendition was never drawn.
    freshness = json.loads((tmp_path / FRESHNESS_NAME).read_text(encoding="utf-8"))
    assert freshness["renditions"][BANNER.name]["placeholder"] is True
    assert freshness["renditions"][PANEL.name]["placeholder"] is False


def test_a_banner_that_refused_for_a_cause_a_retry_could_change_refuses_the_night(
    tmp_path: Path,
):
    """A flat band published for a timeout is a day the retry never gets to redraw.

    The banner is the second of the night's two renders and pays the second cold weight
    load, so it is the rendition the retry was bought for. Refusing the attempt is the
    one outcome that reaches the claimer — the render Job fails and its next attempt
    draws the whole day — where exiting 0 beside a placeholder would have published the
    date and closed the night.
    """
    outcome = run(tmp_path, renderer=SelectiveRenderer(refuses=[BANNER.name]))

    assert isinstance(outcome, RetryableDayRefusal)
    assert outcome.stage == "render"
    assert "the card went away" in outcome.reason
    assert panel_name(DAY) in outcome.reason
    # The panel this run did draw goes back with the refusal: an unwritten date is the
    # only state a later run draws.
    assert list(tmp_path.iterdir()) == []

    assert isinstance(run(tmp_path), Published)
    assert image_size(tmp_path / banner_name(DAY)) == (1536, 512)


def test_a_cli_killed_mid_render_refuses_the_night_for_the_retry(tmp_path: Path):
    """The renderer's own cause, classified — not a double's idea of one.

    A CLI killed by the OOM killer is the failure the retry is priced for, and what is
    under test here is that the refusal `SdCliRenderer` writes is one the pipeline reads
    as worth the second attempt.
    """
    renderer, household = real_cli(tmp_path, FAILING_CLI)

    outcome = run(tmp_path / "panels", renderer=renderer, household=household)

    assert isinstance(outcome, RetryableDayRefusal)
    assert outcome.stage == "render"
    assert "exited 139" in outcome.reason
    assert list((tmp_path / "panels").iterdir()) == []


def test_a_cli_no_host_holds_refuses_the_day_without_spending_the_retry(tmp_path: Path):
    """A diffusion CLI that cannot be run is a host change, and a redraw is not one.

    Both renditions fail the same way, so the day still refuses — but it refuses as a
    placeholder day, the state a banner alone is published in, and the night keeps its
    retry for a cause that could answer differently.
    """
    renderer, household = real_cli(tmp_path, None)

    outcome = run(tmp_path / "panels", renderer=renderer, household=household)

    assert isinstance(outcome, PlaceholderDayRefusal)
    assert outcome.stage == "render"
    assert "could not run" in outcome.reason
    assert list((tmp_path / "panels").iterdir()) == []


def test_a_spawn_that_failed_on_pressure_refuses_the_night_for_the_retry(
    tmp_path: Path, monkeypatch
):
    """A spawn that failed under fd or memory pressure is the retry's own case.

    `posix_spawn` answers `EAGAIN` and `os.pipe` for the capture streams answers `EMFILE`,
    both as a plain `OSError`, and a render pod short of either at the nightly's hour is
    a condition of the attempt and not of the configuration: classified terminal, the day
    would be published as a flat banner under the date and the night would close — the
    one outcome the second attempt was bought to prevent. The CLI on disk is never
    reached, because it is the spawn that fails.
    """

    def fail_to_spawn(argv, *args, **kwargs):
        raise OSError(errno.EAGAIN, "Resource temporarily unavailable")

    monkeypatch.setattr(render_stage.subprocess, "run", fail_to_spawn)
    renderer, household = real_cli(tmp_path, FAILING_CLI)

    outcome = run(tmp_path / "panels", renderer=renderer, household=household)

    assert isinstance(outcome, RetryableDayRefusal)
    assert outcome.stage == "render"
    assert "could not run" in outcome.reason
    assert list((tmp_path / "panels").iterdir()) == []


def test_a_panel_that_refused_refuses_the_day_so_a_later_run_draws_it(tmp_path: Path):
    """A flat panel is published under the day's own name, and that name is the skip.

    The banner arrived and the day is still refused: the panel is the file every
    later run — a nightly, and a backfill of this date too — looks for and stops at,
    so publishing its placeholder would end the day for good while the freshness
    artefact beside it named the renderer of a picture nobody drew. The run that
    cannot draw the panel leaves the date unwritten, and the next one draws it.
    """
    outcome = run(tmp_path, renderer=SelectiveRenderer(refuses=[PANEL.name]))

    assert isinstance(outcome, RetryableDayRefusal)
    assert outcome.stage == "render"
    assert panel_name(DAY) in outcome.reason
    assert list(tmp_path.iterdir()) == []

    assert isinstance(run(tmp_path), Published)
    assert image_size(tmp_path / panel_name(DAY)) == (800, 480)


def test_a_panel_that_refused_for_a_terminal_cause_is_never_published_either(
    tmp_path: Path,
):
    """The placeholder a terminal cause draws is still never a panel.

    A cause a retry cannot change is the kind a placeholder is drawn for, and the panel
    is the one rendition it is not drawn as: publishing it under the day's own name ends
    the day, so the day refuses and the date stays redrawable.
    """
    outcome = run(tmp_path, renderer=SelectiveRenderer(terminal_refuses=[PANEL.name]))

    assert isinstance(outcome, PlaceholderDayRefusal)
    assert outcome.stage == "render"
    assert panel_name(DAY) in outcome.reason
    assert list(tmp_path.iterdir()) == []

    assert isinstance(run(tmp_path), Published)
    assert image_size(tmp_path / panel_name(DAY)) == (800, 480)


@pytest.mark.parametrize(
    ("refuses", "plated"),
    [([], True), ([PANEL.name], False)],
    ids=["the panel was drawn", "the panel refused"],
)
def test_the_weather_card_is_published_beside_the_panel_and_follows_the_drawing(
    tmp_path: Path, monkeypatch, refuses: list[str], plated: bool
):
    """The card is composited onto the base render and published beside it.

    The composite is a separate file: the panel keeps the render's own bytes, the
    card rides beside it as the weather variant, and the device file is the dither
    of the composite. The day whose panel was not drawn is refused before the card
    is reached, so nothing published about that day claims a render happened.
    """
    asked_for: list[Path] = []
    card_bytes = gradient_png(800, 480)

    def card(panel, weather, *, font_path=None):
        asked_for.append(panel)
        return card_bytes

    monkeypatch.setattr("forecats_pipeline.pipeline.overlay_forecast", card)

    outcome = run(
        tmp_path,
        renderer=SelectiveRenderer(refuses=refuses),
        overlay_font=Path("/nix/store/x-dejavu-fonts/share/fonts/truetype/DejaVuSans-Bold.ttf"),
    )

    published = tmp_path / panel_name(DAY)
    if plated:
        assert isinstance(outcome, Published)
        assert (tmp_path / weather_name(DAY)).read_bytes() == card_bytes
        # The composite is derived from the base render, never written over it: the
        # panel keeps the render's bytes and the device file is the composite dithered.
        assert published.read_bytes() != card_bytes
        with Image.open(BytesIO(card_bytes)) as composite:
            expected = recolor_image(composite, SPECTRA6).tobytes()
        with Image.open(tmp_path / device_file_name(DAY)) as device:
            assert device.convert("RGB").tobytes() == expected
        assert "weather" in read_gallery(tmp_path)["days"][0]["variants"]
    else:
        assert isinstance(outcome, PipelineRefusal)
        assert asked_for == []
        assert list(tmp_path.iterdir()) == []


def test_a_day_whose_every_rendition_refused_publishes_nothing(tmp_path: Path):
    """Two placeholders is not a day: it is a day the next run cannot redraw.

    The panel is the file a second run looks for and skips on, so a published flat
    colour is permanent. Refusing instead leaves the date unwritten and the nightly
    free to draw it on the next attempt.
    """
    outcome = run(tmp_path, renderer=SelectiveRenderer(terminal_refuses=[r.name for r in RENDITIONS]))

    assert isinstance(outcome, PipelineRefusal)
    assert outcome.stage == "render"
    assert list(tmp_path.iterdir()) == []


def test_a_banner_of_a_shape_the_render_was_not_asked_for_refuses_the_night(tmp_path: Path):
    """The publish's refusal is the night's refusal, and the refused bytes leave with it.

    A CLI that exits 0 having drawn the banner at 64x64 is a fact about the build the
    render ran under, and the publish is the only stage that can see it: `Rendered`
    echoes the `-W` and `-H` the CLI was handed, and `gallery.json` is rebuilt from the
    files on the volume, so a band of the wrong shape is listed exactly like a band of
    the right one. What is pinned here is the seam between the two stages — that the
    run hands the publish's refusal back as its own, which is what `main` turns into a
    non-zero exit and the line naming the stage, and that the bytes the publish refused
    are taken back on the way out.

    The second half is the half only this level can assert. A refused banner left under
    its scratch name is a half-day no artefact names, and the panel that did arrive,
    left beside it, is the file a later run for the date finds and skips on. The date is
    left unwritten, so a later run whose CLI drew the shape it was handed publishes it.
    """
    renderer, household = real_cli(tmp_path, WRONG_SHAPE_BANNER_CLI)
    panels = tmp_path / "panels"

    outcome = run(panels, renderer=renderer, household=household)

    assert isinstance(outcome, PipelineRefusal)
    assert outcome.stage == "publish"
    banner_scratch = panels / f"render-{DAY.isoformat()}-{BANNER.name}.png"
    panel_scratch = panels / f"render-{DAY.isoformat()}-{PANEL.name}.png"
    assert banner_scratch.name in outcome.reason
    assert "decodes to 64x64" in outcome.reason
    assert not banner_scratch.is_file()
    assert not panel_scratch.is_file()
    assert list(panels.iterdir()) == []

    assert isinstance(run(panels), Published)
    assert image_size(panels / panel_name(DAY)) == (800, 480)


def test_a_panel_of_a_shape_it_was_not_asked_for_refuses_the_night_and_its_scratch(tmp_path):
    """The panel's own bytes refuse the day as data, and the run's bytes leave with the refusal.

    The banner's wrong shape was already a refusal; the panel's raised, walked past the
    discard below the publish call, and left both renditions under their scratch names on
    the served volume. Refused, the date is left as unwritten as a day whose child never
    started, and a later run whose CLI drew the shape it was handed publishes it.
    """
    renderer, household = real_cli(tmp_path, WRONG_SHAPE_PANEL_CLI)
    panels = tmp_path / "panels"

    outcome = run(panels, renderer=renderer, household=household)

    assert isinstance(outcome, PipelineRefusal)
    assert outcome.stage == "publish"
    assert "decodes to 64x64" in outcome.reason
    assert list(panels.iterdir()) == []

    assert isinstance(run(panels), Published)
    assert image_size(panels / panel_name(DAY)) == (800, 480)


def test_the_entry_point_reports_a_panel_byte_refusal_at_publish(tmp_path, monkeypatch, capsys):
    """The one line a nightly leaves names the stage that refused, which is not this program.

    A panel whose bytes are another picture than the render was told to draw is a host
    and build condition the publish models and words for an operator; raised, it reached
    the catch-all and was reported as an unhandled `ValueError` at `stage=pipeline`, the
    label reserved for a bug here.
    """
    monkeypatch.setattr(pipeline, "FakeRenderer", WrongShapePanelRenderer)
    monkeypatch.setenv(CALENDAR_FEEDS_ENV, f"home={DAY_ICS.as_uri()}")
    monkeypatch.setenv(REPORT_ADDRESS_ENV, REPORT_INBOX)
    for name in POD_REMOVED_ENV:
        monkeypatch.delenv(name, raising=False)

    exit_code = main(
        nightly_argv(tmp_path / "panels")
        + ["--household-file", str(household_file(tmp_path)), "--weather", "rain"]
    )

    printed = capsys.readouterr().out
    assert exit_code == 1
    assert "refused at publish:" in printed
    assert "unhandled" not in printed
    assert list((tmp_path / "panels").iterdir()) == []


def test_the_published_prompt_names_no_path_and_no_address(tmp_path: Path):
    """The caption is published; the paths the render read and the inbox are not.

    The real caption is long and quotes the household file, so this is the curation
    rule run against the words the pipeline actually sends rather than against a
    fixture written to pass it.
    """
    run(tmp_path)

    published = (tmp_path / prompt_name(DAY)).read_text(encoding="utf-8")

    assert REPORT_INBOX not in published
    assert "@" not in published
    for photo in ("/refs/milo.jpg", "/refs/mochi.jpg"):
        assert photo not in published
    assert "BEGIN:VCALENDAR" not in published


def test_the_sidecar_records_the_feed_that_was_read(tmp_path: Path):
    published = run(tmp_path)

    record = Path(published.provenance_path).read_text(encoding="utf-8")
    assert "BEGIN:VCALENDAR" in record
    assert "open-meteo" in record


def test_the_sidecar_records_the_style_the_day_was_drawn_in(tmp_path: Path):
    """A panel is explainable only if the style it was drawn in is written down.

    The seed and the style are read back out of one published file and checked
    against each other: both are answers the date gave, so a re-render of the date
    reproduces the pair, which is what makes the sidecar a record of the panel
    beside it rather than of some other run.
    """
    published = run(tmp_path)

    record = json.loads(Path(published.provenance_path).read_text(encoding="utf-8"))
    styles = two_pets().art_styles
    seed = record["renditions"][PANEL.name]["seed"]

    assert record["style"] in styles
    assert record["style"] == styles[seed % len(styles)]


# A scene a model invented, so the sidecar has a `model` to name as well as the
# `table-fallback` a run with no generator gives.
INVENTED = Scene(
    activity="an ambush from behind the sofa",
    foreground="two cats and a feather wand",
    background="a sunlit living room",
)


class StubGenerator:
    """An `ActivityGenerator` whose answer was written down before the test ran.

    `None` is what a gateway that refused answers with, and holding the two apart
    is the behaviour the tests below are about.
    """

    def __init__(self, answer: Scene | None) -> None:
        self._answer = answer

    def scene_for(self, context, household, *, upcoming: tuple[str, ...] = ()) -> Scene | None:
        return self._answer


def test_a_fallback_panel_records_why_the_table_answered(tmp_path: Path):
    """The reason outlives the pod that printed it.

    The render pod's stdout is deleted with the pod — the claimer takes the Job and
    its pod as soon as it has read the verdict — so a week of panels that all came
    off the table is read out of the sidecar or not at all.
    """
    run(tmp_path / "panels")

    assert sidecar(tmp_path)["scene"] == {
        "source": "table-fallback",
        "why": "no model is configured",
    }


def test_a_model_that_answered_nothing_is_recorded_as_the_night_it_was(tmp_path: Path):
    """An absent model and a model that failed are different faults to look for.

    One label for both sends whoever reads it hunting a missing key instead of at a
    gateway that was down, which is the whole cost of the missing distinction.
    """
    run(tmp_path / "panels", generator=StubGenerator(None))

    record = sidecar(tmp_path)["scene"]

    assert record["source"] == "table-fallback"
    assert record["why"] == "the model call failed or timed out"


def test_a_scene_a_model_invented_is_recorded_as_one(tmp_path: Path):
    """The sidecar names the model only for the panel the model actually drew."""
    run(tmp_path / "panels", generator=StubGenerator(INVENTED))

    assert sidecar(tmp_path)["scene"] == {"source": "model", "why": None}


def test_the_sidecar_names_a_private_feed_by_its_label_not_its_address(
    tmp_path, monkeypatch, capsys
):
    """The sidecar is served to whoever can see the panel, and the address is the calendar.

    A private feed carries its read token in its path, so a payload published
    under the URL it was fetched from publishes the household's calendar beside
    the picture of a cat.
    """
    feed = tmp_path / "dav" / FEED_TOKEN / "basic.ics"
    feed.parent.mkdir(parents=True)
    feed.write_text(DAY_ICS.read_text(encoding="utf-8"), encoding="utf-8")

    run_entry_point(tmp_path, monkeypatch, capsys, f"family={feed.as_uri()}")

    on_disk = (tmp_path / "panels" / provenance_name(DAY)).read_text(encoding="utf-8")
    assert FEED_TOKEN not in on_disk
    payloads = json.loads(on_disk)["payloads"]
    assert list(payloads) == ["family"]
    assert "BEGIN:VCALENDAR" in payloads["family"]


def test_two_feeds_sharing_a_label_are_published_as_two_payloads(tmp_path, monkeypatch, capsys):
    """Two feeds under one label are two sources; the sidecar holds neither in place of the other."""
    feeds = []
    for name, summary in (("vet", "Vet check"), ("groomer", "Grooming")):
        feed = tmp_path / f"{name}.ics"
        feed.write_text(one_event_ics(summary), encoding="utf-8")
        feeds.append(f"home={feed.as_uri()}")

    run_entry_point(tmp_path, monkeypatch, capsys, ",".join(feeds))

    payloads = sidecar(tmp_path)["payloads"]
    assert sorted(payloads) == ["home", "home#2"]
    published = json.dumps(payloads)
    assert "Vet check" in published
    assert "Grooming" in published


def test_a_day_of_four_occasions_researches_the_two_a_prompt_can_name(tmp_path: Path):
    """The gather's cost is capped, because one research call is a model call.

    `render_budget.py` prices the gather at one scene brief plus two research
    calls — the count `BRIEF_OCCASIONS` slices — and publishes that budget as the
    render pod's deadline. A loop that asked about every event the feeds add
    spends another call on each one and ends with the pod killed mid-rendition,
    identically on the retry, because the occasion count is decided by the
    calendar. What the cap drops is the description only: every occasion still
    reaches the record, and the panel is still about the first of them.
    """
    summaries = ("Milo's birthday", "Mochi's birthday", "Diwali", "Vet check")
    researcher = RecordingResearcher()

    run(tmp_path, calendar_provider=FourEventCalendar(summaries), researcher=researcher)

    assert researcher.asked == ["Milo's birthday", "Mochi's birthday"]

    published = json.loads((tmp_path / prompt_name(DAY)).read_text(encoding="utf-8"))
    assert published["occasion"] == "Milo's birthday"
    assert "Milo's birthday" in published["prompt"]
    assert "paper lanterns" in published["prompt"]
    assert "Diwali" not in published["prompt"]

    record = json.loads((tmp_path / provenance_name(DAY)).read_text(encoding="utf-8"))
    assert [(o["title"], o["described_as"]) for o in record["occasions"]] == [
        ("Milo's birthday", "paper lanterns, marigold garlands"),
        ("Mochi's birthday", "paper lanterns, marigold garlands"),
        ("Diwali", None),
        ("Vet check", None),
    ]


def test_both_model_stages_are_built_at_the_budgets_own_timeout(tmp_path: Path, monkeypatch):
    """The budget prices the calls the pipeline actually builds, not ones it recalls.

    `render_budget.py` sums the gather at `MODEL_CALL_TIMEOUT_SECONDS` per call and
    publishes the total as the render pod's deadline. Either call site going back to
    a literal of its own leaves that sum green and the pod short of the night it was
    sized for, so this moves the constant instead of reading it where it sits: a
    literal stops matching the moved value, and the test goes red at the construction.

    The value is asserted among the arguments and not under the name `timeout`,
    because the parameter is those modules' to rename and the binding is not.
    """
    wake = 412.5
    built: list[dict[str, object]] = []

    def constructed(*args, **kwargs):
        built.append(kwargs)

    monkeypatch.setattr(pipeline, "MODEL_CALL_TIMEOUT_SECONDS", wake)
    monkeypatch.setenv(RESEARCH_ENDPOINT_ENV, "http://gateway.test/v1/chat/completions")
    monkeypatch.setattr(pipeline, "OccasionResearcher", constructed)
    monkeypatch.setattr(pipeline, "ActivityGenerator", constructed)

    pipeline._researcher(tmp_path)
    pipeline._generator(tmp_path)

    assert len(built) == 2
    for call in built:
        assert wake in call.values()


def test_the_second_run_for_the_same_date_skips_and_says_why(tmp_path: Path):
    first = run(tmp_path)
    panel = tmp_path / panel_name(DAY)
    before = panel.read_bytes()

    second = run(tmp_path)

    assert isinstance(second, Skipped)
    assert second.for_day == DAY
    assert "already published" in second.reason
    assert panel.read_bytes() == before
    assert Path(first.provenance_path).is_file()


def test_a_day_with_no_sky_is_refused_and_nothing_is_published(tmp_path: Path):
    outcome = run(
        tmp_path,
        weather_providers=[
            StubWeatherProvider("open-meteo", ProviderFailure("open-meteo", FailureKind.UNREACHABLE, "dns"))
        ],
    )

    assert isinstance(outcome, PipelineRefusal)
    assert outcome.stage == "weather"
    assert list(tmp_path.iterdir()) == []


def test_a_first_run_creates_the_directory_it_publishes_into(tmp_path):
    """The renderer writes into the output directory, so a fresh host must not
    pay for a two-minute render before finding out it does not exist."""
    fresh = tmp_path / "not" / "made" / "yet"

    outcome = run(fresh)

    assert fresh.is_dir()
    assert isinstance(outcome, Published)


def test_a_failure_no_stage_claimed_still_leaves_a_refusal_with_its_cause(
    tmp_path, monkeypatch, capsys
):
    """Nobody reads the nightly's output until the wall has been wrong for a
    week, so the one line it leaves has to hold the reason by itself."""
    household = tmp_path / "household.yaml"
    household.write_text(
        "pets:\n  - name: Milo\n    reference_photo: /refs/milo.jpg\n"
        "    visual_description: ginger tabby\n",
        encoding="utf-8",
    )

    def disk_full(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setenv(CALENDAR_FEEDS_ENV, f"home={FEED_URL}")
    monkeypatch.setenv(REPORT_ADDRESS_ENV, REPORT_INBOX)
    monkeypatch.setattr("forecats_pipeline.pipeline.run_nightly", disk_full)

    exit_code = main(
        [
            "--day",
            DAY.isoformat(),
            "--timezone",
            "America/New_York",
            "--latitude",
            "40.7128",
            "--longitude",
            "-74.006",
            "--output-dir",
            str(tmp_path / "panels"),
            "--household-file",
            str(household),
        ]
    )

    printed = capsys.readouterr().out
    assert exit_code == 1
    assert "refused at pipeline: unhandled OSError: [Errno 28] No space left on device" in printed


def test_a_malformed_feed_is_refused_without_quoting_its_url(tmp_path, monkeypatch, capsys):
    """A bare feed address is what `label=url` rejects, and the address is the secret.

    The nightly leaves one line in a log that outlives the Secret quoting it
    would publish, so the refusal names the variable and points at the pair.
    """
    monkeypatch.setenv(CALENDAR_FEEDS_ENV, PRIVATE_FEED_URL)

    exit_code = main(nightly_argv(tmp_path / "panels"))

    printed = capsys.readouterr().out
    assert exit_code == 1
    assert f"refused at config: {CALENDAR_FEEDS_ENV} pair 1 is not one label=url pair" in printed
    assert FEED_TOKEN not in printed
    assert "unhandled" not in printed


def test_a_malformed_pair_after_a_good_one_is_named_by_its_position(tmp_path, monkeypatch, capsys):
    """Naming which pair failed is not a licence to name the variable's value."""
    monkeypatch.setenv(CALENDAR_FEEDS_ENV, f"home={DAY_ICS.as_uri()},{PRIVATE_FEED_URL}")

    exit_code = main(nightly_argv(tmp_path / "panels"))

    printed = capsys.readouterr().out
    assert exit_code == 1
    assert "pair 2" in printed
    assert FEED_TOKEN not in printed
    assert DAY_ICS.as_uri() not in printed


def test_the_forecast_plate_names_the_font_variable(tmp_path, monkeypatch, capsys):
    """`KeyError: 'FORECATS_PANEL_FONT'` names a Python detail, not the fix.

    The plate is asked for by a flag and the font is a store path nix resolves:
    whoever hits this ran the module by hand, and the line they need names which
    of the two they left out.
    """
    monkeypatch.setenv(CALENDAR_FEEDS_ENV, f"home={DAY_ICS.as_uri()}")
    monkeypatch.setenv(REPORT_ADDRESS_ENV, REPORT_INBOX)
    monkeypatch.delenv(PANEL_FONT_ENV, raising=False)

    exit_code = main(
        nightly_argv(tmp_path / "panels")
        + [
            "--household-file",
            str(household_file(tmp_path)),
            "--weather",
            "rain",
            "--draw-forecast-plate",
        ]
    )

    printed = capsys.readouterr().out
    assert exit_code == 1
    assert "refused at config: no forecast plate" in printed
    assert f"--draw-forecast-plate is given and {PANEL_FONT_ENV} is not set" in printed
    assert "KeyError" not in printed
    assert "unhandled" not in printed


def test_a_day_that_is_not_a_date_names_the_flag_instead_of_the_failure(tmp_path, capsys):
    """`Invalid isoformat string` is a message about the code; the typo is in a flag."""
    exit_code = main(nightly_argv(tmp_path / "panels", day="not-a-date"))

    printed = capsys.readouterr().out
    assert exit_code == 1
    assert (
        "refused at usage: --day wants an ISO date such as 2026-03-08, got 'not-a-date'" in printed
    )
    assert "isoformat" not in printed
    assert "unhandled" not in printed


def _argv_without_day(output_dir: Path) -> list[str]:
    """The nightly's arguments, minus the --day the run script does not pass."""
    argv = nightly_argv(output_dir)
    flag = argv.index("--day")
    del argv[flag : flag + 2]
    return argv


def test_the_environment_says_the_day_where_the_flag_does_not(tmp_path, monkeypatch, capsys):
    """The run script exports the day beside the card; the flag still wins.

    A nightly exports today and a backfill exports an earlier date — one code
    path, differing only in what the environment says. The flag keeps authority:
    a --day on the command line is not overridden by a stale environment, and an
    unparsable environment date is refused with the message a bad flag gets,
    because a render for the wrong day publishes under the wrong name.
    """
    monkeypatch.setenv(CALENDAR_FEEDS_ENV, f"home={DAY_ICS.as_uri()}")
    monkeypatch.setenv(REPORT_ADDRESS_ENV, REPORT_INBOX)
    monkeypatch.setenv(FOR_DAY_ENV, "2026-03-08")

    exit_code = main(
        _argv_without_day(tmp_path / "panels")
        + ["--household-file", str(household_file(tmp_path)), "--weather", "rain"]
    )

    assert exit_code == 0, capsys.readouterr().out
    # The environment's day, not the clock's: the panel is published under the
    # name the export said, which is the whole reason the variable travels.
    assert (tmp_path / "panels" / "panel-2026-03-08.png").is_file()


def test_a_stale_environment_loses_to_the_flag(tmp_path, monkeypatch, capsys):
    """A backfill job that inherits yesterday's export must not redraw yesterday.

    The date the environment says is deliberately one the flag does not: a test
    where both agree cannot tell the authority order from a coincidence.
    """
    monkeypatch.setenv(CALENDAR_FEEDS_ENV, f"home={DAY_ICS.as_uri()}")
    monkeypatch.setenv(REPORT_ADDRESS_ENV, REPORT_INBOX)
    monkeypatch.setenv(FOR_DAY_ENV, "2026-03-09")

    exit_code = main(
        nightly_argv(tmp_path / "panels")
        + ["--household-file", str(household_file(tmp_path)), "--weather", "rain"]
    )

    assert exit_code == 0, capsys.readouterr().out
    # The flag's day is the one that rendered; the environment's day named a
    # panel that does not exist.
    assert (tmp_path / "panels" / "panel-2026-03-08.png").is_file()
    assert (tmp_path / "panels" / "panel-2026-03-09.png").is_file() is False


def test_an_environment_day_that_is_not_a_date_is_refused_like_a_flag(tmp_path, monkeypatch, capsys):
    """The message names the flag because that is where a reader looks first."""
    monkeypatch.setenv(CALENDAR_FEEDS_ENV, f"home={DAY_ICS.as_uri()}")
    monkeypatch.setenv(REPORT_ADDRESS_ENV, REPORT_INBOX)
    monkeypatch.setenv(FOR_DAY_ENV, "not-a-date")

    exit_code = main(_argv_without_day(tmp_path / "panels"))

    printed = capsys.readouterr().out
    assert exit_code == 1
    assert "refused at usage: --day wants an ISO date such as 2026-03-08, got 'not-a-date'" in printed


def test_a_nightly_with_no_address_to_report_to_publishes_nothing(tmp_path, monkeypatch, capsys):
    """An absent report address is the state the model grant forbids, not a blank to render under.

    The obligation attaches to the published picture, so the run that cannot name
    an inbox stops before it draws one — the same shape as the weights directory
    two tests below, and refused for the same cost: a panel nobody can object to.
    """
    monkeypatch.setenv(CALENDAR_FEEDS_ENV, f"home={DAY_ICS.as_uri()}")
    monkeypatch.delenv(REPORT_ADDRESS_ENV, raising=False)

    exit_code = main(
        nightly_argv(tmp_path / "panels")
        + [
            "--household-file",
            str(household_file(tmp_path)),
            "--weather",
            "rain",
        ]
    )

    printed = capsys.readouterr().out
    assert exit_code == 1
    assert "refused at config: no report address" in printed
    assert REPORT_ADDRESS_ENV in printed
    assert not (tmp_path / "panels" / panel_name(DAY)).exists()


def test_a_render_with_no_weights_directory_names_the_variable_that_holds_it(
    tmp_path, monkeypatch, capsys
):
    """The weights directory is a host fact, so nothing in here defaults it.

    A pod that lost the export would otherwise read the directory the storage
    declaration no longer mounts, and end on a line about four missing weight
    files while the path that moved sits in another language two files away.
    """
    monkeypatch.setenv(CALENDAR_FEEDS_ENV, f"home={DAY_ICS.as_uri()}")
    monkeypatch.setenv(REPORT_ADDRESS_ENV, REPORT_INBOX)  # not what this run is missing
    monkeypatch.delenv(MODEL_DIRECTORY_ENV, raising=False)

    exit_code = main(
        nightly_argv(tmp_path / "panels")
        + [
            "--household-file",
            str(household_file(tmp_path)),
            "--weather",
            "rain",
            "--renderer",
            "sd-cli",
        ]
    )

    printed = capsys.readouterr().out
    assert exit_code == 1
    assert "refused at config: no weights directory" in printed
    assert MODEL_DIRECTORY_ENV in printed
    assert not (tmp_path / "panels" / panel_name(DAY)).exists()


def test_the_named_weights_directory_is_the_one_the_render_looks_in(tmp_path, monkeypatch, capsys):
    """`--model-directory` still names it, and the refusal is what proves it landed.

    The flag outranks the export, and the line the run ends on names the directory
    it actually opened — the derived value, never a default this module no longer
    holds.
    """
    monkeypatch.setenv(CALENDAR_FEEDS_ENV, f"home={DAY_ICS.as_uri()}")
    monkeypatch.setenv(REPORT_ADDRESS_ENV, REPORT_INBOX)  # not what this run is missing
    monkeypatch.setenv(MODEL_DIRECTORY_ENV, str(tmp_path / "exported"))
    named = tmp_path / "named-by-the-flag"
    named.mkdir()

    exit_code = main(
        nightly_argv(tmp_path / "panels")
        + [
            "--household-file",
            str(household_file(tmp_path)),
            "--weather",
            "rain",
            "--renderer",
            "sd-cli",
            "--model-directory",
            str(named),
            "--render-gpu",
            "0",
        ]
    )

    printed = capsys.readouterr().out
    assert exit_code == 1
    assert "refused at render" in printed
    assert str(named) in printed
    assert "exported" not in printed


def test_the_entry_point_renders_with_no_host_and_no_ssh_credentials(tmp_path: Path):
    """The nightly path, in an environment shaped like the render pod.

    `PATH` holds the diffusion CLI and nothing else, so a renderer that still
    shelled out to `ssh` or `scp` would not have found them. `HOME` is an empty
    directory, so there is no key to fall back to even if it did. The card is the
    pod's, named by `NVIDIA_VISIBLE_DEVICES`, and the weights directory arrives as
    the wrapper exports it — from the environment, with no flag on the command
    line and no path of this program's own to fall back on.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_cli = bin_dir / "sd-cli"
    fake_cli.write_text(FAKE_CLI.format(interpreter=sys.executable), encoding="utf-8")
    fake_cli.chmod(0o755)
    log = tmp_path / "cli.json"

    weights = tmp_path / "h3image"
    settings = SdCliSettings(weights, report_address=REPORT_INBOX)
    weights.mkdir()
    for name in settings.files:
        Path(name).write_bytes(b"the bytes of a weight")

    pictures = tmp_path / "photos"
    pictures.mkdir()
    for name in ("milo.jpg", "mochi.jpg"):
        pictures.joinpath(name).write_bytes(b"\xff\xd8\xff\xe0")
    household = tmp_path / "household.yaml"
    entries = "".join(
        f"  - name: {name}\n"
        "    visual_description: a ginger tabby with a look of its own\n"
        f"    reference_photo: {pictures / f'{name.lower()}.jpg'}\n"
        for name in ("Milo", "Mochi")
    )
    household.write_text(f"pets:\n{entries}", encoding="utf-8")

    home = tmp_path / "home"
    home.mkdir()
    environment = {
        key: value
        for key, value in os.environ.items()
        if key not in POD_REMOVED_ENV and key not in {"PATH", "HOME", "PYTHONPATH"}
    } | {
        "PATH": str(bin_dir),
        "HOME": str(home),
        "PYTHONPATH": SOURCE_ROOTS,
        "PYTHONDONTWRITEBYTECODE": "1",
        "FAKE_CLI_LOG": str(log),
        "NVIDIA_VISIBLE_DEVICES": "1",
        CALENDAR_FEEDS_ENV: f"home={DAY_ICS.as_uri()}",
        MODEL_DIRECTORY_ENV: str(weights),
        REPORT_ADDRESS_ENV: "owner@example.invalid",
    }

    run = subprocess.run(
        [
            sys.executable,
            "-m",
            "forecats_pipeline",
            "--day",
            DAY.isoformat(),
            "--timezone",
            "America/New_York",
            "--latitude",
            "40.7128",
            "--longitude",
            "-74.006",
            "--output-dir",
            str(tmp_path / "panels"),
            "--household-file",
            str(household),
            "--renderer",
            "sd-cli",
            "--weather",
            "snow",
            "--high",
            "1",
            "--low",
            "-3",
        ],
        capture_output=True,
        text=True,
        env=environment,
        check=False,
    )

    assert run.returncode == 0, run.stdout + run.stderr
    assert (tmp_path / "panels" / panel_name(DAY)).is_file()

    # One line per rendition: the nightly runs the CLI once for the panel and once
    # for the banner, and the only evidence of the first is the line it left.
    asked = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    shapes = [
        (command["argv"][command["argv"].index("-W") + 1], command["argv"][command["argv"].index("-H") + 1])
        for command in asked
    ]
    assert shapes == [("800", "480"), ("1536", "512")]
    assert [command["nvidia_visible_devices"] for command in asked] == ["1", "1"]
    assert [command["cuda_visible_devices"] for command in asked] == [None, None]
    assert all(command["argv"].count("-r") == 2 for command in asked)

    record = json.loads((tmp_path / "panels" / provenance_name(DAY)).read_text(encoding="utf-8"))
    renditions = record["renditions"]
    assert [entry["renderer"] for entry in renditions.values()] == ["sd-cli", "sd-cli"]
    assert record["report_address"] == "owner@example.invalid"
    assert renditions[PANEL.name]["weights"] == [
        settings.diffusion_model,
        settings.vae,
        settings.text_encoder,
    ]
    assert renditions[PANEL.name]["reference_photos"] == [
        str(pictures / "milo.jpg"),
        str(pictures / "mochi.jpg"),
    ]
    assert renditions[BANNER.name]["seed"] == renditions[PANEL.name]["seed"]


# ---------------------------------------------------------------- hourly refresh


def snapshot(directory: Path) -> dict[str, bytes]:
    """Every file in a directory, by name, as bytes — the state a run must leave alone."""
    return {path.name: path.read_bytes() for path in sorted(directory.iterdir()) if path.is_file()}


def solid_png(width: int, height: int, colour: tuple[int, int, int]) -> bytes:
    """A decodable PNG of one flat colour, distinct from every gradient fixture."""
    buffer = BytesIO()
    Image.new("RGB", (width, height), colour).save(buffer, format="PNG")
    return buffer.getvalue()


def publish_with_card(tmp_path: Path, monkeypatch, card: bytes | None = None) -> Published:
    """One nightly's day, published with a weather card composited onto it.

    The composite is stubbed the way the nightly's own card tests stub it: what
    is under test is what the refresh does with a published day, not the card's
    layout, which is `overlay_stage`'s.
    """
    card_bytes = card if card is not None else gradient_png(800, 480)
    monkeypatch.setattr(
        "forecats_pipeline.pipeline.overlay_forecast", lambda *args, **kwargs: card_bytes
    )
    outcome = run(tmp_path, overlay_font=Path("/nix/store/x-font.ttf"))
    assert isinstance(outcome, Published)
    return outcome


def refresh_env(monkeypatch) -> None:
    """The place the hourly refresh reads from the environment, and the font."""
    monkeypatch.setenv(PLACE_TIMEZONE_ENV, "America/New_York")
    monkeypatch.setenv(PLACE_LATITUDE_ENV, "40.7128")
    monkeypatch.setenv(PLACE_LONGITUDE_ENV, "-74.006")
    monkeypatch.setenv(PANEL_FONT_ENV, "font")


def refresh_argv(output_dir: Path) -> list[str]:
    """The entry point's arguments for an hourly refresh of the fixture day."""
    return [
        "--refresh-weather",
        "--day",
        DAY.isoformat(),
        "--output-dir",
        str(output_dir),
        "--draw-forecast-plate",
    ]


def no_renderer(*args, **kwargs):
    raise AssertionError("the hourly refresh constructed a renderer")


def test_a_refresh_with_no_base_render_exits_zero_and_changes_nothing(
    tmp_path: Path, monkeypatch, capsys
):
    """The midnight-to-nightly window has no base for the new day.

    The refresh composites onto the day's base render and never draws one: with
    no panel there is nothing to refresh, and the nightly composites the card
    when it draws the day. Exiting 0 beside an unwritten date is the only
    outcome that leaves the nightly's own publish undisturbed.
    """
    refresh_env(monkeypatch)
    panels = tmp_path / "panels"

    exit_code = main(refresh_argv(panels))

    printed = capsys.readouterr().out
    assert exit_code == 0, printed
    assert "changed nothing" in printed
    assert not panels.exists()


def test_a_refresh_whose_fetch_failed_keeps_the_previous_composite(tmp_path: Path, monkeypatch):
    """A failed fetch is the condition of the hour, not a fault of the day.

    The previous composite stands — every published file byte-identical — and
    the next hour asks again. The cause the chain gave travels into the reason,
    because a wall that silently keeps a stale card is the state the record
    beside it exists to explain.
    """
    publish_with_card(tmp_path, monkeypatch)
    before = snapshot(tmp_path)

    outcome = refresh_weather_card(
        DAY,
        place(),
        weather_providers=[
            StubWeatherProvider(
                "open-meteo",
                ProviderFailure("open-meteo", FailureKind.UNREACHABLE, "dns"),
            )
        ],
        output_dir=tmp_path,
        overlay_font=Path("/nonexistent"),
    )

    assert isinstance(outcome, WeatherRefreshSkipped)
    assert "dns" in outcome.reason
    assert snapshot(tmp_path) == before


def test_a_refresh_whose_fetch_failed_exits_zero(tmp_path: Path, monkeypatch, capsys):
    """The entry point answers an outage with 0, so the hour's schedule is not a fault list."""

    class UnreachableFetcher:
        def get_json(self, url: str, headers: dict | None = None) -> dict:
            raise TransportError(url, "no route to host")

        def get_text(self, url: str, headers: dict | None = None) -> str:
            raise TransportError(url, "no route to host")

    publish_with_card(tmp_path, monkeypatch)
    before = snapshot(tmp_path)
    refresh_env(monkeypatch)
    monkeypatch.setattr(pipeline, "UrllibFetcher", UnreachableFetcher)

    exit_code = main(refresh_argv(tmp_path))

    assert exit_code == 0, capsys.readouterr().out
    assert snapshot(tmp_path) == before


@pytest.mark.parametrize(
    "malformed, defect",
    [
        pytest.param({"sunrise": ["not-a-time"]}, "not-a-time", id="invalid-sunrise"),
        pytest.param(
            {"temperature_2m_min": [float("nan")]}, "temperature_min_c", id="nan-temperature"
        ),
    ],
)
def test_a_refresh_whose_response_is_malformed_exits_zero(
    tmp_path: Path, monkeypatch, capsys, malformed, defect
):
    """A successful HTTP answer whose row cannot be read is a failed fetch, not
    a crash: the hour exits 0 with every published file byte-identical, the same
    as an outage.

    The payload carries a valid `current` block, because the provider reads it
    before any daily value: without one, every case would be refused as a
    missing `current` block and this test would assert nothing about the daily
    defect it is named for. The printed refusal must therefore name the defect.
    """

    class MalformedFetcher:
        payload = {
            "current": {"temperature_2m": 8.7, "weather_code": 3},
            "daily": {
                "time": [DAY.isoformat()],
                "temperature_2m_min": [2.0],
                "temperature_2m_max": [14.0],
                "precipitation_sum": [0.0],
                "precipitation_probability_max": [10],
                "sunrise": [f"{DAY.isoformat()}T06:44"],
                "sunset": [f"{DAY.isoformat()}T16:44"],
                **malformed,
            }
        }

        def get_json(self, url: str, headers: dict | None = None) -> dict:
            return self.payload

        def get_text(self, url: str, headers: dict | None = None) -> str:
            raise AssertionError("the refresh reads json, never text")

    publish_with_card(tmp_path, monkeypatch)
    before = snapshot(tmp_path)
    refresh_env(monkeypatch)
    monkeypatch.setattr(pipeline, "UrllibFetcher", MalformedFetcher)

    exit_code = main(refresh_argv(tmp_path))

    printed = capsys.readouterr().out
    assert exit_code == 0, printed
    assert "changed nothing" in printed
    assert defect in printed, printed
    assert "no `current` block" not in printed, printed
    assert snapshot(tmp_path) == before


def test_a_successful_refresh_replaces_the_weather_variant_the_device_file_and_the_record(
    tmp_path: Path, monkeypatch
):
    """The refresh's whole output: two renditions, the record and the gallery, and nothing else.

    The base render keeps the night's picture, the records beside it are the
    night's records, and the three files the refresh owns carry the fetch that
    just answered — the composite, its dither, and the account of which fetch
    produced them, at the mode the viewer's uid reads. The gallery is rebuilt
    from the volume, so the day's entry carries the weather variant the moment
    the file lands rather than at the next nightly's publish.
    """
    publish_with_card(tmp_path, monkeypatch)
    before = snapshot(tmp_path)

    new_card = solid_png(800, 480, (200, 30, 30))
    monkeypatch.setattr(
        "forecats_pipeline.pipeline.overlay_forecast", lambda *args, **kwargs: new_card
    )
    payloads = PayloadLog()
    payloads.record("https://api.open-meteo.com/v1/forecast", {"daily": {"time": [DAY.isoformat()]}})

    outcome = refresh_weather_card(
        DAY,
        place(),
        weather_providers=[StubWeatherProvider("open-meteo", _rain())],
        output_dir=tmp_path,
        overlay_font=Path("/nonexistent"),
        payloads=payloads,
    )

    assert isinstance(outcome, WeatherRefreshed)
    assert (tmp_path / weather_name(DAY)).read_bytes() == new_card
    with Image.open(BytesIO(new_card)) as composite:
        expected = recolor_image(composite, SPECTRA6).tobytes()
    with Image.open(tmp_path / device_file_name(DAY)) as device:
        assert device.convert("RGB").tobytes() == expected

    record = json.loads((tmp_path / weather_record_name(DAY)).read_text(encoding="utf-8"))
    assert record == {
        "for_day": DAY.isoformat(),
        "source": "open-meteo",
        "fetched_at": MORNING.isoformat(),
        "payloads": {"api.open-meteo.com": {"daily": {"time": [DAY.isoformat()]}}},
    }

    replaced = (weather_name(DAY), device_file_name(DAY), weather_record_name(DAY), GALLERY_NAME)
    for name in replaced:
        assert (tmp_path / name).stat().st_mode & 0o777 == 0o644, name
    assert "weather" in read_gallery(tmp_path)["days"][0]["variants"]
    kept = {name: body for name, body in before.items() if name not in replaced}
    assert {
        name: body for name, body in snapshot(tmp_path).items() if name not in replaced
    } == kept


def test_a_refresh_makes_a_card_the_nightly_could_not_publish_visible_in_the_gallery(
    tmp_path: Path, monkeypatch
):
    """The gallery the refresh leaves behind is the reason the card shows up at all.

    A day published with no weather variant on the volume has a gallery entry
    that does not list one, and the viewer builds an `<img>` only for a variant
    the entry carries. The refresh that lands the card rebuilds the gallery from
    the volume, so the entry gains the variant the hour's fetch produced instead
    of waiting for the next nightly.
    """
    outcome = run(tmp_path)
    assert isinstance(outcome, Published)
    assert not (tmp_path / weather_name(DAY)).exists()
    assert "weather" not in read_gallery(tmp_path)["days"][0]["variants"]

    new_card = solid_png(800, 480, (30, 200, 30))
    monkeypatch.setattr(
        "forecats_pipeline.pipeline.overlay_forecast", lambda *args, **kwargs: new_card
    )

    refreshed = refresh_weather_card(
        DAY,
        place(),
        weather_providers=[StubWeatherProvider("open-meteo", _rain())],
        output_dir=tmp_path,
        overlay_font=Path("/nonexistent"),
    )

    assert isinstance(refreshed, WeatherRefreshed)
    assert "weather" in read_gallery(tmp_path)["days"][0]["variants"]


def test_the_entry_point_refreshes_without_a_renderer_or_a_weights_directory(
    tmp_path: Path, monkeypatch, capsys
):
    """The refresh is the one path that needs no GPU, and proves it by construction.

    A renderer that is never constructed and a weights directory that is never
    read: the run carries `--renderer sd-cli` with both renderers poisoned, and
    the weights variable the nightly refuses without is taken away. A refresh
    that reached for either fails here rather than on the schedule.
    """
    panels = tmp_path / "panels"
    publish_with_card(panels, monkeypatch)
    refresh_env(monkeypatch)
    monkeypatch.delenv(MODEL_DIRECTORY_ENV, raising=False)
    monkeypatch.setattr(pipeline, "SdCliRenderer", no_renderer)
    monkeypatch.setattr(pipeline, "FakeRenderer", no_renderer)

    new_card = solid_png(800, 480, (30, 30, 200))
    monkeypatch.setattr(
        "forecats_pipeline.pipeline.overlay_forecast", lambda *args, **kwargs: new_card
    )

    exit_code = main(refresh_argv(panels) + ["--renderer", "sd-cli", "--weather", "rain"])

    assert exit_code == 0, capsys.readouterr().out
    assert (panels / weather_name(DAY)).read_bytes() == new_card


def test_the_weather_record_is_named_by_the_artefacts_file(
    tmp_path: Path, monkeypatch
):
    """Renaming the record key in the manifest renames the file the refresh writes.

    The name is the manifest's and never a suffix cut off the variant's, so the
    two answers move together: a literal here would keep writing the old name
    beside a manifest that had moved.
    """
    publish_with_card(tmp_path, monkeypatch)
    raw = json.loads(
        Path(publish_stage.__file__).with_name("published-artefacts.json").read_text(
            encoding="utf-8"
        )
    )
    raw["weather_record"] = "sky-{date}.json"
    raw["private"] = [raw["provenance"], raw["weather_record"]]
    manifest = tmp_path / "published-artefacts.json"
    manifest.write_text(json.dumps(raw), encoding="utf-8")
    monkeypatch.setattr(
        publish_stage, "_PUBLISHED", publish_stage._PublishedArtefacts.read(manifest)
    )

    outcome = refresh_weather_card(
        DAY,
        place(),
        weather_providers=[StubWeatherProvider("open-meteo", _rain())],
        output_dir=tmp_path,
        overlay_font=Path("/nonexistent"),
    )

    assert isinstance(outcome, WeatherRefreshed)
    assert (tmp_path / "sky-2026-03-08.json").is_file()


def test_a_refresh_whose_device_name_cannot_be_resolved_replaces_nothing(
    tmp_path: Path, monkeypatch
):
    """A refresh whose destination names cannot all be read leaves every file alone.

    The refresh writes three files with one staged write each, and a name resolved as
    a write's argument would be resolved after the card had already landed — the wall
    split, and the refusal naming neither half of it. A manifest classifying a second
    device variant is the refusal `device_file_name` answers with, so the test is that
    one and the assertion is the directory unchanged.
    """
    publish_with_card(tmp_path, monkeypatch)
    before = snapshot(tmp_path)
    monkeypatch.setattr(publish_stage, "DEVICE_VARIANTS", ("eink", "spectra6-card"))
    monkeypatch.setattr(
        "forecats_pipeline.pipeline.overlay_forecast",
        lambda *args, **kwargs: solid_png(800, 480, (9, 9, 9)),
    )

    with pytest.raises(ValueError, match="classifies 2 device variants"):
        refresh_weather_card(
            DAY,
            place(),
            weather_providers=[StubWeatherProvider("open-meteo", _rain())],
            output_dir=tmp_path,
            overlay_font=Path("/nonexistent"),
        )

    assert snapshot(tmp_path) == before
