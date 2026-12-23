"""Publishing is where the pipeline becomes the files a stranger can read.

The sidecar, the prompt artefact, the freshness record and the gallery are all
written here, and only two of them may ever be served: what separates the public
ones from the private one is that nothing published is a path, an address or a
mailbox.

The day arrives as two drawings — the panel and the banner — and only the
thumbnail is derived here. Which is the whole shape of this file: two sets of
bytes move to their published names, one picture is scaled off the panel's own,
and every record names both.
"""

import dataclasses
import json
import os
from collections.abc import Mapping
from datetime import date, datetime, timedelta
from fcntl import LOCK_EX, LOCK_NB, flock
from io import BytesIO
from pathlib import Path

import pytest
from conftest import DAY, MORNING, REPORT_INBOX, gradient_png
from day_context import PrecipitationPhase, WeatherCondition
from forecats_pipeline import publish_stage
from forecats_pipeline.contracts import (
    BANNER,
    PANEL,
    Caption,
    DayContext,
    Occasion,
    PipelineRefusal,
    Published,
    Rendered,
    Scene,
    SceneOrigin,
    Staleness,
    WeatherToday,
)
from forecats_pipeline.overlay_stage import (
    _FIXED_PX,
    _FONT_PX,
    _RADIUS_PX,
    _draw_chip,
    chip_rect,
    fit_to_width,
)
from forecats_pipeline.publish_stage import (
    FRESHNESS_NAME,
    GALLERY_NAME,
    PANEL_BLACK,
    PANEL_WHITE,
    THUMB_MAX_PX,
    banner_name,
    device_file_name,
    existing_panel,
    from_sidecar,
    panel_name,
    prompt_name,
    provenance_name,
    publish_panel,
    read_freshness,
    read_gallery,
    rendition_file,
    thumb_name,
    weather_name,
)
from forecats_pipeline.render_stage import REPORT_ADDRESS_ENV, draw_placeholder
from image_processing import DISPLAY_PROFILES, SPECTRA6, recolor_image
from PIL import Image

PAYLOADS = {"api.open-meteo.com": {"daily": {"time": ["2026-03-08"]}}}

# The artefacts file the module reads its published vocabulary out of, and the keys
# the module reads: the fields of the dataclass `read` fills from the file, one
# `_required` per field under the field's own name. The chart renders its whitelist
# from the same file (nix/services/k3s.nix passes it to `viewer.published`), so the
# file's keys are exactly these and no more — the exactness test below pins it.
ARTEFACTS = Path(publish_stage.__file__).with_name("published-artefacts.json")
READ_KEYS = sorted(f.name for f in dataclasses.fields(publish_stage._PublishedArtefacts))

# The scene the caption was written from, and so the activity the prompt artefact
# publishes: the pipeline hands the publish the scene it drew the caption from, so
# a day's page names the words that were actually sent.
SCENE = Scene(
    activity="an ambush from behind the sofa",
    foreground="two cats and a feather wand",
    background="a sunlit living room",
)

# Who the publish step is told invented that scene. It is asked and never guesses,
# so a fallback cannot be filed in the sidecar as a model's work.
ORIGIN = SceneOrigin(source="model")

WEIGHT = "/var/lib/llama-models/h3image/minimax_h3_image_pruned-Q3_K_M.gguf"
REFERENCE_PHOTO = "/var/lib/forecats/refs/owner.png"
FEED_ADDRESS = "https://cloud.example.invalid/dav/public-calendars/token-abc123?export"

# What the provenance sidecar holds and the prompt artefact must not: the two
# paths the render read, the address a viewer writes to, the feed address a
# payload could be filed under.
PRIVATE = (REPORT_INBOX, WEIGHT, REFERENCE_PHOTO, FEED_ADDRESS)

# The day's two drawings, at the shapes the fixtures are drawn at. The banner is
# wider than the panel is in every one of them, which is what lets a test tell the
# second render's bytes from a band cut out of the first.
PANEL_PX = (64, 64)
BANNER_PX = (192, 64)
PANEL_PROMPT = "a rainy street, composed 5:3"
BANNER_PROMPT = "a rainy street, composed 3:1"

# The day's one precipitating phase, as the derivation answers it for the stub
# sky below: the record that explains the composed chip lines in the sidecar.
PHASE = PrecipitationPhase(
    condition=WeatherCondition.RAIN,
    starts_at=datetime(2026, 3, 8, 0, tzinfo=MORNING.tzinfo),
    ends_at=datetime(2026, 3, 8, 23, tzinfo=MORNING.tzinfo),
    precipitation_mm=12.0,
    precipitation_probability_pct=90,
)
CHIP_LINES = ("Rain", "rain continuing after dark")

# The font the chip is drawn in, resolved by the devshell that runs this suite.
FONT = Path(os.environ["FORECATS_PANEL_FONT"])


def weather() -> WeatherToday:
    return WeatherToday(
        condition=WeatherCondition.RAIN,
        temperature_high_c=7.5,
        temperature_low_c=1.5,
        precipitation_mm=12.0,
        precipitation_probability_pct=90,
        chip_lines=CHIP_LINES,
        phases=(PHASE,),
        source="open-meteo",
        fetched_at=MORNING,
    )


def context(day: date = DAY) -> DayContext:
    return DayContext(
        for_day=day,
        timezone="America/New_York",
        weather=weather(),
        occasions=(Occasion("Birthday dinner", all_day=False),),
    )


def caption(text: str = "a rainy street") -> Caption:
    return Caption(text=text, template_hash="deadbeef0000", style="risograph")


def rendered(
    tmp_path: Path,
    rendition: str,
    *,
    day: date = DAY,
    width_px: int,
    height_px: int,
    prompt: str,
) -> Rendered:
    """One rendition's bytes, under the scratch name the render left them at."""
    source = tmp_path / f"render-{day.isoformat()}-{rendition}.png"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(gradient_png(width_px, height_px))
    return Rendered(
        rendition=rendition,
        image_path=source,
        renderer="sd-cli",
        prompt=prompt,
        seed=20260308,
        width_px=width_px,
        height_px=height_px,
        weights=(WEIGHT,),
        reference_photos=(Path(REFERENCE_PHOTO),),
    )


def drawn(
    tmp_path: Path,
    *,
    day: date = DAY,
    panel_px: tuple[int, int] = PANEL_PX,
    banner_px: tuple[int, int] = BANNER_PX,
) -> dict[str, Rendered]:
    """Both of the day's drawings, as the render stage hands them over."""
    return {
        PANEL.name: rendered(
            tmp_path,
            PANEL.name,
            day=day,
            width_px=panel_px[0],
            height_px=panel_px[1],
            prompt=PANEL_PROMPT,
        ),
        BANNER.name: rendered(
            tmp_path,
            BANNER.name,
            day=day,
            width_px=banner_px[0],
            height_px=banner_px[1],
            prompt=BANNER_PROMPT,
        ),
    }


def wrong_shape_banner(tmp_path: Path, day: date = DAY) -> dict:
    """The night's two drawings, the banner's bytes at a shape the render was not asked for."""
    renditions = drawn(tmp_path, day=day)
    renditions[BANNER.name].image_path.write_bytes(gradient_png(BANNER_PX[1], BANNER_PX[0]))
    return renditions


def refused_banner(directory: Path) -> dict:
    """The night's two drawings, the banner among them a flat band."""
    renditions = drawn(directory)
    renditions[BANNER.name] = draw_placeholder(
        BANNER,
        caption(BANNER_PROMPT),
        seed=20260308,
        destination=directory / f"render-{DAY.isoformat()}-{BANNER.name}.png",
        renderer="sd-cli",
        reason="sd-cli: sd-cli exited 139: CUDA out of memory",
    )
    return renditions


