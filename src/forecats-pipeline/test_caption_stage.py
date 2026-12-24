"""The caption stub has to be boring, explainable, and honest about the sky."""

import re
from dataclasses import replace
from pathlib import Path
from datetime import UTC, date, datetime

import pytest
from forecats_pipeline import caption_stage
from forecats_pipeline.caption_stage import (
    _INDOOR_NIGHT_SKY_LIGHT,
    _INDOOR_SKY_LIGHT,
    _NIGHT_SCENE,
    _NIGHT_SKY_LIGHT,
    _PLAYS,
    _BACKGROUNDS,
    _SKY_LIGHT,
    _background_for,
    COMPOSITION_BY_RENDITION,
    PANEL_STYLE,
    draft_caption as _draft_caption,
    table_scene,
    template_hash,
)
from conftest import two_pets
from forecats_pipeline.activity_stage import BRIEF_OCCASIONS, _classify_setting
from forecats_pipeline.contracts import Household, Pet
from forecats_pipeline.contracts import BANNER, PANEL, RENDITIONS, Rendition
from forecats_pipeline.contracts import DayContext, Occasion, WeatherToday, day_pets, day_seed
from forecats_pipeline.household import load_household
from day_context.weather import WeatherCondition

MORNING = datetime(2026, 3, 8, 7, 30, tzinfo=UTC)

# The household file the nightly is drawn from: the list of art styles is data
# there, so every assertion about that list reads this file rather than writing
# the list out a second time.
HOUSEHOLD_FILE = Path(__file__).parent / "household.yaml"


def draft_caption(context, household, scene=None, **over):
    """A caption, with the deterministic scene the pipeline falls back to."""
    return _draft_caption(context, household, scene or table_scene(context, household), **over)


def weather(**over) -> WeatherToday:
    base = dict(
        condition=WeatherCondition.RAIN,
        temperature_high_c=7.5,
        temperature_low_c=1.5,
        precipitation_mm=12.0,
        precipitation_probability_pct=90,
        chip_lines=("Rain", "rain continuing after dark"),
        phases=(),
        source="open-meteo",
        fetched_at=MORNING,
    )
    return WeatherToday(**{**base, **over})


def context(**over) -> DayContext:
    base = dict(
        for_day=date(2026, 3, 8),
        timezone="America/New_York",
        weather=weather(),
        occasions=(),
    )
    return DayContext(**{**base, **over})


def test_the_weather_wins_the_scene_and_the_occasion_wins_the_decoration():
    caption = draft_caption(context(occasions=(Occasion("Birthday dinner", all_day=False),)), two_pets())

    assert "steady rain" in caption.text
    assert "puddles" in caption.text
    assert "Birthday dinner" in caption.text
    # "clearly recognisable" is in the composition rule, so ban the phrase a
    # borrowed sunny mood would actually introduce.
    assert "clear sky" not in caption.text and "sunny" not in caption.text


def test_an_empty_calendar_invents_no_celebration():
    """Silence about the calendar beats a mood the day did not earn."""
    text = draft_caption(context(), two_pets()).text

    assert "celebrating" not in text
    assert "Milo" in text and "Mochi" in text


def test_the_decoration_is_bounded_so_a_crowded_calendar_does_not_become_the_subject():
    """The bound is `BRIEF_OCCASIONS` — the count the research loop caps on — so
    a caption never names a day nobody was asked about. Titles and props are
    zero-padded so one event's name cannot match inside another's."""
    occasions = tuple(
        Occasion(f"Event {index:02d}", all_day=False, described_as=f"lanterns {index:02d}")
        for index in range(BRIEF_OCCASIONS + 4)
    )

    text = draft_caption(context(occasions=occasions), two_pets()).text

    for index in range(BRIEF_OCCASIONS):
        assert f"Event {index:02d}" in text
        assert f"lanterns {index:02d}" in text

    past_the_cap = f"{BRIEF_OCCASIONS:02d}"
    assert f"Event {past_the_cap}" not in text
    assert f"lanterns {past_the_cap}" not in text


def test_the_hash_names_the_words_and_not_the_day():
    rainy = draft_caption(context(), two_pets())
    snowy = draft_caption(
        context(weather=weather(condition=WeatherCondition.SNOW, precipitation_mm=0.0)), two_pets()
    )

    assert rainy.template_hash == snowy.template_hash == template_hash()


def test_a_different_style_is_a_different_template_hash(monkeypatch):
    before = template_hash()

    monkeypatch.setattr(caption_stage, "PANEL_STYLE", "engraving, ink, single colour")

    assert template_hash() != before


