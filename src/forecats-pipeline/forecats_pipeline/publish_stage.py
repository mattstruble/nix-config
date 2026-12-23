"""Stage 4: put the day where it is read, and write down how it was made.

The day arrives as two drawings of one scene brief: the panel, at the shape the
wall has, and the banner, at the 3:1 shape a page's header has. They are two
drawings because a diffusion model draws one seed at one aspect ratio and cannot
redraw that same picture wider; the crop this stage used to cut from the panel's
bytes is what they replaced, and it cost two-thirds of a picture to get a band
across the faces.

The thumbnail is the one rendition still derived, and it is derived from the
panel's own bytes: the gallery tile is the panel smaller and never a second
drawing of the scene, and never the dithered device file either.

The device file is the other rendition written from the day's bytes, and it is
the base render one Spectra6 dither pass away, with the weather chip composited
over the dither when the day carries one. Two constraints decide that order and
the chip's tones: the device file must carry device colors, so the chip is drawn
in the panel's own white and black rather than dithered through the palette, and
flat text under a dither is noise, so the chip is composited over the dither
rather than under it. The panel is drawn at the device's own shape, so nothing
but the dither lies between the picture the wall shows and the picture the panel
drives its inks with. It takes its own name and the panel keeps the name the day
is fetched by, so the surface a browser reads is the clean render and the dither
is only ever what the hardware is fed.

The provenance sidecar is what makes a wrong picture explainable afterwards —
which template, which seed, which weights, which reference photos, who invented
the scene, and the raw payload each source actually answered with, beside the
address a viewer writes to when they believe the picture should not exist. It is
the private half, and the prompt artefact beside the panel is its public
counterpart: the words that were the prompt, and the few facts the picture is a
picture of, with no path and no address in it. Nothing here serves the sidecar.

The freshness artefact is what makes a *stopped* pipeline visible: a panel that
has not been redrawn for nine days looks exactly like one that was, and the only
difference a viewer can see is the timestamp beside it. So the timestamp is
published as a separate, always-current file rather than being something a reader
has to trust the PNG about. It names each of the day's renditions and says whether
that rendition is a drawing or a stand-in, and whether its bytes were refused and
nothing published for it at all, because a flat banner beside a drawn panel is the
same always-current file claiming a healthy night, and it is the one surface a night
like that is read from.

The gallery is what makes the volume a history rather than a wall: one file
naming every day the household holds a panel for and the renditions of it that
exist. It is written here, by the step that wrote the panel, and never by a
server listing the directory at request time — a listing names every date there
has a panel and serves the sidecar beside it, which is the thing the viewer's
whitelist exists to refuse.
"""

import json
import re
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from enum import StrEnum
from fcntl import LOCK_EX, LOCK_UN, flock
from os import close, fchmod, replace
from pathlib import Path
from shutil import move
from tempfile import mkstemp
from typing import IO, assert_never

from PIL import Image

from day_context import PrecipitationPhase, WeatherCondition
from forecats_pipeline.contracts import (
    BANNER,
    PANEL,
    Caption,
    DayContext,
    PipelineRefusal,
    Published,
    Rendered,
    Scene,
    SceneOrigin,
    Staleness,
    WeatherToday,
)
from forecats_pipeline.overlay_stage import overlay_forecast, panel_occasion
from forecats_pipeline.render_stage import REPORT_ADDRESS_ENV
from image_processing import DISPLAY_PROFILES, SPECTRA6, recolor_image

__all__ = [
    "DEVICE_VARIANTS",
    "FRESHNESS_NAME",
    "GALLERY_NAME",
    "PANEL_BLACK",
    "PANEL_VARIANT",
    "PANEL_WHITE",
    "RETAINED_PANEL_DAYS",
    "THUMB_MAX_PX",
    "THUMB_VARIANT",
    "WEATHER_VARIANT",
    "banner_name",
    "device_file_name",
    "existing_panel",
    "from_sidecar",
    "panel_name",
    "prompt_name",
    "provenance_name",
    "publish_panel",
    "read_freshness",
    "read_gallery",
    "rendition_file",
    "retained_days",
    "thumb_name",
    "variant_names",
    "weather_name",
]

# The one part of a published name that moves from day to day.
_DATE_PLACEHOLDER = "{date}"

# The artefacts file's own name, spelled out by every refusal that comes out of
# reading it, because it is the file a person has to edit.
_PUBLISHED_FILE = "published-artefacts.json"


def _required(spec: Mapping[str, object], key: str) -> object:
    """One key of the artefacts file, or a refusal naming the key and the file.

    The file is read at import, so a bare `KeyError` reaches every entry point of
    the pipeline including `--help`, and names a Python detail instead of the file
    to edit and the published artefact that has stopped existing.
    """
    if key not in spec:
        raise ValueError(
            f"{_PUBLISHED_FILE} carries no {key!r} key; that file is what names every "
            "published artefact — the publish step writes these names and nix renders "
            "the viewer's whitelist from the same file — so a key dropped here is an "
            "artefact nothing writes and a path a page fetches into a 404"
        )
    return spec[key]


def _reject_duplicate_private(private: tuple[str, ...]) -> None:
    """Refuse a `private` list that names the same template twice.

    A duplicate entry cannot corrupt a file — the chart blocks the deploy render
    with its own `$privateSeen` check — but the write path is the first line and
    must reject the malformed manifest itself rather than lean on a later gate.
    The check sits at the parse boundary so every entry point of the pipeline
    meets it, including `--help`, before any name is resolved.
    """
    seen: set[str] = set()
    for name in private:
        if name in seen:
            raise ValueError(
                f"{_PUBLISHED_FILE} names {name!r} twice in its `private` list; "
                "the private list is read as a set of distinct names, and an entry "
                "entered twice is a malformed list — what a duplicate proves is the "
                "malformed list and nothing more. Remove the duplicate entry"
            )
        seen.add(name)