def truncated_png(width: int, height: int) -> bytes:
    """A valid PNG cut off inside its IDAT: the header decodes, the pixels do not.

    Written whole and then truncated, because the state a render that died halfway
    leaves is an honest header over bytes that never arrived. A fixture that was
    never a valid PNG at all is refused by the header parse and says nothing about
    the pixels, so this asserts the cut file still opens before handing it over.
    """
    whole = gradient_png(width, height)
    cut = whole[: len(whole) // 3]
    with BytesIO(cut) as buffer, Image.open(buffer) as picture:
        assert picture.size == (width, height), "the cut file no longer opens: it tests the header"
    return cut


def publish(
    tmp_path: Path,
    *,
    day: date = DAY,
    renditions: Mapping[str, Rendered] | None = None,
    **over,
) -> Published | PipelineRefusal:
    """One day published into `tmp_path`, with the run's own scene and renditions."""
    over.setdefault("report_address", REPORT_INBOX)
    payloads = over.pop("payloads", {})
    return publish_panel(
        context(day),
        caption(),
        renditions if renditions is not None else drawn(tmp_path),
        payloads,
        scene=SCENE,
        scene_origin=ORIGIN,
        output_dir=tmp_path,
        **over,
    )


def provenance(tmp_path: Path, day: date = DAY) -> dict:
    return json.loads((tmp_path / provenance_name(day)).read_text(encoding="utf-8"))


def prompt(tmp_path: Path, day: date = DAY) -> dict:
    return json.loads((tmp_path / prompt_name(day)).read_text(encoding="utf-8"))


def freshness(tmp_path: Path) -> dict:
    return json.loads((tmp_path / FRESHNESS_NAME).read_text(encoding="utf-8"))


def prompt_text(tmp_path: Path, day: date = DAY) -> str:
    return (tmp_path / prompt_name(day)).read_text(encoding="utf-8")


def strings(record: object):
    """Every string in a decoded artefact, however deep in it it sits."""
    if isinstance(record, str):
        yield record
    elif isinstance(record, dict):
        for value in record.values():
            yield from strings(value)
    elif isinstance(record, list):
        for value in record:
            yield from strings(value)


def image_size(path: Path) -> tuple[int, int]:
    with Image.open(path) as image:
        return image.size


def artefacts(tmp_path: Path, *, drop: str | None = None, **changes: object):
    """The shipped artefacts file with `changes` applied and `drop` removed, as the module reads it.

    Read back from a file rather than assembled field by field here: the names this
    module writes are that file's, and a fixture holding its own vocabulary could
    agree with nothing.
    """
    raw = json.loads(ARTEFACTS.read_text(encoding="utf-8"))
    if drop is not None:
        del raw[drop]
    raw.update(changes)
    directory = tmp_path / "artefacts"
    directory.mkdir(exist_ok=True)
    path = directory / ARTEFACTS.name
    path.write_text(json.dumps(raw), encoding="utf-8")
    return publish_stage._PublishedArtefacts.read(path)


def left_edge(path: Path) -> list[tuple[int, int, int]]:
    """The pixels down a picture's left edge, which is what a crop cannot change."""
    with Image.open(path) as image:
        return [image.getpixel((0, y)) for y in range(image.height)]


def raw_rgb(path: Path) -> bytes:
    """A published picture's pixels, for telling a dither of a file from a copy."""
    with Image.open(path) as image:
        return image.convert("RGB").tobytes()


def test_the_sidecar_names_the_template_the_seed_the_weights_and_the_photos(tmp_path: Path):
    publish(tmp_path)

    record = provenance(tmp_path)
    panel = record["renditions"][PANEL.name]
    assert record["template_hash"] == "deadbeef0000"
    assert record["style"] == "risograph"
    assert panel["seed"] == 20260308
    assert panel["weights"] == [WEIGHT]
    assert panel["reference_photos"] == [REFERENCE_PHOTO]


def test_the_sidecar_carries_both_drawings_and_the_frame_each_was_drawn_at(tmp_path: Path):
    """One sidecar, two CLI payloads: the frame is the part they cannot share.

    The seed, the weights and the photos are the same for both because the day is
    one scene drawn twice; the size and the prompt are not, and a picture that came
    out wrong is explained by the payload that drew it and not by the other one.
    """
    publish(tmp_path)

    renditions = provenance(tmp_path)["renditions"]
    assert sorted(renditions) == ["banner", "panel"]
    assert renditions[PANEL.name]["width_px"] == PANEL_PX[0]
    assert renditions[BANNER.name]["width_px"] == BANNER_PX[0]
    assert renditions[BANNER.name]["height_px"] == BANNER_PX[1]
    assert renditions[PANEL.name]["prompt"] == PANEL_PROMPT
    assert renditions[BANNER.name]["prompt"] == BANNER_PROMPT
    assert renditions[PANEL.name]["file"] == panel_name(DAY)
    assert renditions[BANNER.name]["file"] == banner_name(DAY)


def test_the_sidecar_holds_the_payloads_the_sources_actually_sent(tmp_path: Path):
    publish(tmp_path, payloads=PAYLOADS)

    record = provenance(tmp_path)
    assert record["payloads"] == PAYLOADS
    assert record["weather"]["source"] == "open-meteo"
    assert record["weather"]["fetched_at"] == MORNING.isoformat()
    assert record["occasions"] == [{"title": "Birthday dinner", "all_day": False, "described_as": None}]


def test_the_sidecar_writes_the_condition_as_its_value_not_its_member_name(tmp_path: Path):
    """The condition in the provenance record is the provider's word, "rain".

    WeatherCondition is a StrEnum today, so json serialises it directly. Were it a
    plain Enum, the write path's fallback would record "WeatherCondition.RAIN"
    instead, and the record's provenance would silently change shape.
    """
    publish(tmp_path)

    condition = provenance(tmp_path)["weather"]["condition"]
    assert condition == "rain"
    assert condition != "WeatherCondition.RAIN"


def test_the_sidecar_carries_the_phases_and_no_hourly_rows(tmp_path: Path):
    """The sidecar is written beside a panel on a volume, and `asdict` recurses:
    a day's 24 hourly rows would ride into every file written there. The phases
    are the compact record that explains a composed chip afterwards."""
    publish(tmp_path)

    record = provenance(tmp_path)["weather"]

    assert record["phases"] == [
        {
            "condition": "rain",
            "starts_at": PHASE.starts_at.isoformat(),
            "ends_at": PHASE.ends_at.isoformat(),
            "precipitation_mm": 12.0,
            "precipitation_probability_pct": 90,
        }
    ]
    assert "hourly" not in record


def test_from_sidecar_rebuilds_the_panel_and_the_weather(tmp_path: Path):
    """The reader the install check rebuilds a published day with.

    The sidecar is written field-for-field by `_cli_record` and `asdict`, and the
    build's install check reads a published day back through this one function to
    re-run the device-file writer over it. The round-trip against a real published
    record is what makes a schema change fail here, beside the writer, rather than
    in a heredoc in nix/forecats-pipeline.nix that no pytest run exercises.
    """
    renditions = drawn(tmp_path)
    publish(tmp_path, renditions=renditions)

    source, sky = from_sidecar(provenance(tmp_path), tmp_path)

    # The one field that moves between the two: the sidecar names the published
    # file, and the render left its bytes under the scratch name.
    assert source == dataclasses.replace(
        renditions[PANEL.name], image_path=tmp_path / panel_name(DAY)
    )
    assert sky == weather()


def test_a_payload_filed_under_its_address_is_not_published(tmp_path: Path):
    """The sidecar is served to whoever can see the panel, so the write refuses.

    The message counts the offending entries without quoting one: the key it is
    complaining about is the calendar's read token.
    """
    with pytest.raises(ValueError, match="feed label") as refusal:
        publish(tmp_path, payloads={FEED_ADDRESS: "ics"})

    assert "token-abc123" not in str(refusal.value)
    assert list(tmp_path.glob("*.provenance.json")) == []


def test_the_sidecar_names_where_to_report_a_panel_that_should_not_exist(tmp_path: Path):
    """The grant obliges a way to report a violation, and the sidecar is what a viewer reads.

    The address is emitted rather than only stored: nothing else beside the PNG
    says who to tell, and a viewer with a complaint has the panel and this file.
    """
    publish(tmp_path)

    assert provenance(tmp_path)["report_address"] == REPORT_INBOX


def test_nothing_is_published_where_nobody_can_report_it(tmp_path: Path):
    """A blank address is no report mechanism, so the write refuses and takes the panel back."""
    with pytest.raises(ValueError, match=REPORT_ADDRESS_ENV):
        publish(tmp_path, report_address="")

    assert list(tmp_path.glob("panel-*")) == []
    assert list(tmp_path.glob("*.json")) == []


def test_a_sidecar_that_cannot_be_written_leaves_no_panel_on_the_wall(tmp_path, monkeypatch):
    """The panel is the last file to appear, and that order is the obligation.

    A published PNG with no sidecar is a picture nobody can explain or report, and
    the nightly cannot notice: a second run for the date finds the panel and skips.
    Failing the other way round costs a sidecar naming a panel that never arrived
    and two renders still under their scratch names, both of which the next run
    replaces.
    """
    writes = publish_stage._write_json
    scratch = tmp_path / f"render-{DAY.isoformat()}-{PANEL.name}.png"

    def sidecar_that_fails(path, record):
        if str(path).endswith(provenance_name(DAY)):
            raise OSError(28, "No space left on device")
        writes(path, record)

    monkeypatch.setattr(publish_stage, "_write_json", sidecar_that_fails)

    with pytest.raises(OSError, match="No space left"):
        publish(tmp_path)

    assert list(tmp_path.glob("panel-*")) == []
    assert scratch.is_file()


def test_a_thumbnail_that_cannot_be_cut_leaves_no_panel_on_the_wall(tmp_path, monkeypatch):
    """The thumbnail comes off the render's scratch bytes, before the panel is named.

    A tile that failed to save costs a sidecar naming a panel that never arrived,
    which is the failure the nightly already tolerates: nothing is listed, nothing
    is served, and the next run for the date writes them again. The panel is the
    file that must not appear, because a second run would find it and skip.
    """

    def no_tile(source, day, output_dir):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(publish_stage, "_write_thumb", no_tile)

    with pytest.raises(OSError, match="No space left"):
        publish(tmp_path)

    assert list(tmp_path.glob("panel-*.png")) == []
    assert not (tmp_path / GALLERY_NAME).exists()
    assert (tmp_path / f"render-{DAY.isoformat()}-{PANEL.name}.png").is_file()


def test_a_thumbnail_that_cannot_be_saved_leaves_no_scratch_behind(tmp_path, monkeypatch):
    """A tile is staged under a scratch name and renamed, never written in place.

    A save that dies halfway is a file a page can fetch and decode badly, and the
    gallery lists only files that exist: what a failure may leave is the scratch
    name, which no page can be built from.
    """
    save = Image.Image.save

    def thumbnail_that_fails(self, fp, *args, **kwargs):
        if thumb_name(DAY) in str(fp):
            raise OSError(28, "No space left on device")
        return save(self, fp, *args, **kwargs)

    monkeypatch.setattr(Image.Image, "save", thumbnail_that_fails)

    with pytest.raises(OSError, match="No space left"):
        publish(tmp_path)

    assert not (tmp_path / thumb_name(DAY)).exists()
    assert list(tmp_path.glob("*.tmp")) == []


def test_a_record_whose_rename_never_happened_keeps_the_previous_document(tmp_path, monkeypatch):
    """A write that dies before the rename leaves the whole document a reader had.

    The scratch is discarded and the published name is untouched: `replace` is the
    only moment at which a served record changes, so the bytes in between — a
    half-written sidecar, or the next day's sidecar — are a state no reader is handed.
    """
    publish(tmp_path)
    first = json.loads((tmp_path / provenance_name(DAY)).read_text(encoding="utf-8"))

    real_replace = publish_stage.replace

    def no_rename_for_the_sidecar(source: Path, target: Path) -> None:
        if target.name == provenance_name(DAY):
            raise OSError(28, "No space left on device")
        real_replace(source, target)

    monkeypatch.setattr(publish_stage, "replace", no_rename_for_the_sidecar)

    with pytest.raises(OSError, match="No space left"):
        publish(tmp_path)

    record = json.loads((tmp_path / provenance_name(DAY)).read_text(encoding="utf-8"))
    assert record == first
    assert list(tmp_path.glob("*.tmp")) == []


def test_every_served_record_is_staged_under_its_own_name(tmp_path, monkeypatch):
    """No file a page reads arrives by writing the file a page reads.

    The four records and the two derived pictures all reach their published names by
    rename, and each scratch is its own name, some entropy nobody predicted, and a
    `.tmp` suffix — the prefix is what keeps a scratch a killed pod left inside the
    `panel-<date>*` erasure glob of `RUNBOOK.md`, the takedown that runs when no
    rollback did, and the entropy is what keeps one write's scratch from being
    another write's target.

    The mode the rename carries is part of what is published: the scratch is created
    `0600`, and a published file that kept that mode is readable by the nightly's own
    uid alone while the panel moved beside it is readable by the group.
    """
    staged: list[tuple[Path, Path]] = []
    real_replace = publish_stage.replace

    def watch(source: Path, target: Path) -> None:
        staged.append((source, target))
        real_replace(source, target)

    monkeypatch.setattr(publish_stage, "replace", watch)
    publish(tmp_path)

    assert {
        GALLERY_NAME,
        FRESHNESS_NAME,
        prompt_name(DAY),
        provenance_name(DAY),
        thumb_name(DAY),
        device_file_name(DAY),
    } <= {target.name for _, target in staged}
    for source, target in staged:
        assert source.parent == target.parent
        assert source.name.startswith(f"{target.name}.")
        assert source.name.endswith(".tmp")
        assert source.name != f"{target.name}.tmp"
        assert target.stat().st_mode & 0o777 == 0o644


def test_a_symlink_planted_at_the_old_scratch_name_is_never_written_through(tmp_path):
    """A scratch name nobody could predict is a name no symlink was planted at.

    What this guards is the scheme the exclusive creation replaced: the scratch used
    to be the published name plus `.tmp`, the published names are public, the panels
    directory is the volume a hand reaches into, and a staging write that opened that
    name opened whatever stood at it — out of the volume and into something that is
    not the day's picture. The scratch now carries entropy nobody predicted, so the
    link planted here is never the file the tile is written to: it stays a link, its
    target keeps its bytes, and the day publishes beside it.
    """
    victim = tmp_path / "not-a-panel.png"
    victim.write_bytes(gradient_png(8, 8))
    planted = tmp_path / f"{thumb_name(DAY)}.tmp"
    planted.symlink_to(victim)

    publish(tmp_path)

    assert victim.read_bytes() == gradient_png(8, 8)
    assert planted.is_symlink()
    assert planted.readlink() == victim
    assert image_size(tmp_path / thumb_name(DAY)) == PANEL_PX


def test_a_banner_that_cannot_be_moved_leaves_no_panel_behind(tmp_path, monkeypatch):
    """The panel is moved last, so a banner that failed to arrive is a redrawable day.

    The panel is the file a second run looks for and skips on, so moving it after
    the banner is what keeps a half-published day recoverable: a banner that got
    there with no panel beside it is invisible to the gallery and is overwritten by
    the next run, and a panel with no banner is a day nothing returns to.
    """
    real_move = publish_stage.move

    def banner_that_cannot_be_moved(source, target):
        if str(target).endswith(banner_name(DAY)):
            raise OSError(28, "No space left on device")
        return real_move(source, target)

    monkeypatch.setattr(publish_stage, "move", banner_that_cannot_be_moved)

    with pytest.raises(OSError, match="No space left"):
        publish(tmp_path)

    assert not (tmp_path / panel_name(DAY)).exists()
    assert not (tmp_path / GALLERY_NAME).exists()


def test_a_panel_whose_bytes_are_not_a_picture_publishes_nothing(tmp_path: Path):
    """A render that exits 0 having written half a file is a state no later run fixes.

    The publish is the only place that can see it: the gallery is built from the
    files on the volume, and a panel that decodes to nothing is listed exactly like a
    panel that decodes. Checked before anything is written, so the day that failed is
    a day the next run draws again. Refused as data and not raised: the nightly's
    refusal path takes this run's bytes back, and an exception walks past it.
    """
    renditions = drawn(tmp_path)
    renditions[PANEL.name].image_path.write_bytes(b"\x89PNG\r\n\x1a\n")

    refusal = publish(tmp_path, renditions=renditions)

    assert isinstance(refusal, PipelineRefusal)
    assert refusal.stage == "publish"
    assert "not a picture" in refusal.reason
    assert list(tmp_path.glob("panel-*")) == []
    assert list(tmp_path.glob("*.json")) == []


def test_a_banner_whose_pixels_never_arrived_refuses_the_day(tmp_path: Path):
    """A truncated IDAT opens as a picture and loads as none, so the pixels are read.

    `Image.open` parses the header and defers the data, so a guard that only opened
    the file published what a render left behind when it died halfway through. Nor is
    the panel that did arrive published: the publish cannot tell a render that died
    halfway from a build that writes half a file every night, and a day published
    without its banner is a day no later run finishes (`existing_panel`) and nothing
    alerts on. The night fails, the redraw either draws the day or says the same line
    twice, and the second time is the alert's.
    """
    renditions = drawn(tmp_path)
    scratch = renditions[BANNER.name].image_path
    scratch.write_bytes(truncated_png(*BANNER_PX))

    refusal = publish(tmp_path, renditions=renditions)

    assert isinstance(refusal, PipelineRefusal)
    assert refusal.stage == "publish"
    assert scratch.name in refusal.reason
    assert list(tmp_path.glob("panel-*")) == []
    assert list(tmp_path.glob("*.json")) == []


def test_a_banner_of_a_shape_the_render_was_not_asked_for_refuses_the_day(tmp_path: Path):
    """A rendition's size is the size the CLI was handed, never the size it wrote.

    A banner drawn at the panel's shape is a band across the scene published under
    the 3:1 name, and nothing downstream of the render looks at those bytes again. An
    sd-cli bumped to a build that rounds to a latent grid writes that shape every
    night, and every night that publishes its panel and drops its banner is a night
    that exits 0 and is never revisited — so the shape gate refuses the day and the
    build is what the failing run names.
    """
    renditions = drawn(tmp_path)
    renditions[BANNER.name].image_path.write_bytes(gradient_png(BANNER_PX[1], BANNER_PX[0]))

    refusal = publish(tmp_path, renditions=renditions)

    assert f"decodes to {BANNER_PX[1]}x{BANNER_PX[0]}" in refusal.reason
    assert list(tmp_path.glob("panel-*")) == []
    assert list(tmp_path.glob("*.json")) == []


def test_a_panel_of_a_shape_it_was_not_asked_for_is_no_day(tmp_path: Path):
    """The panel keeps the day-lock a placeholder panel has: wrong bytes refuse the day.

    A banner's wrong shape costs a rendition; the panel's is published under the date
    and a second run for that date finds the file and skips, so the wrong shape is
    that day for good. It is refused as the same data the banner's refusal is, so the
    nightly reads it as a host condition and not as a bug in this program.
    """
    renditions = drawn(tmp_path)
    renditions[PANEL.name].image_path.write_bytes(gradient_png(PANEL_PX[0] * 2, PANEL_PX[1]))

    refusal = publish(tmp_path, renditions=renditions)

    assert isinstance(refusal, PipelineRefusal)
    assert refusal.stage == "publish"
    assert f"not the {PANEL_PX[0]}x{PANEL_PX[1]}" in refusal.reason
    assert list(tmp_path.glob("panel-*")) == []
    assert list(tmp_path.glob("*.json")) == []


def test_a_banner_that_would_blow_up_the_decoder_refuses_the_day(tmp_path, monkeypatch):
    """`DecompressionBombError` is caught by name because it is not an `OSError`.

    The limit is lowered rather than a giant picture drawn: what is under test is
    that the publish turns what `Image.open` raises into a refusal naming the scratch
    file, and that the refusal is the day's and not the banner's.
    """
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 5_000)
    renditions = drawn(tmp_path)

    refusal = publish(tmp_path, renditions=renditions)

    assert renditions[BANNER.name].image_path.name in refusal.reason
    assert list(tmp_path.glob("panel-*")) == []
    assert list(tmp_path.glob("*.json")) == []


