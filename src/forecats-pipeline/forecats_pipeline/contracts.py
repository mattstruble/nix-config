'''Typed values crossing stage boundaries.

Every stage returns either a value or a PipelineRefusal. A refusal is data, not
an exception, because "the weather service was down" and "today has nothing in
it" must not look the same to the thing that decides whether to publish.

The surfaces a day is drawn for are stated here for the same reason the refusal
kinds are: the caption stage composes for one and the render stage draws one, and
a stage that had to import the render stage to name the surface it is writing for
could not become a node of its own — the rule `WeatherToday` states for the values.

Two rules are stated here as well, because more than one stage derives from
each: the seed a date is drawn by, and the printable-character rule a text
carries. A second copy of either is how two stages drift — a re-rendered date
drawing the same picture in a different style and no longer matching the
sidecar written beside it, or a title scrubbed on the one path and left raw on
the other.

The printable rule's boundary is the constructor, not the stage: `Occasion` and
`Scene` scrub every text field they take, so a value carrying an escape sequence
cannot be built here at all. Which stages run depends on whether a gateway key
is configured, so a stage that scrubs on the way in — the day context, the
researcher — is an idempotent extra layer and never the thing the guarantee
rests on.
'''

from dataclasses import dataclass, field
from datetime import date, datetime
from math import gcd, isfinite
from pathlib import Path

from day_context import PrecipitationPhase, WeatherCondition
from image_processing import PANEL_SIZE

# The bounds every temperature on the strip must sit within. A value outside
# them is not weather any sky produces — it is a malformed answer, refused at
# the fetch boundary so the provider chain moves to its next source. The bound
# also keeps the drawn temperature short enough that the strip's shrink floor
# is never reached for valid data.
_HUMANE_TEMPERATURE_C = (-100.0, 100.0)

__all__ = [
    "BANNER",
    "PANEL",
    "RENDITIONS",
    "Caption",
    "DayContext",
    "Occasion",
    "Pet",
    "PipelineRefusal",
    "Published",
    "Rendered",
    "Rendition",
    "SceneOrigin",
    "Staleness",
    "WeatherToday",
    "Household",
    "day_pets",
    "day_seed",
    "printable_text",
]


def day_seed(for_day: date) -> int:
    """The number a date is drawn by: that date's own digits, and nothing else.

    Derived from the day and not from the clock, so a second run for a date
    reproduces what its provenance already records. Both the diffusion seed and
    the day's place in the household's list of art styles are this one number.
    """
    return int(for_day.strftime("%Y%m%d"))


def day_pets(household: "Household", for_day: date) -> "tuple[Pet, ...]":
    """The pets in the order the day's caption names them.

    Milo is first in the household file, and a text-to-image model places the
    first subject it reads on the left of the frame — a week of that is Milo
    owning the left half. The order rotates by day like the styles.

    The caption's identity lines and the reference photos handed to the renderer
    both come from here: the prompt numbers the reference images by position, so
    a list ordered differently from the caption points a picture at the wrong
    animal.
    """
    pets = household.pets
    offset = day_seed(for_day) % len(pets)
    return pets[offset:] + pets[:offset]


def printable_text(text: str) -> str:
    """The text with every non-printable character replaced by a space.

    A calendar title is written by anyone with a slot on the shared calendar,
    and a model's answer is whatever the model emitted. Both reach the image
    prompt, the text drawn on the panel and the artefact published beside it, so
    an escape sequence in either is a control character in whatever renders
    them. The rule runs in the constructor of the value that carries the text —
    `Occasion` and `Scene` below both call this — so no stage has to remember to.

    A space rather than nothing keeps two words a control character sat between
    two words, and leaves what followed the escape the inert text it always was.
    """
    return "".join(character if character.isprintable() else " " for character in text)


