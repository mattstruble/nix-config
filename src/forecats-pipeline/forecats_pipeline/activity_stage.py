'''Stage 2a: invent what the pets are doing today.

The template was ported from jwardbond/forecats and the backgrounds matched its
control render. The activities did not, and the reason is that upstream does not
keep a list. It asks a model for one each day and shows it the twenty it already
used, under the rule "must not be similar to any of the last 20".

A table cannot compete with that. Forty-odd plays across eleven skies is a
rotation with a short period, and it drifts towards the passive end — "bathe in a
rectangle of winter sun", "press their faces to the glass" — because those are the
easy ones to write. The owner's comparison said it plainly: the control had cats
rolling snowballs and wearing sunglasses, ours had cats sitting.

The twenty-day history is advisory text the model has been free to ignore — it
ignored it (repeats on Dec 3 and 5, Nov 24 to Dec 13, Nov 23 to Dec 11) — so the
no-repeat rule is checked after the parse as well as asked in the prompt: an
answer whose Activity or Background repeats a line in the window is refused and
the generator is asked once more, and a second refusal falls to the table.

So this stage asks, and the table in `caption_stage` becomes what a table is for:
the fallback when nobody was asked.
'''

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

from forecats_pipeline.contracts import DayContext, Household, Scene
from forecats_pipeline.gateway import (
    MODEL_CALL_TIMEOUT_SECONDS,
    completion_content,
    post_completion,
)

__all__ = [
    "ActivityGenerator",
    "ACTIVITY_INSTRUCTIONS",
    "BRIEF_OCCASIONS",
    "SCENE_CALLS_PER_NIGHTLY",
]

# How many of the day's occasions a prompt is written to hold. The research loop
# caps itself on this number (`pipeline.run_nightly`), because one research call
# is one `MODEL_CALL_TIMEOUT_SECONDS` call and `render_budget.py` sums the gather
# from this cap into the render pod's budget; an occasion past the cap is
# researched for a prompt that cannot name it.
BRIEF_OCCASIONS = 2

# The worst-case model calls the generator makes for one nightly: the ask, and
# the one re-ask a repeat refusal earns. `render_budget.py` sums this — the loop
# below runs on it, so the priced count and the run count cannot drift.
SCENE_CALLS_PER_NIGHTLY = 2


