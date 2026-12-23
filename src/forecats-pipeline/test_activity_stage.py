"""A model invents the day's pose; a table cannot, and the owner saw the difference."""

import json
from datetime import UTC, date, datetime, timedelta

import pytest
from day_context import WeatherCondition
from forecats_pipeline.activity_stage import (
    ACTIVITY_INSTRUCTIONS,
    SCENE_CALLS_PER_NIGHTLY,
    ActivityGenerator,
    _classify_setting,
    _line_setting,
    _outdoor_share,
    _parse,
)
from forecats_pipeline.caption_stage import _background_for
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
            temperature_high_c=-1.0,
            temperature_low_c=-7.0,
            precipitation_mm=6.0,
            precipitation_probability_pct=85,
            chip_lines=("Snow", "snow continuing after dark"),
            phases=(),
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


def seed_lines(tmp_path, lines: list[str]) -> None:
    (tmp_path / "activity-history.json").write_text(json.dumps(lines), encoding="utf-8")


def indoor_line(offset: int) -> str:
    """One night answered indoors, in the shape `_remember` writes now."""
    night = (date(2026, 1, 9) + timedelta(days=offset)).isoformat()
    return (
        f"{night} Setting: indoors, Activity: Mending a torn mitten number {offset}, "
        "Foreground: Milo holds a ball of yarn while Mochi balances a mitten on one paw, "
        "Background: a kitchen table under a window with rain on the glass"
    )


def old_indoor_line(offset: int) -> str:
    """One night answered indoors, in the pre-Setting shape: no field to read."""
    night = (date(2026, 1, 9) + timedelta(days=offset)).isoformat()
    return (
        f"{night} Activity: Mending a torn mitten number {offset}, "
        "Foreground: Milo holds a ball of yarn, "
        "Background: a kitchen table under a window with rain on the glass"
    )


def old_outdoor_line(offset: int) -> str:
    night = (date(2026, 1, 9) + timedelta(days=offset)).isoformat()
    return (
        f"{night} Activity: Stacking snow on the fence rail {offset}, "
        "Foreground: both cats mid-stride in fresh snow, "
        "Background: a snow-covered front garden with a picket fence"
    )


def old_unplaced_line(offset: int) -> str:
    """One night answered at a place no word list knows: not evidence either way."""
    night = (date(2026, 1, 9) + timedelta(days=offset)).isoformat()
    return (
        f"{night} Activity: Watching the ferries turn {offset}, "
        "Foreground: both cats sit squarely, tails wrapped, "
        "Background: the harbour at dusk, gulls wheeling above the boats"
    )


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


def test_the_style_is_named_in_the_brief_and_the_director_rules_in_the_instructions(
    tmp_path, monkeypatch
):
    """The scene is invented for the medium, not repainted afterward.

    The brief names the day's style; the system instructions carry the
    style-director layer — the Style field and the separation of the picture's
    visual language from the place the scene happens (a style that read as a
    location dragged the Setting indoors and fought the outdoor balance). The
    token cap carries the seventh field: a longer brief that truncates the
    answer is the silent table fallback again.
    """
    gateway = Gateway()
    generator(tmp_path, gateway, monkeypatch).scene_for(
        day(), two_pets(), style="cathedral stained glass window"
    )

    brief = gateway.bodies[-1]["messages"][-1]["content"]
    system = gateway.bodies[-1]["messages"][0]["content"]
    assert "Today's art style is: cathedral stained glass window." in brief
    assert "the place the scene happens" in system
    assert gateway.bodies[-1]["max_tokens"] == 900


def test_no_style_means_no_style_director_layer(tmp_path, monkeypatch):
    """With no style named there is nothing to direct: the brief names none and
    the system instructions carry no style-director layer."""
    gateway = Gateway()
    generator(tmp_path, gateway, monkeypatch).scene_for(day(), two_pets())

    brief = gateway.bodies[-1]["messages"][-1]["content"]
    system = gateway.bodies[-1]["messages"][0]["content"]
    assert "Today's art style is" not in brief
    assert "style director" not in system