def test_the_stub_never_invents_a_sky_for_a_day_that_had_none():
    blind = context(weather=None, occasions=(), weather_refusals=("open-meteo: unreachable: down",))

    with pytest.raises(ValueError, match="needs a sky"):
        draft_caption(blind, two_pets())


def test_each_pet_is_bound_to_its_photo_without_borrowing_the_photos_room():
    """The photos say who is who. They used to also say how the cats sat.

    "Edit <Picture 1> and <Picture 2>" reads as *change this picture*, and the
    renders obliged with the composition, the pose and the room of the input
    photo. Upstream's wording — reference for appearance, nothing else — drew
    better from the same model and the same seed.
    """
    text = draft_caption(context(), two_pets()).text

    assert "milo.jpg is Milo" in text
    assert "mochi.jpg is Mochi" in text
    assert "only as a reference for each cat's face, coat and markings" in text
    assert "belong to today, not to the photos" in text
    assert not text.startswith("Edit ")


def test_a_household_with_no_pets_cannot_be_captioned():
    """The photorealistic empty building: no subjects, so the model drew a street."""
    from forecats_pipeline.contracts import Household

    with pytest.raises(ValueError, match="no pets"):
        Household(pets=())


def test_a_pet_with_no_appearance_is_refused_at_construction():
    from forecats_pipeline.contracts import Pet

    with pytest.raises(ValueError, match="no visual description"):
        Pet("Nobody", "cat", "", Path("/refs/x.jpg"))


def test_the_picture_carries_no_weather_box_and_no_numbers():
    """The box is out of the generated image, and the rule about it went with it.

    A model that can render `16°` can render `86°`, and a wrong temperature on a
    wall nobody is watching is a wrong temperature forever. Leaving the rule that
    kept the box off the edges would only invite the box back as a hallucination.
    """
    text = draft_caption(context(), two_pets()).text

    assert "No text anywhere in the picture." in text
    assert "weather box" not in text.lower()
    assert "bottom left corner" not in text
    assert "7.5" not in text and "1.5" not in text, "the numbers are nobody's to guess"


def test_the_e_ink_heuristics_govern_every_surface():
    """The line about dithering outlived the box: every surface shows this art now."""
    for rendition in COMPOSITION_BY_RENDITION:
        text = draft_caption(context(), two_pets(), rendition=rendition).text

        assert "colour e-ink screen" in text
        assert "avoid very fine detail" in text


def test_no_day_prompts_for_bare_ground():
    """The first panels were cats in a desert: the dry-day line described dust."""
    for sky in ("clear", "overcast", "mainly-clear", "partly-cloudy"):
        subject = weather(condition=WeatherCondition(sky))
        assert "dust" not in draft_caption(context(weather=subject), two_pets()).text


def test_an_unresearched_occasion_names_the_day_without_inventing_its_look():
    """No research, no props. "Surrounded by what it looks like" renders as an
    empty field, because it offers the image model no noun to hold."""
    text = draft_caption(context(occasions=(Occasion("Diwali/Deepavali", all_day=True),)), two_pets()).text

    assert "Diwali/Deepavali" in text
    assert "what it looks like" not in text


def test_a_researched_occasion_puts_the_things_themselves_in_the_prompt():
    occasion = Occasion(
        "Diwali/Deepavali",
        all_day=True,
        described_as="oil lamps set in windows, marigold garlands, a coloured rangoli",
    )

    text = draft_caption(context(occasions=(occasion,)), two_pets()).text

    assert "oil lamps set in windows" in text
    assert "marigold garlands" in text
    assert "coloured rangoli" in text


def test_a_scene_declaring_night_is_not_asked_for_a_blue_sky():
    """A night scene is an evening; 'bright warm sunlight' contradicts it."""
    evening = _draft_caption(
        context(weather=weather(condition=WeatherCondition.CLEAR)),
        two_pets(),
        indoor_scene(time_of_day="night"),
    ).text

    assert "sunlight" not in evening
    assert "moonlight" in evening
    assert "clear" in evening, "night changes the light, not the weather"


def test_every_day_sky_has_a_night_counterpart():
    """A summary missing from the night table would silently render as daytime."""
    assert _SKY_LIGHT.keys() == _NIGHT_SKY_LIGHT.keys()
    assert _INDOOR_SKY_LIGHT.keys() == _NIGHT_SKY_LIGHT.keys()
    assert _INDOOR_NIGHT_SKY_LIGHT.keys() == _SKY_LIGHT.keys()


def _line(text: str, marker: str) -> str:
    """The one line of a caption that carries `marker`."""
    return [line for line in text.splitlines() if marker in line][0]