# Upstream's heuristics, kept because they are the part that produces variety
# rather than merely producing text. The mundane/exciting split and the outdoor
# heuristics are what stop every day becoming a greeting card; the indoor/outdoor
# balance itself is not asked of the model here — the pipeline computes the
# outdoor share of the history and puts the hard requirement in the brief when
# the window has run too far indoors.
ACTIVITY_INSTRUCTIONS = (
    "You are writing the composition brief for one panel of a daily illustrated "
    "weather card starring the pets named below. Choose one thing they do together.\n"
    "\n"
    "Answer in exactly this form, on one line:\n"
    "Setting: <indoors or outdoors — one of those two words, first, before the "
    "Activity>, TimeOfDay: <day or night — one of those two words, after the "
    "Setting>, "
    "Activity: <three words at most>, Foreground: <a scene sentence: what they "
    "are doing, each animal's body position named — standing on hind legs and "
    "reaching, crouched low, mid-stride, sprawled on his back, perched — plus "
    "any clothing or accessories they are wearing, and the named props>, "
    "Background: <where they are, with named objects and places — a shop, "
    "a garden, a kitchen, wherever the day suggests>, "
    "Composition: <where the camera stands and how much of the scene it takes: "
    "eye level, from the floor, wide, close — never mention a body part of an "
    "unseen animal>, "
    "Pose: <one sentence naming how the two bodies are arranged relative to "
    "each other and to the prop, in the language a painter would follow: who "
    "stands, who crouches, which paw works what>\n"
    "\n"
    "Heuristics:\n"
    "- Bad weather does not force the cats indoors. Rain boots and puddles, "
    "snow shovelling, the porch under an umbrella, a summer sprinkler and "
    "raking leaves are answers on any day of the year.\n"
    "- Most days the pets do activities a person would recognise — shopping, "
    "cooking, decorating, working at a desk, playing board games — but "
    "pet-like days and outdoor days belong too: a week of any one kind is "
    "too narrow.\n"
    "- The activity must involve all of them at once, not each on their own.\n"
    "- Prefer hands-on: carrying, building, pulling, digging, wearing, stealing, "
    "chasing. Name what they are holding or wearing, because props are what make "
    "a pose readable.\n"
    "- The pets must interact with the props they are given — paws on them, "
    "climbing into them, tipping them over, wearing them, building with them. "
    "A turkey they sit beside is set dressing; a turkey they are stuffing or "
    "stealing is the picture. Nothing named may be idle scenery.\n"
    "- Aim high occasionally: building a pillow fort, rigging a contraption, "
    "staging a play, constructing something out of boxes and blankets. The best "
    "panels show them making something, not posing near it.\n"
    "- Keep every body on the ground: no leaping, jumping or floating. A paw may "
    "reach up, but the body stays grounded.\n"
    "- Neither cat owns a side of the frame: some days Milo works from the left, "
    "some days from the right, and the Pose always names who is where.\n"
    "- They are both male brothers. No bonnets, headbands, bows, dresses or any "
    "attire that reads feminine; a plain hat or scarf tied to the occasion is fine.\n"
    "- Write one frozen moment: the brief describes the single frame that shows "
    "the fun best, not a sequence of it. Motion through space — going in and out "
    "of a door, circling — does not survive a still image, so name the frame.\n"
    "- Say what each animal's body is doing — standing on hind legs, crouched, "
    "mid-stride, lying on his back, reaching up — because a pose the brief does "
    "not name is a sitting pose by default. Rendered proof from 2026-11-28: one "
    "caption, one seed, the action leading the prompt put both cats mid-motion, "
    "while the same brief buried under the identities kept them sitting.\n"
    "- A quiet day is allowed: watching the rain from a window ledge is a fine "
    "answer. Most days, though, have something in their paws.\n"
    "- When the Setting is indoors, the Background names the dry floor material "
    "the cats are on — wooden boards, a rag rug, tiles — as a noun: the renderer "
    "follows nouns, and a named dry floor holds where a prohibition does not.\n"
    "- Most days are day; say night when the day calls for it — an occasion that "
    "belongs after dark.\n"

    "- Half the days are mundane (waiting, shopping, commuting, tidying) and half "
    "are exciting (snowball fights, festivals, games).\n"
    "- Do not describe the weather itself, and do not describe what the pets look "
    "like apart from what they are wearing for the activity.\n"
    "- The activity, the way the two bodies are arranged, the camera and the "
    "place must not repeat anything you gave in the last twenty days — the "
    "Already used lines name all of it.\n"
    "- If a day is coming up, the household may be getting ready for it, and that "
    "is a better picture than a day that ignores its own calendar. Count the days "
    "honestly: five days away means preparation, tomorrow means the eve of it, and "
    "only a day that has arrived may be shown as being celebrated."
)

_STYLE_DIRECTOR = (
    "\n"
    "\n"
    "You are also the style director for today's panel, and the request names "
    "the day's art style. Add one field to the end of that one-line answer:\n"
    "Style: <two to four sentences of concrete directives for how the WHOLE "
    "picture is made in this medium — the line quality, the palette, the light, "
    "the texture, and how the scene is composed in it>\n"
    "\n"
    "The Style field is directions an illustrator could paint from: never a "
    "label, and never just the style name repeated. Write Foreground and "
    "Background so the scene is conceived IN the medium — if the medium is "
    "stained glass the cats and the scene ARE glass, if pixel art they ARE "
    "pixels — not a realistic scene with a filter dropped over it. The style is "
    "the visual language of the whole picture, NOT the place the scene happens: "
    "a medium that suggests interiors (stained-glass windows, cathedral light) "
    "must not drag the scene indoors. The scene stays where the day puts it; "
    "the medium does not move it.\n"
)


