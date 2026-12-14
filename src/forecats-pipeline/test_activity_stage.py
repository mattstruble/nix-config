"""A model invents the day's pose; a table cannot, and the owner saw the difference."""

import json
from datetime import UTC, date, datetime

import pytest
from day_context import WeatherCondition
from forecats_pipeline.activity_stage import ACTIVITY_INSTRUCTIONS, ActivityGenerator
from forecats_pipeline.contracts import DayContext, Occasion, WeatherToday
from conftest import two_pets

ANSWER = (
    "Activity: Building a snow cat, Foreground: Milo and Mochi wearing red knit scarves "
    "and tiny mittens, packing snow into a small cat-shaped snowman, Background: a "
    "snow-covered front garden with a picket fence and bare birch trees"
)

# A second day's answer: distinct Activity and Background, so the repeat check
# passes on the re-ask and the indoors classification has words to read.
ANSWER_TWO = (
    "Setting: indoors, Activity: Mending a torn mitten, Foreground: Milo holds a "
    "ball of yarn while Mochi balances a mitten on one paw, Background: a kitchen "
    "table under a window with rain on the glass"
)

# The history line a repeat check reads: the day before, same answer as ANSWER.
REPEATED_HISTORY_LINE = "2026-01-13 " + ANSWER


class Gateway:
    def __init__(self, content: str = ANSWER) -> None:
        self._content = content
        self.bodies: list[dict] = []
        self.calls = 0

    def __call__(self, request, timeout=None):
        self.calls += 1
        self.bodies.append(json.loads(request.data))
        payload = {"choices": [{"message": {"content": self._content}}]}

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return json.dumps(payload).encode()

        return Response()


class SequencedGateway:
    """Answers each call in order; extra calls get the last answer held."""

    def __init__(self, answers: list[str]) -> None:
        self._answers = answers
        self.bodies: list[dict] = []
        self.calls = 0

    def __call__(self, request, timeout=None):
        self.calls += 1
        self.bodies.append(json.loads(request.data))
        content = self._answers[min(self.calls, len(self._answers)) - 1]
        payload = {"choices": [{"message": {"content": content}}]}

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return json.dumps(payload).encode()

        return Response()


def dead_gateway(body: object):
    """An endpoint that is up and answers this body: a 200 with what it chose."""
    payload = json.dumps(body).encode()

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return payload

    return lambda request, timeout=None: Response()


def day(summary="snow", on=date(2026, 1, 14), occasions=()) -> DayContext:
    return DayContext(
        for_day=on,
        timezone="America/New_York",
        weather=WeatherToday(
            condition=WeatherCondition(summary),
            current_temperature_c=-4.0,
            current_condition=WeatherCondition(summary),
            temperature_high_c=-1.0,
            temperature_low_c=-7.0,
            precipitation_mm=6.0,
            precipitation_probability_pct=85,
            is_daylight_at_panel_time=True,
            source="fixed",
            fetched_at=datetime(2026, 1, 1, tzinfo=UTC),
        ),
        occasions=occasions,
    )


def generator(tmp_path, gateway, monkeypatch) -> ActivityGenerator:
    monkeypatch.setattr("urllib.request.urlopen", gateway)
    return ActivityGenerator(
        endpoint="http://model.test/v1/chat/completions",
        history_path=tmp_path / "activity-history.json",
        cache_path=tmp_path / "activity-cache.json",
    )


def seed_history(tmp_path, line: str) -> None:
    """A history file as if an earlier night had already answered it."""
    (tmp_path / "activity-history.json").write_text(json.dumps([line]), encoding="utf-8")


def test_the_three_part_answer_becomes_a_scene(tmp_path, monkeypatch):
    scene = generator(tmp_path, Gateway(), monkeypatch).scene_for(day(), two_pets())

    assert scene.activity == "Building a snow cat"
    assert "red knit scarves" in scene.foreground
    assert "picket fence" in scene.background


def test_an_answer_missing_its_foreground_is_no_answer(tmp_path, monkeypatch):
    """A brief with no foreground is cats standing in a named room.

    That is the exact failure this stage was written to end, so a partial reply
    has to fall back to the table rather than render.
    """
    partial = Gateway("Activity: Napping, Background: a sunny windowsill")

    assert generator(tmp_path, partial, monkeypatch).scene_for(day(), two_pets()) is None


