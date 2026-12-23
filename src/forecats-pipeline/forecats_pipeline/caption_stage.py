'''Stage 2: turn a day into the words the renderer is given.

Deterministic, with no model call. The shape of the prompt is not an accident:
it is jwardbond/forecats' `generate_image()` prompt, ported after a control
render proved it drew better pictures than ours from the same model, the same
seed and the same reference photos.

What upstream knows that our template did not:

*   **Name a background.** Ours described what the cats do and never said where
    they are. The model filled the gap from the only noun offered, so "cool tiles
    in front of an open window" became a bathroom and a snowy day became two cats
    in a white void.
*   **Say the weather must be visible.** Light alone is a mood; snow on a fence
    is a fact.
*   **Do not ask for an edit of the photos.** "Edit <Picture 1>" reads as *change
    this picture*, which anchors the pose, the camera and the room to the input
    photo. The photos are an identity reference and nothing else.

What we keep that upstream does not have: the owner's proven descriptions, the
negative rules that stop two ginger brothers merging, the researched festival
props, and a night variant of every sky.
'''

import hashlib
from datetime import date

from forecats_pipeline.activity_stage import BRIEF_OCCASIONS
from forecats_pipeline.contracts import (
    BANNER,
    PANEL,
    Caption,
    DayContext,
    Household,
    Rendition,
    Scene,
    WeatherToday,
    day_seed,
)

__all__ = [
    "PANEL_STYLE",
    "draft_caption",
    "style_for_day",
    "table_scene",
    "template_hash",
]

# The style a household that names none in `household.yaml` is drawn in, and the
# style every panel of the first year was drawn in. Cartoon, per the owner's pick
# of forecats' look, and deliberately free of fine detail: the destination is a
# colour e-ink panel, where thin texture dithers away into mud. Deliberately
# silent about the setting — the first version of this string said "warm detailed
# interior", which put every panel of a year indoors no matter what the day said.
#
# The list a day actually picks from is data, in `household.yaml`.
PANEL_STYLE = (
    "bright flat cartoon illustration, bold clean outlines, saturated cheerful "
    "colours, deep readable depth"
)

# The camera for a day that invented none: a table scene has no generator to ask.
# Deliberately silent about the shape of the picture — the rendition clause below
# states it once per caption, and a shape word here tells the model a square and
# the rendition's ratio in the same breath on every fallback day.
DEFAULT_COMPOSITION = "an eye-level view with both animals fully in frame"

# The frame each rendition is drawn to, in the words the model is given. A
# diffusion model draws one seed at one aspect ratio and cannot redraw that same
# picture wider, so the two shapes are two drawings of one scene brief; the owner
# accepted the differing pictures because the two surfaces are read differently —
# the wall holds the whole scene, a dashboard header is read at the height it has.
#
# Keyed by the rendition rather than by the ratio: a caller names the surface it
# is filling and the ratio it implies travels with the answer. The keys are the
# rendition constants themselves, so a clause cannot outlive the surface it frames
# and no other surface reaches it; the ratio in each clause is read off the
# rendition, so a surface re-sized to another shape cannot go on being composed for
# the shape it no longer has.
COMPOSITION_BY_RENDITION: dict[Rendition, str] = {
    PANEL: f"Compose for a {PANEL.ratio} landscape picture; keep nothing important "
    "near the edges. Keep the cats and their paws clear of the bottom edge of "
    "the picture: the caption chip covers the panel's bottom edge.",
    BANNER: f"Compose for a {BANNER.ratio} landscape strip; keep the animals' faces on "
    "the centre line and nothing important near the top or bottom edges.",
}

# The pose a household that names none gets: the arrangement every panel before
# the list was drawn in, and the one the owner read as two cats sitting beside a
# prop. The explicit anti-sitting clause rides with the default because a pose
# the renderer is left to infer from an activity verb comes out sitting.
DEFAULT_BODY_POSE = (
    "both animals fully in frame and mid-motion, standing or walking, working at "
    "something with their front paws. They are not sitting, and this is not a "
    "portrait."
)