def _system_prompt(style: str) -> str:
    """The scene instructions, plus the style-director layer when a style is named.

    The layer is what makes adherence a scene-invention problem: gemma fleshes
    the day's style out into concrete "how the picture is made" directives and
    conceives the scene in the medium, instead of receiving a label the encoder
    cannot execute. With no style named there is nothing to direct.
    """
    if not style:
        return ACTIVITY_INSTRUCTIONS
    return ACTIVITY_INSTRUCTIONS + _STYLE_DIRECTOR


# Both cats airborne is the render the owner named twice: mid-leap drew as
# levitation. A pose the brief suspends in the air is not a pose, so the brief
# is refused and the grounded rotation answers instead. "In the air" is
# deliberately absent: paws wave in the air on a grounded belly, and that
# refusal took a third of a week to the table before this line changed.
_AIRBORNE = re.compile(
    r"leap|leaping|jump|jumping|airborne|suspend|float|hover|levitat|mid-air|off the ground",
    re.IGNORECASE,
)

# The TimeOfDay separator takes its comma optionally: a comma the model drops
# there would otherwise abandon the whole optional prefix, discarding a
# well-formed Setting with the hour.
_ANSWER = re.compile(
    r"(?:Setting:\s*(?P<setting>[A-Za-z]+)\s*,\s*)?"
    r"(?:TimeOfDay:\s*(?P<time_of_day>[A-Za-z]+)\s*,?\s*)?"
    r"Activity:\s*(?P<activity>.*?),\s*Foreground:\s*(?P<foreground>.*?),\s*"
    r"Background:\s*(?P<background>.*?)(?:,\s*Composition:\s*(?P<composition>.*?))?"
    r"(?:,\s*Pose:\s*(?P<pose>.*?))?"
    r"(?:,\s*Style:\s*(?P<style>.*))?$",
    re.DOTALL,
)

# The words that place a Background outdoors when the answer named no usable
# Setting. A Background that names a garden needs no field to say so, and a scene
# is not refused over a word the model omitted.
_OUTDOOR_WORDS = (
    "garden", "yard", "park", "street", "pavement", "sidewalk", "lawn",
    "beach", "forest", "field", "meadow", "patio", "terrace", "balcony",
    "rooftop", "alley", "playground", "trail", "snow-covered", "snowy",
    "snow-dusted", "mud", "frost",
)

# Rooms that place a Background indoors when the opening clause names one: the
# garden in the shipped thunderstorm fallback ("a room lit by a flash through
# the window, the garden beyond it silver and bending") is the view through the
# glass, not the place.
_INDOOR_WORDS = (
    "room", "kitchen", "living-room", "bedroom", "bathroom", "dining-room",
    "sunroom", "conservatory", "study", "attic", "basement", "cellar",
    "mudroom", "playroom", "hallway", "loft", "office", "library",
)


def _place_pattern(words: tuple[str, ...]) -> re.Pattern[str]:
    """A whole-word alternation with an optional plural ending: the `park` inside
    `sparkling`, the `frost` inside `frosting` and the `mud` inside `mudroom` no
    longer place a scene, while `gardens`, `parks` and `beaches` still do."""
    return re.compile(
        r"\b(?:" + "|".join(re.escape(word) + r"(?:es|s)?" for word in words) + r")\b"
    )


_OUTDOOR_PLACE = _place_pattern(_OUTDOOR_WORDS)
_INDOOR_PLACE = _place_pattern(_INDOOR_WORDS)

_SETTINGS = ("indoors", "outdoors")

# The hours of the day a scene may declare. Anything outside this pair — a word
# the model invented, or no field at all — leaves the scene with no declaration,
# which the caption reads as day.
_TIME_OF_DAY = ("day", "night")