def _around_date(name: str) -> tuple[str, str]:
    """The name split around the placeholder, as the nightly's run script and the chart's serve pattern split it.

    A name that does not split in two is a name the gallery reads no date out of.
    """
    parts = name.split(_DATE_PLACEHOLDER)
    if len(parts) != 2:
        raise ValueError(
            f"{_PUBLISHED_FILE} names a published artefact {name!r}, which carries "
            f"{len(parts) - 1} {_DATE_PLACEHOLDER} placeholders; a day is one file per "
            "date, so a dated name holds exactly one and the date is read out of the "
            "middle of it"
        )
    return parts[0], parts[1]


@dataclass(frozen=True)
class _PublishedArtefacts:
    """The published vocabulary, read out of the file that ships beside this module.

    Every name this module writes is a field of it: the two undated artefacts, every
    variant, the prompt artefact, the private artefacts, and which variants are the
    day's own picture, the gallery tile and the device file. Nothing below holds a
    name of its own, because the same file is what nix renders the viewer's whitelist
    from (`nix/services/k3s.nix`) and the chart refuses a name outside it; a name
    kept twice is a second answer to "what is the day called", and the two disagree
    on the day one of them is edited, which is a panel a page cannot fetch.
    """

    manifest: str
    freshness: str
    variants: Mapping[str, str]
    panel_variant: str
    tile_variant: str
    device_variants: tuple[str, ...]
    prompt: str
    provenance: str
    private: tuple[str, ...]

    @classmethod
    def read(cls, path: Path) -> "_PublishedArtefacts":
        raw: Mapping[str, object] = json.loads(path.read_text(encoding="utf-8"))
        private = tuple(_required(raw, "private"))
        _reject_duplicate_private(private)
        return cls(
            manifest=_required(raw, "manifest"),
            freshness=_required(raw, "freshness"),
            variants=_required(raw, "variants"),
            panel_variant=_required(raw, "panel_variant"),
            tile_variant=_required(raw, "tile_variant"),
            device_variants=tuple(_required(raw, "device_variants")),
            prompt=_required(raw, "prompt"),
            provenance=_required(raw, "provenance"),
            private=private,
        )

    def template(self, variant: str) -> str:
        """The variant's published name, with the day placeholder still in it.

        A name built for a variant the file does not carry is a file no page can be
        shown — the viewer answers the whitelist nix renders from this file and
        nothing else — so a missing variant is refused at the write instead.
        """
        if variant not in self.variants:
            raise ValueError(
                f"{_PUBLISHED_FILE} names no {variant!r} variant, so nothing publishes a "
                "file a page could fetch for it; that file "
                "(src/forecats-pipeline/forecats_pipeline/published-artefacts.json) is "
                f"what names a variant, and it holds {', '.join(sorted(self.variants))}"
            )
        return self.variants[variant]

    def panel_glob(self) -> str:
        """What a volume listing asks for to find a day: the full variant around a `*`."""
        prefix, suffix = _around_date(self.template(self.panel_variant))
        return f"{prefix}*{suffix}"

    def panel_day_pattern(self) -> re.Pattern[str]:
        """The full variant's name as the test for "this file is a day", capturing its date.

        The banner and the thumbnail are not days, so the match is on the whole name
        and not on a prefix — and the whole name is the file's, because a pattern
        that kept an older one rewrites the gallery empty on a night that drew every
        panel, and exits 0.
        """
        prefix, suffix = _around_date(self.template(self.panel_variant))
        return re.compile(
            rf"\A{re.escape(prefix)}(\d{{4}}-\d{{2}}-\d{{2}}){re.escape(suffix)}\Z"
        )


# The one read of the artefacts file: every name this module writes, and every name
# it looks for on the volume, comes out of this object.
_PUBLISHED = _PublishedArtefacts.read(Path(__file__).with_name(_PUBLISHED_FILE))

FRESHNESS_NAME = _PUBLISHED.freshness
GALLERY_NAME = _PUBLISHED.manifest

# The volume keeps every panel, and the gallery lists every panel the volume
# keeps. A window is a value here rather than a change here: set it to N and the
# gallery lists the newest N days while the older PNGs stay on the wall, unserved
# and unlisted, until somebody decides what to do with them.
RETAINED_PANEL_DAYS: int | None = None

# The edge a gallery tile is drawn at.
THUMB_MAX_PX = 512

# The variant keys this module writes a file under by name rather than by
# enumeration: which key is the day's own picture and which is the gallery tile
# are fields of the artefacts file, beside the keys themselves. Renaming a
# variant there renames the published file and the served path together, and a key
# the file no longer carries is refused by `_variant_file` rather than published
# under a name invented here.
PANEL_VARIANT = _PUBLISHED.panel_variant
THUMB_VARIANT = _PUBLISHED.tile_variant

# The variant the weather composite is published under. A key of the artefacts
# file's `variants` map rather than a name of this module's own: `_variant_file`
# refuses a key the file no longer carries, so renaming the variant there is
# refused here on the write instead of publishing under a stale name.
WEATHER_VARIANT = "weather"

# The variants written for a piece of hardware rather than for a reader, and so
# the names a page must never draw: what a browser is shown is the clean render a
# device file was dithered from. The artefacts file classifies once and carries
# that classification to the chart, which reads the file and imports no Python;
# this is the same answer read out of it, not a second one to keep in step.
DEVICE_VARIANTS: tuple[str, ...] = _PUBLISHED.device_variants


# The chip the device file carries is drawn in the panel's own tones: the white
# and black the Spectra6 color map drives the inks with, read out of the same
# map the dither quantises against, so the chip's two tones are the two tones
# the dither would give white and black.
_SPECTRA6_COLOR_MAP = DISPLAY_PROFILES[SPECTRA6]["color_map"]


def _device_color(hex_color: str) -> tuple[int, int, int]:
    return tuple(int(hex_color[offset : offset + 2], 16) for offset in (1, 3, 5))


PANEL_WHITE = _device_color(_SPECTRA6_COLOR_MAP["#FFFFFF"])
PANEL_BLACK = _device_color(_SPECTRA6_COLOR_MAP["#000000"])


