'''The one reading of a completion body, whatever else the body turns out to hold.

Both stages that ask a model for something end here, and both promised their
caller they do not raise. What the body holds is set by software outside this
repo: a gateway that filtered its own completion answers `{"choices": []}`, a
reasoning-only one answers `content: null`, and a proxy in front of one answers
200 with its own error document — a list, a string, nothing at all. A caller
cannot name those shapes in advance, which is why every node is tested here
rather than the call site catching a tuple of exception types: an enumerated
tuple has to be re-widened every time the navigation grows a link, and the link
it was not widened for is a night that died to a response shape.

`TypeError` is the one thing raised, and it is a signal rather than a failure:
a body with no text in it is not an answer, so the caller must not remember it
as one.
'''

__all__ = ["completion_content"]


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
