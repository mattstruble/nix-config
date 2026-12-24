'''The one model call this pipeline makes, and the one reading of its answer.

The call is bounded by the wall clock and not by a socket operation. `urllib`'s
`timeout` is rearmed by every successful receive, so an endpoint that sends one
byte a minute keeps a request built with `timeout=300` alive for as long as it
likes — and `render_budget.py` prices a nightly out of the timeouts its calls run
with, so a term that is not a bound makes that sum a guess about the one thing it
is there to bound. The exchange therefore runs in a worker thread and the caller
waits on a deadline read from the monotonic clock. A thread blocked in `recv`
cannot be stopped, so what the deadline abandons is the wait, and the abandoned
wait closes the response the worker is reading through.

The close ends the connection and not the receive: measured against a peer that
stopped sending, `close` waits for the receive that holds the reader's lock, and a
receive parked in the kernel wakes on the gateway's next byte or on `urllib`'s own
per-receive bound. What the close buys is the gateway that keeps talking — one
whose bytes re-arm that bound for as long as it likes, and whose socket would
otherwise stay open with nobody left waiting for the answer. The worker is
deliberately not given a socket timeout shorter than the deadline instead: a
gateway sends nothing while the model generates, so a timeout that short ends the
healthy cold wake and not the stalled call. A thread that outlives its deadline is
a daemon thread in a process that lives one nightly long.

The answer is read here for the same reason the call is made here. Both stages
that ask a model for something end at this module, and both promised their caller
they do not raise. What the body holds is set by software outside this repo: a
gateway that filtered its own completion answers `{"choices": []}`, a
reasoning-only one answers `content: null`, and a proxy in front of one answers
200 with its own error document — a list, a string, nothing at all. A caller
cannot name those shapes in advance, which is why every node is tested here
rather than the call site catching a tuple of exception types: an enumerated
tuple has to be re-widened every time the navigation grows a link, and the link
it was not widened for is a night that died to a response shape.

`TypeError` is the one thing `completion_content` raises on purpose, and it is a
signal rather than a failure: a body with no text in it is not an answer, so the
caller must not remember it as one.
'''

import contextlib
import http.client
import json
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence

__all__ = [
    "MODEL_CALL_TIMEOUT_SECONDS",
    "WAKE_RETRY_WAIT_SECONDS",
    "ModelCallTimeout",
    "completion_content",
    "post_completion",
]

# What one model call may take, end to end, and the bound every stage that asks a
# model runs with. The 03:00 model is asleep: a wake is a card claim plus a cold MTP
# load, ~150 s measured, and the 60 s and 120 s these calls used to default to
# expired mid-wake — two silent fallbacks a night, the brief that followed timed out
# against a model still loading. `render_budget.py` imports this number to price a
# nightly's gather, so a stage that ran with a bound of its own left the render pod
# short of the night that sum was sized for.
MODEL_CALL_TIMEOUT_SECONDS = 300.0

# How long the one wake retry waits between its two attempts. A model woken
# mid-night answers 502/503 `not-ready` while its weights load, and the router
# surfaces that state after ~2 minutes instead of holding the request inside its
# wake deadline (mjolnir, 2026-12-24: two 503s at 06:04, two minutes after the
# gemma pod was placed, against an 80 s nominal load that a dirty eviction ran
# long). The wait is a cold-start remainder — the measured load plus the margin a
# slow one needs — not the whole cold-start budget, and the retry is a second
# call the render budget prices (`render_budget.py`). A wait shorter than this is
# a retry against the same loading pod; the number is the pod-to-Ready time with
# the slack the dirty-card handoff showed it can need.
WAKE_RETRY_WAIT_SECONDS = 120.0

# The statuses a loading pod answers with. Anything else — an auth failure, a
# 404, a timed-out generation — is not the wake, and retrying it would be paying
# twice for a call that was never going to answer.
_WAKE_RETRIABLE_CODES = frozenset({502, 503})

# Whether the nightly has spent its one wake retry. The pipeline process lives
# one nightly long, so a module flag is the latch the render budget prices
# against: exactly one retry per nightly, whatever a night's later calls
# answer. A second cold-pod refusal is not the wake still running — it is
# something new wrong with the pod — and the caller's fallback answers for it
# as it answers for any other refusal.
_wake_retry_spent = False


class ModelCallTimeout(TimeoutError):
    """The call ran past its wall-clock bound while the gateway was still talking.

    A `TimeoutError` and not a `urllib.error.URLError`: nothing was refused and
    nothing failed. The request is simply still going, and this is the caller
    stopping rather than the endpoint answering.
    """


def _close_abandoned(responses: Sequence[http.client.HTTPResponse]) -> None:
    """Close the responses of a call whose wait was abandoned, and say nothing.

    The thread this runs on is not the caller's: `close` waits for the receive that
    holds the reader's lock, which is the peer's pace and not the deadline's, and
    the deadline is the bound `post_completion` promises. Nothing is left to raise
    to — the caller already has its `ModelCallTimeout`, and a socket that would not
    close is that same deadline's story rather than a second one.
    """
    for response in responses:
        with contextlib.suppress(Exception):
            response.close()