def test_a_model_that_cannot_be_reached_yields_no_scene(tmp_path, monkeypatch):
    def down(request, timeout=None):
        raise OSError("connection refused")

    monkeypatch.setattr("urllib.request.urlopen", down)
    researcher = ActivityGenerator(endpoint="http://model.test/v1/chat/completions")

    assert researcher.scene_for(day(), two_pets()) is None


@pytest.mark.parametrize(
    "body",
    [{"choices": []}, {"choices": [{"message": {"content": None}}]}],
    ids=["no-choice-to-offer", "content-is-null"],
)
def test_a_gateway_that_sent_no_text_yields_no_scene(tmp_path, monkeypatch, body):
    """A 200 whose body carries no brief is the same night as a refused socket.

    `scene_for` answers None and the caller falls back to the table, which is
    what a day without a model is drawn from; an `IndexError` out of a response
    body is this pipeline's bug rather than the gateway's, and it would take the
    whole render with it.
    """
    scene = generator(tmp_path, dead_gateway(body), monkeypatch).scene_for(day(), two_pets())

    assert scene is None


def test_yesterday_is_shown_so_today_is_not_the_same(tmp_path, monkeypatch):
    """The history is the whole mechanism; without it the model repeats itself."""
    gateway = SequencedGateway([ANSWER, ANSWER_TWO])
    first = generator(tmp_path, gateway, monkeypatch).scene_for(day(), two_pets())
    assert first is not None

    again = generator(tmp_path, gateway, monkeypatch).scene_for(
        day(on=date(2026, 1, 15)), two_pets()
    )

    assert again is not None
    already = gateway.bodies[-1]["messages"][-1]["content"]
    assert "Building a snow cat" in already, "the last twenty have to travel with the ask"


def test_a_generated_scene_is_reused_when_a_date_is_re_rendered(tmp_path, monkeypatch):
    """The seed is the date, so the picture a date draws must not change under it."""
    gateway = Gateway()
    generator(tmp_path, gateway, monkeypatch).scene_for(day(), two_pets())
    assert gateway.calls == 1

    second = generator(tmp_path, gateway, monkeypatch).scene_for(day(), two_pets())

    assert gateway.calls == 1, "a re-render must not invent a different day"
    assert second is not None and second.activity == "Building a snow cat"


def test_the_brief_asks_for_hands_and_forbids_sitting():
    """The owner's comparison: the control wore hats and rolled snowballs, ours sat.

    A heuristic that is not in the instructions is a preference nobody has.
    """
    assert "clothing or accessories" in ACTIVITY_INSTRUCTIONS
    assert (
        "the camera and the place must not repeat" in ACTIVITY_INSTRUCTIONS
    )
    # Preferred, not required: the owner wants quiet days to stay possible.
    assert "A quiet day is allowed" in ACTIVITY_INSTRUCTIONS


def test_habits_are_not_in_the_scene_brief(tmp_path, monkeypatch):
    """The activities were keying on the personalities, and the owner asked for
    upstream's shape: the scene prompt carries the day, the weather and the
    no-repeat history — the characters live in the identity block of the
    caption, where "capture their personalities" is a soft instruction to the
    renderer rather than a constraint on the scene.

    Upstream's own activity prompt names no habits at all, and its history is
    the proof the variety does not need them: board games by a fireplace,
    snow-forts in a park, elf costumes on a gingerbread house.
    """
    gateway = Gateway()

    generator(tmp_path, gateway, monkeypatch).scene_for(day(), two_pets())

    brief = gateway.bodies[-1]["messages"][-1]["content"]
    assert "Their habits:" not in brief
    assert "sparkling ball toy" not in brief
    assert "Weave in at most one of their habits" not in gateway.bodies[-1]["messages"][0]["content"]


def test_the_day_and_the_forecast_reach_the_model(tmp_path, monkeypatch):
    gateway = Gateway()
    diwali = Occasion("Diwali/Deepavali", all_day=True, described_as="oil lamps")

    generator(tmp_path, gateway, monkeypatch).scene_for(day("clear", occasions=(diwali,)), two_pets())

    brief = gateway.bodies[0]["messages"][-1]["content"]
    assert "Milo" in brief and "Mochi" in brief
    assert "clear" in brief
    assert "Diwali/Deepavali" in brief