# Where the weather happens. Without this the model reads "steady rain, rippled
# puddles" as a floor feature and drew the cats standing in a puddle in the
# middle of the house, under a ceiling. Whether the scene itself is indoors or
# outdoors is not this clause's to decide — the earlier wording made indoors the
# default and the sky's far side the exception, and twenty-three of the last
# panels came out that way.
WEATHER_IS_OUTSIDE = (
    "The weather happens outside. The scene itself may be set indoors or\n"
    "outdoors, but the rain, snow or storm belongs out there only — never\n"
    "indoors, and never under the same roof as the cats. A wet floor indoors\n"
    "is forbidden too: the ground can only look wet where the weather itself\n"
    "is."
)

_TEMPLATE = """{action_lead}

You are an AI artist creating a daily weather illustration of {n_pets} pet cats, from a weather forecast and an activity.

The pets:
{identities}

You are given {n_pets} input images, one for each cat above. Use them only as a reference for each cat's face, coat and markings. The pose, the camera and the setting belong to today, not to the photos.
{consistency}
Today is {date}, at {location}. The forecast: {weather}.
{occasion}The scene they are in:
Setting: {background}

{weather_is_outside}

Compose the picture as: {composition}.

{style_block}

Make the weather unmistakable in the picture, and keep the scene lively for the time of year.

Heuristics:
- Capture the mood of the weather, the season and the activity.
- This is for a colour e-ink screen, so avoid very fine detail that would be lost in dithering.

Rules:
- Only a single image.
- {composition_clause}
- No text anywhere in the picture.
"""

# What the sky does to the light. Phrased as light, not ground: the first panels
# described the pavement for any rainless day and the model obliged with a desert.
#
# Keyed by WeatherCondition's own spelling. These keys were once written with
# spaces while the domain answers with hyphens, and three of eleven skies fell
# through to `unknown` for a year without a single test noticing.
_SKY_LIGHT = {
    "clear": "bright warm sunlight and a clean blue sky",
    "mainly-clear": "soft warm sunlight under a mostly clear sky",
    "partly-cloudy": "dappled sunlight with drifting clouds",
    "overcast": "cool even light under a heavy grey sky",
    "fog": "soft mist with distant shapes going hazy",
    "drizzle": "fine drifting rain and glossy wet surfaces",
    "rain": "steady rain, rippled puddles, an umbrella",
    "freezing-precipitation": "sleet glazing everything",
    "snow": "falling snow blanketing the ground",
    "thunderstorm": "dramatic storm light and a dark electric sky",
    "unknown": "ambiguous light, the sky half seen through cloud",
}

# The same weather read from indoors: the forecast describes it through the
# glass, because the ground-wet nouns above were read as floor features — an
# indoor rainy-day caption said "rippled puddles" and the renderer put the
# ripples on the floor. The keys are the same conditions as the tables below.
_INDOOR_SKY_LIGHT = {
    "clear": "bright warm sunlight streaming through the window",
    "mainly-clear": "soft warm sunlight under a mostly clear sky seen through the window",
    "partly-cloudy": "dappled sunlight moving across the room as cloud drifts past the window",
    "overcast": "cool even light through the window under a heavy grey sky",
    "fog": "the world beyond the window gone soft and hazy with mist",
    "drizzle": "fine rain streaking the window",
    "rain": "steady rain streaking the window, the gutters running beyond the glass",
    "freezing-precipitation": "sleet ticking against the window and icing the glass",
    "snow": "falling snow beyond the window, hushing the world outside",
    "thunderstorm": "a flash of lightning beyond the window and a dark electric sky",
    "unknown": "ambiguous light, the sky half seen through cloud beyond the window",
}

# The same weather after dark. A separate table rather than a suffix, because
# night changes what the light is without changing what falls from the sky.
_NIGHT_SKY_LIGHT = {
    "clear": "cool moonlight and a deep blue sky scattered with stars",
    "mainly-clear": "moonlight thinning through high cloud",
    "partly-cloudy": "moonlight opening and closing behind drifting cloud",
    "overcast": "flat dim light under a low grey night sky",
    "fog": "mist lit from below by lamplight",
    "drizzle": "fine rain glinting in lamplight on wet surfaces",
    "rain": "rain falling through pools of lamplight, rippled puddles",
    "freezing-precipitation": "sleet glazing everything under a streetlight",
    "snow": "snow falling quietly through the glow of a porch light",
    "thunderstorm": "lightning splitting a black sky",
    "unknown": "the sky half seen through night cloud",
}