@dataclass(frozen=True)
class WeatherToday:
    """What the sky is doing, as the renderer needs it and no more.

    Deliberately not the provider's own value type: stages exchange plain data
    so a boundary can become an n8n node without either side importing the
    other. The provider's richer forecast stays where it is.

    Written field-for-field into the day's provenance sidecar (`asdict` in
    `publish_stage`), so a field added or removed here is a key added or
    removed in a file already on the volume beside a published panel. That is
    a change to the published schema, and it is made deliberately.
    """

    # The day's major weather: one representation for one fact, and every
    # reading of it — the caption's sky tables, the picture's noun — derives from
    # this field. Never stored twice: two fields initialized from one source are
    # two things that can disagree.
    condition: WeatherCondition
    temperature_high_c: float
    temperature_low_c: float
    precipitation_mm: float
    precipitation_probability_pct: int
    # The chip's two composed lines, and the one place either surface reads them
    # from, so the panel and the page cannot phrase one sky two ways.
    chip_lines: tuple[str, str]
    # The day's precipitating phases, which are what explains the composed lines
    # afterwards. The hourly rows stay off this value because `asdict` recurses,
    # and a day's 24 rows would ride into every sidecar written on the volume.
    phases: tuple[PrecipitationPhase, ...]
    source: str
    fetched_at: datetime

    def __post_init__(self) -> None:
        if self.fetched_at.tzinfo is None:
            raise ValueError("fetched_at must be timezone-aware; it is the freshness proof")
        for name, value in (
            ("temperature_high_c", self.temperature_high_c),
            ("temperature_low_c", self.temperature_low_c),
        ):
            # The finite check first so an infinite bound is reported as what it
            # is, not as out of range.
            if not isfinite(value):
                raise ValueError(f"the temperatures must be finite numbers; {name} is {value}")
            if not _HUMANE_TEMPERATURE_C[0] <= value <= _HUMANE_TEMPERATURE_C[1]:
                raise ValueError(
                    f"{name} ({value}) is outside the humane physical range "
                    f"{_HUMANE_TEMPERATURE_C[0]:g}..{_HUMANE_TEMPERATURE_C[1]:g}°C; "
                    "a reading outside it is a malformed answer, not weather"
                )
        if not 0 <= self.precipitation_probability_pct <= 100:
            raise ValueError(
                f"precipitation_probability_pct must be within [0, 100], "
                f"got {self.precipitation_probability_pct}"
            )
        if self.temperature_low_c > self.temperature_high_c:
            raise ValueError(
                f"the low ({self.temperature_low_c}) cannot exceed the high "
                f"({self.temperature_high_c}); a panel that prints them the wrong "
                "way round states a weather the sky did not forecast"
            )
        if len(self.chip_lines) != 2 or not all(line.strip() for line in self.chip_lines):
            raise ValueError(
                "the chip's lines are two and neither is empty: a line that says "
                "nothing publishes a day the panel does not describe"
            )

    @property
    def is_dry(self) -> bool:
        """True only when the source positively said nothing will fall."""
        return self.precipitation_mm == 0.0

    # The published artefact has one weather field, so the chip's two lines go
    # out as one string.
    _LINE_SEPARATOR = " · "

    @property
    def forecast_words(self) -> str:
        """The day's arc in the words a viewer reads: the chip's two lines.

        The published artefact carries this beside the picture, as one string
        rather than as the two lines the chip draws them on. It is the chip's own
        content and not a phrase over `condition`, so the page and the panel say
        the same day.
        """
        return self._LINE_SEPARATOR.join(self.chip_lines)

    @property
    def summary(self) -> str:
        """The day's condition, spelled as the normalized enum value.

        Derived, never stored: the caption and activity stages read the daily
        condition through this, and a second field initialized from the same
        source is a second thing that can disagree.
        """
        return self.condition.value


@dataclass(frozen=True)
class Occasion:
    """A calendar event, before and after the model looked at it.

    researched is None when the research stage has not run. It is not False, so
    "we did not ask" cannot be read as "we asked and it means nothing".
    """

    title: str
    all_day: bool
    described_as: str | None = None

    def __post_init__(self) -> None:
        # A title is written by anyone with a slot on a shared calendar and
        # `described_as` by a model; both are named in the caption and published
        # in the artefact, so an escape sequence leaves at this constructor rather
        # than at whichever stage happened to think of it.
        object.__setattr__(self, "title", printable_text(self.title))
        if self.described_as is not None:
            object.__setattr__(self, "described_as", printable_text(self.described_as))


@dataclass(frozen=True)
class Pet:
    """One subject the panel is about, and the picture that shows what it looks like.

    The reference photo is identity, not attachment: the prompt binds this name
    to that file's `<Picture N>` index, so a pet listed without its photo is a
    pet the renderer has never met and will invent instead.

    `visual_description` is where inventing stops. The first descriptions in
    this repo were guesses, and one of them called a ginger tabby a black-and-
    white tuxedo — the render then obeyed the words over the photo and produced
    an animal that was almost right, which is worse than obviously wrong.
    """

    name: str
    kind: str
    visual_description: str
    reference_photo: Path
    personality: str = ""
    signature_details: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise ValueError("a pet the prompt cannot name is a pet that will not appear")
        if not self.visual_description.strip():
            raise ValueError(
                f"{self.name}: a pet with no visual description is a pet the model "
                "will colour in from its own imagination"
            )
        if not self.reference_photo.parts:
            raise ValueError(f"{self.name}: a pet needs a reference photo the render can open")