def test_a_day_with_no_panel_is_not_a_day(tmp_path: Path):
    """The panel is the name the day is published under and the tile is cut from.

    A `KeyError` would name a Python detail; what the caller has to be told is
    which rendition the call left out.
    """
    renditions = drawn(tmp_path)
    del renditions[PANEL.name]

    with pytest.raises(ValueError, match=f"{PANEL.name} rendition"):
        publish(tmp_path, renditions=renditions)


def test_a_placeholder_panel_is_never_published_under_the_day_s_name(tmp_path: Path):
    """A published panel is the day, and a published day is never drawn again.

    The pipeline refuses such a day before it reaches this stage; the write is where
    the day that can never be redrawn is actually left behind, and where a
    `freshness.json` naming the renderer of a picture nobody drew would be published,
    so the invariant is asserted here too.
    """
    renditions = drawn(tmp_path)
    renditions[PANEL.name] = draw_placeholder(
        PANEL,
        caption(PANEL_PROMPT),
        seed=20260308,
        destination=tmp_path / f"render-{DAY.isoformat()}-{PANEL.name}.png",
        renderer="sd-cli",
        reason="sd-cli: sd-cli exited 139: CUDA out of memory",
    )

    with pytest.raises(ValueError, match="placeholder and not a drawing"):
        publish(tmp_path, renditions=renditions)

    assert list(tmp_path.glob("panel-*")) == []
    assert list(tmp_path.glob("*.json")) == []