def test_a_night_panel_is_not_asked_for_a_brightly_lit_room():
    """The published 2026-12-12 prompt, two lines apart:

        The forecast: mainly clear, moonlight thinning through high cloud.
        Setting: a bright room with a window looking out over rooftops ...

    The forecast clause read the hour and the scene line overruled it, and the
    panel came out a bright indoor picture. The scene's own words are a model's
    answer and are not ours to rewrite, so the hour rides on the line that names
    the room.
    """
    night = context(weather=weather(condition=WeatherCondition.MAINLY_CLEAR))
    scene = indoor_scene(
        background="a bright room with a window looking out over rooftops", time_of_day="night"
    )

    text = _draft_caption(night, two_pets(), scene).text
    setting = _line(text, "Setting: ")

    assert "moonlight" in _line(text, "The forecast: ")
    assert "night" in setting and "lamp" in setting, setting
    assert setting.endswith(_NIGHT_SCENE), "the hour rides on the line that names the room"


def test_the_scene_line_is_told_the_hour_the_forecast_clause_already_read():
    """One declaration, two lines: the sky table and the Setting line cannot disagree.

    Both a generated scene and the table's are checked, both ways round, so a sky
    whose night table went missing cannot leave its scene in daylight either.
    """
    for condition in WeatherCondition:
        for scene in (indoor_scene(), table_scene(context(), two_pets())):
            texts = {
                hour: _draft_caption(
                    context(weather=weather(condition=condition)),
                    two_pets(),
                    replace(scene, time_of_day=hour),
                ).text
                for hour in ("day", "night")
            }

            assert "night" in _line(texts["night"], "Setting: "), f"{condition}: {scene}"
            assert _NIGHT_SCENE not in texts["day"], f"{condition}: {scene}"


@pytest.mark.parametrize(
    ("declared", "table", "clause"),
    [
        ("night", _NIGHT_SKY_LIGHT, True),
        ("day", _SKY_LIGHT, False),
        ("", _SKY_LIGHT, False),
    ],
    ids=["night", "day", "missing"],
)
def test_the_declaration_is_what_picks_the_sky_table_and_the_clause(declared, table, clause):
    """One word, two places, and no third source.

    The scene's own declaration reaches the sky table and the night clause, and
    `day` and a missing declaration are the same picture: the clock is not a
    source, so nothing but the scene can put a panel after dark.
    """
    day = context(weather=weather(condition=WeatherCondition.SNOW))
    scene = replace(table_scene(day, two_pets()), time_of_day=declared)

    text = _draft_caption(day, two_pets(), scene).text

    assert _line(text, "The forecast: ").endswith(table["snow"] + ".")
    assert (_NIGHT_SCENE in text) is clause


def test_the_table_fallback_scene_is_a_day():
    """The scene nobody invented is drawn in daylight.

    `table_scene` answers for a night with no generator to ask, and it declares
    no hour: a fallback that silently claimed night would put every table day
    after dark without a model having asked for it.
    """
    day = context()

    assert table_scene(day, two_pets()).time_of_day == ""
    assert _NIGHT_SCENE not in draft_caption(day, two_pets()).text


def test_the_night_scene_clause_places_no_room_of_its_own():
    """It rides on every night panel, the outdoor skies included.

    "The only light in the room is a lamp" one line under "a snow-covered front
    garden" is a room in a yard, which is the spatial contradiction the indoor and
    outdoor sky tables exist to keep out of a prompt — so the clause names the
    light and leaves the place to the scene's own words.
    """
    places = re.compile(r"\b(room|floor|wall|ceiling|window|indoors)\b")

    assert not places.search(_NIGHT_SCENE), _NIGHT_SCENE


# The nouns that put the weather on the floor: a ground-wet noun in an indoor
# caption is what the renderer read as a floor feature, and the reason the whole
# sky came indoors on days like Dec 3.
GROUND_WET_NOUNS = ("puddle", "glossy", "wet surface", "blanketing the ground", "glazing everything")


def indoor_scene(**over):
    """A scene whose Setting places it inside, with the dry floor the brief must name."""
    from forecats_pipeline.contracts import Scene

    base = dict(
        activity="batting raindrops off the window",
        foreground="both on hind legs at the glass",
        background="a living room, a rag rug over dry wooden boards",
        setting="indoors",
    )
    return Scene(**{**base, **over})