def test_the_cache_key_splits_by_style(tmp_path, monkeypatch):
    """A date whose style changed is a different picture and asks again."""
    gateway = SequencedGateway([ANSWER, ANSWER_TWO])
    gen = generator(tmp_path, gateway, monkeypatch)
    gen.scene_for(day(), two_pets(), style="linocut print")
    gen.scene_for(day(), two_pets(), style="watercolor")
    assert gateway.calls == 2

    gen.scene_for(day(), two_pets(), style="linocut print")
    assert gateway.calls == 2, "the first style's scene is still cached under its own key"


def test_a_cache_key_written_before_the_style_existed_is_ignored(tmp_path, monkeypatch):
    """Bare-date keys are ignored, not migrated.

    A re-render of a day cached under the old key draws a fresh scene under the
    new one — which is the point of the key change, not a bug to fix later.
    """
    gateway = SequencedGateway([ANSWER])
    (tmp_path / "activity-cache.json").write_text(
        json.dumps(
            {"2026-01-14": {"activity": "Old scene", "foreground": "f", "background": "b"}}
        ),
        encoding="utf-8",
    )

    scene = generator(tmp_path, gateway, monkeypatch).scene_for(day(), two_pets(), style="pixar")

    assert gateway.calls == 1
    assert scene is not None and scene.activity == "Building a snow cat"


def test_a_cache_entry_carrying_a_field_this_builds_scene_does_not_have_is_not_read(
    tmp_path, monkeypatch
):
    """A rollback leaves entries a build with another value shape wrote.

    The constructor raises TypeError on the unknown field, and the read is
    unguarded — scene_for is called outside any try, and main's top-level
    handler turns the escape into a PipelineRefusal, so every cached date of
    the nightly fails instead of the table answering for it. The entry is
    left unread; with no model to ask, the night degrades to the table.
    """

    def down(request, timeout=None):
        raise OSError("connection refused")

    (tmp_path / "activity-cache.json").write_text(
        json.dumps(
            {
                "2026-01-14\x1f": {
                    "activity": "Building a snow cat",
                    "foreground": "Milo and Mochi packing snow into a small cat-shaped snowman",
                    "background": "a snow-covered front garden with a picket fence",
                    "palette": "a field only a build with another value shape has",
                }
            }
        ),
        encoding="utf-8",
    )

    scene = generator(tmp_path, down, monkeypatch).scene_for(day(), two_pets())

    assert scene is None


@pytest.mark.parametrize(
    "entry",
    [
        5,
        None,
        True,
        {
            "activity": None,
            "foreground": "Milo and Mochi packing snow into a small cat-shaped snowman",
            "background": "a snow-covered front garden with a picket fence",
        },
    ],
    ids=["number", "null", "bool", "null-valued-field"],
)
def test_a_cache_entry_this_build_cannot_read_is_left_unread(entry, tmp_path, monkeypatch):
    """The key-set guard caught only an unknown field. An entry that is not a
    mapping at all — a number, a null, a bool — and a mapping whose value is
    null are unreadable too. The entry is left unread; with no model to ask, the
    night degrades to the table.
    """

    def down(request, timeout=None):
        raise OSError("connection refused")

    (tmp_path / "activity-cache.json").write_text(
        json.dumps({"2026-01-14\x1f": entry}), encoding="utf-8"
    )

    scene = generator(tmp_path, down, monkeypatch).scene_for(day(), two_pets())

    assert scene is None


def test_the_medium_instruction_cannot_parse_as_a_scene_answer(tmp_path, monkeypatch):
    """A brief echoed back verbatim is no answer.

    The brief the style-director layer reads must not accidentally satisfy the
    strict parser: an echo that parsed would publish the brief as the day's
    scene instead of falling back.
    """
    gateway = Gateway()
    generator(tmp_path, gateway, monkeypatch).scene_for(day(), two_pets(), style="stained glass")
    brief = gateway.bodies[-1]["messages"][-1]["content"]

    assert _parse(brief) is None