_INDOOR_NIGHT_SKY_LIGHT = {
    "clear": "cool moonlight through the window and a deep blue sky scattered with stars",
    "mainly-clear": "moonlight thinning through high cloud beyond the window",
    "partly-cloudy": "moonlight at the window opening and closing behind drifting cloud",
    "overcast": "flat dim light through the window under a low grey night sky",
    "fog": "mist beyond the window, the far shapes gone soft in the dark",
    "drizzle": "fine rain streaking the window, glinting in the lamplight outside",
    "rain": "rain running down the window through pools of lamplight beyond the glass",
    "freezing-precipitation": "sleet ticking against the window under a streetlight outside",
    "snow": "snow falling beyond the window through the glow of a porch light",
    "thunderstorm": "lightning splitting a black sky beyond the window",
    "unknown": "the sky half seen through night cloud beyond the window",
}

# Read off the same field the sky tables above are picked by, and stated after the
# scene's own words because those are the generator's: the published 2026-12-12
# prompt put "a bright room with a window looking out over rooftops" one line under
# "moonlight thinning through high cloud", and the picture followed the room.
# Phrased as presence, because a clause naming the light it forbids hands that
# noun back to the picture, and without a room of its own: it rides on every night
# panel, the outdoor skies included, and "the only light in the room is a lamp"
# asserts a room in a snow-covered yard — the spatial contradiction the indoor and
# outdoor sky tables exist to keep out of a prompt.
_NIGHT_SCENE = (
    "It is night: the sky is the night sky, and every light in the picture is a "
    "lamp's or the moon's. Nothing in this picture is brightly lit."
)

# Where the day happens, per sky. Written out because the model is otherwise
# obliged to invent a room from the activity, and does so literally.
_BACKGROUNDS: dict[str, dict[str, str]] = {
    "snow": {
        "winter": "a snow-covered front garden with a picket fence, bare birch trees, "
        "a shovelled stone path, and warm light in the windows of the house behind",
        "any": "a snow-covered yard under a low winter sky, with a fence line and "
        "bare trees",
    },
    "clear": {
        "any": "an open sunny yard under a clear sky, a fence line, dry grass and a "
        "wide blue afternoon",
        "winter": "a snow-covered front garden under a low winter sun, bare birch trees, "
        "a shovelled stone path, and snow piled against the fence",
        "spring": "a garden coming back to life: new green, blossom on the branch of a "
        "tree, an open door with the mat still wet",
        "summer": "a sunny back garden with a spinning sprinkler, an inflatable pool, "
        "green lawn, a white fence and a bright blue sky with a few small clouds",
        "autumn": "a garden mid-turn: a pile of raked leaves, conkers on the path, a "
        "ladder against the gutter and a grey-warm sky",
    },
    "mainly-clear": {"any": "a garden where the cloud has just broken, warm light "
        "patching the lawn and the path drying"},
    "partly-cloudy": {"any": "a garden under moving cloud, patches of sun crossing the "
        "lawn and the hedge bending slightly"},
    "overcast": {"any": "a front garden under a flat grey sky, the lawn even and "
        "still, the hedges dark with damp"},
    "fog": {"any": "a garden with the far half missing, the fence posts fading out into "
        "white, the near ones sharp and wet"},
    "drizzle": {"any": "a doorstep and a garden going soft and grey under a fine rain, "
        "leaves glossy on the path"},
    "rain": {"any": "a wet pavement of puddles reflecting a row of houses, gutters "
        "running, the sky low and grey"},
    "freezing-precipitation": {"any": "a garden glazed in clear ice, branches varnished, "
        "the air hard and grey"},
    "thunderstorm": {"any": "a room lit by a flash through the window, the garden beyond "
        "it silver and bending"},
    "unknown": {"any": "an ordinary day in the garden or on the pavement, the sky "
        "not quite committed"},
}