class _ByteCause(StrEnum):
    """Why a rendition's bytes cannot be published: one member per answer `_bytes_refusal` gives.

    What a member costs the day is decided in `_refuses_the_day`, which names every
    member and has no default. A member added here and not answered there is a run
    that stops on the omission, never a rendition dropped from the day quietly.
    """

    DECODE = "decode"
    SHAPE = "shape"


def _stamp(template: str, day: date) -> str:
    """One published name for one day: the artefacts file's name with the date in it.

    The one substitution a name needs, and the same one the nightly's run script and
    the chart's serve pattern make on the same file.
    """
    return template.replace(_DATE_PLACEHOLDER, day.isoformat())


def variant_names(day: date) -> dict[str, str]:
    """Every rendition of one day's panel, keyed by variant.

    The names are the artefacts file's with the day stamped into them, and that
    file is the whole vocabulary: a variant is added by writing its name there and
    nowhere else here, because it is also the file nix renders the viewer's
    whitelist from.

    A map keyed by the variant rather than one field per rendition, because the
    e-ink derivative is a key and not a schema change: the gallery, and anything
    reading it, takes whatever variants a day holds.
    """
    return {variant: _stamp(name, day) for variant, name in _PUBLISHED.variants.items()}


def _variant_file(day: date, variant: str) -> str:
    """The published name of one variant, or a refusal naming the file to edit."""
    return _stamp(_PUBLISHED.template(variant), day)


def rendition_file(day: date, rendition: str) -> str:
    """The published name one rendered rendition of `day` is written under.

    A rendition's name is its variant key, except the day's own drawing: the render
    stage calls it `panel` and the day is published under `full`, because what a
    page hangs beside the day's name is the whole picture whatever shape the render
    drew it at. A rendition the artefacts file does not name is refused rather than
    written under a name derived from the rendition's own.
    """
    return _variant_file(day, PANEL_VARIANT if rendition == PANEL.name else rendition)


def panel_name(day: date) -> str:
    return _variant_file(day, PANEL_VARIANT)


def banner_name(day: date) -> str:
    return rendition_file(day, BANNER.name)


def thumb_name(day: date) -> str:
    return _variant_file(day, THUMB_VARIANT)


def weather_name(day: date) -> str:
    return _variant_file(day, WEATHER_VARIANT)


def device_file_name(day: date) -> str:
    """The device file's name: the day's picture one dither pass away.

    Named by its variant and not off the panel, because the file is what the
    hardware is fed and never the surface a browser reads. Which variant that is
    is the artefacts file's classification, and this module runs one dither
    profile: `SPECTRA6` in `image_processing` is the only palette this repo holds,
    so a file that classifies a second device variant is refused here rather than
    published as a copy of the first under a second name.
    """
    if len(DEVICE_VARIANTS) != 1:
        raise ValueError(
            f"published-artefacts.json classifies {len(DEVICE_VARIANTS)} device variants "
            f"({', '.join(DEVICE_VARIANTS) or 'none'}) and this module writes one dithered "
            "file per day from one palette; a second device variant is a second piece of "
            "hardware, which is a second profile in image_processing and a second set of "
            "bytes, not the same bytes under a second name"
        )
    return _variant_file(day, DEVICE_VARIANTS[0])


def prompt_name(day: date) -> str:
    """The prompt artefact's name, read from the file the chart renders its whitelist from.

    Never cut off the panel's name: a `prompt` edited in that file moves the served
    name, and a name derived off the panel moves only one of the two, leaving the
    page to fetch the new name into a 404 while the publish keeps writing the old.
    """
    return _stamp(_PUBLISHED.prompt, day)


def provenance_name(day: date) -> str:
    """The provenance sidecar's name: the artefacts file's `provenance`, stamped.

    Read out of its own key for the same reason the prompt artefact is — the
    panel's name decides neither — and selected by that key rather than by a place
    in the private list, which holds every private name the file classifies and
    grows as artefacts are classified into it. The classification itself is the
    check below: a provenance name the file does not carry in `private` is refused,
    because that list is what the viewer renders its unserved names from and a
    private file left out of it is a file the whitelist serves.
    """
    _classified_private(_PUBLISHED.provenance, "provenance")
    return _stamp(_PUBLISHED.provenance, day)


def _classified_private(template: str, key: str) -> None:
    """Refuse a private artefact the file does not classify in its `private` list.

    The list is what the chart renders the viewer's unserved names from, and the
    only thing standing between a private write and the served directory is that
    the name is in it: a private name left out of the list is a file the whitelist
    answers, and the record it carries — a feed payload, a report address, the
    queried place — goes out with it. The check sits at the name, so every writer
    of a private artefact meets it before the first byte lands.
    """
    if template not in _PUBLISHED.private:
        raise ValueError(
            f"{_PUBLISHED_FILE} names {key!r} as {template!r} and its `private` list "
            f"({', '.join(_PUBLISHED.private) or 'empty'}) does not carry that name; "
            "the private list is what the chart renders the viewer's unserved names "
            "from, so add the name to it or the write is refused rather than staging "
            "a private file into a served directory"
        )


def existing_panel(day: date, output_dir: Path) -> Path | None:
    """The panel this run would have written, if it is already there.

    Existence is the whole test: the file is named by date, so a second run for
    a date would overwrite the only record of the first one. It is the test for a
    backfill too, and nothing in this repository deletes a published file — the
    recovery sequence in `RUNBOOK.md` is a hand deleting it.
    """
    candidate = output_dir / panel_name(day)
    return candidate if candidate.is_file() else None