ANSWER_WITH_STYLE = (
    "Setting: outdoors, Activity: Hauling a sled, Foreground: Milo is mid-stride "
    "leaning into a harness while Mochi grips the sled's edge with both paws, "
    "Background: a snow-covered front garden with a picket fence, Composition: a "
    "low angle from the snow, Pose: the two bodies angled forward in a shared "
    "diagonal pull, Style: Thick, dark lead cames divide every shape into "
    "translucent jewel-toned panes of cobalt and icy cerulean. Light glows from "
    "behind the panels, casting caustic patterns across the snow. The cats are "
    "silhouettes of deep navy glass against the bright drifts."
)


def test_a_seven_field_answer_parses_with_its_style_directives(tmp_path, monkeypatch):
    """The Style field is the heart of the brief: concrete directives, not a label."""
    gateway = Gateway(ANSWER_WITH_STYLE)
    scene = generator(tmp_path, gateway, monkeypatch).scene_for(
        day(), two_pets(), style="stained glass"
    )

    assert scene is not None
    assert scene.activity == "Hauling a sled"
    assert "lead cames" in scene.style
    assert "jewel-toned" in scene.style


def test_an_answer_without_a_style_field_parses_with_an_empty_style(tmp_path, monkeypatch):
    """Style is droppable like Pose: an answer that omits it still renders, the
    caption falling back to the style name anchor."""
    scene = generator(tmp_path, Gateway(ANSWER), monkeypatch).scene_for(
        day(), two_pets(), style="stained glass"
    )

    assert scene is not None
    assert scene.style == ""


def test_a_cached_scene_reproduces_its_style_directives(tmp_path, monkeypatch):
    """The directives ride in the cache value, so a re-render reproduces the
    picture its own provenance describes."""
    gateway = Gateway(ANSWER_WITH_STYLE)
    generator(tmp_path, gateway, monkeypatch).scene_for(
        day(), two_pets(), style="stained glass"
    )

    second = generator(tmp_path, gateway, monkeypatch).scene_for(
        day(), two_pets(), style="stained glass"
    )

    assert gateway.calls == 1, "a re-render must not ask again"
    assert second is not None and "lead cames" in second.style


def test_the_style_director_layer_requires_the_style_field_and_the_separation(
    tmp_path, monkeypatch
):
    """The load-bearing pieces of the instructions: the Style field spec and the
    separation clause. Behavioural weight sits on the parser and the live batch,
    not on exhaustive prose assertions."""
    gateway = Gateway()
    generator(tmp_path, gateway, monkeypatch).scene_for(
        day(), two_pets(), style="stained glass"
    )

    system = gateway.bodies[-1]["messages"][0]["content"]
    assert "Style: <two to four sentences" in system
    assert "the medium does not move it" in system


def test_a_style_carrying_an_escape_arrives_scrubbed(tmp_path, monkeypatch):
    escaped = ANSWER_WITH_STYLE.replace("lead cames", "le" + chr(27) + "[2Jad cames")
    gateway = Gateway(escaped)
    scene = generator(tmp_path, gateway, monkeypatch).scene_for(
        day(), two_pets(), style="stained glass"
    )

    assert scene is not None
    assert scene.style.isprintable()
    assert "le [2Jad cames" in scene.style


def test_a_truncated_style_is_dropped_not_published(tmp_path, monkeypatch):
    """A Style the token cap cut mid-sentence is dropped to the name anchor,
    not cached and rendered as a broken "how the picture is made" line."""
    truncated = (
        "Setting: outdoors, Activity: Hauling a sled, Foreground: Milo pulls the "
        "harness while Mochi grips the sled's edge, Background: a snow-covered "
        "front garden, Style: Thick dark lead cames divide the scene, and light "
        "glows from beh"
    )
    scene = generator(tmp_path, Gateway(truncated), monkeypatch).scene_for(
        day(), two_pets(), style="stained glass"
    )

    assert scene is not None
    assert scene.style == ""