def test_an_indoor_rainy_day_reads_the_weather_through_the_window():
    """The forecast is keyed by the Setting: indoors gets the glass, never the ground."""
    day = context()
    outdoor = _draft_caption(day, two_pets(), table_scene(day, two_pets())).text
    indoor = _draft_caption(day, two_pets(), indoor_scene()).text

    forecast = [line for line in indoor.splitlines() if "The forecast:" in line][0]
    assert "window" in forecast or "glass" in forecast
    assert not any(noun in indoor.casefold() for noun in GROUND_WET_NOUNS), indoor
    # The outdoor caption keeps the phrasing where the weather is.
    assert "rippled puddles" in outdoor


def test_an_indoor_night_rainy_day_also_reads_through_the_window():
    """Night changes the light, not the medium: indoors after dark is still the glass."""
    day = context(weather=weather(condition=WeatherCondition.RAIN))

    indoor = _draft_caption(day, two_pets(), indoor_scene(time_of_day="night")).text

    forecast = [line for line in indoor.splitlines() if "The forecast:" in line][0]
    assert "window" in forecast or "glass" in forecast
    assert not any(noun in indoor.casefold() for noun in GROUND_WET_NOUNS), indoor


def test_an_indoor_caption_of_any_sky_never_names_wet_ground():
    """Every sky's indoor phrasing is the window's, so no condition can leak the ground in."""
    spellings = {condition.value for condition in WeatherCondition}

    assert spellings <= set(_INDOOR_SKY_LIGHT), spellings - set(_INDOOR_SKY_LIGHT)
    assert spellings <= set(_INDOOR_NIGHT_SKY_LIGHT), spellings - set(_INDOOR_NIGHT_SKY_LIGHT)
    for table in (_INDOOR_SKY_LIGHT, _INDOOR_NIGHT_SKY_LIGHT):
        for sky, phrase in table.items():
            assert not any(noun in phrase.casefold() for noun in GROUND_WET_NOUNS), f"{sky}: {phrase}"


def test_two_festivals_one_day_do_not_list_the_same_lamp_twice():
    """Same evening, same room: a repeated prop reads as uncertainty to the model."""
    diwali = Occasion("Diwali/Deepavali", all_day=True, described_as="marigold garlands, oil lamps")
    naraka = Occasion("Naraka Chaturdasi", all_day=True, described_as="oil lamps, brass plates of sweets")

    text = draft_caption(context(occasions=(diwali, naraka)), two_pets()).text

    assert text.count("oil lamps") == 1
    assert "brass plates of sweets" in text


def test_a_prop_is_not_a_costume():
    """Milo's ball rotates rather than following him into every scene."""
    days = [date(2026, 11, day) for day in range(1, 15)]
    prompts = [
        draft_caption(
            DayContext(for_day=day, timezone="America/New_York", weather=weather(), occasions=()),
            two_pets(),
        ).text
        for day in days
    ]
    with_ball = [text for text in prompts if "sparkling ball" in text]

    assert 0 < len(with_ball) < len(prompts), "sometimes the ball, sometimes not"


def test_the_same_date_always_asks_for_the_same_prop():
    """Rotation is by date, so a re-render reproduces the picture the seed implies."""
    monday = date(2026, 11, 9)
    day = DayContext(for_day=monday, timezone="America/New_York", weather=weather(), occasions=())

    first = draft_caption(day, two_pets()).text
    again = draft_caption(day, two_pets()).text

    assert first == again


def scene(day, sky="clear", occasions=()):
    context = DayContext(
        for_day=day,
        timezone="America/New_York",
        weather=weather(condition=WeatherCondition(sky)),
        occasions=occasions,
    )
    return draft_caption(context, two_pets()).text


def test_the_same_weather_across_a_month_does_not_render_the_same_picture():
    """The complaint this exists to answer: Milo always standing, Mochi always flat."""
    days = [date(2026, 1, day) for day in range(1, 29)]
    plays = {scene(day, "snow").split("two of them ")[1].split(".")[0] for day in days}

    assert len(plays) >= 4, f"a month of snow gave only {len(plays)} compositions"


def test_the_weather_is_what_they_do_not_just_what_is_behind_them():
    """A blizzard used to render as two cats sitting in a room while snow happened."""
    text = scene(date(2026, 1, 14), "snow")

    assert "snow" in text or "mittens" in text or "sled" in text
    # The named place moved into the lead line (Setting:), because the action
    # leads and the place follows it.
    assert "Setting:" in text, "a named place is what stopped snow becoming a void"