def test_a_viewer_can_date_the_panel_that_is_hanging_up(tmp_path: Path):
    publish(tmp_path, published_at=MORNING)

    later = MORNING + timedelta(hours=30)
    staleness = read_freshness(tmp_path, now=later)

    assert staleness == Staleness(rendered_at=MORNING, age_hours=30.0)


def test_the_freshness_artefact_names_the_panel_it_is_about(tmp_path: Path):
    publish(tmp_path, published_at=MORNING)

    record = freshness(tmp_path)
    assert record["panel"] == panel_name(DAY)
    assert record["rendered_at"] == MORNING.isoformat()


def test_the_freshness_record_tells_a_half_day_from_a_whole_one(tmp_path: Path):
    """A banner that refused is a fact the staleness surface can read.

    The run exits 0, the panel is drawn, the CronJob succeeds and the timestamp is
    fresh, so nothing else about the day says a rendition was never drawn — and no
    later run finishes it, because a second run finds the panel and skips. The record
    names the fact and not the reason: a reason quotes the paths a render could not
    open, and this file is served beside the picture.
    """
    whole = tmp_path / "whole"
    half = tmp_path / "half"

    publish(whole, published_at=MORNING)
    publish(half, renditions=refused_banner(half), published_at=MORNING)

    assert freshness(whole)["renditions"] == {
        PANEL.name: {"file": panel_name(DAY), "placeholder": False, "dropped": False},
        BANNER.name: {"file": banner_name(DAY), "placeholder": False, "dropped": False},
    }
    assert freshness(half)["renditions"] == {
        PANEL.name: {"file": panel_name(DAY), "placeholder": False, "dropped": False},
        BANNER.name: {"file": banner_name(DAY), "placeholder": True, "dropped": False},
    }
    assert "CUDA" not in (half / FRESHNESS_NAME).read_text(encoding="utf-8")


def test_a_dropped_rendition_is_named_by_both_of_the_day_s_records(tmp_path, monkeypatch, capsys):
    """The other half of the split `_refuses_the_day` states: a cause that drops leaves the day.

    Nothing the publish can see today drops one, so the half is held open by a stubbed
    policy. What it asserts is that a drop stayed a drop — the panel publishes, the
    rendition is not on the volume — and that the fact reached both records: the
    always-current file the homepage reads, and the day's own artefact the day page
    reads. One answer for a day that has both is the point.

    It is recorded as a state and not as a reason: a refusal quotes the scratch path
    the render left the bad bytes at, and both files are served beside the picture.
    """
    monkeypatch.setattr(publish_stage, "_refuses_the_day", lambda cause: False)

    publish(tmp_path, renditions=wrong_shape_banner(tmp_path), published_at=MORNING)

    assert image_size(tmp_path / panel_name(DAY)) == PANEL_PX
    assert not (tmp_path / banner_name(DAY)).exists()
    assert freshness(tmp_path)["renditions"][BANNER.name] == {
        "file": banner_name(DAY),
        "placeholder": False,
        "dropped": True,
    }
    assert prompt(tmp_path)["renditions"][BANNER.name]["dropped"] is True
    assert prompt(tmp_path)["renditions"][PANEL.name]["dropped"] is False
    published = (tmp_path / FRESHNESS_NAME).read_text(encoding="utf-8") + prompt_text(tmp_path)
    assert f"render-{DAY.isoformat()}-{BANNER.name}.png" not in published
    assert "decodes to" in capsys.readouterr().out


def test_an_older_day_keeps_the_rendition_its_own_bytes_were_refused_for(tmp_path, monkeypatch):
    """`freshness.json` is one file for the newest panel, so it cannot hold an older day's fact.

    A dropped rendition read out of that file alone is a fact about tonight, and every
    dropped day before it goes back to saying "no banner published" — what a household
    that never had a banner says. The day's own artefact is where the day keeps it, and
    this is the join the day page makes when the volume has moved on.
    """
    monkeypatch.setattr(publish_stage, "_refuses_the_day", lambda cause: False)
    later = DAY + timedelta(days=1)

    publish(tmp_path, renditions=wrong_shape_banner(tmp_path), published_at=MORNING)
    publish(
        tmp_path,
        day=later,
        renditions=drawn(tmp_path, day=later),
        published_at=MORNING + timedelta(days=1),
    )

    assert freshness(tmp_path)["for_day"] == later.isoformat()
    assert prompt(tmp_path, DAY)["renditions"][BANNER.name]["dropped"] is True
    assert prompt(tmp_path, later)["renditions"][BANNER.name]["dropped"] is False


def test_no_cause_the_byte_guard_answers_with_drops_a_rendition():
    """Every cause `_bytes_refusal` answers with refuses the day, so none drops one today.

    Read out of `_ByteCause` rather than listed here: a member added to the enum is
    asked its policy by this test, and one added without an answer in
    `_refuses_the_day` fails here instead of publishing a day missing a rendition.
    """
    assert all(publish_stage._refuses_the_day(cause) for cause in publish_stage._ByteCause)


