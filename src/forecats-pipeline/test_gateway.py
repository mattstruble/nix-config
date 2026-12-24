"""A model call's timeout bounds the call, and not one socket operation.

The gateway here is a real one on loopback rather than a double: what is under
test is that bytes arriving faster than the timeout do not extend the call, and a
double that answered immediately would say nothing about how a body arrives. The
stage suites keep their fake `urlopen`s, because what they assert is what a stage
does with an answer and not how the answer travels. The doubles below are for the
two things a real gateway will not do on a schedule: refuse its own socket after a
whole body, and open one a moment after the caller stopped waiting.
"""

import json
import threading
import time
import urllib.error

import pytest
from forecats_pipeline import gateway
from forecats_pipeline.gateway import (
    WAKE_RETRY_WAIT_SECONDS,
    ModelCallTimeout,
    completion_content,
    post_completion,
)

ENDPOINT = "http://model.test/v1/chat/completions"
ASK = {"model": "gemma-4-26b-a4b", "messages": [{"role": "user", "content": "Diwali"}]}
WORKER_NAME = "forecats-model-call"


@pytest.fixture(autouse=True)
def fresh_nightly(monkeypatch):
    """Every test starts the nightly the pipeline process would: no retry spent."""
    monkeypatch.setattr(gateway, "_wake_retry_spent", False)


def every_worker_ended() -> bool:
    """Whether the model-call workers have gone, polled rather than slept on.

    A worker the caller abandoned ends a thread switch after its socket closes, not
    after a fixed delay, so a fixed sleep would be both slower and the flakier of
    the two. The count is the observable that says whether a nightly is leaving
    threads and their open connections behind.
    """
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        if not any(thread.name == WORKER_NAME for thread in threading.enumerate()):
            return True
        time.sleep(0.02)
    return False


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
    # Against a real socket, from the other side of it: the abandoned wait closed
    # the response, so the receive ended, and the worker with it.
    assert every_worker_ended()


class FakeResponse:
    """A gateway's answer, and the socket the worker closes through it.

    `read` hands over the whole body at once and `close` is everything that happens
    to the socket afterwards, so a test can name which of the two failed. A body
    that arrived and a close that did not is the one exit that reads both ways.
    """

    def __init__(self, payload: object, *, close_error: Exception | None = None) -> None:
        self._body = json.dumps(payload).encode()
        self._close_error = close_error
        self.closed = threading.Event()

    def read(self) -> bytes:
        return self._body

    def close(self) -> None:
        self.closed.set()
        if self._close_error is not None:
            raise self._close_error


class StalledResponse:
    """A response whose body never finishes arriving, and whose close ends it.

    `close_waits` is how long the close takes to get out of the way. Measured
    against a peer that stopped sending, the `close` of a response returns only when
    the receive ends, and the parameter makes that wait long enough for a test to
    tell the deadline from the close.
    """

    def __init__(self, *, close_waits: float = 0.0) -> None:
        self.closed = threading.Event()
        self._close_waits = close_waits

    def read(self) -> bytes:
        if not self.closed.wait(5):
            raise AssertionError("nothing ever abandoned this receive")
        raise OSError("the receive woke because the socket was closed")

    def close(self) -> None:
        self.closed.set()
        time.sleep(self._close_waits)


def test_an_answer_crosses_the_worker_thread_whole(monkeypatch):
    """The mechanism that stops a late call may not eat the one that was on time."""
    response = FakeResponse(
        {"choices": [{"message": {"content": "oil lamps, marigold garlands"}}]},
    )
    monkeypatch.setattr("urllib.request.urlopen", lambda request, timeout=None: response)

    answer = post_completion(ENDPOINT, ASK, timeout=5)

    assert completion_content(answer) == "oil lamps, marigold garlands"
    assert response.closed.is_set()


def test_a_socket_that_refused_to_close_after_its_body_is_still_an_answer(monkeypatch):
    """One exit, one outcome, and the outcome is the answer.

    The body arrived whole and the close after it raised: an outcome holding both
    is a caller that cannot tell which it got, and the unpack this replaced raised
    `ValueError` here, which `activity_stage._ask` swallowed into the table
    fallback — a night that had its invention drew a recycled pose instead.
    """
    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda request, timeout=None: FakeResponse(
            {"choices": [{"message": {"content": "oil lamps, marigold garlands"}}]},
            close_error=OSError("the socket refused to close"),
        ),
    )

    answer = post_completion(ENDPOINT, ASK, timeout=5)

    assert completion_content(answer) == "oil lamps, marigold garlands"


def test_the_abandoned_wait_closes_the_socket_the_worker_is_parked_on(monkeypatch):
    """A deadline that leaves the socket open leaves a thread and a connection.

    `urllib`'s timeout re-arms per receive, so a gateway that keeps a receive
    completing holds the call, the worker, and the socket open for as long as it
    likes. The caller that stopped waiting is the one holding the handle, so closing
    it is the abandoned wait's job — and not the caller's own thread, which is why
    the test waits on the close rather than asserting it already happened.
    """
    stalled = StalledResponse()
    monkeypatch.setattr("urllib.request.urlopen", lambda request, timeout=None: stalled)

    with pytest.raises(ModelCallTimeout):
        post_completion(ENDPOINT, ASK, timeout=0.3)

    assert stalled.closed.wait(2.0)
    assert every_worker_ended()