def test_a_clear_december_cannot_draw_a_summer_day():
    """The same sky in January and July must not reach for the same plays.

    The play sets come out of the table rather than being listed again here: a
    second hand-written list could agree with the code and still be wrong.
    """
    summer = _PLAYS["clear"]["summer"]
    winter = _PLAYS["clear"]["winter"]

    january = [scene(date(2026, 1, day), "clear") for day in range(1, 32)]
    july = [scene(date(2026, 7, day), "clear") for day in range(1, 32)]

    assert not [text for text in january if any(play in text for play in summer)]
    assert not [text for text in july if any(play in text for play in winter)]
    assert any(any(play in text for play in summer) for text in july)


def test_the_style_string_does_not_chose_the_room():
    """'warm detailed interior' in the style put every panel indoors for a year.

    The list is data in the household file, so the words it may not contain are
    checked against that file: a hand-copied list here would pass while the real
    one grew a room.
    """
    shipped = load_household(HOUSEHOLD_FILE).art_styles

    for style in (PANEL_STYLE, *shipped):
        for place in ("interior", "indoor", "outdoor", "room"):
            assert place not in style.lower(), f"{style!r} names where the cats are"


def test_a_day_is_drawn_in_one_of_the_household_styles():
    """One style for a year of panels is the same picture, thirty times a month."""
    caption = draft_caption(context(), two_pets())

    assert caption.style in two_pets().art_styles
    assert f"The art style is {caption.style}." in caption.text
    assert "How the picture is made" not in caption.text


def test_the_caption_carries_the_scenes_style_directives():
    """The Style field is the concrete language the encoder executes; the
    caption must carry it beside the name, not just the name."""
    scene = indoor_scene(
        style="Thick, dark lead cames divide every shape; light glows from behind the panels."
    )
    caption = draft_caption(context(), two_pets(), scene)

    assert "How the picture is made: Thick, dark lead cames" in caption.text
    assert f"The art style is {caption.style}." in caption.text


def test_the_style_and_the_seed_come_from_one_number():
    """A date re-rendered reproduces its style, by the rule its seed follows.

    The renderer's seed is `day_seed(day)` and the style is that number's place in
    the household's list. A style drawn from the clock instead would leave the
    provenance beside a panel describing a drawing that no longer exists.
    """
    styles = two_pets().art_styles

    for day in (date(2026, 3, 8), date(2026, 11, 27), date(2027, 1, 1)):
        caption = draft_caption(context(for_day=day), two_pets())
        assert caption.style == styles[day_seed(day) % len(styles)]


def test_a_month_of_days_is_drawn_in_every_style_the_household_names():
    """The rotation runs: consecutive days walk the list, so none of it goes unused."""
    drawn = {
        draft_caption(context(for_day=date(2026, 5, day)), two_pets()).style
        for day in range(1, 32)
    }

    assert drawn == set(two_pets().art_styles)


def test_a_household_naming_no_style_is_drawn_in_the_one_this_stage_ships_with():
    """A household file older than the list still renders, in the style it knew."""
    caption = draft_caption(context(), replace(two_pets(), art_styles=()))

    assert caption.style == PANEL_STYLE


def test_a_celebration_asks_for_an_action_not_a_pose():
    """'in the middle of the celebration' is a pose, and the same one every year."""
    diwali = Occasion("Diwali/Deepavali", all_day=True, described_as="oil lamps, rangoli")
    days = [date(2026, 11, day) for day in range(1, 25)]
    plays = {
        scene(day, "clear", (diwali,)).split("The two of them ")[1].split(", dressed")[0]
        for day in days
    }

    assert len(plays) >= 4
    assert all(not play.startswith(("are ", "is ")) for play in plays), "reads after a subject"


def test_every_condition_the_domain_can_answer_has_words():
    """A table key that no real summary can spell renders as `unknown`, silently.

    `mainly clear`, `partly cloudy` and `freezing precipitation` were written with
    spaces while `WeatherCondition` answers with hyphens, so three of eleven skies
    fell through to the fallback and nobody noticed in a year of panels. The
    condition set is the domain's own; the tables have to cover it.
    """
    spellings = {condition.value for condition in WeatherCondition}

    assert spellings <= set(_SKY_LIGHT), spellings - set(_SKY_LIGHT)
    assert spellings <= set(_NIGHT_SKY_LIGHT), spellings - set(_NIGHT_SKY_LIGHT)
    assert spellings <= set(_PLAYS), spellings - set(_PLAYS)
    assert spellings <= set(_BACKGROUNDS), spellings - set(_BACKGROUNDS)


def test_every_play_table_covers_every_season_it_claims():
    for condition, by_season in _PLAYS.items():
        assert "any" in by_season or set(by_season) >= {"winter", "spring", "summer", "autumn"}, (
            f"{condition} offers plays for some seasons and not the others"
        )