def publish_panel(
    context: DayContext,
    caption: Caption,
    rendered: Mapping[str, Rendered],
    payloads: dict[str, object],
    *,
    scene: Scene,
    scene_origin: SceneOrigin,
    output_dir: Path,
    report_address: str,
    weather_card: bytes | None = None,
    overlay_font: Path | None = None,
    published_at: datetime | None = None,
) -> Published | PipelineRefusal:
    """Write the day's renditions, their two records, and the gallery.

    `rendered` is keyed by rendition name and holds what the render stage drew —
    a placeholder is a `Rendered` too, carrying the reason it stands in for a
    drawing, and the day publishes with it rather than without the rendition that
    refused. A key is the `Rendered.rendition` of the value it keys, and a call where
    the two disagree is refused here: every name below — the file written, the sidecar
    entry, the freshness record a page joins to the gallery on — is read off the
    `Rendered`, so the key is the call's order and never a second name for a picture.

    `weather_card` is the weather composite — the base render with the caption
    strip composited onto it — or None when the day carries no strip. With one, it
    is published as the day's weather variant. The device file is dithered from
    the base render either way, with the chip composited over the dither when
    `overlay_font` and the day's forecast are both there: the device file must
    carry device colors, and flat text under a dither is noise.

    `overlay_font` is the font the chip is drawn in, or None when the plate is
    off; with it and a forecast the device file carries the chip in the panel's
    own white and black, and without either the device file is the panel's own
    bytes dithered.

    The panel is never one of those placeholders: see `_panel_of`. A rendition whose
    own bytes cannot be published is answered by `_publishable_renditions`, which
    returns the day's refusal for a cause that refuses the day — this call then
    returns it having written nothing at all — and the dropped rendition, beside the
    ones to write, for a cause that drops one.
    """
    _require_rendition_identity(rendered)
    _named_not_addressed(payloads)
    if not report_address.strip():
        # The obligation is on the published picture, so the check sits at the write
        # and not only at the render: a panel nobody can object to is the state the
        # model grant forbids, and it is reached as easily by a caller that forgot an
        # argument as by a configuration that never had one.
        raise ValueError(
            "report_address must name the inbox a viewer reports a suspected violation of "
            f"the model grant to; {REPORT_ADDRESS_ENV} carries it to the pipeline, and "
            "nothing is published beside the panel until it is set"
        )
    panel = _panel_of(rendered)
    renditions = _publishable_renditions(rendered)
    if isinstance(renditions, PipelineRefusal):
        return renditions
    # Read out before the first write: `rendition_file` refuses a rendition the
    # artefacts file does not name, and a refusal raised here is one that leaves the
    # sidecar, the tile and the dither unwritten rather than half a day behind.
    rendition_states = _rendition_states(context.for_day, renditions)
    rendered_at = published_at or datetime.now(UTC)
    if rendered_at.tzinfo is None or rendered_at.utcoffset() is None:
        raise ValueError("published_at must be timezone-aware; it is what staleness is measured from")

    output_dir.mkdir(parents=True, exist_ok=True)
    staleness = Staleness(rendered_at=rendered_at, age_hours=0.0)
    panel_path = output_dir / panel_name(context.for_day)
    provenance_path = output_dir / provenance_name(context.for_day)
    # The sidecar is written first and the panel last, and every other file lands
    # between them. A panel that got there with no sidecar beside it is a picture
    # nobody can explain and nobody can report — the state the model grant forbids —
    # and the nightly cannot recover from it: see `existing_panel`. Anything else
    # that failed to be written is the failure left behind instead: nothing shows,
    # the renders are still under their scratch names, and the next run writes all
    # of them again.
    _write_json(
        provenance_path,
        {
            "for_day": context.for_day.isoformat(),
            "timezone": context.timezone,
            "template_hash": caption.template_hash,
            "style": caption.style,
            # How the picture was made, beside the style name: the directives a
            # re-render of this date reproduces, so the sidecar explains the
            # picture and not only the medium it was drawn in.
            "style_directives": scene.style,
            # The hour the scene declared, and empty when it declared none: the
            # caption reads an empty value as day, so a sidecar showing one is a
            # record that the answer missed the field rather than that the day
            # was drawn in daylight by choice.
            "time_of_day": scene.time_of_day,
# Who invented the scene, and why the table answered instead of a model: the
# run prints the same fact, and the pod that prints it is deleted once the
# claimer has read the Job's verdict.
"scene": asdict(scene_origin),
            "report_address": report_address.strip(),
            "weather": asdict(context.weather) if context.weather else None,
            "occasions": [asdict(occasion) for occasion in context.occasions],
            "weather_refusals": list(context.weather_refusals),
            "calendar_refusals": list(context.calendar_refusals),
            "payloads": payloads,
            # One entry per published rendition, each the payload that rendition's
            # own render was drawn from: the two share a seed, a style and a set of
            # weights, and differ in the frame, the clause that asked for it, and
            # whether anything was drawn at all. A rendition the guard refused has no
            # entry, because an entry names the file it would have been published
            # under and this file is written before any of them exist.
            "renditions": {
                name: _cli_record(context.for_day, source)
                for name, source in renditions.to_publish.items()
            },
            # No entry for the device file. This file is written before any of the
            # day's pictures exist, and the dither carries no fact of its own to
            # record — the panel's bytes, one profile, and the chip when the day
            # carries one are the whole recipe — so an entry here would be a claim
            # about a file this run had not yet written.
            # `gallery.json`, rebuilt from the files that are on the volume, is what
            # says a day holds one.
            "rendered_at": rendered_at.isoformat(),
        },
    )
    _write_json(
        output_dir / prompt_name(context.for_day),
        _prompt_record(context, caption, renditions, scene),
    )
    if weather_card is not None:
        _write_staged(
            output_dir / weather_name(context.for_day),
            lambda scratch: scratch.write_bytes(weather_card),
        )
    _write_thumb(panel, context.for_day, output_dir)
    _write_device_file(
        panel,
        context.for_day,
        output_dir,
        weather=context.weather,
        overlay_font=overlay_font,
    )
    _write_json(
        output_dir / FRESHNESS_NAME,
        {
            "for_day": context.for_day.isoformat(),
            "panel": panel_path.name,
            "rendered_at": rendered_at.isoformat(),
            "renderer": panel.renderer,
            "template_hash": caption.template_hash,
            "age_hours_at_write": staleness.age_hours,
            # Every rendition this run was asked to publish, a placeholder standing in
            # for a drawing and a dropped one among them: see `_rendition_states`.
            "renditions": rendition_states,
        },
    )
    # Moved, not copied: the scratch name a render drew under is a renderer
    # detail, and a published directory that keeps both is a directory where a
    # viewer has to guess which PNG is the panel. The panel goes last for the reason
    # stated beside the sidecar write above: a banner that arrived with no panel
    # beside it is invisible to the gallery and is overwritten by the next run.
    for name, source in renditions.to_publish.items():
        if name != PANEL.name:
            move(source.image_path, output_dir / rendition_file(context.for_day, source.rendition))
    move(panel.image_path, panel_path)
    # The gallery is the one file written after the panel, because it describes the
    # directory rather than the day: it lists the days whose full panel is on the
    # volume, so today counts only once it has arrived, and a rendition left
    # behind by an interrupted run is never listed. It is rebuilt whole on every
    # publish, so a run that died between the move and here is corrected by the
    # next nightly rather than staying a day short for good.
    _write_gallery(output_dir, generated_at=rendered_at)
    return Published(
        panel_path=str(panel_path),
        provenance_path=str(provenance_path),
        for_day=context.for_day,
        staleness=staleness,
    )