# How far below an even split the outdoor share of the history window may fall
# before today's brief carries the hard outdoors requirement. Half is the
# target; the floor is where the correction starts, not where it ends.
_OUTDOOR_SHARE_FLOOR = 0.4

# The Setting a history line names, and the Background it places the scene by.
# Lines written since the Setting field landed answer the first directly; older
# lines are placed from their Background the same way an answer without the
# field is.
_SETTING_IN_LINE = re.compile(r"Setting:\s*(indoors|outdoors)")
_BACKGROUND_IN_LINE = re.compile(r"Background:\s*(.*?)(?:,\s*(?:Composition|Pose):|$)")
_ACTIVITY_IN_LINE = re.compile(r"Activity:\s*(.*?)(?:,\s*Foreground:|$)")


def _line_setting(line: str) -> str | None:
    named = _SETTING_IN_LINE.search(line)
    if named:
        return named.group(1)
    background = _BACKGROUND_IN_LINE.search(line)
    return _classify_setting(background.group(1) if background else line)


def _outdoor_share(history: list[str]) -> float | None:
    """The outdoor share of the history window, or None when no line in it is
    placed.

    An unplaced Background — no word either list knows — leaves both sides of
    the share: the word lists will always miss places the model invents, and
    counting those lines indoors depresses the share and can hand the
    hard-outdoors brief to a window that was never indoors.
    """
    settings = [setting for line in history if (setting := _line_setting(line))]
    if not settings:
        return None
    return sum(setting == "outdoors" for setting in settings) / len(settings)


def _classify_setting(background: str) -> str | None:
    """Where a Background places the scene, or None when it names no place
    either word list knows — unclassified, not a third answer of its own."""
    lowered = background.casefold()
    head = lowered.split(",", 1)[0]
    # A room in the opening clause makes the scene indoors even when a later
    # clause names a garden; the clause must name no outdoor place itself, so
    # "the kitchen garden in spring" is not overridden.
    if _INDOOR_PLACE.search(head) and not _OUTDOOR_PLACE.search(head):
        return "indoors"
    if _OUTDOOR_PLACE.search(lowered):
        return "outdoors"
    return None


# The words a field is compared on without: articles, conjunctions and the
# like are what two different sentences about different pictures share.
_REPEAT_STOPWORDS = frozenset(
    "a an the and or of in on at to from with by for into onto over under while "
    "is are was were be been being it its this that there here their his her "
    "both all some any than then as".split()
)

# A field with fewer content words than this is not compared: "Napping" on its
# own is not a repeat of any night that napped somewhere, and a one-word needle
# has no boundary worth matching.
_MIN_REPEAT_WORDS = 2


def _repeat_words(text: str) -> frozenset[str]:
    """The comparable words of a field; tokens are whole words by construction."""
    return frozenset(
        word
        for word in re.findall(r"[a-z0-9']+", text.casefold())
        if len(word) > 2 and word not in _REPEAT_STOPWORDS
    )


def _repeats(history: list[str], scene: Scene) -> bool:
    """True when the answer's Activity or Background repeats one in the window.

    The check is content-word-set subset matching over the parsed Activity and
    Background fields: either field may be the subset of the other, so a
    paraphrase that drops or grows a word is caught in both directions. It reads
    only those two fields of each line — a short Activity that happens to appear
    as wording inside an older night's Foreground is not that older night's
    picture.
    """
    needles = [
        words
        for words in (_repeat_words(scene.activity), _repeat_words(scene.background))
        if len(words) >= _MIN_REPEAT_WORDS
    ]
    if not needles:
        return False
    for line in history:
        haystacks = []
        for pattern in (_ACTIVITY_IN_LINE, _BACKGROUND_IN_LINE):
            named = pattern.search(line)
            if named:
                words = _repeat_words(named.group(1))
                if len(words) >= _MIN_REPEAT_WORDS:
                    haystacks.append(words)
        for haystack in haystacks:
            if any(needle <= haystack or haystack <= needle for needle in needles):
                return True
    return False


