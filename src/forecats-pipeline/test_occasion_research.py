"""A calendar title is not an image, and an invented tradition is worse than none."""

import json
import time

import pytest
from forecats_pipeline.contracts import Occasion
from forecats_pipeline.occasion_research import (
    MAX_DESCRIBED_CHARS,
    MAX_TITLE_CHARS,
    OccasionResearcher,
    _usable,
)
from datetime import date

DIWALI = Occasion("Diwali/Deepavali", all_day=True)

# A stand-in credential. These tests never reach a network; what they assert is
# that a key is sent when one was configured, not that the value is secret.
FAKE_KEY = "sk-test"  # pragma: allowlist secret


def response(payload: object):
    """A gateway's body, as the object `urlopen` hands back."""
    body = json.dumps(payload).encode()

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return body

    return Response()


def dead_gateway(payload: object):
    """An endpoint that is up and answers this body: a 200 with what it chose."""
    return lambda request, timeout=None: response(payload)


class Gateway:
    def __init__(self, content: str) -> None:
        self._content = content
        self.bodies: list[dict] = []

    def __call__(self, request, timeout=None):
        self.bodies.append(json.loads(request.data))
        return response({"choices": [{"message": {"content": self._content}}]})


def research(monkeypatch, content: str) -> Occasion:
    monkeypatch.setattr("urllib.request.urlopen", Gateway(content))
    return OccasionResearcher(api_key=FAKE_KEY).research(DIWALI, date(2026, 11, 8))


def test_a_known_occasion_comes_back_with_things_to_draw(monkeypatch):
    described = research(
        monkeypatch,
        "oil lamps set in windows, marigold garlands, a coloured rangoli, plates of sweets.",
    )

    assert described.described_as.startswith("oil lamps")
    assert described.title == "Diwali/Deepavali"


def test_an_unknown_occasion_stays_unknown_rather_than_inventing_a_tradition(monkeypatch):
    described = research(monkeypatch, "UNKNOWN")

    assert described.described_as is None


def test_a_blank_answer_is_not_a_description(monkeypatch):
    assert research(monkeypatch, "   ").described_as is None


def test_a_gateway_that_is_down_still_renders_the_day(monkeypatch):
    def refuse(*args, **kwargs):
        raise OSError("connection refused")

    monkeypatch.setattr("urllib.request.urlopen", refuse)

    assert OccasionResearcher(api_key=FAKE_KEY).research(DIWALI, date(2026, 11, 8)).described_as is None


def test_a_gateway_still_answering_is_not_a_night_without_a_panel(trickle_gateway):
    """A call still arriving at its bound is a panel without props, not a kill.

    The timeout is the pipeline's `MODEL_CALL_TIMEOUT_SECONDS` at the scale a
    suite can wait for, and the gateway is a socket that never finishes its body.
    What is under test is this stage's "never raises" promise against a peer that
    keeps sending: the alternative is the render pod's deadline ending the nightly
    over one calendar entry, with no cause in the claimer's log.
    """
    started = time.monotonic()
    researcher = OccasionResearcher(endpoint=trickle_gateway, api_key=FAKE_KEY, timeout=0.5)

    occasion = researcher.research(DIWALI, date(2026, 11, 8))

    assert occasion.described_as is None
    assert time.monotonic() - started < 2.0


def test_a_gateway_with_no_choice_to_offer_still_renders_the_day(monkeypatch):
    """A gateway that filtered its own completion back answers `{"choices": []}`.

    Nothing about the day changed: an empty choice list is a panel without
    festival props, exactly like a connection refused, and an IndexError here is
    this pipeline's bug rather than the calendar's.
    """
    monkeypatch.setattr("urllib.request.urlopen", dead_gateway({"choices": []}))

    assert OccasionResearcher(api_key=FAKE_KEY).research(DIWALI, date(2026, 11, 8)).described_as is None


# Every body a reviewer reproduced, none of them an object shaped like an
# answer. The empty choice list and the null `content` are named tests on either
# side of this one, because what those must not do is be remembered as a refusal.
@pytest.mark.parametrize(
    "body",
    [
        {"choices": "x"},
        ["a"],
        None,
        {},
        {"choices": [None]},
        {"choices": [{"message": "s"}]},
        {"choices": [{"message": {}}]},
    ],
    ids=[
        "choices-is-a-string",
        "body-is-a-list",
        "body-is-nothing",
        "body-has-no-choices",
        "choice-is-nothing",
        "message-is-a-string",
        "message-has-no-content",
    ],
)
def test_a_body_that_is_not_shaped_like_an_answer_still_renders_the_day(monkeypatch, body):
    """A proxy answering 200 with its own error document is a day without props.

    Nothing about the day changed. The stage cannot know which shape a gateway
    will send, so the navigation holds for all of them rather than for the types
    someone thought of, and an `AttributeError` out of a response body is this
    pipeline's bug rather than the calendar's.
    """
    monkeypatch.setattr("urllib.request.urlopen", dead_gateway(body))

    assert OccasionResearcher(api_key=FAKE_KEY).research(DIWALI, date(2026, 11, 8)).described_as is None