def test_airborne_language_in_the_style_field_is_not_refused(tmp_path, monkeypatch):
    """The _AIRBORNE guard covers the body fields (Foreground, Pose), not the
    Style: medium direction is not a body pose. Pinned so the exemption is a
    decision, not an accident."""
    airborne = ANSWER_WITH_STYLE.replace(
        "The cats are silhouettes of deep navy glass",
        "The cats float through the air as deep navy glass",
    )
    scene = generator(tmp_path, Gateway(airborne), monkeypatch).scene_for(
        day(), two_pets(), style="stained glass"
    )

    assert scene is not None
    assert "float" in scene.style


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


def test_the_instructions_require_a_dry_floor_material_for_an_indoor_setting():
    """The renderer follows nouns: a named dry floor holds where a prohibition does not."""
    assert "dry floor material" in ACTIVITY_INSTRUCTIONS
    assert "wooden boards" in ACTIVITY_INSTRUCTIONS
    assert "a rag rug" in ACTIVITY_INSTRUCTIONS
    assert "tiles" in ACTIVITY_INSTRUCTIONS


def test_the_answer_form_names_the_setting_first():
    """Setting is the first of the six fields, named before Activity."""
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


def test_the_answer_form_names_the_time_of_day_beside_the_setting():
    """The hour is the scene's to declare, and the brief says so beside the field
    it sits next to — with the default stated, because a field the model is told
    to fill is a field it fills."""
    assert "TimeOfDay: <day or night" in ACTIVITY_INSTRUCTIONS
    assert ACTIVITY_INSTRUCTIONS.index("TimeOfDay: <day") < ACTIVITY_INSTRUCTIONS.index(
        "Activity: <three words"
    )
    assert "Most days are day" in ACTIVITY_INSTRUCTIONS


@pytest.mark.parametrize(
    ("field", "expected"),
    [
        ("TimeOfDay: night, ", "night"),
        ("TimeOfDay: day, ", "day"),
        ("TimeOfDay: NIGHT, ", "night"),
        ("", ""),
        ("TimeOfDay: twilight, ", ""),
    ],
    ids=["night", "day", "upper-case", "absent", "not-one-of-the-two"],
)
def test_the_declared_hour_is_taken_when_it_is_one_of_the_two(field, expected, tmp_path, monkeypatch):
    """A missing or malformed hour is the empty string, which the caption reads as
    day: the panel is the day's card, and a night nobody asked for is not one."""
    gateway = Gateway("Setting: outdoors, " + field + ANSWER)
    scene = generator(tmp_path, gateway, monkeypatch).scene_for(day(), two_pets())

    assert scene is not None
    assert scene.time_of_day == expected


def test_an_omitted_comma_after_time_of_day_still_yields_both_declarations():
    """The model drops the comma after TimeOfDay often enough to matter, and a
    comma required there abandons the whole optional prefix: a well-formed
    Setting discarded with the hour, and a Background the classifier cannot
    place defaulting the scene indoors. The separator inside the group takes
    the comma optionally, so both declarations stand."""
    scene = _parse(
        "Setting: outdoors, TimeOfDay: night Activity: playing, "
        "Foreground: two cats pouncing on a rug, Background: a sunny yard"
    )

    assert scene is not None
    assert scene.setting == "outdoors"
    assert scene.setting_explicit is True
    assert scene.time_of_day == "night"


def test_an_omitted_comma_after_the_setting_still_yields_both_declarations():
    """The model drops the comma after the Setting as readily as after the hour,
    and a comma required there abandons the whole optional prefix: a well-formed
    Setting and a declared hour both lost, the Background left to the classifier.
    The separator takes the comma optionally, so both declarations stand."""
    scene = _parse(
        "Setting: outdoors TimeOfDay: night, Activity: playing, "
        "Foreground: two cats pouncing on a rug, Background: a sunny yard"
    )

    assert scene is not None
    assert scene.setting == "outdoors"
    assert scene.setting_explicit is True
    assert scene.time_of_day == "night"