def _require_rendition_identity(rendered: Mapping[str, Rendered]) -> None:
    """Refuse a call that keys a rendition under a name the rendition does not carry.

    The key and `Rendered.rendition` are one fact stated twice, and the second
    statement is what every published record reads: a call where they disagree is a
    caller that iterated one surface and drew another, and what it leaves is a file
    the volume holds under one name beside records naming another — the state a page
    joins wrongly, and joins without saying so.
    """
    for key, source in rendered.items():
        if key != source.rendition:
            raise ValueError(
                f"the rendition passed under the key {key!r} carries {source.rendition!r} "
                "as its own name; a rendition is written and recorded under the name it "
                "carries, so the map is keyed by that name and by nothing else"
            )


def _panel_of(rendered: Mapping[str, Rendered]) -> Rendered:
    """The day's panel rendition, which is the file the day is named by.

    A `KeyError` here would name a Python detail; what the caller needs is that a
    day without a panel has no name to be published under and no bytes a thumbnail
    can be cut from.

    A placeholder panel is refused at the write for the cost the pipeline already
    refuses it at: the panel's name is the day's name, a later run for that date
    finds the file and skips, so a flat panel is a day that can never be drawn — and
    `freshness.json` would name the renderer of a picture nobody drew, which is the
    state the staleness alert reads as a healthy night.
    """
    if PANEL.name not in rendered:
        raise ValueError(
            f"a day is published under its {PANEL.name}'s name and its thumbnail is cut "
            f"from those bytes, so publishing needs a {PANEL.name} rendition; this call "
            f"holds {', '.join(sorted(rendered)) or 'nothing'}"
        )
    panel = rendered[PANEL.name]
    if panel.placeholder_reason is not None:
        raise ValueError(
            f"the {PANEL.name} rendition is a placeholder and not a drawing: publishing "
            "it under the day's own name leaves a day no later run redraws, beside a "
            f"freshness record naming the renderer of a picture nobody drew; refuse the "
            f"day instead ({panel.placeholder_reason})"
        )
    return panel


@dataclass(frozen=True)
class _PublishableRenditions:
    """The renditions a day is written from, and the ones its bytes were refused for.

    What `_publishable_renditions` answers a day it did not refuse with: a day it did
    refuse comes back as the refusal, so no caller reads a half of a call that
    answered by refusing the day.
    """

    to_publish: Mapping[str, Rendered]
    dropped: Mapping[str, Rendered]


def _refuses_the_day(cause: _ByteCause) -> bool:
    """Whether a rendition refused for `cause` takes the day with it, or is dropped alone.

    `DECODE` and `SHAPE` both refuse the day and no member drops one, which is the
    whole answer today and the whole policy: both causes are in the bytes, so both are
    facts about the build the render ran under and nothing here can tell one from the
    attempt that met it — an sd-cli bumped to a build that rounds to a latent grid
    writes the same wrong shape every night. Dropping the rendition on such a cause
    publishes every one of those nights the same way — banner missing, panel published,
    exit 0, the date never revisited. Refusing the day sends the run non-zero into the
    render failure the alert already reads, and the redraw either draws the day or says
    this line a second time.

    A member that dropped one would be named here instead, and the day would publish
    without the rendition: `gallery.json` is rebuilt from the files on the volume, so
    the day lists the variants it holds and no page is handed a tile it cannot decode.
    The cost is paid knowingly — a panel with no banner is a day no later run finishes
    (`existing_panel`) — and it is paid against a drawing that did arrive and would
    otherwise be thrown away with the rendition that did not.

    The `match` names every member of `_ByteCause` and has no default: a member added
    to the enum reaches `assert_never` rather than the drop branch of
    `_publishable_renditions`.
    """
    match cause:
        case _ByteCause.DECODE | _ByteCause.SHAPE:
            return True
    assert_never(cause)


def _publishable_renditions(
    rendered: Mapping[str, Rendered],
) -> _PublishableRenditions | PipelineRefusal:
    """The renditions whose bytes are the picture they would be published as, or the day's refusal.

    What a refusal costs is decided by its cause at `_refuses_the_day`; the panel is
    refused whole whatever its cause, as `_panel_of` refuses a placeholder one, because
    it is the name the day is published under and the bytes the tile and the device
    file are cut from — a day published without its panel is no day at all.

    A dropped rendition is returned as well as printed, because the print is not a
    record: a nightly's whole log is its stdout and the pod holding it is collected a
    day later. The sidecar names only the renditions that were written and the gallery
    lists only files that exist, so the two records that say a rendition was refused —
    `freshness.json` for the newest panel and the day's own prompt artefact for every
    older one — are where "the banner was refused" stops being the same published
    state as "this household never had a banner".
    """
    to_publish: dict[str, Rendered] = {}
    dropped: dict[str, Rendered] = {}
    for name, source in rendered.items():
        refusal = _bytes_refusal(source)
        if refusal is None:
            to_publish[name] = source
            continue
        cause, reason = refusal
        if name == PANEL.name or _refuses_the_day(cause):
            return PipelineRefusal(
                stage="publish",
                reason=(
                    f"{reason}; the day is refused rather than published without its "
                    f"{source.rendition}, because a {source.rendition} the publish "
                    "dropped is one no later run draws and nothing alerts on, and the "
                    "redraw that follows either draws the day or repeats this line — "
                    "which is what a build that writes this shape has to leave behind"
                ),
            )
        # The print is for whoever is watching the pod re-run the day; the entry in
        # `dropped` is what outlives the pod. The refusal text itself stays out of
        # every published record: it quotes the scratch path.
        dropped[name] = source
        print(f"publish: {name} is not published ({reason})")
    return _PublishableRenditions(to_publish=to_publish, dropped=dropped)