def test_the_deadline_bounds_the_call_even_when_the_close_cannot(monkeypatch):
    """The close runs on a thread of its own, or the deadline is not a bound.

    A close of a response whose receive is parked waits for that receive, which is
    the peer's pace and not this module's. A caller that closed on its own thread
    would come back from a "0.3 second" call a second late, and `render_budget.py`
    prices a nightly out of these numbers.
    """
    stalled = StalledResponse(close_waits=1.0)
    monkeypatch.setattr("urllib.request.urlopen", lambda request, timeout=None: stalled)
    started = time.monotonic()

    with pytest.raises(ModelCallTimeout):
        post_completion(ENDPOINT, ASK, timeout=0.3)

    assert time.monotonic() - started < 0.8
    assert stalled.closed.wait(2.0)


def test_a_response_opened_after_the_deadline_is_closed_too(monkeypatch):
    """The window between the deadline and `urlopen` returning is still a socket.

    The abandoned wait looked for a handle to close and found none, because the
    request was still going out. The worker is the only party left that knows the
    response exists, so the fact that nobody is waiting has to travel to it.
    """
    late = FakeResponse({"choices": [{"message": {"content": "oil lamps"}}]})

    def opened_after_the_deadline(request, timeout=None):
        time.sleep(0.4)
        return late

    monkeypatch.setattr("urllib.request.urlopen", opened_after_the_deadline)

    with pytest.raises(ModelCallTimeout):
        post_completion(ENDPOINT, ASK, timeout=0.05)

    assert late.closed.wait(2.0)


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


def _not_ready(request, timeout=None):
    raise urllib.error.HTTPError(ENDPOINT, 503, "Service Unavailable", None, None)


def test_a_wake_not_ready_refusal_is_retried_once_after_its_wait(monkeypatch):
    """The call a cold wake refused is asked again once the weights have loaded.

    mjolnir, 2026-12-24: the scene call reached a gemma pod still loading, the
    router surfaced 503 `not-ready` after ~2 minutes, and the night answered with
    the table fallback — no style, a generic puddle scene. The wait between the
    attempts is the cold-start remainder the refusal said was still running, and
    one retry is the whole policy: the wake happens once a night.
    """
    sleeps: list[float] = []
    monkeypatch.setattr("time.sleep", lambda seconds: sleeps.append(seconds))
    attempts = iter(
        [
            _not_ready,
            lambda request, timeout=None: FakeResponse(
                {"choices": [{"message": {"content": "the scene"}}]},
            ),
        ]
    )
    calls: list[int] = []

    def attempt(request, timeout=None):
        calls.append(1)
        return next(attempts)(request, timeout)

    monkeypatch.setattr("urllib.request.urlopen", attempt)

    answer = post_completion(ENDPOINT, ASK, timeout=5)

    assert completion_content(answer) == "the scene"
    assert calls == [1, 1]
    assert sleeps == [WAKE_RETRY_WAIT_SECONDS]


def test_a_wake_retry_that_still_refuses_is_the_refusal_the_caller_sees(monkeypatch):
    """One retry is the whole policy, and what it could not answer is what the
    caller's fallback answers for."""
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    monkeypatch.setattr("urllib.request.urlopen", _not_ready)

    with pytest.raises(urllib.error.HTTPError) as refusal:
        post_completion(ENDPOINT, ASK, timeout=5)

    assert refusal.value.code == 503


def test_a_second_cold_pod_refusal_in_one_nightly_is_not_retried(monkeypatch):
    """The latch the render budget prices against is the policy over the wire.

    The budget prices one wake retry per nightly because the wake happens once a
    night; a call that answers 503 after that one spent is not the wake still
    loading but something new wrong with the pod, and a second 120 s wait plus a
    second attempt is the 720 s a four-call gather was never priced to spend.
    """
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    calls: list[int] = []

    def attempt(request, timeout=None):
        calls.append(1)
        raise _not_ready(request, timeout)

    monkeypatch.setattr("urllib.request.urlopen", attempt)

    with pytest.raises(urllib.error.HTTPError):
        post_completion(ENDPOINT, ASK, timeout=5)
    assert gateway._wake_retry_spent

    with pytest.raises(urllib.error.HTTPError) as second:
        post_completion(ENDPOINT, ASK, timeout=5)

    assert second.value.code == 503
    # Two attempts for the first call (ask + the one retry), one for the second.
    assert len(calls) == 3


def test_a_refusal_that_is_not_the_wake_is_not_retried(monkeypatch):
    """An auth failure, a 404, a dead endpoint is not the wake, and paying for a
    second attempt at one is a budget spent on a call that was never going to
    answer."""

    def unauthorized(request, timeout=None):
        raise urllib.error.HTTPError(ENDPOINT, 401, "Unauthorized", None, None)

    calls: list[int] = []

    def attempt(request, timeout=None):
        calls.append(1)
        raise unauthorized(request, timeout)

    monkeypatch.setattr("urllib.request.urlopen", attempt)

    with pytest.raises(urllib.error.HTTPError) as refusal:
        post_completion(ENDPOINT, ASK, timeout=5)

    assert refusal.value.code == 401
    assert len(calls) == 1
    assert not gateway._wake_retry_spent