def test_an_hour_set_off_beside_punctuation_keeps_the_setting_and_degrades_to_day():
    """A period the model writes after the hour fails a bare-word hour group, and
    the abandoned optional prefix discards the well-formed Setting with it. The
    hour group scans to the next comma and the _TIME_OF_DAY whitelist rejects the
    punctuated token, so the Setting stands and the hour degrades to day."""
    scene = _parse(
        "Setting: outdoors, TimeOfDay: night. Activity: playing, "
        "Foreground: two cats pouncing on a rug, Background: a sunny yard"
    )

    assert scene is not None
    assert scene.setting == "outdoors"
    assert scene.setting_explicit is True
    assert scene.time_of_day == ""


def test_a_misplaced_time_of_day_degrades_to_day_with_its_text_inside_background():
    """A TimeOfDay outside the position the answer form names is no declaration:
    trailing the Background it degrades to day — missing or malformed means
    day — and its literal text rides inside the Background, the swallow any
    stray trailing field makes. Pinned so the degradation is deliberate: the
    comma-tolerant separator covers a comma dropped beside the field, not a
    field in the wrong place."""
    scene = _parse(
        "Setting: outdoors, Activity: Building a snow cat, "
        "Foreground: Milo packs snow into a cat-shaped mound while Mochi "
        "carries a branch, Background: a garden, TimeOfDay: night"
    )

    assert scene is not None
    assert scene.time_of_day == ""
    assert scene.setting == "outdoors"
    assert scene.background == "a garden, TimeOfDay: night"


def test_a_night_scene_is_reused_when_the_date_is_re_rendered(tmp_path, monkeypatch):
    """The hour rides in the cache value, so a re-render draws the picture its own
    provenance describes rather than a daylight one."""
    gateway = Gateway("Setting: outdoors, TimeOfDay: night, " + ANSWER)
    generator(tmp_path, gateway, monkeypatch).scene_for(day(), two_pets())

    second = generator(tmp_path, gateway, monkeypatch).scene_for(day(), two_pets())

    assert gateway.calls == 1
    assert second is not None and second.time_of_day == "night"


@pytest.mark.parametrize(
    "background",
    [
        "a sparkling clean kitchen with two mugs on the sill",
        "the kitchen counter dusted with frosting after the cake",
        "the mudroom by the back door with the boots in a row",
    ],
    ids=["sparkling", "frosting", "mudroom"],
)
def test_an_indoor_word_containing_an_outdoor_place_is_indoors(background):
    """The classifier matched bare substrings, so the "park" in "sparkling",
    the "frost" in "frosting" and the "mud" in "mudroom" placed the scene
    outdoors — a sparkling-clean kitchen on a rainy day was handed the
    ground-wet sky table and skewed the outdoor share."""
    assert _classify_setting(background) == "indoors"


@pytest.mark.parametrize(
    "background",
    [
        "the community gardens in full bloom",
        "three parks and a plaza",
        "lawns drying in the sun",
        "the streets after the parade",
        "on the beaches",
        "gardens and planters",
    ],
    ids=["gardens", "parks", "lawns", "streets", "beaches", "planters"],
)
def test_an_inflected_outdoor_place_is_still_outdoors(background):
    """Whole-word matching must not become exact-form matching: the substring
    code it replaced matched "garden" inside "gardens", and a bare
    \bgarden\b would drop every plural back indoors — an outdoor day handed
    the indoor sky table and the share depressed against it."""
    assert _classify_setting(background) == "outdoors"


def test_a_garden_named_as_the_place_is_still_outdoors():
    """Word boundaries fix the substrings, not the word: a Background that names
    the garden as its place is outdoors, and an outdoor place past the comma
    still places the scene when the opening clause names no room."""
    assert _classify_setting("a snow-covered front garden with a picket fence") == "outdoors"
    assert _classify_setting("on the lawn, raking leaves into a pile") == "outdoors"
    assert (
        _classify_setting("the puddles after the rain, the street shining") == "outdoors"
    )