def test_a_cause_the_split_does_not_name_drops_nothing_and_publishes_nothing(tmp_path, monkeypatch):
    """A cause added to the guard without a policy is a bug in this program, not a drop.

    The default the publish used to hold was the silent one this module exists to
    refuse, so the split has no default: an unnamed cause stops the run where it is
    met, with nothing written, rather than publishing the day without its banner.
    """

    def a_cause_nothing_answers_for(source):
        if source.rendition == BANNER.name:
            return "colour profile", f"{source.image_path} carries a profile nothing reads"
        return None

    monkeypatch.setattr(publish_stage, "_bytes_refusal", a_cause_nothing_answers_for)

    # `typing.assert_never` raises `AssertionError`, and `main` reports it as the
    # unhandled bug in this program that an unlisted cause is.
    with pytest.raises(AssertionError, match="colour profile"):
        publish(tmp_path, published_at=MORNING)

    assert list(tmp_path.glob("panel-*")) == []
    assert list(tmp_path.glob("*.json")) == []


def test_a_panel_already_on_disk_is_found_by_its_date(tmp_path: Path):
    assert existing_panel(DAY, tmp_path) is None

    (tmp_path / panel_name(DAY)).write_bytes(b"\x89PNG\r\n\x1a\n")

    assert existing_panel(DAY, tmp_path) is not None
    assert existing_panel(date(2026, 3, 9), tmp_path) is None


def test_a_clock_without_a_zone_cannot_claim_a_render_time(tmp_path: Path):
    naive = datetime(2026, 3, 8, 3, 0, tzinfo=None)

    with pytest.raises(ValueError, match="timezone-aware"):
        publish(tmp_path, published_at=naive)


def test_freshness_cannot_be_read_against_a_naive_clock(tmp_path: Path):
    publish(tmp_path, published_at=MORNING)

    naive_now = datetime(2026, 3, 9).replace(tzinfo=None)

    with pytest.raises(ValueError, match="timezone-aware"):
        read_freshness(tmp_path, now=naive_now)


def test_the_names_the_page_fetches_are_the_names_the_publish_writes(tmp_path: Path):
    """Exact, because a page that guesses a name 404s and a server that lists is refused."""
    assert panel_name(DAY) == "panel-2026-03-08.png"
    assert banner_name(DAY) == "panel-2026-03-08-banner.png"
    assert thumb_name(DAY) == "panel-2026-03-08-thumb.png"
    assert device_file_name(DAY) == "panel-2026-03-08-eink.png"
    assert prompt_name(DAY) == "panel-2026-03-08.prompt.json"
    assert rendition_file(DAY, PANEL.name) == panel_name(DAY)
    assert rendition_file(DAY, BANNER.name) == banner_name(DAY)

    publish(tmp_path)

    for name in (
        panel_name(DAY),
        banner_name(DAY),
        thumb_name(DAY),
        device_file_name(DAY),
        prompt_name(DAY),
        provenance_name(DAY),
        FRESHNESS_NAME,
        GALLERY_NAME,
    ):
        assert (tmp_path / name).is_file(), name


def test_a_key_that_names_another_rendition_publishes_nothing(tmp_path: Path):
    """One rendition, one name: the key a rendition is called by is the name it carries.

    The key and `Rendered.rendition` are the same fact stated twice, and every
    published record reads the second one. A call where they disagree is a caller that
    iterated the gallery tile and drew the banner, and what it would leave is bytes
    under one name beside records naming another — a page joining a picture to no file,
    and a placeholder annotation appearing beside a picture it is not about.

    The key here is itself a published variant, because that is the call that reads as
    a day: the banner's bytes would become the tile, and the banner a record naming a
    file the volume does not hold.
    """
    drawings = drawn(tmp_path)
    keyed_by_order = {PANEL.name: drawings[PANEL.name], "thumb": drawings[BANNER.name]}

    with pytest.raises(ValueError, match="key 'thumb' carries 'banner'"):
        publish(tmp_path, renditions=keyed_by_order)

    assert not (tmp_path / panel_name(DAY)).exists()
    assert not (tmp_path / FRESHNESS_NAME).exists()


def test_the_published_artefacts_file_names_every_variant_a_dated_slug():
    """The artefacts file is the source the publish writes from, so it is read alone.

    Nothing here holds a second list for it to be compared against: the names the
    publish writes, the gallery's keys and the viewer's whitelist are all read out of
    this file, and a checker of their agreement would be a fourth copy that passed
    while all of them were wrong. What is pinned is what a wrong entry costs and
    nothing else can catch — a name with no `{date}` is one file every day
    overwrites, a name with a directory in it or a leading dot is a write outside the
    published volume or a half-written staging artefact served as a picture, and a
    variant the file names as the day's own picture, the gallery tile or a device
    file while `variants` carries no such key is a file nothing publishes and a name
    the chart would refuse.
    """
    spec = json.loads(ARTEFACTS.read_text(encoding="utf-8"))

    for variant, name in spec["variants"].items():
        assert name.count("{date}") == 1, variant
        assert Path(name).name == name, variant
        assert not name.startswith("."), variant

    # The prompt artefact and the private ones are read by the publish too, and the
    # line between them is a served file and an unserved one: a `prompt` with no
    # `{date}` is one artefact every nightly overwrites, and a `{date}` in the two
    # names a page fetches before it knows a date is a name it cannot fetch at all.
    for name in (spec["prompt"], *spec["private"]):
        assert name.count("{date}") == 1, name
        assert Path(name).name == name, name
        assert not name.startswith("."), name
    for field in ("manifest", "freshness"):
        assert "{date}" not in spec[field], field

    for field in ("panel_variant", "tile_variant"):
        assert spec[field] in spec["variants"], field
    for variant in spec["device_variants"]:
        assert variant in spec["variants"], variant


def test_a_rendition_the_artefacts_file_does_not_name_refuses_the_day(tmp_path: Path):
    """A rendition is published under the variant named for it, or under none.

    The viewer answers the whitelist nix renders from the artefacts file and nothing
    else, so a third rendition the render stage grew without an entry there is a file
    on the volume no page can be shown. The refusal lands before the sidecar is
    written, so the day is never left half-published under a name no page has.
    """
    renditions = drawn(tmp_path)
    renditions["postcard"] = rendered(
        tmp_path, "postcard", width_px=64, height_px=64, prompt="a rainy street, composed 1:1"
    )

    with pytest.raises(ValueError, match="names no 'postcard' variant"):
        publish(tmp_path, renditions=renditions)

    assert list(tmp_path.glob("panel-*")) == []
    assert list(tmp_path.glob("*.json")) == []


@pytest.mark.parametrize("key", READ_KEYS)
def test_a_dropped_artefacts_key_names_the_key_and_the_file(tmp_path: Path, key: str):
    """Every key the module reads is a name it cannot invent, and says which one is gone.

    The file is read at import, so a bare `KeyError` is what every entry point of the
    pipeline raises — `--help` among them — and it names a Python detail instead of
    the file to edit and the published artefact that has stopped existing.
    """
    with pytest.raises(ValueError, match=f"carries no {key!r} key"):
        artefacts(tmp_path, drop=key)


def test_the_artefacts_file_holds_exactly_the_keys_the_module_reads():
    """The file is the vocabulary in both directions, because the chart reads it too.

    `k8s/apps/forecats/templates/_helpers.tpl` `required`s keys of the same file the
    dataclass reads, so a key the module ignores while the chart requires passes
    every test here and breaks `helm template` at render time; a field the file
    drops breaks the pipeline's import. The keys are the dataclass fields, exactly.
    """
    spec = json.loads(ARTEFACTS.read_text(encoding="utf-8"))

    assert sorted(spec) == READ_KEYS


def test_the_prompt_and_sidecar_names_are_literals_of_their_own_keys():
    """The two dated names the panel's name does not decide, pinned to the file.

    They were once `.png` cut off the panel's name with a suffix glued on, which is a
    second answer that survives an edit of `prompt` or `private`: the whitelist nix
    renders from that file moves, the file the publish writes does not, and the page
    fetches the artefact into a 404 while the nightly exits 0.
    """
    spec = json.loads(ARTEFACTS.read_text(encoding="utf-8"))

    assert prompt_name(DAY) == spec["prompt"].replace("{date}", DAY.isoformat())
    assert provenance_name(DAY) == spec["provenance"].replace("{date}", DAY.isoformat())