# What the two of them get up to, per sky and season. The date picks one, so a
# month of the same weather does not draw the same picture thirty times.
_PLAYS: dict[str, dict[str, tuple[str, ...]]] = {
    "clear": {
        "winter": (
            "stomp a row of boot-shaped paw prints down the shovelled path",
            "dig a tunnel into the snowbank and argue over who crawls through it",
            "flick snow off the fence rail with one paw and recoil from the cold",
            "chase the falling snowflakes with one outstretched paw",
        ),
        "spring": (
            "bounce on the new grass and scatter the sparrows feeding there",
            "wallow in a patch of new grass that has just dried off",
            "ambush the falling petals of a blossom branch",
            "chase a butterfly across the lawn and miss badly",
        ),
        "summer": (
            "share a striped beach towel, sunglasses and sun hats on the lawn",
            "take turns ambushing the sprinkler and getting soaked for it",
            "steal a popsicle off the table and melt it before they are caught",
            "guard a bowl of ice cream that is not theirs",
        ),
        "autumn": (
            "pounce into a pile of raked leaves and scatter them",
            "hunt a drifting leaf across the pavement",
            "hoard conkers in the deepest corner of the leaf pile",
            "bury each other in the raked-leaf pile until only eyes show",
        ),
    },
    "mainly-clear": {
        "any": (
            "race the patch of sun crossing the lawn and pin it with both paws",
            "patrol the fence line for anything crossing their territory",
            "dig in the flower bed they are firmly not supposed to dig in",
        )
    },
    "partly-cloudy": {
        "any": (
            "take turns in and out of the moving patches of sun",
            "chase the shadow of a cloud across the lawn",
            "argue over a sunbeam that keeps going away",
        )
    },
    "overcast": {
        "any": (
            "push a toy mouse under the front door, then go and fetch it again",
            "bat at the soap bubble the grey light caught in the garden",
            "herd a wandering beetle off the path and back into the hedge",
        )
    },
    "fog": {
        "any": (
            "carry every stick in the garden in from the fog, one at a time",
            "patrol the edge of the mist on the porch",
        )
    },
    "drizzle": {
        "any": (
            "sample rain from the doorstep and decisively dislike it",
            "share an umbrella, lose the argument with it, and stay under it anyway",
        )
    },
    "rain": {
        "any": (
            "jump into a puddle on the pavement, badly, on purpose",
            "stomp one perfect puddle and inspect the damage",
            "bat raindrops off the outside of the glass",
        )
    },
    "snow": {
        "any": (
            "have a snowball fight behind a small snow-cat they have built",
            "sled down the garden steps on a baking tray",
            "wear tiny mittens and fail to walk in it",
            "bury their paws in the deep new snow and shake it off, indignantly",
        )
    },
    "freezing-precipitation": {
        "any": (
            "lick the first icy railing of the year and immediately regret it",
            "test the ice glaze with one cautious paw and retreat",
        )
    },
    "thunderstorm": {
        "any": (
            "shelter inside a blanket fort from the thunder",
            "watch the lightning from the bottom of the stairs",
        )
    },
    "unknown": {"any": ("do something they are both entirely committed to",)},
}

# The same idea for a day with a calendar entry on it. "In the middle of the
# celebration" is a pose, and it was the same pose every year.
_CELEBRATION_PLAYS = (
    "wear the party hats and refuse to accept it",
    "knock the decorations off the table one at a time",
    "guard the food from the wrong side of the table",
    "unwrap the ribbon off something far too large for them",
    "supervise the preparations from inside the cardboard box",
    "investigate the candles from a sensible distance",
    "fall asleep in the middle of the tidying up",
    "make their own present the main event",
)

# Meteorological seasons by month, for the household's northern-hemisphere
# garden. A household in the south needs this inverted, and the place to do it is
# here rather than spread through the tables above.
_SEASONS = {
    12: "winter", 1: "winter", 2: "winter",
    3: "spring", 4: "spring", 5: "spring",
    6: "summer", 7: "summer", 8: "summer",
    9: "autumn", 10: "autumn", 11: "autumn",
}