def test_the_thunderstorm_fallback_background_classifies_indoors():
    """The shipped fallback is a room seen through the window: "garden" there
    survives whole-word matching, and it is the view, not the place — the
    opening clause names the room and the scene is indoors."""
    assert _classify_setting(_background_for("thunderstorm", "winter")) == "indoors"


def test_an_unplaced_background_is_neither_indoors_nor_outdoors():
    """The word lists will always miss places the model invents — a harbour, a
    station, a cinema. An unplaced Background is unclassified, not a default:
    it leaves both sides of the share instead of counting as indoors."""
    assert _classify_setting("the harbour at dusk, gulls wheeling above the boats") is None
    assert _outdoor_share([old_outdoor_line(0), old_unplaced_line(1)]) == 1.0
    assert _outdoor_share([old_unplaced_line(1), old_unplaced_line(2)]) is None


def test_unplaced_nights_do_not_drag_the_window_below_the_floor(tmp_path, monkeypatch):
    """A window of one garden day and three harbour nights was never indoors.

    Counted as indoors they depressed the share past the floor and handed the
    hard-outdoors brief to that window, and the correction was
    self-reinforcing: the new night was another unlisted place, counted indoors
    again. The unplaced nights leave the share, so it reads 1.0 and stays quiet.
    """
    seed_lines(
        tmp_path,
        [old_outdoor_line(0)] + [old_unplaced_line(offset) for offset in range(1, 4)],
    )
    gateway = Gateway()

    generator(tmp_path, gateway, monkeypatch).scene_for(day(), two_pets())

    brief = gateway.bodies[-1]["messages"][-1]["content"]
    assert "Hard requirement" not in brief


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
    assert gateway.calls == SCENE_CALLS_PER_NIGHTLY


# The same picture with one word grown into the Activity and a different
# Background, so only the Activity comparison can refuse it.
GROWN_PARAPHRASE = ANSWER.replace("Building a snow cat", "Building a large snow cat").replace(
    "a snow-covered front garden with a picket fence and bare birch trees",
    "a kitchen table under a window with rain on the glass",
)


def test_a_paraphrase_that_grows_a_word_is_still_a_repeat(tmp_path, monkeypatch):
    """Bidirectional content-word subset matching catches a paraphrase that grows
    a word: "Building a large snow cat" is a superset of "Building a snow cat", so
    the check still recognises it as the same picture a second night running."""
    seed_history(tmp_path, REPEATED_HISTORY_LINE)
    gateway = SequencedGateway([GROWN_PARAPHRASE, ANSWER_TWO])

    scene = generator(tmp_path, gateway, monkeypatch).scene_for(day(), two_pets())

    assert gateway.calls == 2
    assert scene is not None and scene.activity == "Mending a torn mitten"


# A night whose Foreground — a field the check does not read — happens to carry
# the wording ACTIVITY_INSTRUCTIONS offers as a fine answer.
FOREGROUND_ECHO_LINE = (
    "2026-01-10 Activity: Raking wet leaves, "
    "Foreground: both cats sprawled on the cushion watching the rain from a "
    "window ledge behind them, "
    "Background: a muddy back garden under a grey sky"
)

WINDOW_LEDGE_ANSWER = (
    "Activity: Watching the rain from a window ledge, "
    "Foreground: Milo lies flat on the cushion while Mochi sits upright beside "
    "him with his tail over his paws, "
    "Background: a warm kitchen with fogged glass and two mugs on the sill"
)


def test_a_short_activity_echoed_in_an_older_foreground_is_not_a_repeat(tmp_path, monkeypatch):
    """The old check matched the needle against the whole history line, so an
    Activity whose words appeared anywhere in an older night's Foreground or
    Background was refused as the same picture. The check reads Activity and
    Background fields only."""
    seed_history(tmp_path, FOREGROUND_ECHO_LINE)
    gateway = Gateway(WINDOW_LEDGE_ANSWER)

    scene = generator(tmp_path, gateway, monkeypatch).scene_for(day(), two_pets())

    assert gateway.calls == 1
    assert scene is not None and scene.activity == "Watching the rain from a window ledge"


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