def test_a_renamed_prompt_or_private_key_moves_the_name_the_publish_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Renaming either artefact key renames the file the publish writes.

    The literal equality above would still hold if either name were cut off the
    panel's name, because the shipped file happens to be shaped that way; this is the
    case where the two derivations part — the whitelist nix renders from the file
    moves, and a name derived off the panel goes on writing the old file beside it.
    """
    monkeypatch.setattr(
        publish_stage,
        "_PUBLISHED",
        artefacts(
            tmp_path,
            prompt="words-{date}.json",
            provenance="how-{date}.json",
            private=("how-{date}.json",),
        ),
    )

    assert prompt_name(DAY) == "words-2026-03-08.json"
    assert provenance_name(DAY) == "how-2026-03-08.json"


def test_a_private_name_is_selected_by_its_key_however_long_the_list_grows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """The private list holds every private name, and the writer resolves its own key.

    Selection by place in the list — or a refusal when the list grew past one —
    made a second classified private artefact impossible to name, so the name is
    resolved by its own key however long the list grows.
    """
    monkeypatch.setattr(
        publish_stage,
        "_PUBLISHED",
        artefacts(
            tmp_path,
            provenance="where-{date}.json",
            private=("where-{date}.json", "sky-{date}.json", "how-{date}.json"),
        ),
    )

    assert provenance_name(DAY) == "where-2026-03-08.json"


def test_a_private_writer_refuses_a_name_the_private_list_does_not_classify(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """A private artefact the file leaves out of `private` is refused at the name.

    The list is what the chart renders the viewer's unserved names from, so a
    private name absent from it is a file the whitelist serves.
    """
    monkeypatch.setattr(
        publish_stage, "_PUBLISHED", artefacts(tmp_path, private=())
    )

    with pytest.raises(ValueError, match="names 'provenance'"):
        provenance_name(DAY)


def test_a_duplicate_entry_in_the_private_list_is_refused(tmp_path: Path):
    """A `private` list that names the same template twice is refused at the parse.

    The chart blocks the deploy render with its own duplicate check, but the write
    path is the first line and must reject the malformed manifest itself rather
    than lean on a later gate. The check sits at the parse boundary, so it fires
    when the artefacts file is read — before any name is resolved or a byte lands.
    """
    with pytest.raises(ValueError, match="names .* twice in its `private` list") as excinfo:
        artefacts(
            tmp_path,
            private=(
                "panel-{date}.provenance.json",
                "panel-{date}-weather.json",
                "panel-{date}.provenance.json",
            ),
        )
    message = str(excinfo.value)
    assert "malformed list" in message
    assert "replaces the earlier" not in message


def test_the_device_file_is_the_panel_one_dither_pass_away(tmp_path: Path):
    """Re-running the pass over the published panel reproduces the published device file.

    The device file is neither a third drawing of the scene nor the panel renamed:
    it is those bytes and that one pass, which is the claim about it a reader can
    check without the nightly.
    """
    publish(tmp_path)

    device = tmp_path / device_file_name(DAY)
    assert image_size(device) == PANEL_PX

    with Image.open(tmp_path / panel_name(DAY)) as panel:
        assert raw_rgb(device) == recolor_image(panel, SPECTRA6).tobytes()
    # A copy of the panel would satisfy the line above only if the pass were a
    # no-op, and a six-colour dither of a gradient is not one.
    assert raw_rgb(device) != raw_rgb(tmp_path / panel_name(DAY))


def test_a_weather_card_publishes_beside_the_panel_without_passing_through_the_dither(
    tmp_path: Path,
):
    """The card is the day's weather variant; the device file is no longer its dither.

    The device file must carry device colors and flat text under a dither is
    noise, so the card's pixels never reach Floyd-Steinberg: the device file is
    the base render dithered, and the chip is composited over that dither in the
    panel's own tones — the test below. The gallery lists the variant because the
    file is on the volume.
    """
    card = gradient_png(PANEL_PX[0], PANEL_PX[1])

    publish(tmp_path, weather_card=card)

    assert (tmp_path / weather_name(DAY)).read_bytes() == card
    with Image.open(tmp_path / panel_name(DAY)) as panel:
        assert raw_rgb(tmp_path / device_file_name(DAY)) == recolor_image(
            panel, SPECTRA6
        ).tobytes()
    # A copy of the panel would satisfy the line above only if the pass were a
    # no-op, and a six-colour dither of a gradient is not one.
    assert raw_rgb(tmp_path / device_file_name(DAY)) != raw_rgb(tmp_path / panel_name(DAY))
    assert read_gallery(tmp_path)["days"][0]["variants"]["weather"] == weather_name(DAY)


def _chip_box(width: int, height: int) -> tuple[int, int, int, int]:
    """The chip's rect, measured the way the renderer measures it: the day's
    bounds are 46° and 35° (7.5°C and 1.5°C), and both columns fit at the
    type size in the room the panel leaves.
    """
    numbers_room = width - _FIXED_PX
    numbers_w = max(
        fit_to_width(line, FONT, _FONT_PX, numbers_room).getlength(line)
        for line in ("HI 46°", "LO 35°")
    )
    words_w = max(
        fit_to_width(line, FONT, _FONT_PX, numbers_room - numbers_w).getlength(line)
        for line in CHIP_LINES
    )
    return chip_rect(width, height, numbers_w=numbers_w, words_w=words_w)


def test_the_device_file_carries_the_chip_in_the_panels_own_colors(tmp_path: Path):
    """The chip is composited over the dither, in the panel's own white and black.

    The device file must carry device colors, and flat text under a dither is
    noise: the dither runs over the base render first and the chip lands on top
    of it, so the chip's fill is exactly the panel white #E8E8E8 and its ink
    exactly the panel black #191E21, with no dither noise inside the chip — and
    every pixel outside the chip is the base render dithered.
    """
    renditions = {
        PANEL.name: rendered(
            tmp_path, PANEL.name, width_px=800, height_px=480, prompt=PANEL_PROMPT
        ),
        BANNER.name: rendered(
            tmp_path, BANNER.name, width_px=1600, height_px=480, prompt=BANNER_PROMPT
        ),
    }

    publish(tmp_path, renditions=renditions, overlay_font=FONT)

    x0, y0, chip_w, chip_h = _chip_box(800, 480)

    with Image.open(tmp_path / device_file_name(DAY)) as device:
        rgb = device.convert("RGB")
    with Image.open(tmp_path / panel_name(DAY)) as panel:
        dithered = recolor_image(panel, SPECTRA6)

    # Outside the chip the device file is the base render dithered: the chip
    # touches nothing else.
    width, height = rgb.size
    for region in (
        (0, 0, width, y0),
        (0, y0, x0, y0 + chip_h),
        (x0 + chip_w, y0, width, y0 + chip_h),
        (0, y0 + chip_h, width, height),
    ):
        assert rgb.crop(region).tobytes() == dithered.crop(region).tobytes(), (
            f"the chip touched {region}"
        )

    # Inside the chip: the panel's own white, exactly, in a band below the type
    # and clear of the corners — no dither noise where the fill is.
    fill_band = {
        rgb.getpixel((x, y))
        for y in range(y0 + chip_h - 10, y0 + chip_h - 6)
        for x in range(x0 + _RADIUS_PX, x0 + chip_w - _RADIUS_PX)
    }
    assert fill_band == {(232, 232, 232)}, "the chip's fill is not the panel's white #E8E8E8"
    # And the panel's black, exactly, in the outline at the top edge mid-span.
    assert rgb.getpixel((x0 + chip_w // 2, y0)) == (25, 30, 33), (
        "the chip's outline is not the panel's black #191E21"
    )


def test_the_device_chip_snaps_only_what_it_painted_and_keeps_its_corners(
    tmp_path: Path,
):
    """Inside the chip's rect: the pixels the chip painted are exactly its two
    tones, and the corner notches carry the dithered base's own bytes.

    Palette membership is not the claim here: a mid-blend between the panel
    white and black is nearer to blue than to either chip tone, so a snap to
    the nearest of the six device colours keeps the file inside the palette
    while drawing the glyph edges in inks the panel drives but the chip is not
    drawn in. Every pixel the chip painted is therefore exactly the panel white
    #E8E8E8 or the panel black #191E21; the notches inside the rounded corners
    are pixels the chip never painted, and they are the dithered base — the
    corners reveal it, they are not squared over it.
    """
    renditions = {
        PANEL.name: rendered(
            tmp_path, PANEL.name, width_px=800, height_px=480, prompt=PANEL_PROMPT
        ),
        BANNER.name: rendered(
            tmp_path, BANNER.name, width_px=1600, height_px=480, prompt=BANNER_PROMPT
        ),
    }
    # A base the dither keeps off the chip's two tones: the gradient stand-in
    # dithers to white and black under the chip, and a notch squared over a
    # white base still equals it, so on that base the notches' claim would pass
    # without the chip ever leaving them alone. Red dithers to a device colour
    # that is neither tone, and the notches can only reveal it.
    buffer = BytesIO()
    Image.new("RGB", (800, 480), (255, 0, 0)).save(buffer, format="PNG")
    renditions[PANEL.name].image_path.write_bytes(buffer.getvalue())

    publish(tmp_path, renditions=renditions, overlay_font=FONT)

    x0, y0, chip_w, chip_h = _chip_box(800, 480)
    with Image.open(tmp_path / device_file_name(DAY)) as device:
        rgb = device.convert("RGB")
    with Image.open(tmp_path / panel_name(DAY)) as panel:
        dithered = recolor_image(panel, SPECTRA6)

    # The painted mask, from the same layer the writer composited: the box and
    # the weather are the ones the publish step drew with.
    box, chip_layer = _draw_chip(
        dithered.convert("RGBA"), weather(), FONT, PANEL_WHITE, PANEL_BLACK
    )
    assert box == (x0, y0, chip_w, chip_h), "the mask is not the chip the file was written with"
    alpha = chip_layer.getchannel("A").load()
    device_pixels = rgb.load()
    base_pixels = dithered.convert("RGB").load()
    tones = {PANEL_WHITE, PANEL_BLACK}
    for y in range(chip_h):
        for x in range(chip_w):
            pixel = device_pixels[x0 + x, y0 + y]
            if alpha[x, y] == 0:
                assert pixel == base_pixels[x0 + x, y0 + y], (
                    f"the chip's notch at {(x0 + x, y0 + y)} does not reveal the dithered base"
                )
            else:
                assert pixel in tones, (
                    f"the chip painted {(x0 + x, y0 + y)} in {pixel}, "
                    f"neither of its two tones"
                )


def test_the_device_file_stays_inside_the_spectra6_palette_with_a_chip(tmp_path: Path):
    """Every byte the chip composite leaves is one of the six device colours.

    The panel draws the device file's bytes as they arrive and does no image
    processing of its own, so a colour outside the six the dither writes is a
    colour no ink was measured for. The chip's antialiased glyph edges and
    rounded-corner blends are the only source of such bytes once the dither has
    run, and the chip's painted pixels are reduced to its two tones before it is
    written, its corner notches carrying the dithered base's own bytes; this
    asserts the palette of the whole file, chip included.
    """
    publish(tmp_path, renditions=drawn(tmp_path), overlay_font=FONT)

    with Image.open(tmp_path / device_file_name(DAY)) as device:
        rgb = device.convert("RGB")
    palette = {
        tuple(int(colour[offset : offset + 2], 16) for offset in (1, 3, 5))
        for colour in DISPLAY_PROFILES[SPECTRA6]["color_map"].values()
    }
    assert set(rgb.get_flattened_data()) <= palette, (
        "the device file carries colours outside the Spectra6 palette"
    )


def test_a_second_device_variant_is_refused_rather_than_dithered_twice(
    monkeypatch: pytest.MonkeyPatch,
):
    """One palette writes one device file, however wide the classification grows.

    A second device variant is a second piece of hardware, and the same bytes under
    its name are a file whose inks were never measured against that device; the
    refusal is the sentence that sends whoever adds one to a dither profile rather
    than to the artefacts file alone.
    """
    monkeypatch.setattr(publish_stage, "DEVICE_VARIANTS", ("eink", "spectra6-card"))

    with pytest.raises(ValueError, match="classifies 2 device variants"):
        device_file_name(DAY)


def test_the_sidecar_records_no_device_file_the_run_may_not_have_written(tmp_path: Path):
    """The sidecar is written before the dither runs, so it claims nothing about it.

    A day whose dither failed and a day published before the device file existed are
    two facts the sidecar cannot tell, and it is not the file that tries to: it is
    the seed, the weights and the payload that made a drawing explainable, and the
    gallery — rebuilt from the files on the volume — is what names a day's renditions.
    """
    publish(tmp_path)

    record = provenance(tmp_path)
    assert "device_file" not in record
    assert record["renditions"][PANEL.name]["file"] == panel_name(DAY)


def test_a_device_file_that_cannot_be_dithered_leaves_no_panel_and_no_scratch(
    tmp_path, monkeypatch
):
    """The dither runs before the panel is named, and a failed one is staged away.

    A day whose device file failed is a day the next run draws again; a day whose
    panel arrived is a day nothing returns to, because a second run finds the panel
    and skips. A half-written dither under the scratch name is the one thing that
    must not stay: no page can be built from it and nothing will overwrite it.
    """
    save = Image.Image.save

    def device_file_that_cannot_be_saved(self, fp, *args, **kwargs):
        if device_file_name(DAY) in str(fp):
            raise OSError(28, "No space left on device")
        return save(self, fp, *args, **kwargs)

    monkeypatch.setattr(Image.Image, "save", device_file_that_cannot_be_saved)

    with pytest.raises(OSError, match="No space left"):
        publish(tmp_path)

    assert not (tmp_path / panel_name(DAY)).exists()
    assert not (tmp_path / GALLERY_NAME).exists()
    assert list(tmp_path.glob("*.tmp")) == []
    # The sidecar is the one artefact that got there before the failure, and the
    # dither is not in it: what a reader may not be left believing is that a day
    # has a device file because one was written.
    assert "device_file" not in json.loads((tmp_path / provenance_name(DAY)).read_text(encoding="utf-8"))


def test_the_banner_is_the_second_drawing_and_not_a_band_cut_from_the_panel(tmp_path: Path):
    """The banner's pixels are the banner render's pixels, and cannot be the panel's.

    The panel these fixtures are drawn at is 64 px wide and the banner is 192, so no
    crop of the one is the other — which is the property the crop machinery used to
    guarantee the opposite of, and the reason it is deleted rather than defaulted.
    """
    renditions = drawn(tmp_path)
    drawn_edge = left_edge(renditions[BANNER.name].image_path)

    publish(tmp_path, renditions=renditions)

    banner = tmp_path / banner_name(DAY)
    assert image_size(banner) == BANNER_PX
    assert image_size(tmp_path / panel_name(DAY)) == PANEL_PX
    assert left_edge(banner) == drawn_edge


def test_the_publish_stage_cuts_no_banner_any_more(tmp_path: Path):
    """The crop is gone, and a reintroduced one would be published as a drawing.

    A band cut from the panel and saved under `panel-<day>-banner.png` claims to be
    the 3:1 drawing the caption composed for and is a third of one; the published
    names cannot tell the two apart, so this assertion is what can.
    """
    for gone in ("BANNER_ASPECT", "BANNER_ANCHOR", "_banner_crop"):
        assert not hasattr(publish_stage, gone), gone


def test_the_thumbnail_is_the_panel_smaller_and_never_bigger(tmp_path: Path):
    big = tmp_path / "big"
    publish(big, renditions=drawn(big, panel_px=(800, 480)))
    assert image_size(big / thumb_name(DAY)) == (THUMB_MAX_PX, 307)

    small = tmp_path / "small"
    publish(small, renditions=drawn(small, panel_px=(64, 64)))
    assert image_size(small / thumb_name(DAY)) == (64, 64)


def test_the_thumbnail_is_cut_from_the_panel_and_not_from_the_banner(tmp_path: Path):
    """The tile is the wall's picture smaller, so it carries the panel's shape.

    The banner is 3:1 and the panel 5:3, and a tile of either is 512 px wide: the
    aspect ratio is the only thing that shows which bytes it was cut from.
    """
    publish(tmp_path, renditions=drawn(tmp_path, panel_px=(800, 480), banner_px=(1536, 512)))

    width, height = image_size(tmp_path / thumb_name(DAY))
    assert (width, height) == (THUMB_MAX_PX, 307)
    assert abs(width / height - 800 / 480) < 0.01


def test_the_gallery_lists_every_day_the_volume_holds(tmp_path: Path):
    publish(tmp_path, day=date(2026, 3, 7))
    publish(tmp_path, day=date(2026, 3, 8))

    gallery = read_gallery(tmp_path)

    assert [entry["day"] for entry in gallery["days"]] == ["2026-03-08", "2026-03-07"]
    assert gallery["days"][0]["variants"] == {
        "full": "panel-2026-03-08.png",
        "banner": "panel-2026-03-08-banner.png",
        "thumb": "panel-2026-03-08-thumb.png",
        "eink": "panel-2026-03-08-eink.png",
    }
    assert gallery["days"][0]["prompt"] == "panel-2026-03-08.prompt.json"


def test_a_day_missing_a_variant_lists_only_the_variants_it_holds(tmp_path: Path):
    """A day drawn before a variant existed is a day with the variants it has.

    Naming a file the volume does not hold turns one interrupted nightly into a
    broken image on every page that reads the index. The device file is the variant
    this is load-bearing for: the archive holds days it was never run for, and none
    is backfilled.
    """
    earlier = date(2026, 3, 7)
    publish(tmp_path, day=earlier)
    (tmp_path / banner_name(earlier)).unlink()
    (tmp_path / device_file_name(earlier)).unlink()

    publish(tmp_path)

    record = read_gallery(tmp_path)["days"][1]
    assert record["day"] == "2026-03-07"
    assert sorted(record["variants"]) == ["full", "thumb"]


def test_a_banner_is_not_a_day(tmp_path: Path):
    """The index is built from full panels; a variant hangs off a day, it is not one."""
    (tmp_path / "panel-2026-03-09-banner.png").write_bytes(gradient_png(8, 8))
    (tmp_path / "panel-2026-13-45.png").write_bytes(gradient_png(8, 8))

    publish(tmp_path)

    assert [entry["day"] for entry in read_gallery(tmp_path)["days"]] == ["2026-03-08"]


def test_a_renamed_full_variant_moves_the_gallery_with_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """The days on the wall are the name the file gives the day, whatever that name is.

    The index is read back out of the volume by the same name the publish writes
    under, because a rename of `variants.full` that left an older pattern behind
    rewrites the gallery empty on a night that drew every panel: the viewer reports
    no panel, the run exits 0, and the date is never revisited.
    """
    for name in (
        "wall-2026-03-08.poster.png",
        "wall-2026-03-07.poster.png",
        "wall-2026-03-07.poster-banner.png",
        # The name the file used to carry, which is no day once the file does not.
        "panel-2026-03-06.png",
    ):
        (tmp_path / name).write_bytes(gradient_png(8, 8))

    monkeypatch.setattr(
        publish_stage,
        "_PUBLISHED",
        artefacts(
            tmp_path,
            variants={
                "full": "wall-{date}.poster.png",
                "banner": "wall-{date}.poster-banner.png",
                "thumb": "wall-{date}.poster-thumb.png",
                "eink": "wall-{date}.poster-eink.png",
            },
        ),
    )

    assert publish_stage.retained_days(tmp_path) == (date(2026, 3, 8), date(2026, 3, 7))


def test_the_retention_window_is_a_value_and_not_a_deletion(tmp_path, monkeypatch):
    """The volume keeps every panel; a window only decides what the index names."""
    publish(tmp_path, day=date(2026, 3, 6))
    publish(tmp_path, day=date(2026, 3, 7))

    monkeypatch.setattr(publish_stage, "RETAINED_PANEL_DAYS", 1)
    publish(tmp_path, day=date(2026, 3, 8))

    gallery = read_gallery(tmp_path)
    assert [entry["day"] for entry in gallery["days"]] == ["2026-03-08"]
    assert gallery["retained_days"] == 1
    assert (tmp_path / panel_name(date(2026, 3, 6))).is_file()


def test_a_gallery_that_cannot_be_renamed_keeps_the_previous_index(tmp_path, monkeypatch):
    """The index is the publish's last write, so a death inside it is not its own state.

    The panel took its published name before this write, so the nightly that follows
    finds it and skips the day: nothing rewrites the index again. What a reader may
    be left with is the previous whole index — a day short, every entry in it true —
    and never the truncated one the wall prints as unreadable until a hand redraws.
    """
    publish(tmp_path, day=date(2026, 3, 7))
    before = read_gallery(tmp_path)

    real_replace = publish_stage.replace

    def gallery_that_dies_mid_write(source: Path, target: Path) -> None:
        if target.name == GALLERY_NAME:
            raise OSError(137, "Killed")
        real_replace(source, target)

    monkeypatch.setattr(publish_stage, "replace", gallery_that_dies_mid_write)

    with pytest.raises(OSError, match="Killed"):
        publish(tmp_path, day=date(2026, 3, 8))

    assert (tmp_path / panel_name(date(2026, 3, 8))).is_file()
    assert read_gallery(tmp_path) == before
    assert [entry["day"] for entry in before["days"]] == ["2026-03-07"]


def test_the_gallery_rebuild_holds_the_lock_through_its_scan_and_replace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """A manual re-run overlaps the scheduled night, so the lock is what keeps the two rebuilds from losing each other's writes.

    The RUNBOOK's redraw is a Job created from the nightly CronJob: the CronJob's
    own `concurrencyPolicy: Forbid` reaches only the CronJob's past runs, never
    the redraw's, so both runs can be rebuilding the index at once. A run that
    scanned the volume before the other run's panel landed and replaced the
    gallery after the other run's rebuild drops that day from the index until
    the next rebuild. The probe descriptor below stands in for the overlapping
    run: its non-blocking attempt must fail at both ends of the critical section
    — at the scan, where a stale snapshot is taken, and at the replace, where a
    stale snapshot would land — on the same lockfile.
    """
    publish(tmp_path, day=date(2026, 3, 7))

    probed: list[bool] = []

    def probe_the_lock() -> None:
        with (tmp_path / publish_stage._GALLERY_LOCK_NAME).open("a") as probe:
            try:
                flock(probe, LOCK_EX | LOCK_NB)
            except BlockingIOError:
                probed.append(True)
            else:
                probed.append(False)

    real_retained_days = publish_stage.retained_days
    real_write_json = publish_stage._write_json

    def probe_at_the_scan(directory: Path):
        probe_the_lock()
        return real_retained_days(directory)

    def probe_at_the_replace(path: Path, record: dict[str, object]) -> None:
        if path.name == GALLERY_NAME:
            probe_the_lock()
        real_write_json(path, record)

    monkeypatch.setattr(publish_stage, "retained_days", probe_at_the_scan)
    monkeypatch.setattr(publish_stage, "_write_json", probe_at_the_replace)

    publish(tmp_path, day=date(2026, 3, 8))

    assert probed == [True, True]


def test_the_gallery_lock_is_released_when_the_rebuild_ends(tmp_path: Path):
    """The lock is held for one rebuild and no longer: a writer that ended must not wedge the other."""
    publish(tmp_path)

    with (tmp_path / publish_stage._GALLERY_LOCK_NAME).open("a") as probe:
        flock(probe, LOCK_EX | LOCK_NB)  # must not raise: the rebuild that ran let go


def test_the_prompt_artefact_is_the_public_half_of_the_sidecar(tmp_path: Path):
    publish(tmp_path)

    assert prompt(tmp_path) == {
        "for_day": "2026-03-08",
        "prompt": "a rainy street",
        "seed": 20260308,
        "style": "risograph",
        "activity": "an ambush from behind the sofa",
        "weather_words": "Rain · rain continuing after dark",
        "occasion": "Birthday dinner",
        "renditions": {
            "panel": {
                "file": "panel-2026-03-08.png",
                "prompt": PANEL_PROMPT,
                "width_px": PANEL_PX[0],
                "height_px": PANEL_PX[1],
                "placeholder": False,
                "dropped": False,
            },
            "banner": {
                "file": "panel-2026-03-08-banner.png",
                "prompt": BANNER_PROMPT,
                "width_px": BANNER_PX[0],
                "height_px": BANNER_PX[1],
                "placeholder": False,
                "dropped": False,
            },
        },
    }


def test_the_prompt_artefact_holds_no_path_and_no_report_address(tmp_path: Path):
    """The assertion that decides whether this file may be served at all.

    The sidecar written by the same call holds every string on this list, and the
    viewer refuses to serve it. The artefact is the curated counterpart, so the
    line is not a blacklist of paths: nothing published is a path, an address or a
    mailbox, whatever the caption happens to be about.
    """
    publish(tmp_path, payloads=PAYLOADS)

    published = prompt_text(tmp_path)
    for private in PRIVATE:
        assert private not in published

    for value in strings(prompt(tmp_path)):
        assert not value.startswith("/"), value
        assert "@" not in value, value
        assert "://" not in value, value

    sidecar = (tmp_path / provenance_name(DAY)).read_text(encoding="utf-8")
    assert REPORT_INBOX in sidecar
    assert REFERENCE_PHOTO in sidecar


def test_a_placeholder_rendition_is_published_beside_the_one_that_arrived(tmp_path: Path):
    """One drawing that refused is a flat band beside the drawing that did not.

    The day still publishes, and both records say which of the two is flat: a
    placeholder nobody can identify afterwards is a picture of nothing hanging on
    the wall with a sidecar that claims it was drawn.
    """
    publish(tmp_path, renditions=refused_banner(tmp_path))

    assert image_size(tmp_path / banner_name(DAY)) == (BANNER.width_px, BANNER.height_px)
    assert image_size(tmp_path / panel_name(DAY)) == PANEL_PX

    records = provenance(tmp_path)["renditions"]
    assert records[BANNER.name]["placeholder"] == "sd-cli: sd-cli exited 139: CUDA out of memory"
    assert records[BANNER.name]["weights"] == []
    assert records[PANEL.name]["placeholder"] is None
    assert prompt(tmp_path)["renditions"][BANNER.name]["placeholder"] is True
    assert prompt(tmp_path)["renditions"][PANEL.name]["placeholder"] is False


def test_a_day_with_no_sky_publishes_no_weather_words(tmp_path: Path):
    """A refused sky has no words to publish, and the artefact says so rather than inventing."""
    skyless = DayContext(
        for_day=DAY,
        timezone="America/New_York",
        weather=None,
        weather_refusals=("open-meteo was unreachable",),
    )

    publish_panel(
        skyless,
        caption(),
        drawn(tmp_path),
        {},
        scene=SCENE,
        scene_origin=ORIGIN,
        output_dir=tmp_path,
        report_address=REPORT_INBOX,
    )

    assert prompt(tmp_path)["weather_words"] is None