class ActivityGenerator:
    """Asks a local model for the day's scene, and remembers what it already said.

    The history file is the whole mechanism: without it a model asked the same
    question about snow on consecutive days answers the same way, which is the
    behaviour the table has and is the thing being replaced.
    """

    def __init__(
        self,
        endpoint: str,
        *,
        model: str = "gemma-4-26b-a4b",
        api_key: str | None = None,
        timeout: float = MODEL_CALL_TIMEOUT_SECONDS,
        history_path: Path | None = None,
        cache_path: Path | None = None,
        history_length: int = 20,
    ) -> None:
        self._endpoint = endpoint
        self._model = model
        self._api_key = api_key
        self._timeout = timeout
        self._history_path = history_path
        self._cache_path = cache_path
        self._history_length = history_length
        self._history = _read_json(history_path, [])
        self._cache = _read_json(cache_path, {})

    def scene_for(
        self,
        context: DayContext,
        household: Household,
        *,
        upcoming: tuple[str, ...] = (),
        style: str = "",
    ) -> Scene | None:
        """A scene for the day, or None when the model could not be asked.

        `upcoming` is the countdown — "Halloween is in 5 days" — and it is the only
        way the generator learns that a blank calendar is actually a busy week.

        `style` is the day's art style as a medium instruction: the scene is
        invented for the medium instead of repainted afterward. An empty style
        (a caller with no style to name) briefs without the medium line.

        None is the honest answer and the caller has a fallback for it. A
        generated scene is cached against the date and the style together, so
        re-rendering a date reproduces the picture its own provenance describes
        instead of drawing a new one under the same seed; a date whose style
        changed is a different picture and asks again. Cache keys written before
        the style existed are bare dates and never match: they are ignored, not
        migrated, and a re-render of such a day draws a fresh scene — which is
        the point of the key change. An entry whose value carries a field this
        build's Scene does not have — one a build with another value shape left
        behind by a rollback — is likewise not read: the night asks again, and
        _remember rewrites the entry under this build's shape.
        """
        key = f"{context.for_day.isoformat()}\x1f{style}"
        if self._cache_path and key in self._cache:
            entry = self._cache[key]
            # The read is unguarded: scene_for is called outside any try, and
            # main's top-level handler turns an escape into a PipelineRefusal
            # that fails every cached date of the nightly. An entry carrying a
            # field this Scene does not have — one a build with another value
            # shape left behind by a rollback — would raise in the constructor,
            # so it is left unread and the night asks the model again.
            if not set(entry) - set(Scene.__dataclass_fields__):
                return Scene(**entry)

        scene: Scene | None = None
        outdoors_required = self._outdoors_required(context)
        for _attempt in range(SCENE_CALLS_PER_NIGHTLY):
            scene = self._ask(context, household, upcoming, outdoors_required, style)
            # A parse failure ends the night here: there is no parsed scene to
            # check against the history, and the table is the fallback.
            if scene is None:
                return None
            # The hard-outdoors brief is code-owned: an indoors answer against
            # it is refused under the same one-reask cap as a repeat.
            if _repeats(self._history[-self._history_length :], scene) or (
                outdoors_required and scene.setting == "indoors"
            ):
                scene = None
                continue
            break
        if scene is None:
            return None

        self._remember(context.for_day, scene, style)
        return scene

    def _outdoors_required(self, context: DayContext) -> bool:
        """True when the history window has run too far indoors for today.

        A thunderstorm day is exempt: the sky itself is the reason to be in,
        and forcing the cats out into it is a worse picture than the fort.
        """
        if context.weather is not None and context.weather.summary == "thunderstorm":
            return False
        share = _outdoor_share(self._history[-self._history_length :])
        return share is not None and share < _OUTDOOR_SHARE_FLOOR

    def _ask(
        self,
        context: DayContext,
        household: Household,
        upcoming: tuple[str, ...],
        outdoors_required: bool = False,
        style: str = "",
    ) -> Scene | None:
        weather = context.weather
        request = (
            f"{_brief(context, household, weather, upcoming, outdoors_required, style)}\n\n"
            f"Already used:\n{self._recent()}"
        )
        body = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": _system_prompt(style)},
                {"role": "user", "content": request},
            ],
            # Sized so the eight-field answer fits with room: 420 truncated a
            # four-field answer mid-Background and the strict parser then
            # published the table, so a cap under the content is what a week's
            # fallback rate was — and the Setting, TimeOfDay, Composition, Pose
            # and Style fields each make answers longer still.
            "max_tokens": 900,
            "temperature": 0.9,
        }
        try:
            payload = post_completion(
                self._endpoint,
                body,
                headers=self._headers(),
                timeout=self._timeout,
            )
            answer = completion_content(payload)
        except Exception:
            # `None` is the answer scene_for promises and the caller's table is
            # the fallback that answers for it, so no body the gateway can send
            # — a filtered `{"choices": []}`, a reasoning-only `content: null`,
            # its own error document where the completion should have been —
            # may escape here. Nor may the call that never got a body: a gateway
            # still sending bytes at the bound leaves as `ModelCallTimeout`, and
            # the table answers for that exactly as it answers for a refusal.
            return None
        return _parse(answer)

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    def _recent(self) -> str:
        return "\n".join(self._history[-self._history_length :]) or "(none yet)"

    def _remember(self, for_day: date, scene: Scene, style: str = "") -> None:
        # The pose rides in the history line so the no-repeat window covers it
        # too: a week of distinct activities around one repeated pose is still
        # a week of the same picture. The Setting rides with it so the outdoor
        # share is read off what the night answered, not re-guessed. An
        # "indoors" that the classifier guessed rather than the model named stays
        # off the line: read back, the stamp is knowledge forever and depresses
        # the share of nights that were never placed; unstamped, the night simply
        # leaves the share. A model-explicit "indoors" at an unlisted place is
        # knowledge and keeps its stamp.
        guessed_indoors = (
            scene.setting == "indoors"
            and not scene.setting_explicit
            and _classify_setting(scene.background) is None
        )
        line = (
            f"{for_day.isoformat()} "
            + (
                ""
                if guessed_indoors or not scene.setting
                else f"Setting: {scene.setting}, "
            )
            + f"Activity: {scene.activity}, "
            f"Foreground: {scene.foreground}, Background: {scene.background}"
            + (f", Composition: {scene.composition}" if scene.composition else "")
            + (f", Pose: {scene.pose}" if scene.pose else "")
        )
        self._history.append(line)
        self._history = self._history[-self._history_length :]
        _write_json(self._history_path, self._history)
        if self._cache_path:
            # The same key scene_for reads: a date whose style changed is a
            # different picture, and a cache entry must live under the key that
            # will look for it.
            self._cache[f"{for_day.isoformat()}\x1f{style}"] = {
                "activity": scene.activity,
                "foreground": scene.foreground,
                "background": scene.background,
                "composition": scene.composition,
                "pose": scene.pose,
                "setting": scene.setting,
                "time_of_day": scene.time_of_day,
                "style": scene.style,
            }
            _write_json(self._cache_path, self._cache)