def test_the_answer_form_names_composition():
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


def test_the_instructions_name_outdoor_answers_and_refuse_the_indoor_default():
    """Bad weather read as "go inside" and December was grey all month.

    The outdoors heuristics name the year-round answers so the model does not
    have to invent one under a hard requirement.
    """
    assert "Bad weather does not force the cats indoors" in ACTIVITY_INSTRUCTIONS
    for answer in (
        "Rain boots and puddles",
        "snow shovelling",
        "porch under an umbrella",
        "summer sprinkler",
        "raking leaves",
    ):
        assert answer in ACTIVITY_INSTRUCTIONS


def test_the_instructions_do_not_lean_on_household_chores():
    """The old human-like-activities line named no activity the weather owns."""
    assert "shopping, cooking, decorating, working at a desk, playing board games" in (
        ACTIVITY_INSTRUCTIONS
    )
    assert "Pet-like ones are fine occasionally" not in ACTIVITY_INSTRUCTIONS
    assert "human-like activities" not in ACTIVITY_INSTRUCTIONS


def test_five_indoor_days_carry_the_hard_outdoors_requirement(tmp_path, monkeypatch):
    """The balance is code-owned: a window that ran entirely indoors forces today out."""
    seed_lines(tmp_path, [indoor_line(offset) for offset in range(1, 6)])
    gateway = Gateway()

    generator(tmp_path, gateway, monkeypatch).scene_for(day(), two_pets())

    brief = gateway.bodies[-1]["messages"][-1]["content"]
    assert "Hard requirement" in brief
    assert "Setting for today is outdoors" in brief


def test_an_indoors_answer_against_the_hard_requirement_is_refused_once(
    tmp_path, monkeypatch
):
    """The brief's hard requirement is code-owned: one indoors answer buys one re-ask."""
    seed_lines(tmp_path, [indoor_line(offset) for offset in range(1, 6)])
    gateway = SequencedGateway(
        ["Setting: indoors, " + ANSWER, "Setting: outdoors, " + ANSWER]
    )

    scene = generator(tmp_path, gateway, monkeypatch).scene_for(day(), two_pets())

    assert gateway.calls == 2
    assert scene is not None and scene.setting == "outdoors"


def test_two_indoors_answers_against_the_hard_requirement_fall_to_the_table(
    tmp_path, monkeypatch
):
    """A second indoors answer ends the night: the table, not the brief, answers."""
    seed_lines(tmp_path, [indoor_line(offset) for offset in range(1, 6)])
    gateway = SequencedGateway(["Setting: indoors, " + ANSWER] * 2)

    scene = generator(tmp_path, gateway, monkeypatch).scene_for(day(), two_pets())

    assert scene is None
    assert gateway.calls == SCENE_CALLS_PER_NIGHTLY


def test_a_thunderstorm_day_is_exempt_from_the_outdoors_requirement(tmp_path, monkeypatch):
    """The sky itself is the reason to be in; forcing the cats out is worse."""
    seed_lines(tmp_path, [indoor_line(offset) for offset in range(1, 6)])
    gateway = Gateway()

    generator(tmp_path, gateway, monkeypatch).scene_for(day("thunderstorm"), two_pets())

    brief = gateway.bodies[-1]["messages"][-1]["content"]
    assert "Hard requirement" not in brief


def test_old_history_lines_are_classified_by_their_background(tmp_path, monkeypatch):
    """Lines written before the Setting field carried no field: the words place them."""
    seed_lines(
        tmp_path,
        [old_indoor_line(offset) for offset in range(1, 4)]
        + [old_outdoor_line(offset) for offset in range(4, 6)],
    )
    gateway = Gateway()

    # 2 of 5 outdoors is exactly the floor, so the correction does not fire.
    generator(tmp_path, gateway, monkeypatch).scene_for(day(on=date(2026, 1, 15)), two_pets())
    assert "Hard requirement" not in gateway.bodies[-1]["messages"][-1]["content"]

    seed_lines(
        tmp_path,
        [old_indoor_line(offset) for offset in range(1, 5)] + [old_outdoor_line(5)],
    )
    gateway = Gateway()
    generator(tmp_path, gateway, monkeypatch).scene_for(day(on=date(2026, 1, 16)), two_pets())
    assert "Hard requirement" in gateway.bodies[-1]["messages"][-1]["content"]


