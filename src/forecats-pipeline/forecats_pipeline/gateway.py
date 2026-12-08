'''The one model call this pipeline makes, and the one reading of its answer.

The call is bounded by the wall clock and not by a socket operation. `urllib`'s
`timeout` is rearmed by every successful receive, so an endpoint that sends one
byte a minute keeps a request built with `timeout=300` alive for as long as it
likes — and `render_budget.py` prices a nightly out of the timeouts its calls run
with, so a term that is not a bound makes that sum a guess about the one thing it
is there to bound. The exchange therefore runs in a worker thread and the caller
waits on a deadline read from the monotonic clock. A thread blocked in `recv`
cannot be stopped: what the deadline abandons is the wait, and the connection goes
when the worker's own socket timeout or the gateway's last byte ends it, which is
the `with` below closing it. A nightly leaves at most one idle thread behind per
call that overran, and the process that leaves it behind is one nightly long.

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

import json
import threading
import time
import urllib.request
from collections.abc import Mapping

__all__ = ["ModelCallTimeout", "completion_content", "post_completion"]


class ModelCallTimeout(TimeoutError):
    """The call ran past its wall-clock bound while the gateway was still talking.

    A `TimeoutError` and not a `urllib.error.URLError`: nothing was refused and
    nothing failed. The request is simply still going, and this is the caller
    stopping rather than the endpoint answering.
    """


def post_completion(
    endpoint: str,
    body: Mapping[str, object],
    *,
    headers: Mapping[str, str] | None = None,
    timeout: float,
) -> object:
    """The gateway's answer to `body`, decoded, or the exception that stopped it.

    `timeout` bounds the whole exchange — the connect, the send, and every byte of
    the body — against the monotonic clock. Whatever stopped the worker propagates
    unchanged, the endpoint's refusal as plainly as a request that was never built,
    because what a stage's fallback answers for is that and not this module's.

    Raises:
        ModelCallTimeout: when the deadline passes with the body still arriving.
    """
    outcome: list[object] = []
    finished = threading.Event()

    def exchange() -> None:
        # The try covers the whole body and not just the socket: the caller waits
        # on `finished` with no way to be woken by anything else, so a request that
        # raised its way out of being built would be a call that never ended.
        try:
            request = urllib.request.Request(
                endpoint,
                data=json.dumps(body).encode(),
                headers=dict(headers or {}),
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=timeout) as response:
                outcome.append(json.load(response))
        except BaseException as failure:
            # The worker's one job is to tell the caller what happened, and the
            # caller works to a clock: whatever escapes this body is an outcome
            # the caller never learns about, and an empty `outcome` behind a set
            # event is a failure that reads as a bug in this file.
            outcome.append(failure)
        finally:
            finished.set()

    deadline = time.monotonic() + timeout
    threading.Thread(target=exchange, name="forecats-model-call", daemon=True).start()
    if not finished.wait(max(0.0, deadline - time.monotonic())):
        raise ModelCallTimeout(f"a model call ran past its {timeout:g} second bound")
    (result,) = outcome
    if isinstance(result, BaseException):
        raise result
    return result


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