PASSIVE_PLAY = re.compile(
    r"^(sit|stare|watch|lie|lay|press|bathe|rest|sleep|gaze|look)\b|\bwatch the\b|\bsit at\b"
)


def test_most_fallback_plays_have_something_in_their_paws():
    """The owner's comparison named the failure: the control rolled snowballs, ours sat.

    Not a ban. "Watch the rain from a window ledge under a blanket" is a good
    panel, and a card where something is happening every single day is a card
    that has stopped letting the weather be the point. Activity is preferred;
    a quiet day is allowed to be quiet.
    """
    plays = [play for by_season in _PLAYS.values() for group in by_season.values() for play in group]
    passive = [play for play in plays if PASSIVE_PLAY.search(play)]

    assert len(passive) * 3 <= len(plays), f"{len(passive)} of {len(plays)} plays are sitting"


def test_researched_props_survive_a_generated_scene():
    """A generated Scene is invented from the date and the sky, and never sees the
    research. Carrying the props inside the Scene meant a generated Diwali panel
    had no Diwali in it — the failure the research stage exists to prevent.

    So the props are a fact about the day, stated by the template, whatever
    supplied the composition.
    """
    from forecats_pipeline.contracts import Scene

    diwali = Occasion("Diwali/Deepavali", all_day=True, described_as="oil lamps, a coloured rangoli")
    day = context(occasions=(diwali,))
    invented = Scene(
        activity="Lighting the lamps",
        foreground="The two of them wearing small silk scarves",
        background="a living room with low furniture",
    )

    text = _draft_caption(day, two_pets(), invented).text

    assert "Diwali/Deepavali" in text
    assert "oil lamps" in text
    assert "coloured rangoli" in text


def test_researched_props_are_named_once_whatever_the_scene():
    diwali = Occasion("Diwali/Deepavali", all_day=True, described_as="oil lamps, marigold garlands")
    naraka = Occasion("Naraka Chaturdasi", all_day=True, described_as="oil lamps, brass plates")
    day = context(occasions=(diwali, naraka))

    text = draft_caption(day, two_pets()).text

    assert text.count("oil lamps") == 1


def test_the_scene_camera_rides_in_the_composition_line():
    """The camera is the scene's own invention, not a rotation."""
    scene = replace(
        table_scene(context(), two_pets()),
        composition="a low angle from the floor, the cats towering into the frame",
    )
    caption = draft_caption(context(), two_pets(), scene)

    assert "Compose the picture as: a low angle from the floor" in caption.text


def test_a_table_scene_names_its_shape_once():
    """The default composition is a camera; the rendition clause owns the shape.

    A shape word in the default told the model a square and the rendition's ratio
    in one prompt on every fallback day, and a test that quoted the square back is
    how that stayed green.
    """
    for rendition in COMPOSITION_BY_RENDITION:
        caption = draft_caption(context(), two_pets(), rendition=rendition)
        clause = COMPOSITION_BY_RENDITION[rendition]
        shape = re.search(r"\b\d+:\d+\b", clause)[0]

        assert caption.text.count(shape) == 1, f"{rendition.name} names {shape} twice"
        assert caption.text.count(clause) == 1
        assert "square" not in caption.text
        assert "Compose the picture as: an eye-level view" in caption.text


def test_each_rendition_is_composed_for_the_shape_it_is_drawn_at():
    """The panel is the e-ink display's 5:3; the banner is a 3:1 dashboard strip.

    The clauses are read out of the table rather than quoted here: a copy in this
    file could agree with itself and still not be what the caption carries.
    """
    panel = draft_caption(context(), two_pets(), rendition=PANEL)
    banner = draft_caption(context(), two_pets(), rendition=BANNER)

    assert COMPOSITION_BY_RENDITION[PANEL] in panel.text
    assert COMPOSITION_BY_RENDITION[BANNER] in banner.text
    assert "Compose for a square crop" not in panel.text


def test_the_two_renditions_differ_in_their_frame_and_nowhere_else():
    """One scene brief, two frames.

    A second difference would mean the banner illustrates a different day from the
    panel hung beside it, which is the difference the owner did not accept.
    """
    def without_frame(text):
        clauses = set(COMPOSITION_BY_RENDITION.values())
        return [line for line in text.splitlines() if line.removeprefix("- ") not in clauses]

    panel = draft_caption(context(), two_pets(), rendition=PANEL).text
    banner = draft_caption(context(), two_pets(), rendition=BANNER).text

    assert without_frame(panel) == without_frame(banner)
    assert panel != banner