def _rendition_states(
    day: date,
    renditions: _PublishableRenditions,
) -> dict[str, dict[str, object]]:
    """What `freshness.json` says about every rendition this run was asked to publish.

    Keyed as the prompt artefact keys its renditions and naming for each the file it
    is published under, which is what a page joins the two records on — a dropped
    rendition included, whose file the volume does not hold and whose name is the only
    thing saying which rendition was refused.

    No entry carries a reason: a refusal quotes the scratch path the render left the
    bytes at, and this file is served beside the picture.
    """
    states: dict[str, dict[str, object]] = {}
    for was_dropped, group in ((False, renditions.to_publish), (True, renditions.dropped)):
        for name, source in group.items():
            states[name] = {
                "file": rendition_file(day, source.rendition),
                "placeholder": source.placeholder_reason is not None,
                "dropped": was_dropped,
            }
    return states


def _bytes_refusal(source: Rendered) -> tuple[_ByteCause, str] | None:
    """Why these bytes cannot be published, as which cause it is and the sentence naming the file, or `None`.

    The pixels are read and not only the header: `Image.open` parses the IHDR and
    defers the IDAT, so a file the render stopped writing halfway opens as a picture
    of the shape its header claims and only `load()` finds the bytes that are
    missing. The shape is checked against the rendition because `Rendered.width_px`
    echoes the `-W` the CLI was handed, never what it wrote; that those two can ever
    be equal is an external fact about the pinned sd-cli build — measured at both
    rendition shapes, see the note beside `contracts.RENDITIONS` — and nothing in
    this repo can confirm it.

    `DecompressionBombError` is named in the `except` because it subclasses
    `Exception` and not `OSError`, and escaping here it is a traceback where the
    nightly's log is otherwise one line naming a file.
    """
    try:
        with Image.open(source.image_path) as picture:
            picture.load()
            shape = picture.size
    except (OSError, Image.DecompressionBombError) as problem:
        return (
            _ByteCause.DECODE,
            (
                f"{source.image_path} is not a picture the {source.rendition} rendition "
                f"can be published as: {problem}"
            ),
        )
    if shape != (source.width_px, source.height_px):
        return (
            _ByteCause.SHAPE,
            (
                f"{source.image_path} decodes to {shape[0]}x{shape[1]} and not the "
                f"{source.width_px}x{source.height_px} the {source.rendition} render was "
                "asked to draw"
            ),
        )
    return None


def _cli_record(day: date, source: Rendered) -> dict[str, object]:
    """One rendition's own CLI payload, as the render stage reported sending it."""
    return {
        "file": rendition_file(day, source.rendition),
        "renderer": source.renderer,
        "prompt": source.prompt,
        "seed": source.seed,
        "width_px": source.width_px,
        "height_px": source.height_px,
        "weights": list(source.weights),
        "reference_photos": [str(photo) for photo in source.reference_photos],
        "placeholder": source.placeholder_reason,
    }


def from_sidecar(
    record: Mapping[str, object], output_dir: Path
) -> tuple[Rendered, WeatherToday | None]:
    """The panel and the day's weather, as the values the run drew and published from.

    The reader for what `_cli_record` and `asdict` write into the sidecar, and
    the only place that knows the published record's value shape: the install
    check re-runs the device-file writer over a published day through this
    reader, so a schema change breaks the round-trip test beside it rather than
    a heredoc in nix/forecats-pipeline.nix.
    """
    drawn = record["renditions"][PANEL.name]
    source = Rendered(
        rendition=PANEL.name,
        image_path=output_dir / drawn["file"],
        renderer=drawn["renderer"],
        prompt=drawn["prompt"],
        seed=drawn["seed"],
        width_px=drawn["width_px"],
        height_px=drawn["height_px"],
        weights=tuple(drawn["weights"]),
        reference_photos=tuple(Path(photo) for photo in drawn["reference_photos"]),
        placeholder_reason=drawn["placeholder"],
    )
    sky = record["weather"]
    if sky is None:
        return source, None
    return source, WeatherToday(
        condition=WeatherCondition(sky["condition"]),
        temperature_high_c=sky["temperature_high_c"],
        temperature_low_c=sky["temperature_low_c"],
        precipitation_mm=sky["precipitation_mm"],
        precipitation_probability_pct=sky["precipitation_probability_pct"],
        chip_lines=tuple(sky["chip_lines"]),
        phases=tuple(
            PrecipitationPhase(
                condition=WeatherCondition(phase["condition"]),
                starts_at=datetime.fromisoformat(phase["starts_at"]),
                ends_at=datetime.fromisoformat(phase["ends_at"]),
                precipitation_mm=phase["precipitation_mm"],
                precipitation_probability_pct=phase["precipitation_probability_pct"],
            )
            for phase in sky["phases"]
        ),
        source=sky["source"],
        fetched_at=datetime.fromisoformat(sky["fetched_at"]),
    )


def retained_days(output_dir: Path) -> tuple[date, ...]:
    """Every day the volume holds a full panel for, newest first.

    Read by the publish step, which is the only writer of the gallery. A server
    answering a request must never call this: what it would publish is the set of
    dates, which is household information and not picture information.
    """
    pattern = _PUBLISHED.panel_day_pattern()
    days = []
    for candidate in output_dir.glob(_PUBLISHED.panel_glob()):
        named = pattern.match(candidate.name)
        if named is None:
            continue
        try:
            days.append(date.fromisoformat(named.group(1)))
        except ValueError:
            # A date the calendar has never had, sitting between the two halves of
            # the full variant's name, is a file and not a day on the wall.
            continue
    days.sort(reverse=True)
    return tuple(days if RETAINED_PANEL_DAYS is None else days[:RETAINED_PANEL_DAYS])