def test_the_countdown_reaches_the_model(tmp_path, monkeypatch):
    """A blank calendar is not an empty week; only the lookahead knows otherwise."""
    gateway = Gateway()

    generator(tmp_path, gateway, monkeypatch).scene_for(
        day(), two_pets(), upcoming=("Halloween is in 5 days",)
    )

    brief = gateway.bodies[-1]["messages"][-1]["content"]
    assert "Coming up:" in brief
    assert "Halloween is in 5 days" in brief


def test_the_brief_distinguishes_preparation_from_celebration():
    """Five days away means getting ready; only an arrived day may be celebrated."""
    assert "five days away means preparation" in ACTIVITY_INSTRUCTIONS
    assert "only a day that has arrived may be shown as being celebrated" in ACTIVITY_INSTRUCTIONS


_ANSWER_WITH_POSE = (
    "Activity: Building a snow cat, Foreground: Milo and Mochi wearing red knit "
    "scarves and tiny mittens, packing snow into a small cat-shaped snowman, "
    "Background: a snow-covered front garden with a picket fence and bare birch "
    "trees, Pose: Milo stands packed against the snow cat's side while Mochi "
    "crouches at its base, patting the snow flat"
)


def test_an_airborne_brief_is_refused_not_rendered(tmp_path, monkeypatch):
    """Levitating cats were named twice by the owner; a suspended pose is not a pose."""
    gateway = Gateway(
        _ANSWER_WITH_POSE.replace(
            "Milo stands packed against the snow cat's side",
            "Milo and Mochi suspended in the air facing one another",
        )
    )
    assert generator(tmp_path, gateway, monkeypatch).scene_for(day(), two_pets()) is None

    gateway = Gateway(
        _ANSWER_WITH_POSE.replace(
            "packing snow into a small cat-shaped snowman",
            "Milo is mid-leap with legs gathered under him, snatching a coupon",
        )
    )
    assert generator(tmp_path, gateway, monkeypatch).scene_for(day(), two_pets()) is None


def test_a_floating_prop_named_in_the_activity_does_not_refuse_the_brief(tmp_path, monkeypatch):
    """The guard reads the body fields only: day 21's feather was the toy, not the cats."""
    gateway = Gateway(
        _ANSWER_WITH_POSE.replace(
            "Activity: Building a snow cat", "Activity: Catching a floating blue feather"
        )
    )
    scene = generator(tmp_path, gateway, monkeypatch).scene_for(day(), two_pets())
    assert scene is not None and "feather" in scene.activity


def test_the_instructions_forbid_feminine_attire():
    """A sequined headband reached Mochi from the generator, which never saw the caption's rules."""
    assert "No bonnets, headbands, bows, dresses" in ACTIVITY_INSTRUCTIONS


def test_the_instructions_keep_bodies_grounded_and_briefs_single_frame():
    assert "Keep every body on the ground" in ACTIVITY_INSTRUCTIONS
    assert "no leaping, jumping or floating" in ACTIVITY_INSTRUCTIONS
    assert "Write one frozen moment" in ACTIVITY_INSTRUCTIONS


def test_the_answer_form_names_the_setting_first():
    """Setting is the sixth field and the first word of the answer."""
    assert "Setting: <indoors or outdoors" in ACTIVITY_INSTRUCTIONS
    assert ACTIVITY_INSTRUCTIONS.index("Setting: <indoors") < ACTIVITY_INSTRUCTIONS.index(
        "Activity: <three words"
    )


def test_a_six_field_answer_parses(tmp_path, monkeypatch):
    gateway = Gateway("Setting: outdoors, " + ANSWER)
    scene = generator(tmp_path, gateway, monkeypatch).scene_for(day(), two_pets())

    assert scene is not None
    assert scene.setting == "outdoors"
    assert scene.activity == "Building a snow cat"


def test_a_missing_setting_is_classified_from_the_background_not_refused(tmp_path, monkeypatch):
    """The garden in the Background says outdoors; a scene is not refused over a
    word the model omitted."""
    scene = generator(tmp_path, Gateway(ANSWER), monkeypatch).scene_for(day(), two_pets())

    assert scene is not None
    assert scene.setting == "outdoors"

    indoor = ANSWER.replace(
        "Activity: Building a snow cat", "Activity: Watching the rain"
    ).replace(
        "a snow-covered front garden with a picket fence and bare birch trees",
        "a kitchen table under a window with rain on the glass",
    )
    scene = generator(tmp_path, Gateway(indoor), monkeypatch).scene_for(
        day(on=date(2026, 1, 15)), two_pets()
    )

    assert scene is not None
    assert scene.setting == "indoors"