def _brief(
    context: DayContext,
    household: Household,
    weather,
    upcoming: tuple[str, ...] = (),
    outdoors_required: bool = False,
    style: str = "",
) -> str:
    lines = [
        f"The pets are: {', '.join(f'{pet.name} ({pet.kind})' for pet in household.pets)}.",
        f"The date is {context.for_day.isoformat()}.",
    ]
    if weather is not None:
        lines.append(f"The forecast is: {weather.summary.replace('-', ' ')}.")
    if style:
        # The medium separation and the Style field are defined by the system
        # instructions (_STYLE_DIRECTOR); the brief only names the day's style,
        # so the rules cannot drift from the field they govern.
        lines.append(f"Today's art style is: {style}.")
    if outdoors_required:
        lines.append(
            "Hard requirement: the recent history has run too far indoors. "
            "The Setting for today is outdoors and the scene must take place "
            "outside; bad weather is not a reason to stay in."
        )
    occasions = ", ".join(
        occasion.title for occasion in context.occasions[:BRIEF_OCCASIONS]
    )
    if occasions:
        lines.append(f"Today is: {occasions}.")
    if upcoming:
        lines.append("Coming up:\n" + "\n".join(f"- {item}" for item in upcoming))
    return "\n".join(lines)


def _parse(answer: str) -> Scene | None:
    """The three-part answer, or None.

    Deliberately strict. A half-answer with no Foreground is a panel of cats
    standing in a named room, which is the failure this stage exists to fix, so
    it is better to fall back to the table than to render a partial brief.
    """
    match = _ANSWER.search(" ".join(answer.split()))
    if not match:
        return None
    # The optional pose group is None when the answer carried no Pose field;
    # None is not a string to strip, and dropping it here is how the fallback
    # below distinguishes "named no pose" from "named one".
    parts = {
        key: value.strip(" .")
        for key, value in match.groupdict().items()
        if value is not None
    }
    # The pose is the field a weaker answer may drop; an absent pose falls back
    # to the caption's rotation rather than failing the whole brief.
    if not parts.get("pose"):
        parts.pop("pose", None)
    # A floating prop is fine; a floating cat is what the owner named. The
    # check rides on the two fields that describe the bodies, not on the whole
    # brief — day 21's floating feather was the toy, not the cats.
    if _AIRBORNE.search(f"{parts.get('foreground', '')} {parts.get('pose', '')}"):
        return None
    required = ("activity", "foreground", "background")
    if not all(parts.get(field) for field in required):
        return None
    # The hour of the day the scene is set in, when the answer named one of the
    # two. Never a refusal, and never a stamp in the history: a night the model
    # did not ask for is a day, and a night it did ask for says nothing about
    # what the cats do that the no-repeat rule would refuse.
    declared_hour = (parts.get("time_of_day") or "").casefold()
    parts["time_of_day"] = declared_hour if declared_hour in _TIME_OF_DAY else ""
    # The Setting the answer named, when it named one of the two; otherwise the
    # Background's own words place the scene. Never a refusal: a picture of where
    # they are does not need the model to have repeated the label back.
    setting = (parts.get("setting") or "").casefold()
    setting_explicit = setting in _SETTINGS
    if not setting_explicit:
        # The caption keys its sky table off the Setting, so a Background the
        # word lists cannot place still answers "indoors" here — the caption
        # default this stage has always given. It is a rendering fallback, not
        # knowledge: _remember keeps the guess out of the history line, so it
        # never enters the outdoor share.
        setting = _classify_setting(parts["background"]) or "indoors"
    parts["setting"] = setting
    parts["setting_explicit"] = setting_explicit
    # A Style the token cap cut mid-sentence would otherwise be cached and
    # published as a broken directive; parts strips the trailing period, so the
    # completeness check reads the raw match. A well-formed Style is sentences
    # and ends with a terminator; anything else drops to the caption's name.
    raw_style = (match.group("style") or "").strip()
    if parts.get("style") and not raw_style.endswith((".", "!", "?")):
        parts["style"] = ""
    fields = ("activity", "foreground", "background", "composition", "pose", "setting", "setting_explicit", "time_of_day", "style")
    return Scene(**{k: v for k, v in parts.items() if k in fields})


def _read_json(path: Path | None, default):
    if path is None:
        return default
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def _write_json(path: Path | None, value) -> None:
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, indent=2))
    except OSError:
        pass