def test_a_reasoning_only_answer_is_not_a_description(monkeypatch):
    """A reasoning-only gateway answers `{"content": null}`: no text, no props.

    A non-string `content` is not a thing to publish, however the gateway chose
    to spell its silence.
    """
    monkeypatch.setattr(
        "urllib.request.urlopen", dead_gateway({"choices": [{"message": {"content": None}}]})
    )

    assert OccasionResearcher(api_key=FAKE_KEY).research(DIWALI, date(2026, 11, 8)).described_as is None


def test_the_key_is_sent_and_the_title_is_the_question(monkeypatch):
    gateway = Gateway("diyas")
    monkeypatch.setattr("urllib.request.urlopen", gateway)

    OccasionResearcher(api_key=FAKE_KEY).research(DIWALI, date(2026, 11, 8))

    messages = gateway.bodies[0]["messages"]
    assert messages[-1]["content"] == "2026-11-08: Diwali/Deepavali"


def test_the_instructions_are_actually_sent(monkeypatch):
    """A constant nobody puts in the request is a policy nobody follows."""
    gateway = Gateway("diyas")
    monkeypatch.setattr("urllib.request.urlopen", gateway)

    OccasionResearcher(api_key=FAKE_KEY).research(DIWALI, date(2026, 11, 8))

    system = gateway.bodies[0]["messages"][0]
    assert system["role"] == "system"
    # The refusal instruction is the part that stops an invented tradition, so
    # it has to be the part that travels.
    assert "UNKNOWN" in system["content"]


def test_usable_strips_the_trailing_period_a_model_always_adds():
    assert _usable("diyas, sweets.") == "diyas, sweets"
    assert _usable("Unknown.") == ""


def test_a_control_character_does_not_reach_the_published_description(monkeypatch):
    """The answer is published beside the panel; an escape sequence is not text.

    A control character becomes a space rather than nothing, so the two words it
    sits between are still two words, and what followed the escape — `[2J` here —
    is left behind as the inert text it always was.
    """
    described = research(monkeypatch, "oil\x00lamps,\x1b[2J marigold\x0bgarlands")

    assert described.described_as == "oil lamps, [2J marigold garlands"


def test_a_control_character_does_not_reach_the_published_title(monkeypatch):
    """The title is published in the prompt artefact and named in the caption.

    Clamping its length kept the question short, not clean. The scrub runs before
    the ask, so the text the model was shown is the text that gets published, and
    the escape sequence arrives there as the inert text it always was.
    """
    gateway = Gateway("diyas")
    monkeypatch.setattr("urllib.request.urlopen", gateway)

    researched = OccasionResearcher(api_key=FAKE_KEY).research(
        Occasion("Diwali\x1b[2JDeepavali", all_day=True), date(2026, 11, 8)
    )

    assert researched.title == "Diwali [2JDeepavali"
    assert gateway.bodies[0]["messages"][-1]["content"] == "2026-11-08: Diwali [2JDeepavali"


def test_a_title_is_scrubbed_even_when_nothing_answered(monkeypatch):
    """The failure path still hands the occasion back to be published.

    Returning the occasion unchanged is the whole of the failure path, and
    unchanged may not mean unscrubbed: the artefact writes the title of whatever
    comes back, whether or not a model ever answered it.
    """
    def down(*args, **kwargs):
        raise OSError("connection refused")

    monkeypatch.setattr("urllib.request.urlopen", down)

    researched = OccasionResearcher(api_key=FAKE_KEY).research(
        Occasion("Deepavali\x00Eve", all_day=True), date(2026, 11, 8)
    )

    assert researched.described_as is None
    assert researched.title == "Deepavali Eve"


def test_a_title_longer_than_an_event_name_is_not_asked_about_whole(monkeypatch):
    """Anyone with a slot on the shared calendar writes the question this asks.

    The title is the only noun the model is given, and the whole of what a
    stranger can put into a prompt this stage will never get to read back.
    """
    gateway = Gateway("diyas")
    monkeypatch.setattr("urllib.request.urlopen", gateway)
    title = "Community street party planning meeting " + "with the neighbours " * 20 + "TAIL"

    OccasionResearcher(api_key=FAKE_KEY).research(Occasion(title, all_day=True), date(2026, 11, 8))

    asked = gateway.bodies[0]["messages"][-1]["content"]
    assert asked.startswith("2026-11-08: Community street party")
    assert len(asked) <= len("2026-11-08: ") + MAX_TITLE_CHARS
    assert "TAIL" not in asked