def test_every_composition_clause_names_the_shape_it_draws_to():
    """The ratio is the one thing two renditions cannot share.

    A clause that lost its numbers draws the banner at the panel's shape and says
    nothing about having done so; a clause that kept numbers of its own draws it
    at a shape no surface of the house has. Both sides are read off `RENDITIONS`:
    a ratio written out in this file agrees with itself after a re-sizing, which
    is the drift the clause exists to prevent.
    """
    for rendition in RENDITIONS:
        clause = COMPOSITION_BY_RENDITION[rendition]
        named = re.search(r"\b(\d+):(\d+)\b", clause)
        assert named, f"{rendition.name} names no shape"
        assert named[0] == rendition.ratio, (
            f"{rendition.name} is composed for {named[0]} and drawn at {rendition.ratio}"
        )


def test_every_surface_the_pipeline_draws_has_a_frame_here():
    """A rendition added to the render stage with no clause here is a refusal.

    The table is keyed off the rendition constants, so the only way this fails is
    a surface missing from the table: the first caption of the night raises rather
    than a banner being drawn at the panel's shape. Whether each clause names the
    shape its rendition is drawn at is the test above's.
    """
    assert set(COMPOSITION_BY_RENDITION) == set(RENDITIONS)


def test_a_surface_this_stage_has_no_frame_for_is_refused():
    """A misspelt rendition must not quietly draw the panel's picture at banner dims."""
    with pytest.raises(ValueError, match="no composition clause"):
        draft_caption(context(), two_pets(), rendition=Rendition("postcard", 800, 600))


def test_the_weather_is_told_where_it_happens():
    """Rain that lands on the living-room floor is the model reading the sky's
    phrase as interior decor: the caption states the boundary.

    The boundary is where the weather is, not where the cats are: the old
    wording made indoors the default in every caption and the sky the far side
    of glass, and 21 of 23 panels came out indoors.
    """
    caption = draft_caption(context(), two_pets())

    assert "The weather happens outside" in caption.text
    assert "indoors unless" not in caption.text
    assert "may be set indoors or" in caption.text


def test_the_fallback_backgrounds_can_still_take_the_cats_out():
    """A fallback night has no brief to force it out, so the table itself must be
    able to reach the half-outdoor target: no sky's default is a room with a
    window. The thunderstorm is the exception the pipeline's exemption shares —
    its day may stay indoors.
    """
    for sky in _BACKGROUNDS:
        if sky == "thunderstorm":
            continue
        for season in ("winter", "spring", "summer", "autumn", "any"):
            background = _background_for(sky, season)
            assert _classify_setting(background) == "outdoors", f"{sky}/{season}: {background}"


# The furniture a fallback play must not name on a sky whose background is
# outdoors: the caption puts the Setting and the foreground in one prompt, so a
# room noun beside a garden background sends the model two places at once. The
# list is words, not a classifier — a play may name a prop the list misses and
# still be indoors, which is why the sky it guards is the whole table's.
INDOOR_NOUNS = (
    "sofa", "windowsill", "window ledge", "radiator", "bookshelf", "by the fire",
    "blanket fort", "cushion", "armchair", "best chair", "laundry", "warm room",
    "living room", "up the wall", "the rug",
)


def test_no_fallback_play_on_an_outdoor_sky_is_indoor():
    """A background moved outdoors drags its plays with it.

    "In a snow-covered yard" beside "from a warm room" is the contradiction the
    reworded defaults exist to end. The thunderstorm is the exempt sky: its
    brief never carries the outdoors requirement and its plays stay indoors.
    """
    for sky, by_season in _PLAYS.items():
        if sky == "thunderstorm":
            continue
        for play in (p for group in by_season.values() for p in group):
            named = [noun for noun in INDOOR_NOUNS if noun in play.casefold()]
            assert not named, f"{sky} play names {named}: {play}"


def test_the_identities_carry_who_the_cats_are():
    """The personality was written by the household and never reached the model."""
    caption = draft_caption(context(), two_pets())

    assert "Milo is" in caption.text
    assert "curious" in caption.text


def test_the_scene_pose_rides_in_the_lead():
    """The pose the generator wrote is in the lead sentence where the render reads it.

    The renderer obeys a named body position and cannot derive one from an
    activity verb — "hanging lights" drew two sitting cats holding the strand
    until the caption said standing on hind legs with paws raised. The pose is
    the scene's own now (invented with the activity against the history); the
    default is only for a table scene, which has nobody to ask.
    """
    scene = replace(table_scene(context(), two_pets()), pose="one sprawled belly-up, the other crouched over him")
    caption = draft_caption(context(), two_pets(), scene)

    assert caption.text.startswith("Today's picture:")
    assert "Their bodies today: one sprawled belly-up" in caption.text