def read_gallery(output_dir: Path) -> dict[str, object]:
    """The published index, as the publish step wrote it."""
    return json.loads((output_dir / GALLERY_NAME).read_text(encoding="utf-8"))


def read_freshness(output_dir: Path, *, now: datetime) -> Staleness:
    """How old the current panel is, as of `now`.

    A viewer calls this instead of trusting the picture. `rendered_at` is the
    fact; the age is derived from it at read time, so the artefact stays true
    however long it sits there.

    The age and nothing else: which of the day's renditions stand in for a drawing
    and which were refused outright is in the same record and is not a staleness
    fact, so a reader that needs that reads the file and not this value.
    """
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware to compare against a render")
    record = json.loads((output_dir / FRESHNESS_NAME).read_text(encoding="utf-8"))
    rendered_at = datetime.fromisoformat(record["rendered_at"])
    age_hours = (now - rendered_at).total_seconds() / 3600
    return Staleness(rendered_at=rendered_at, age_hours=age_hours)


def _named_not_addressed(payloads: dict[str, object]) -> None:
    """Refuse to publish a payload filed under the address it was fetched from.

    This directory is served to whoever can see the panel, and a private feed
    address carries the calendar's read token in its path. The check sits at the
    write rather than in a job that might not have run, and it counts the
    offending entries without naming them: the key is the secret.
    """
    addressed = [name for name in payloads if "://" in name]
    if addressed:
        raise ValueError(
            f"{len(addressed)} of {len(payloads)} payloads are filed under an address "
            "instead of a feed label; the addresses are not repeated here because a feed "
            "address is a credential, and this file is published beside the panel"
        )


def _prompt_record(
    context: DayContext,
    caption: Caption,
    renditions: _PublishableRenditions,
    scene: Scene,
) -> dict[str, object]:
    """The public half of what made this panel.

    The provenance sidecar is the other half and stays unserved: it carries the
    reference-photo paths, the weight paths, the feed payloads and the report
    address. This record is the curated counterpart — the prompt itself, the seed,
    the style, and what the day was — and none of its fields is a path or an
    address, which is the line between the two files and the whole reason both
    exist.

    The top-level prompt is the panel's, because it is the picture the page hangs;
    `renditions` names every rendition the day holds or was refused its bytes for, and
    the clause each was drawn from, which is the part a viewer reads when the banner and
    the panel disagree. A placeholder is said as a fact and not as a reason: a refusal
    quotes the paths the render could not open, and nothing published quotes a path.

    `dropped` is the fact `freshness.json` already carries, and it is carried here
    because that file is one record for the newest panel alone: a day's own artefact
    is the only place an older day keeps "this rendition's bytes were refused", and
    without it the page for that day says "no banner published" — what a household
    that never had a banner says — beside a homepage saying the render was refused.
    """
    return {
        "for_day": context.for_day.isoformat(),
        "prompt": caption.text,
        "seed": _panel_of(renditions.to_publish).seed,
        "style": caption.style,
        "activity": scene.activity,
        # The page carries the chip's own two lines and not a phrase over the day's
        # condition: the panel and this file are the two surfaces that phrase one
        # sky, and a page that disagreed with the chip is a bug a viewer can read.
        "weather_words": context.weather.forecast_words if context.weather else None,
        "occasion": panel_occasion(context.occasions),
        "renditions": {
            name: {
                "file": rendition_file(context.for_day, source.rendition),
                "prompt": source.prompt,
                "width_px": source.width_px,
                "height_px": source.height_px,
                "placeholder": source.placeholder_reason is not None,
                "dropped": was_dropped,
            }
            for was_dropped, group in (
                (False, renditions.to_publish),
                (True, renditions.dropped),
            )
            for name, source in group.items()
        },
    }


def _write_staged(destination: Path, write: Callable[[Path], None]) -> None:
    """Write `destination` by renaming a scratch file onto it, never in place.

    A reader that lands inside a truncate-then-write window gets half a document,
    and for `gallery.json` — the last write of the publish, after the panel took its
    published name — that is permanent: the next nightly finds the panel and skips
    the day before this step runs again. `replace` is the whole mechanism, so a
    reader sees the previous whole document or the new whole one.

    `mkstemp` is the whole mechanism for the other half, and it is a name. A scratch
    name derived from the destination is one name that two publishes of the same day
    both choose — a hand redraw beside the nightly, a retry beside the attempt it
    replaces — and two writers sharing it each see the other's bytes: one rename
    promotes a file the other is still writing, and one rollback unlinks a file the
    other still needs. The name `mkstemp` answers is created with `O_EXCL` and
    `O_NOFOLLOW` and carries characters nobody predicted, so a symlink planted at the
    name a writer was going to choose is neither opened nor followed out of the
    volume, and the scratch of one write is never another's target.

    The scratch keeps the published name as its prefix, so every glob that reaches a
    published name reaches what it is staged under: a process killed outright runs no
    rollback, and the `panel-<date>*` erasure glob of `RUNBOOK.md` is what takes a
    leftover scratch of the day's picture down together with the picture.

    The published mode is set here rather than inherited: `mkstemp` creates at `0600`
    and `replace` carries that mode onto the published name, so the mode is put back to
    `0644` deliberately — the directory's own mode is the access control, and a served
    file inside it stays group-readable for a reader that reaches the volume as its
    group, exactly as it was before any staging scheme existed.
    """
    handle, name = mkstemp(dir=destination.parent, prefix=f"{destination.name}.", suffix=".tmp")
    # The descriptor is the exclusive creation and the mode, and nothing more: what
    # writes the bytes opens them by name, which is the path the callers below hand
    # to Pillow.
    fchmod(handle, 0o644)
    close(handle)
    scratch = Path(name)
    try:
        write(scratch)
        replace(scratch, destination)
    except BaseException:
        # Rollback path, and it must re-raise whatever it caught: `BaseException`
        # because a Ctrl-C during a hand redraw raises a KeyboardInterrupt that may
        # not leave the scratch name behind. The name is this write's alone, so what
        # the unlink takes back is this write's bytes and no one else's.
        scratch.unlink(missing_ok=True)
        raise