# A rule that says "always depict Milo as orange-and-white" restates Milo's
# description one clause later and buys nothing but length. The negatives are the
# ones with nothing else to carry them: they name the mistake a model makes when
# two ginger brothers are close enough to merge.
_NEGATIVE_STARTS = ("never", "do not", "avoid", "not ", "no ")


def template_hash() -> str:
    """Which template built this panel, as something a provenance file can hold.

    The material is the template and the fallback style, both of them fixed for a
    version of this file. The style a given day drew in is recorded beside the
    hash, and rotating it must not move the hash: a year of panels has to stay
    groupable by the words they were all built from.
    """
    material = f"{_TEMPLATE}\n{PANEL_STYLE}".encode()
    return hashlib.sha256(material).hexdigest()[:12]


def style_for_day(household: Household, for_day: date) -> str:
    """The art style this date is drawn in, taken from the household's list.

    Rotated by the day rather than drawn at random: `day_seed` is the rule the
    diffusion seed already follows, so re-rendering a date reproduces the style
    its own provenance names, and a sidecar never describes a drawing that no
    longer exists. Upstream picks at random and keeps nothing; a panel here is
    published with the record of how it was made.

    A household that names no style gets `PANEL_STYLE`, which is what every panel
    was before the list existed.
    """
    styles = household.art_styles or (PANEL_STYLE,)
    return styles[day_seed(for_day) % len(styles)]

# The camera, the bodies and the place are the generator's to invent each day
# against the twenty-day history. The rotations that used to live here were
# the repeats the owner read and the mash the renderer drew: a list is a
# second idea of the day that only sometimes agrees with the scene's own.


def draft_caption(
    context: DayContext,
    household: Household,
    scene: Scene,
    *,
    location: str = "home",
    rendition: Rendition = PANEL,
) -> Caption:
    """Write the caption for one day, given the scene someone chose for it.

    One scene brief and one frame: `rendition` picks the composition clause, and
    that clause is the only line of the caption a surface changes.

    Raises:
        ValueError: if the day has no weather. A `DayContext` may legitimately
            carry a refusal instead of a sky, and this stage must not answer that
            day with an invented one.
        ValueError: if the rendition names a surface with no frame. A banner that
            silently took the panel's clause is a banner drawn at the wrong shape
            and a panel that cannot be told from it afterwards.
    """
    if context.weather is None:
        raise ValueError(
            "a caption needs a sky; a day carrying only refusals is declined by the "
            "pipeline before it reaches this stage"
        )
    try:
        composition_clause = COMPOSITION_BY_RENDITION[rendition]
    except KeyError:
        raise ValueError(
            f"no composition clause for rendition {rendition.name!r}; this stage draws "
            f"{', '.join(sorted(other.name for other in COMPOSITION_BY_RENDITION))}"
        ) from None
    weather = context.weather
    style = style_for_day(household, context.for_day)
    # The caption carries the scene's Style directives beside the name because
    # the encoder executes concrete language and guesses from a label: that is
    # the whole reason the style-director field exists. A scene with no
    # directives (the table's) keeps the name alone.
    directives = scene.style
    style_block = (
        f"The art style is {style}. How the picture is made: {directives}"
        if directives
        else f"The art style is {style}."
    )
    # The scene's own composition — invented with the activity — or the default
    # for a table scene, which has nobody to ask.
    composition = scene.composition or DEFAULT_COMPOSITION
    # The action leads because it is the part the render kept losing: the text
    # encoder weights what it reads first, and a brief buried under the
    # identities came out as two cats sitting beside whatever the brief named —
    # lights held but never hung, plates set but never decorated. Rendered both
    # ways with one caption and one seed on 2026-11-28: leading with the action
    # and naming body positions put both cats mid-motion; raising CFG on the
    # buried brief dropped the props and kept the sitting.
    # The activity field is a verb phrase ("push a toy mouse under the door"),
    # so the lead attaches it to a subject rather than to "are": "the pets push
    # a toy mouse" is a sentence, "Milo and Mochi are push a toy mouse" was
    # what the first lead produced, and it read as noise to the encoder. The
    # body pose rides in the same sentence because it is the part the renderer
    # actually obeys — an activity verb alone drew sitting cats.
    # A pose the generator wrote fits the activity it also wrote; the rotated
    # list is the fallback for a brief that named none. Either way the lead
    # carries it, because the lead is what the renderer obeys. The lead avoids
    # gluing the activity to a subject: the field has arrived as a verb phrase
    # ("push a toy mouse under the door") and a gerund ("Catching a feather"),
    # and only a colon frame reads clean after both.
    body_pose = scene.pose or DEFAULT_BODY_POSE
    action_lead = (
        f"Today's picture: the {len(household.pets)} cats {scene.activity}. "
        f"{scene.foreground} Their bodies today: {body_pose}."
    )
    text = _TEMPLATE.format(
        action_lead=action_lead,
        n_pets=len(household.pets),
        identities=_identities(household, context.for_day),
        consistency=_consistency(household),
        weather_is_outside=WEATHER_IS_OUTSIDE,
        composition=composition,
        composition_clause=composition_clause,
        date=context.for_day.strftime("%-d %B %Y"),
        location=location,
        weather=_forecast(weather, scene),
        occasion=_occasion(context.occasions),
        background=_setting_line(scene),
        style_block=style_block,
    )
    return Caption(text=text, template_hash=template_hash(), style=style)