def test_an_answer_longer_than_the_contract_is_not_published_whole(monkeypatch):
    """Four to six noun phrases is the contract; a paragraph is somebody else.

    `described_as` is published in the prompt artefact beside the panel, so its
    length is a promise made to a viewer and not only a prompt budget.
    """
    described = research(
        monkeypatch,
        "oil lamps set in windows, " + "marigold garlands across the doorframe, " * 40 + "TAIL",
    )

    assert described.described_as is not None
    assert len(described.described_as) <= MAX_DESCRIBED_CHARS
    assert described.described_as.startswith("oil lamps set in windows")
    assert "TAIL" not in described.described_as


class CountingGateway(Gateway):
    """Answers, and keeps a tally: not calling the model is the behaviour here."""

    def __init__(self, content: str) -> None:
        super().__init__(content)
        self.calls = 0

    def __call__(self, request, timeout=None):
        self.calls += 1
        return super().__call__(request, timeout)


def cached_against(tmp_path, gateway, monkeypatch) -> Occasion:
    monkeypatch.setattr("urllib.request.urlopen", gateway)
    researcher = OccasionResearcher(api_key=FAKE_KEY, cache_path=tmp_path / "cache.json")
    return researcher.research(DIWALI, date(2026, 11, 8))


def test_a_cached_occasion_needs_no_model(tmp_path, monkeypatch):
    """The model and the image renderer want the same GPU; only one can have it."""
    gateway = CountingGateway("oil lamps, marigold garlands")
    first = cached_against(tmp_path, gateway, monkeypatch)
    assert gateway.calls == 1

    second = cached_against(tmp_path, gateway, monkeypatch)

    assert gateway.calls == 1, "the second render must not wake the model"
    assert second.described_as == "oil lamps, marigold garlands"


def test_a_day_it_could_not_place_stays_plain_without_re_asking(tmp_path, monkeypatch):
    gateway = CountingGateway("UNKNOWN")
    plain = cached_against(tmp_path, gateway, monkeypatch)
    assert plain.described_as is None

    assert cached_against(tmp_path, gateway, monkeypatch).described_as is None
    assert gateway.calls == 1, "an occasion it does not know is not worth re-asking"


def test_a_dead_endpoint_is_not_remembered_as_an_answer(tmp_path, monkeypatch):
    """Connection refused is not evidence that a festival looks like nothing."""

    def down(request, timeout=None):
        raise OSError("connection refused")

    monkeypatch.setattr("urllib.request.urlopen", down)
    unreachable = OccasionResearcher(api_key=FAKE_KEY, cache_path=tmp_path / "cache.json")
    assert unreachable.research(DIWALI, date(2026, 11, 8)).described_as is None

    recovered = cached_against(tmp_path, CountingGateway("oil lamps"), monkeypatch)

    assert recovered.described_as == "oil lamps"


def test_a_gateway_that_produced_nothing_is_not_remembered_as_a_refusal(tmp_path, monkeypatch):
    """An empty completion is not evidence that a festival has no look.

    A refusal is an answer and is never re-asked; a gateway that returned no text
    is not an answer, so the cache stays empty and the next render asks again.
    """
    monkeypatch.setattr(
        "urllib.request.urlopen", dead_gateway({"choices": [{"message": {"content": None}}]})
    )
    silent = OccasionResearcher(api_key=FAKE_KEY, cache_path=tmp_path / "cache.json")
    assert silent.research(DIWALI, date(2026, 11, 8)).described_as is None

    recovered = cached_against(tmp_path, CountingGateway("oil lamps"), monkeypatch)

    assert recovered.described_as == "oil lamps"


def test_a_cached_answer_is_cut_to_the_same_length_as_a_fresh_one(tmp_path, monkeypatch):
    """The bound sits where the value is set, so a cache file cannot pass it.

    The cache is a file on disk and outlives the version that wrote it; a bound
    applied only to a reply as it arrives would publish an old entry whole.
    """
    (tmp_path / "cache.json").write_text(
        json.dumps(
            {
                "2026-11-08|Diwali/Deepavali": "oil lamps, "
                + "marigold garlands across the doorframe, " * 40
                + "TAIL"
            }
        ),
        encoding="utf-8",
    )
    gateway = CountingGateway("never asked")

    described = cached_against(tmp_path, gateway, monkeypatch)

    assert gateway.calls == 0, "the cached answer is the answer"
    assert len(described.described_as) <= MAX_DESCRIBED_CHARS
    assert "TAIL" not in described.described_as