def test_an_unparseable_setting_is_classified_not_refused(tmp_path, monkeypatch):
    gateway = Gateway("Setting: somewhere, " + ANSWER)
    scene = generator(tmp_path, gateway, monkeypatch).scene_for(day(), two_pets())

    assert scene is not None
    assert scene.setting == "outdoors"


def test_a_repeated_scene_is_asked_once_more_and_a_new_answer_is_taken(tmp_path, monkeypatch):
    """The history was advisory text the model ignored; a repeat is now refused
    and the generator asked once more, and the second answer is the scene."""
    seed_history(tmp_path, REPEATED_HISTORY_LINE)
    gateway = SequencedGateway([ANSWER, ANSWER_TWO])

    scene = generator(tmp_path, gateway, monkeypatch).scene_for(day(), two_pets())

    assert gateway.calls == 2
    assert scene is not None and scene.activity == "Mending a torn mitten"


def test_a_second_repeat_falls_back_to_the_table(tmp_path, monkeypatch):
    seed_history(tmp_path, REPEATED_HISTORY_LINE)
    gateway = SequencedGateway([ANSWER, ANSWER])

    scene = generator(tmp_path, gateway, monkeypatch).scene_for(day(), two_pets())

    assert scene is None
    assert gateway.calls == 2


def test_a_second_answer_that_cannot_be_parsed_falls_back_to_the_table(tmp_path, monkeypatch):
    seed_history(tmp_path, REPEATED_HISTORY_LINE)
    gateway = SequencedGateway([ANSWER, "Activity: Napping, Background: a sunny windowsill"])

    scene = generator(tmp_path, gateway, monkeypatch).scene_for(day(), two_pets())

    assert scene is None
    assert gateway.calls == 2


def test_a_parse_failure_on_the_first_ask_is_not_reeasked(tmp_path, monkeypatch):
    """There is no parsed scene to check against the history, so the table answers."""
    gateway = Gateway("Activity: Napping, Background: a sunny windowsill")

    scene = generator(tmp_path, gateway, monkeypatch).scene_for(day(), two_pets())

    assert scene is None
    assert gateway.calls == 1


def test_the_answer_form_names_five_fields():
    """Composition is the generator's invention now: a rotation painted the shoulder it implied."""
    assert "Composition: <where the camera stands" in ACTIVITY_INSTRUCTIONS
    assert "never mention a body part of an unseen animal" in ACTIVITY_INSTRUCTIONS


def test_the_composition_reaches_the_scene(tmp_path, monkeypatch):
    gateway = Gateway(ANSWER + ", Composition: a low angle from the floor, Pose: both crouched side by side")
    scene = generator(tmp_path, gateway, monkeypatch).scene_for(day(), two_pets())

    assert scene.composition == "a low angle from the floor"


def test_an_answer_carrying_an_escape_arrives_scrubbed(tmp_path, monkeypatch):
    """Folding the answer's whitespace removes line breaks, not an escape sequence.

    A model's answer is whatever the model emitted, and these fields go into the
    image prompt and into the artefact published beside the panel with no
    researcher between the two — the `Scene` constructor is what makes them text.
    """
    gateway = Gateway(ANSWER.replace("red knit scarves", "red\x1b[2Jknit scarves"))

    scene = generator(tmp_path, gateway, monkeypatch).scene_for(day(), two_pets())

    assert scene is not None
    fields = (scene.activity, scene.foreground, scene.background, scene.pose, scene.composition)
    assert [text for text in fields if not text.isprintable()] == []
    assert "red [2Jknit scarves" in scene.foreground


def test_the_instructions_demand_prop_interaction_and_building():
    assert "A turkey they sit beside is set dressing" in ACTIVITY_INSTRUCTIONS
    assert "building a pillow fort" in ACTIVITY_INSTRUCTIONS


def test_the_instructions_lean_human():
    """A week of chasing yarn and dust motes was the narrowness the owner read."""
    assert "Most days the pets do human-like activities" in ACTIVITY_INSTRUCTIONS


def test_the_instructions_give_neither_cat_a_side():
    """Milo held the left of the frame for a whole week: first-mentioned goes left."""
    assert "Neither cat owns a side of the frame" in ACTIVITY_INSTRUCTIONS