@dataclass(frozen=True)
class Household:
    """Who lives here, and the rules that keep them themselves across pictures.

    `consistency_rules` are negative and deliberate: the pair are similar
    enough that a model will happily swap their markings, and the only thing
    that stopped Mochi acquiring Milo's white chest was being told not to.

    `art_styles` is the list a day's panel is drawn in one of. It is empty when
    the household file names none, and the caption stage then draws in the one
    style it was written with — which is every panel this repo ever made, before
    the list existed.

    The scene's composition, pose and setting are deliberately NOT lists here:
    they were rotations, and a rotation repeats on day N+k and mashes unrelated
    parts together. The generator invents all three per day against the
    20-day history, which is the mechanism that actually buys variety.
    """

    pets: tuple[Pet, ...]
    relationship: tuple[str, ...] = ()
    consistency_rules: tuple[str, ...] = ()
    art_styles: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.pets:
            raise ValueError("a household with no pets renders an empty street")
        names = [pet.name for pet in self.pets]
        if len(set(names)) != len(names):
            raise ValueError("two pets with one name cannot be told apart by a prompt")


@dataclass(frozen=True)
class DayContext:
    """Everything the caption stage reads, gathered from the day-context layer."""

    for_day: date
    timezone: str
    weather: WeatherToday | None
    occasions: tuple[Occasion, ...] = ()
    weather_refusals: tuple[str, ...] = field(default_factory=tuple)
    calendar_refusals: tuple[str, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        if self.weather is None and not self.weather_refusals:
            raise ValueError(
                "a day with no weather must carry the refusal that explains it; "
                "an empty weather field is how a stale sky gets rendered silently"
            )
        if self.occasions and self.calendar_refusals:
            raise ValueError(
                "a day whose calendar could not be read has no occasions to show; "
                "rendering a schedule nobody fetched is the same lie as a blank sky"
            )


@dataclass(frozen=True)
class PipelineRefusal:
    """A stage declined to produce a value, and says why."""

    stage: str
    reason: str

    def __post_init__(self) -> None:
        if not self.reason.strip():
            raise ValueError("a refusal must name its cause; a blank reason is unusable")


@dataclass(frozen=True)
class Scene:
    """What the pets are doing, what they wear doing it, and where they are.

    Three fields because that is the shape upstream's activity generator is
    required to answer, and the third is the one our own prompts never supplied.
    With no background named, "cool tiles in front of an open window" rendered as
    a bathroom and a snowy day rendered as two cats standing in a white void —
    the model was not guessing badly, it was completing a prompt that had left
    the room out.
    """

    activity: str
    foreground: str
    background: str
    # How the bodies are arranged, in the renderer's own language — the field
    # that made the difference between "hanging lights" drawn and "hanging
    # lights" held: the renderer follows a named body position and cannot
    # derive one from an activity verb. Generated with the scene so the pose
    # fits it; the household's rotated list is the fallback.
    pose: str = ""
    # Where the camera stands and how much of the scene it takes. Generated
    # with the scene: a rotated list put an over-the-shoulder camera in the
    # rotation, and the renderer painted the shoulder it implied as a third
    # cat. Chosen per day by whoever invents the scene; the caption's default
    # is for the table scene, which has nobody to ask.
    composition: str = ""
    # Where the scene takes place, `indoors` or `outdoors`. The caption stage
    # reads this when non-empty and prefixes it to the background in the
    # Setting: line of the artist prompt; a scene the generator did not answer
    # for (the table's, or a cache written before the field existed) carries
    # the empty string and the caption falls back to the background alone.
    setting: str = ""
    # True when the model's answer named the Setting. False when the classifier
    # or the default assigned it. _remember suppresses the history stamp only
    # for the classifier guess: a model-explicit "indoors" at an unlisted place
    # is knowledge, not a rendering fallback.
    setting_explicit: bool = False
    # Whether the scene is set in daylight or after dark: `day`, `night`, or the
    # empty string when the answer named neither, which reads as day. The caption
    # keys its sky-light tables and its night clause off this and nothing else —
    # the clock is not a source, because the nightly assembles at an hour that is
    # night in every month of the year, and the panel is the day's card.
    time_of_day: str = ""
    # How the whole picture is made in the day's art style: the concrete
    # "how the picture is made" directives the scene writer fleshes the style
    # out into — line quality, palette, light, texture, composition-in-medium —
    # never the style name itself. The caption will read this for the "How the
    # picture is made" section; a scene with no style named (the table's, or a
    # cache written before the field existed) carries the empty string.
    style: str = ""

    def __post_init__(self) -> None:
        # These fields are a model's answer whenever the activity stage ran, and
        # folding that answer's whitespace removes line breaks but not an escape
        # sequence; they are put in the image prompt and written to the artefact,
        # so the scrub belongs to the constructor and holds with no researcher in
        # the run.
        for name in ("activity", "foreground", "background", "pose", "composition", "setting", "time_of_day", "style"):
            object.__setattr__(self, name, printable_text(getattr(self, name)))


@dataclass(frozen=True)
class SceneOrigin:
    """Who invented the scene the panel was drawn from, as the sidecar records it.

    `source` is the vocabulary the sidecar holds: `model` for a scene a gateway
    invented, `table-fallback` for the one the caption stage rotated out of a
    table. `why` belongs to the fallback alone, and only the run knows it: the
    table cannot tell "nobody was configured to ask" from "the call timed out".

    It goes into the provenance sidecar because the line the run prints is the
    least durable thing the nightly produces — it lives in the render pod's
    stdout, and the claimer deletes that pod once it has the Job's verdict. Two
    weeks of panels that all look like the same three plays is read out of this
    field, not out of a log that is already gone.
    """

    source: str
    why: str | None = None


@dataclass(frozen=True)
class Caption:
    """The text handed to the renderer, plus the template that produced it.

    template_hash is what makes a published panel explainable after the fact:
    when a picture is wrong, the hash says which prompt built it.
    """

    text: str
    template_hash: str
    style: str


@dataclass(frozen=True)
class Rendition:
    """One surface the day is drawn for, and the shape it is drawn at.

    The constants below are what `COMPOSITION_BY_RENDITION` in the caption stage
    is keyed by: a surface added here with no clause there is a caption stage that
    refuses, not a picture drawn at one shape and published under another.

    The sizes are measurements and not preferences. The panel is the e-ink
    display's 5:3 because the display is the surface the archive is kept for. The
    banner is 1536x512: of the two 3:1 sizes tried on 2026-12-05 the wider held
    identity and line work at 232 s on a TITAN, and the narrower 1440x480 fallback
    the decision carried was never needed.
    """

    name: str
    width_px: int
    height_px: int

    def __post_init__(self) -> None:
        if not self.name.strip() or self.width_px <= 0 or self.height_px <= 0:
            raise ValueError(
                f"{self.name!r} is not a rendition: it needs the name of the surface "
                "it is drawn for and a positive width and height to draw it at"
            )

    @property
    def ratio(self) -> str:
        """The shape in the reduced `W:H` form a caption names a frame in.

        A diffusion model draws one seed at one aspect ratio and is told which
        one in words, so the words are arithmetic on the size the pixels are
        drawn at: a re-sized surface changes them and nothing else can.
        """
        divisor = gcd(self.width_px, self.height_px)
        return f"{self.width_px // divisor}:{self.height_px // divisor}"


# Measured against the pinned sd-cli (532d2c1), not only asked of it: on a TITAN on
# 2026-12-07 `-W 800 -H 480` and `-W 1536 -H 512` each wrote exactly the requested
# pixels, with none of the latent-grid rounding a diffusion CLI commonly applies —
# which is what makes the panel's shape, no multiple of 64, worth asking about. The
# publish gate compares a finished render's decoded shape to these two numbers
# (`publish_stage._bytes_refusal`), so it holds for a build measured this way alone.

# The device file is this rendition dithered with nothing resized between them, so
# the shape is the Spectra6 glass's own — `image_processing.PANEL_SIZE` — and not a
# preference this file holds alone.
PANEL = Rendition("panel", PANEL_SIZE.width, PANEL_SIZE.height)
BANNER = Rendition("banner", 1536, 512)

# Drawn in this order, and the panel first: it is the file a day is named by, and
# the bytes every derived rendition is cut from.
RENDITIONS: tuple[Rendition, ...] = (PANEL, BANNER)


@dataclass(frozen=True)
class Rendered:
    """One rendition that exists, and what it took to draw it.

    `weights` and `reference_photos` are paths, not digests: a provenance field
    must not cost a read of the 18 GB it describes, and the digests of what is on
    the volume are the placement step's job (`stage_inputs.py`), taken when the
    bytes arrived.

    `placeholder_reason` is set when nothing was drawn. It rides on the value
    rather than beside it because a flat colour that cannot be told from a render
    afterwards is the state this record exists to prevent.
    """

    rendition: str
    image_path: Path
    renderer: str
    prompt: str
    seed: int
    width_px: int
    height_px: int
    weights: tuple[str, ...]
    reference_photos: tuple[Path, ...]
    placeholder_reason: str | None = None


@dataclass(frozen=True)
class Staleness:
    """How old the newest render is, as a value a viewer can read.

    With no history kept, a stale panel is indistinguishable from a working one
    unless the age is published beside it. This is the only mechanism a viewer
    has to notice the nightly job stopped.
    """

    rendered_at: datetime
    age_hours: float

    def __post_init__(self) -> None:
        if self.rendered_at.tzinfo is None:
            raise ValueError("rendered_at must be timezone-aware to be comparable")
        if self.age_hours < 0:
            raise ValueError(f"age_hours cannot be negative, got {self.age_hours}")


@dataclass(frozen=True)
class Published:
    panel_path: str
    provenance_path: str
    for_day: date
    staleness: Staleness