def table_scene(context: DayContext, household: Household) -> Scene:
    """The deterministic scene: a play chosen from the sky, the season and the date.

    This is the fallback when no model was asked, and it is deliberately modest.
    A table can hold a few dozen ideas; the point of `ActivityGenerator` is that
    it does not have to hold them all.
    """
    season = _SEASONS[context.for_day.month]
    summary = context.weather.summary if context.weather else "unknown"
    props = _props(context.occasions)
    play = _pick(_CELEBRATION_PLAYS if props else _plays_for(summary, season), context.for_day)
    habit = _habit(household, context.for_day)

    if props:
        return Scene(
            activity=f"celebrating {_named(context.occasions)}",
            foreground=f"The two of them {play}, dressed for the occasion. {habit}".strip(),
            # No props here: the template states what the day looks like, and
            # naming them twice reads as a drafter who was unsure.
            background=_background_for(summary, season),
        )
    return Scene(
        activity=play,
        foreground=f"The two of them {play}. {habit}".strip(),
        background=_background_for(summary, season),
    )


def _background_for(summary: str, season: str) -> str:
    """Where the day happens. Every sky has an `any`, so a season can never miss.

    Written as a lookup rather than `by_season.get(season, by_season["any"])`,
    which evaluates the default eagerly and raises on any sky that omits it.
    """
    by_season = _BACKGROUNDS.get(summary.casefold(), _BACKGROUNDS["unknown"])
    return by_season.get(season) or by_season["any"]


def _day_pets(household: Household, for_day: date) -> tuple:
    """The pets in the order the day's caption names them.

    Milo is first in the household file, and a text-to-image model places the
    first subject it reads on the left of the frame — a week of that is Milo
    owning the left half. The order rotates by day like the styles; the
    name-to-photo binding is explicit per line, so nothing else moves.
    """
    pets = household.pets
    return pets[day_seed(for_day) % len(pets) :] + pets[: day_seed(for_day) % len(pets)]


def _identities(household: Household, for_day: date) -> str:
    """One affirmative line per cat, binding its photo, its name and its markings.

    The renderer obeys nouns, not prohibitions: the 2026-11-26 panels carried
    the negative "never give Mochi Milo's white markings" rule and still drew
    both cats with Milo's white, because no line positively said which photo was
    which cat. So each line states the binding as presence — the contrast the
    negative consistency rules back up, not the other way round. The personality
    rides along because the activity brief does not say who does what.
    """
    lines = []
    for pet in _day_pets(household, for_day):
        line = f"- {pet.reference_photo.name} is {pet.name}: {pet.visual_description.strip()}"
        if pet.personality and pet.personality.strip():
            line += f" {pet.name} is {pet.personality.strip()}"
        lines.append(line)
    return "\n".join(lines)