def _exchange_once(
    endpoint: str,
    body: Mapping[str, object],
    headers: Mapping[str, str] | None,
    timeout: float,
) -> object:
    """One attempt: the gateway's answer to `body`, or the exception that stopped it."""
    outcome: list[object] = []
    finished = threading.Event()
    # The response the worker is reading through, and the fact that the caller has
    # stopped waiting for it. Both are read on the way out of an abandoned wait and
    # on the way into a receive, and the lock is what makes the one that happens
    # second see the one that happened first.
    in_flight = threading.Lock()
    opened: list[http.client.HTTPResponse] = []
    abandoned = False

    def exchange() -> None:
        # The try covers the whole body and not just the socket: the caller waits
        # on `finished` with no way to be woken by anything else, so a request that
        # raised its way out of being built would be a call that never ended.
        #
        # One outcome per exit, appended in the `finally`. A response whose `close`
        # raises after its body was read is an exit that both answered and failed,
        # and an outcome holding both is a caller that cannot tell which it got; the
        # answer wins, because the bytes were complete and a socket this module was
        # closing anyway is nothing the caller asked to hear about.
        answer: object = None
        stopped: BaseException | None = None
        answered = False
        try:
            request = urllib.request.Request(
                endpoint,
                data=json.dumps(body).encode(),
                headers=dict(headers or {}),
                method="POST",
            )
            response = urllib.request.urlopen(request, timeout=timeout)
            with in_flight:
                opened.append(response)
                # Opened after the caller had already given up: nothing else will
                # end this receive, and the answer is worth nothing to anyone.
                if abandoned:
                    response.close()
            try:
                answer = json.load(response)
                answered = True
            finally:
                response.close()
        except BaseException as failure:
            # The worker's one job is to tell the caller what happened, and the
            # caller works to a clock: whatever escapes this body is an outcome
            # the caller never learns about, and an empty `outcome` behind a set
            # event is a failure that reads as a bug in this file.
            stopped = failure
        finally:
            outcome.append(answer if answered else stopped)
            finished.set()

    deadline = time.monotonic() + timeout
    threading.Thread(target=exchange, name="forecats-model-call", daemon=True).start()
    if not finished.wait(max(0.0, deadline - time.monotonic())):
        # The wait is abandoned and the worker is not, so the handle it is reading
        # through goes here, and `abandoned` is what ends the receive of a response
        # opened while this was running — the one window this thread cannot reach.
        with in_flight:
            abandoned = True
            handles = list(opened)
        if handles:
            threading.Thread(
                target=_close_abandoned,
                args=(handles,),
                name="forecats-model-call-close",
                daemon=True,
            ).start()
        raise ModelCallTimeout(f"a model call ran past its {timeout:g} second bound")
    # The worker appends before it sets the event, so a set event is an outcome.
    result = outcome[0]
    if isinstance(result, BaseException):
        raise result
    return result


def post_completion(
    endpoint: str,
    body: Mapping[str, object],
    *,
    headers: Mapping[str, str] | None = None,
    timeout: float,
) -> object:
    """The gateway's answer to `body`, decoded, or the exception that stopped it.

    `timeout` bounds each attempt — the connect, the send, and every byte of the
    body — against the monotonic clock. Whatever stopped the attempt propagates
    unchanged, the endpoint's refusal as plainly as a request that was never built,
    because what a stage's fallback answers for is that and not this module's. One
    attempt produces one outcome, and a body that was read whole is an answer even
    when the socket then refused to close.

    A model woken mid-night answers 502/503 `not-ready` while its weights load, and
    the router surfaces that state instead of holding the request inside its wake
    deadline, so the nightly's first such refusal earns a single retry after
    `WAKE_RETRY_WAIT_SECONDS` — the call the wake needed and did not get. The retry
    is a second call with the same bound, and `render_budget.py` prices exactly one
    per nightly, which the `_wake_retry_spent` latch enforces: a later refusal in
    the same night propagates unretired, so the policy and the priced term agree.

    Raises:
        ModelCallTimeout: when an attempt's deadline passes with the body still arriving.
    """
    global _wake_retry_spent
    try:
        return _exchange_once(endpoint, body, headers, timeout)
    except urllib.error.HTTPError as refusal:
        if refusal.code not in _WAKE_RETRIABLE_CODES or _wake_retry_spent:
            raise
    _wake_retry_spent = True
    time.sleep(WAKE_RETRY_WAIT_SECONDS)
    return _exchange_once(endpoint, body, headers, timeout)


def completion_content(payload: object) -> str:
    """The completion text the gateway sent.

    Raises:
        TypeError: when the body carries no text, in whatever way it managed that.
    """
    choices = payload.get("choices") if isinstance(payload, dict) else None
    first = choices[0] if isinstance(choices, list) and choices else None
    message = first.get("message") if isinstance(first, dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, str):
        raise TypeError(f"the gateway answered with {type(content).__name__}")
    return content