def test_an_empty_history_carries_no_requirement(tmp_path, monkeypatch):
    """There is no share to correct on the first night."""
    gateway = Gateway()

    generator(tmp_path, gateway, monkeypatch).scene_for(day(), two_pets())

    assert "Hard requirement" not in gateway.bodies[-1]["messages"][-1]["content"]


def test_the_history_line_now_names_the_setting(tmp_path, monkeypatch):
    """The share is read off what the night answered, not re-guessed from prose."""
    generator(tmp_path, Gateway(ANSWER), monkeypatch).scene_for(day(), two_pets())

    lines = json.loads((tmp_path / "activity-history.json").read_text())
    assert "Setting: outdoors" in lines[-1]


def test_an_unplaceable_answer_leaves_no_indoors_stamp_in_history(tmp_path, monkeypatch):
    """The share fix has to hold on the write side, not only the read side.

    A night whose Background names a place no word list knows is remembered
    without a Setting stamp: stamped "indoors", the line reads back as indoors
    to _line_setting forever and the exclusion in _outdoor_share never sees the
    night — the self-reinforcing loop the read-side fix alone would leave open.
    The scene keeps the classifier's setting for its caption, so the sky table
    it is drawn under is the one it always had; the guess does not become
    history.
    """
    harbour_answer = (
        "Activity: Watching the ferries turn, Foreground: both cats sit squarely, "
        "tails wrapped, Background: the harbour at dusk, gulls wheeling above the boats"
    )

    scene = generator(tmp_path, Gateway(harbour_answer), monkeypatch).scene_for(
        day(), two_pets()
    )

    assert scene is not None
    assert scene.setting == "indoors"
    lines = json.loads((tmp_path / "activity-history.json").read_text())
    assert "Setting:" not in lines[-1]
    assert _line_setting(lines[-1]) is None


def test_explicit_indoors_at_an_unlisted_place_keeps_its_history_stamp(tmp_path, monkeypatch):
    """A model-explicit "Setting: indoors" at a place no word list knows is knowledge.

    The classifier-fallback stamp is suppressed because it is a rendering guess,
    not because the night was not indoors. When the model itself answers
    "Setting: indoors" over a Background the word lists cannot place, the stamp
    is real knowledge: suppressing it would let the night leave the share
    entirely, and _outdoors_required would never fire for exactly the
    genuinely-indoors windows it exists to catch.
    """
    explicit_harbour = (
        "Setting: indoors, Activity: Watching the ferries turn, "
        "Foreground: both cats sit squarely, tails wrapped, "
        "Background: the harbour at dusk, gulls wheeling above the boats"
    )

    scene = generator(tmp_path, Gateway(explicit_harbour), monkeypatch).scene_for(
        day(), two_pets()
    )

    assert scene is not None
    assert scene.setting == "indoors"
    lines = json.loads((tmp_path / "activity-history.json").read_text())
    assert "Setting: indoors" in lines[-1]
    assert _line_setting(lines[-1]) == "indoors"


def test_the_instructions_still_offer_person_shaped_days():
    """The chores bias went, not the variety it sat in: pet-only weeks were the narrowness."""
    assert "Most days the pets do activities a person would recognise" in ACTIVITY_INSTRUCTIONS
    assert "a week of any one kind is too narrow" in ACTIVITY_INSTRUCTIONS


def test_the_instructions_give_neither_cat_a_side():
    """Milo held the left of the frame for a whole week: first-mentioned goes left."""
    assert "Neither cat owns a side of the frame" in ACTIVITY_INSTRUCTIONS