def test_the_household_declares_the_brothers_male_and_forbids_feminine_attire():
    """The renderer put a sequined headband on Mochi; the correction is household data."""
    household = load_household(HOUSEHOLD_FILE)
    assert any(
        "both male" in rule and "bonnets" in rule for rule in household.consistency_rules
    )


def test_the_household_pins_amber_eyes_and_two_cats():
    """The renders said orange-eyed and grew a third cat; both corrections are household data."""
    household = load_household(HOUSEHOLD_FILE)
    assert any("warm amber eyes" in rule for rule in household.consistency_rules)
    assert any(
        "Exactly two cats" in rule and "no third" in rule
        for rule in household.consistency_rules
    )


def test_the_setting_line_reflects_scene_setting_when_present():
    """scene.setting is prefixed to the background in the Setting: line."""
    from forecats_pipeline.contracts import Scene

    invented = Scene(
        activity="Building a snow cat",
        foreground="The two of them wearing red knit scarves",
        background="a snow-covered front garden with a picket fence",
        setting="outdoors",
    )
    caption = _draft_caption(context(), two_pets(), invented)

    assert "Setting: outdoors — a snow-covered front garden" in caption.text


def test_the_setting_line_falls_back_to_background_when_setting_is_empty():
    """A table scene carries no setting; the background alone fills the Setting: line."""
    caption = draft_caption(context(), two_pets())  # table_scene has no setting
    setting_line = caption.text.split("Setting: ")[1].split("\n")[0]

    assert not setting_line.startswith("indoors")
    assert not setting_line.startswith("outdoors")
    assert "garden" in setting_line or "yard" in setting_line or "pavement" in setting_line


def test_the_identity_order_rotates_so_neither_cat_owns_the_left():
    """First-mentioned goes left: Milo was first in every list and owned the left half of a week."""
    household = load_household(HOUSEHOLD_FILE)
    orders = set()
    for day in (date(2026, 11, 21), date(2026, 11, 22)):
        caption = _draft_caption(
            context(for_day=day), household, table_scene(context(for_day=day), household)
        )
        first_line = caption.text.split("The pets:\n", 1)[1].splitlines()[0]
        orders.add(re.match(r"- \S+ is (\w+):", first_line).group(1))
    assert orders == {"Milo", "Mochi"}


def test_the_identity_lines_and_the_reference_photos_share_one_order():
    """The prompt numbers reference images by position, so the two lists must agree.

    The caption's identity lines and the renderer's reference photos both derive
    from `day_pets`; a caption ordering them differently from the photos would
    point a picture at the wrong cat. One odd and one even day, because the
    rotation is `day_seed % len(pets)` and one day exercises one branch only.
    """
    household = load_household(HOUSEHOLD_FILE)
    for day in (date(2026, 12, 17), date(2026, 12, 18)):
        caption = draft_caption(context(for_day=day), household).text
        block = caption.split("The pets:\n", 1)[1].split("\n\n", 1)[0]
        named = [
            re.match(r"- (\S+) is (\w+):", line).groups()
            for line in block.splitlines()
            if line.startswith("- ")
        ]
        expected = [(pet.reference_photo.name, pet.name) for pet in day_pets(household, day)]
        assert named == expected


def test_each_cat_carries_one_contrast_line_binding_its_photo_name_and_markings():
    """The renderer obeys nouns, not prohibitions.

    The 2026-11-26 panels carried the negative "never give Mochi Milo's white
    markings" rule and still drew both cats with Milo's white, because nothing
    positively bound a photo to a cat's markings. Each cat now carries one
    affirmative line doing that binding: the photo filename, the name, and the
    markings stated as presence. The name-to-photo binding stays explicit per
    line, so the per-day order rotation cannot untether a photo from its cat.
    """
    household = load_household(HOUSEHOLD_FILE)
    text = draft_caption(context(), household).text
    block = text.split("The pets:\n", 1)[1].split("\n\n", 1)[0]
    lines = [line for line in block.splitlines() if line.startswith("- ")]

    assert len(lines) == len(household.pets), "one contrast line per cat"
    for pet in household.pets:
        bound = [
            line
            for line in lines
            if line.startswith(f"- {pet.reference_photo.name} is {pet.name}:")
        ]
        assert len(bound) == 1, f"{pet.name} is bound to its photo on {len(bound)} lines"
        assert pet.visual_description.strip() in bound[0], "the line carries the markings"