def _write_thumb(source: Rendered, day: date, output_dir: Path) -> None:
    """The gallery tile, cut from the panel's own bytes.

    From the panel and from nothing else: the tile is the day's picture smaller,
    and a thumbnail of the dithered device file is a thumbnail of a dither. It is
    written before the panel takes its published name, so a tile that cannot be
    written leaves no half-published day behind.
    """

    def cut(scratch: Path) -> None:
        with Image.open(source.image_path) as panel:
            _thumbnail(panel).save(scratch, format="PNG")

    _write_staged(output_dir / thumb_name(day), cut)


def _thumbnail(panel: Image.Image) -> Image.Image:
    thumb = panel.copy()
    # `thumbnail` never enlarges, so a small panel is published small rather than
    # padded into a blurry version of itself.
    thumb.thumbnail((THUMB_MAX_PX, THUMB_MAX_PX), Image.Resampling.LANCZOS)
    return thumb


def _write_device_file(
    source: Rendered,
    day: date,
    output_dir: Path,
    *,
    weather: WeatherToday | None,
    overlay_font: Path | None,
) -> None:
    """The day's Spectra6 device file: the base render dithered, the chip over the dither.

    Two constraints decide the order and the chip's tones. The device file must
    carry device colors, so the chip is composited in the panel's own white and
    black — the tones the Spectra6 color map drives the inks with — and not
    dithered through the palette. And flat text under a dither is noise: the chip
    composited before the dither comes out of Floyd-Steinberg as mottled glyphs,
    so the dither runs over the base render first and the chip is composited over
    the result — and the pixels the chip painted are then reduced to exactly its
    two tones, because an antialiased glyph edge or a rounded-corner blend is a
    byte the dither did not leave palette-only, and the nearest of the six device
    colours to such a byte is not one of the chip's; the corner notches the chip
    never painted keep the dithered base's bytes, so the chip's corners stay
    rounded. With no weather or no font there is no chip, and the device file is
    the panel's own bytes dithered.

    The dither and nothing else over the base render: the picture is drawn at the
    device's own shape, so a crop or a resize here would answer a question the
    render stage had already answered and would compound error Floyd-Steinberg has
    already committed.

    Written before the panel takes its published name, so a dither that cannot be
    run leaves no half-published day behind.
    """

    def dither(scratch: Path) -> None:
        with Image.open(source.image_path) as picture:
            _dither_to(picture, scratch)
        if weather is not None and overlay_font is not None:
            scratch.write_bytes(
                overlay_forecast(
                    scratch,
                    weather,
                    font_path=overlay_font,
                    fill=PANEL_WHITE,
                    ink=PANEL_BLACK,
                    exact_tones=True,
                )
            )

    _write_staged(output_dir / device_file_name(day), dither)


def _dither_to(picture: Image.Image, destination: Path | IO[bytes]) -> None:
    """The Spectra6 device dither written to `destination`: the palette, the format, and nothing else.

    The one recipe the device file is dithered with. No crop and no resize: the
    picture is drawn at the device's own shape, so a crop or a resize here would
    answer a question the render stage had already answered and would compound
    error Floyd-Steinberg has already committed.
    """
    recolor_image(picture, SPECTRA6).save(destination, format="PNG")


# The lockfile every gallery rebuild takes, on the volume the gallery describes.
_GALLERY_LOCK_NAME = ".gallery.lock"


@contextmanager
def _gallery_lock(output_dir: Path) -> Iterator[None]:
    """Hold the volume's gallery lock exclusively, for one gallery rebuild.

    An `flock` on this lockfile makes two pipeline runs' scan-and-replace mutually
    exclusive, so a snapshot computed before the other run's renames can never
    replace that run's rebuild. The overlap is the manual re-run: the RUNBOOK's
    redraw is a Job created from the nightly CronJob, and the CronJob's own
    `concurrencyPolicy: Forbid` reaches only the CronJob's past runs, never the
    redraw's, so a redraw and the scheduled night can both be rebuilding the index
    while the other's panel is still moving.
    """
    with (output_dir / _GALLERY_LOCK_NAME).open("a") as lockfile:
        flock(lockfile, LOCK_EX)
        try:
            yield
        finally:
            flock(lockfile, LOCK_UN)


def _write_gallery(output_dir: Path, *, generated_at: datetime) -> None:
    with _gallery_lock(output_dir):
        _write_json(
            output_dir / GALLERY_NAME,
            {
                "generated_at": generated_at.isoformat(),
                "retained_days": RETAINED_PANEL_DAYS,
                "days": [_day_record(day, output_dir) for day in retained_days(output_dir)],
            },
        )


def _day_record(day: date, output_dir: Path) -> dict[str, object]:
    """What a page for this day can be built from: only the files that are there.

    A day published before a variant existed lists the variants it has. Naming a
    file the volume does not hold turns one interrupted nightly into a broken
    image on every page that reads the index.

    This is also the only record that can tell a rendition that was never due from
    one that did not arrive, because the sidecar beside the panel is written before
    any of these files exist and claims nothing about them.
    """
    variants = {
        variant: name
        for variant, name in variant_names(day).items()
        if (output_dir / name).is_file()
    }
    record: dict[str, object] = {"day": day.isoformat(), "variants": variants}
    prompt = prompt_name(day)
    if (output_dir / prompt).is_file():
        record["prompt"] = prompt
    return record


def _write_json(path: Path, record: dict[str, object]) -> None:
    text = json.dumps(record, indent=2, sort_keys=True, default=_serialisable) + "\n"
    _write_staged(path, lambda scratch: scratch.write_text(text, encoding="utf-8"))


def _serialisable(value: object) -> str:
    # Instants round-trip through `datetime.fromisoformat`, which is what
    # `read_freshness` does to find out how old the panel is.
    return value.isoformat() if isinstance(value, datetime | date) else str(value)
