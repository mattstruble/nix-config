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

So this stage asks, and the table in `caption_stage` becomes what a table is for:
the fallback when nobody was asked.
'''

from __future__ import annotations

import json
import re
import urllib.request
from datetime import date
from pathlib import Path

from forecats_pipeline.contracts import DayContext, Household, Scene
from forecats_pipeline.gateway import completion_content

__all__ = ["ActivityGenerator", "ACTIVITY_INSTRUCTIONS", "BRIEF_OCCASIONS"]

# How many of the day's occasions a prompt is written to hold. The research loop
# caps itself on this number (`pipeline.run_nightly`), because one research call
# is one 300 s model call and the render pod's deadline
# (k8s/apps/forecats/values.yaml) prices the gather against it; an occasion past
# the cap is researched for a prompt that cannot name it. `caption_stage` names
# and describes the same count of occasions and has to be changed with this.
BRIEF_OCCASIONS = 2


# Upstream's heuristics, kept because they are the part that produces variety
# rather than merely producing text. The indoor/outdoor split by season and the
# mundane/exciting split are what stop every day becoming a greeting card.
ACTIVITY_INSTRUCTIONS = (
    "You are writing the composition brief for one panel of a daily illustrated "
    "weather card starring the pets named below. Choose one thing they do together.\n"
    "\n"
    "Answer in exactly this form, on one line:\n"
    "Activity: <three words at most>, Foreground: <a scene sentence: what they "
    "are doing, each animal's body position named — standing on hind legs and "
    "reaching, crouched low, mid-stride, sprawled on his back, perched — plus "
    "any clothing or accessories they are wearing, and the named props>, "
    "Background: <where they are, with named objects and places — outdoors, "
    "indoors, a shop, a garden, wherever the day suggests>, "
    "Composition: <where the camera stands and how much of the scene it takes: "
    "eye level, from the floor, wide, close — never mention a body part of an "
    "unseen animal>, "
    "Pose: <one sentence naming how the two bodies are arranged relative to "
    "each other and to the prop, in the language a painter would follow: who "
    "stands, who crouches, which paw works what>\n"
    "\n"
    "Heuristics:\n"
    "- Most days the pets do human-like activities — shopping, cooking, "
    "decorating, working at a desk, playing board games, tending plants. "
    "Pet-like ones are fine occasionally, but a week of only pet activities "
    "is too narrow.\n"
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

# Both cats airborne is the render the owner named twice: mid-leap drew as
# levitation. A pose the brief suspends in the air is not a pose, so the brief
# is refused and the grounded rotation answers instead. "In the air" is
# deliberately absent: paws wave in the air on a grounded belly, and that
# refusal took a third of a week to the table before this line changed.
_AIRBORNE = re.compile(
    r"leap|leaping|jump|jumping|airborne|suspend|float|hover|levitat|mid-air|off the ground",
    re.IGNORECASE,
)

_ANSWER = re.compile(
    r"Activity:\s*(?P<activity>.*?),\s*Foreground:\s*(?P<foreground>.*?),\s*"
    r"Background:\s*(?P<background>.*?)(?:,\s*Composition:\s*(?P<composition>.*?))?"
    r"(?:,\s*Pose:\s*(?P<pose>.*))?$",
    re.DOTALL,
)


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
        timeout: float = 120.0,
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
    ) -> Scene | None:
        """A scene for the day, or None when the model could not be asked.

        `upcoming` is the countdown — "Halloween is in 5 days" — and it is the only
        way the generator learns that a blank calendar is actually a busy week.

        None is the honest answer and the caller has a fallback for it. A
        generated scene is cached against the date, so re-rendering a date
        reproduces the picture its own provenance describes instead of drawing a
        new one under the same seed.
        """
        key = context.for_day.isoformat()
        if self._cache_path and key in self._cache:
            return Scene(**self._cache[key])

        scene = self._ask(context, household, upcoming)
        if scene is None:
            return None

        self._remember(context.for_day, scene)
        return scene

    def _ask(
        self,
        context: DayContext,
        household: Household,
        upcoming: tuple[str, ...],
    ) -> Scene | None:
        weather = context.weather
        request = (
            f"{_brief(context, household, weather, upcoming)}\n\n"
            f"Already used:\n{self._recent()}"
        )
        body = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": ACTIVITY_INSTRUCTIONS},
                {"role": "user", "content": request},
            ],
            # 220 truncated four-field answers mid-Background and the parse
            # then failed into the table: the pose field made answers longer
            # than the cap, and the cap is what a week's fallback rate was.
            "max_tokens": 420,
            "temperature": 0.9,
        }
        try:
            with urllib.request.urlopen(
                urllib.request.Request(
                    self._endpoint,
                    data=json.dumps(body).encode(),
                    headers=self._headers(),
                    method="POST",
                ),
                timeout=self._timeout,
            ) as response:
                payload = json.load(response)
            answer = completion_content(payload)
        except Exception:
            # `None` is the answer scene_for promises and the caller's table is
            # the fallback that answers for it, so no body the gateway can send
            # — a filtered `{"choices": []}`, a reasoning-only `content: null`,
            # its own error document where the completion should have been —
            # may escape here.
            return None
        return _parse(answer)

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    def _recent(self) -> str:
        return "\n".join(self._history[-self._history_length :]) or "(none yet)"

    def _remember(self, for_day: date, scene: Scene) -> None:
        # The pose rides in the history line so the no-repeat window covers it
        # too: a week of distinct activities around one repeated pose is still
        # a week of the same picture.
        line = (
            f"{for_day.isoformat()} Activity: {scene.activity}, "
            f"Foreground: {scene.foreground}, Background: {scene.background}"
            + (f", Composition: {scene.composition}" if scene.composition else "")
            + (f", Pose: {scene.pose}" if scene.pose else "")
        )
        self._history.append(line)
        self._history = self._history[-self._history_length :]
        _write_json(self._history_path, self._history)
        if self._cache_path:
            self._cache[for_day.isoformat()] = {
                "activity": scene.activity,
                "foreground": scene.foreground,
                "background": scene.background,
                "composition": scene.composition,
                "pose": scene.pose,
            }
            _write_json(self._cache_path, self._cache)


def _brief(
    context: DayContext,
    household: Household,
    weather,
    upcoming: tuple[str, ...] = (),
) -> str:
    lines = [
        f"The pets are: {', '.join(f'{pet.name} ({pet.kind})' for pet in household.pets)}.",
        f"The date is {context.for_day.isoformat()}.",
    ]
    if weather is not None:
        lines.append(f"The forecast is: {weather.summary.replace('-', ' ')}.")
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
    fields = ("activity", "foreground", "background", "composition", "pose")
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