def _consistency(household: Household) -> str:
    """The negative space: what the model must not do to these two animals."""
    negatives = [
        rule.strip()
        for rule in household.consistency_rules
        if rule.strip().casefold().startswith(_NEGATIVE_STARTS)
    ]
    if not negatives:
        return ""
    return "Rules about who is who:\n" + "\n".join(f"- {rule}" for rule in negatives) + "\n"


def _is_night(scene: Scene) -> bool:
    """Whether the scene declared itself after dark.

    `night` is the only word that reaches the night tables and the night clause.
    An answer that named no TimeOfDay — the table's, or a cache written before
    the field existed — is a day: the clock is not a source, and nothing tells a
    panel it is dark but the scene that invented it.
    """
    return scene.time_of_day.casefold() == "night"


def _setting_line(scene: Scene) -> str:
    line = f"{scene.setting} — {scene.background}" if scene.setting else scene.background
    return f"{line} {_NIGHT_SCENE}" if _is_night(scene) else line


def _forecast(weather: WeatherToday, scene: Scene) -> str:
    # Keyed by the scene's Setting: an indoor scene is told the weather through
    # the window, and never the ground-wet nouns, whose ripple and sheen the
    # renderer reads as floor features.
    night = _is_night(scene)
    if scene.setting.casefold() == "indoors":
        table = _INDOOR_NIGHT_SKY_LIGHT if night else _INDOOR_SKY_LIGHT
    else:
        table = _NIGHT_SKY_LIGHT if night else _SKY_LIGHT
    light = table.get(weather.summary.casefold(), table["unknown"])
    return f"{weather.summary.replace('-', ' ')}, {light}"


def _occasion(occasions) -> str:
    """Name the day and say what it looks like there.

    The props are a fact about the day, researched and cached, not a composition
    choice — which is why they live here and not inside the Scene. A generated
    Scene is invented from the date and the sky and never sees them, so putting
    them in the background meant a generated Diwali panel had no Diwali in it.
    """
    if not occasions:
        return ""
    named = _named(occasions)
    props = _dedupe(_props(occasions))
    if not props:
        # Naming the day is honest; inventing what it looks like is not, and an
        # abstraction with no noun behind it renders as cats in an empty field.
        return f"It is also {named}.\n"
    return f"It is also {named}, and the household is full of it: {props}.\n"


def _named(occasions) -> str:
    return ", ".join(occasion.title for occasion in occasions[:BRIEF_OCCASIONS])


def _props(occasions) -> str:
    return ", ".join(
        occasion.described_as
        for occasion in occasions[:BRIEF_OCCASIONS]
        if occasion.described_as
    )


def _dedupe(props: str) -> str:
    """Drop repeated props. Two festivals on one day are the same evening, and a
    noun listed twice only tells the model the drafter was unsure."""
    seen: dict[str, None] = {}
    for phrase in props.split(","):
        phrase = phrase.strip()
        if phrase:
            seen.setdefault(phrase.lower(), phrase)
    return ", ".join(seen.values())


def _plays_for(summary: str, season: str) -> tuple[str, ...]:
    by_season = _PLAYS.get(summary.casefold(), _PLAYS["unknown"])
    return by_season.get(season) or by_season["any"]


def _pick(options, for_day: date):
    # Ordinals and not `day_seed`, which is not contiguous: it jumps 70 at a
    # month boundary and 72 over a leap February, so a two-play list repeats the
    # same play on the two days either side of every 31-day month, and a
    # four-play list repeats at every leap year. The style rotation is keyed to
    # the seed because a provenance file names the style a day drew in; a play is
    # recorded nowhere, and only has to keep moving.
    return options[for_day.toordinal() % len(options)]


def _habit(household: Household, for_day: date) -> str:
    """One pet's signature habit, on some days, as flavour rather than composition.

    Every day is wrong in its own way: a signature detail in every panel is a
    costume, and Milo would carry that ball into a snowstorm.
    """
    pets = [pet for pet in household.pets if pet.signature_details]
    if not pets or for_day.toordinal() % 3:
        return ""
    pet = pets[for_day.toordinal() % len(pets)]
    detail = pet.signature_details[for_day.toordinal() % len(pet.signature_details)]
    return f"{pet.name}, as ever, {detail.strip().rstrip('.').lower()}."
