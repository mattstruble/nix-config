"""A model call's timeout bounds the call, and not one socket operation.

The gateway here is a real one on loopback rather than a double: what is under
test is that bytes arriving faster than the timeout do not extend the call, and a
double that answered immediately would say nothing about how a body arrives. The
stage suites keep their fake `urlopen`s, because what they assert is what a stage
does with an answer and not how the answer travels.
"""

import json
import time
import urllib.error

import pytest
from forecats_pipeline.gateway import (
    ModelCallTimeout,
    completion_content,
    post_completion,
)

ENDPOINT = "http://model.test/v1/chat/completions"
ASK = {"model": "gemma-4-26b-a4b", "messages": [{"role": "user", "content": "Diwali"}]}


def test_a_gateway_that_trickles_bytes_is_stopped_by_its_own_deadline(trickle_gateway):
    """The bound is the deadline, and not the gap between two chunks.

    The trickle sends a chunk every 50 ms against a 500 ms bound, so every
    receive completes well inside the timeout `urllib` was handed and only the
    wall clock can end the call. The handler gives up after 5 s, so an elapsed
    time under 2 s says the call ended on its deadline and not on the socket.
    """
    started = time.monotonic()

    with pytest.raises(ModelCallTimeout):
        post_completion(trickle_gateway, ASK, timeout=0.5)

    assert time.monotonic() - started < 2.0


def answered(payload: object):
    """A `urlopen` that returns this body, and asks nothing of the caller."""
    body = json.dumps(payload).encode()

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return body

    return lambda request, timeout=None: Response()


def test_an_answer_crosses_the_worker_thread_whole(monkeypatch):
    """The mechanism that stops a late call may not eat the one that was on time."""
    monkeypatch.setattr(
        "urllib.request.urlopen",
        answered({"choices": [{"message": {"content": "oil lamps, marigold garlands"}}]}),
    )

    answer = post_completion(ENDPOINT, ASK, timeout=5)

    assert completion_content(answer) == "oil lamps, marigold garlands"


def test_what_the_gateway_raised_is_what_the_caller_sees(monkeypatch):
    """A request the endpoint refused is the endpoint's answer, not a timeout.

    The stages' fallbacks answer for a gateway that would not speak, and a night
    logged as having run out of its deadline when a 503 answered it is a night
    an owner goes looking for the wrong thing about.
    """

    def refused(request, timeout=None):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr("urllib.request.urlopen", refused)

    with pytest.raises(urllib.error.URLError):
        post_completion(ENDPOINT, ASK, timeout=5)


def test_a_request_that_was_never_built_still_ends_the_call():
    """The wait has no waker but the worker, so every exit path owes one.

    A body `json.dumps` refuses never reaches the socket, so nothing is in flight
    to end the call. The bound is deliberately short: a worker that exited without
    saying so is a call that ran to its deadline and answered `ModelCallTimeout`,
    which fails this test instead of hanging the suite.
    """
    unsendable = {"model": "gemma-4-26b-a4b", "messages": [object()]}

    with pytest.raises(TypeError):
        post_completion(ENDPOINT, unsendable, timeout=0.5)
