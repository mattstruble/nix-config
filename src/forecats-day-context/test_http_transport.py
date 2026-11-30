"""Transport failure classification, and what a failure is allowed to say.

The first constraint under test: every way a fetch can fail must arrive as an
`HttpError`, because `ProviderFailure` is the only channel by which a provider
says "I could not look today". A raw exception escaping here becomes a crashed
nightly run with no provenance record.

The second: a failure string travels into `calendar_refusals`, the provenance
sidecar and the nightly log, and a feed URL authenticates by possession — so
the address, and the token inside it, may never be part of what a failure says.

The third: the address is the credential, so nothing may leave this process
for a host the configuration did not name. A redirect is the one way a client
is talked into a new host, and `urllib` replays the request's headers there.

These are boundary tests against the failure modes of a real HTTP client, not
against the fetcher's internals: the exceptions below are what `urllib` raises
on ordinary bad network nights, and which of them get wrapped is the whole
contract. Everything is patched at `AbstractHTTPHandler.do_open`, the one place
`urllib` would open a socket, so the fetcher's own opener and redirect policy
run rather than being bypassed — except the two addresses the client refuses
before it connects, whose own error text is the leak being closed.
"""

import email.message
import http.client
import socket
import ssl
import urllib.error
import urllib.request
from collections.abc import Mapping
from typing import Self

import pytest

from day_context.contracts import FailureKind
from day_context.http_transport import (
    MAX_RESPONSE_BYTES,
    HttpError,
    MalformedPayload,
    TransportError,
    UnsupportedScheme,
    UnusableAddress,
    UrllibFetcher,
    as_failure,
)

FEED_URL = "https://calendar.example.invalid/public-calendars/s3cr3t-t0ken/priv.ics"
CLEARTEXT_URL = "http://calendar.example.invalid/public-calendars/s3cr3t-t0ken/priv.ics"
OTHER_HOST = "https://somewhere-else.example.org/feed.ics"

# The two shapes of an address that carry a token: the userinfo of a password,
# and the path. Neither reaches a resolver — the port parse and the
# control-character check both happen before a socket opens.
USERINFO_URL = (
    "https://user:s3cr3t-t0ken@calendar.example.invalid/feed.ics"  # pragma: allowlist secret
)
CONTROL_CHARACTER_URL = (
    "https://calendar.example.invalid/public-calendars/s3cr3t-t0ken/\x01priv.ics"
)

# urllib raises the first four directly, without wrapping them in URLError.
# A peer that resets mid-response or a failed TLS handshake are ordinary bad
# nights, and each was observed to escape as a raw exception before OSError
# joined the transport's catch list.
FETCH_FAILURES = [
    (ConnectionResetError, "reset by peer"),
    (ConnectionRefusedError, "refused"),
    (ssl.SSLError, "handshake failed"),
    (OSError, "raw os error"),
    (socket.timeout, "timed out"),
    (urllib.error.URLError, "no route to host"),
    (http.client.RemoteDisconnected, "closed"),
]


class _Response:
    """The parts of a peer's answer that `urllib` and the fetcher read off it."""

    def __init__(self, code: int, headers: Mapping[str, str], body: bytes) -> None:
        self.code = code
        self.msg = "Found" if code == 302 else "OK"
        self.headers = email.message.Message()
        for name, value in headers.items():
            self.headers[name] = value
        self._body = body

    def info(self) -> email.message.Message:
        return self.headers

    def read(self, amount: int = -1) -> bytes:
        return self._body if amount is None or amount < 0 else self._body[:amount]

    def close(self) -> None:
        pass

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc: object) -> bool:
        return False


def _served_by(monkeypatch, answers: Mapping[str, tuple[int, Mapping[str, str], bytes]]):
    """Answer each URL from `answers` where `urllib` would open a socket.

    Returns the addresses actually asked for, which is how a test tells
    "refused the redirect" from "followed it and then complained".
    """
    requested: list[str] = []

    def do_open(_handler, _connection_class, request, **_kwargs):
        requested.append(request.full_url)
        status, headers, body = answers[request.full_url]
        return _Response(status, headers, body)

    monkeypatch.setattr(urllib.request.AbstractHTTPHandler, "do_open", do_open)
    return requested


def _raising_from(monkeypatch, error_type, message):
    def do_open(*_args, **_kwargs):
        raise error_type(message)

    monkeypatch.setattr(urllib.request.AbstractHTTPHandler, "do_open", do_open)


def _raised(call, *args):
    with pytest.raises(HttpError) as caught:
        call(*args)
    return caught.value


@pytest.mark.parametrize(("error_type", "message"), FETCH_FAILURES)
def test_a_failed_fetch_is_classified_not_raised(monkeypatch, error_type, message):
    _raising_from(monkeypatch, error_type, message)

    with pytest.raises(TransportError) as caught:
        UrllibFetcher().get_text(FEED_URL)

    assert caught.value.url == FEED_URL


def test_the_failure_names_its_cause(monkeypatch):
    """A failure that does not say why is only marginally better than silence."""
    _raising_from(monkeypatch, ConnectionResetError, "reset by peer")

    with pytest.raises(TransportError) as caught:
        UrllibFetcher().get_text(FEED_URL)

    assert "reset by peer" in str(caught.value)


def test_a_failure_names_the_host_and_never_the_path(monkeypatch):
    _raising_from(monkeypatch, ConnectionRefusedError, "refused")

    with pytest.raises(TransportError) as caught:
        UrllibFetcher().get_text(FEED_URL)

    assert "calendar.example.invalid" in str(caught.value)
    assert "s3cr3t-t0ken" not in str(caught.value)


def _each_failure(monkeypatch):
    """One instance of every way the transport can refuse to look at a feed.

    The two addresses the client refuses itself come last, with the patch lifted:
    their own error text is what has to stay quiet about the address.
    """
    for error_type, message in FETCH_FAILURES:
        _raising_from(monkeypatch, error_type, message)
        yield error_type.__name__, _raised(UrllibFetcher().get_text, FEED_URL)

    _served_by(monkeypatch, {FEED_URL: (200, {}, b"<html>not json</html>")})
    yield "a body that is not json", _raised(UrllibFetcher().get_json, FEED_URL)

    _served_by(monkeypatch, {FEED_URL: (200, {}, b"x" * (MAX_RESPONSE_BYTES + 1))})
    yield "a body over the bound", _raised(UrllibFetcher().get_text, FEED_URL)

    yield "a cleartext address", _raised(UrllibFetcher().get_text, CLEARTEXT_URL)

    _served_by(
        monkeypatch,
        {FEED_URL: (302, {"location": OTHER_HOST}, b""), OTHER_HOST: (200, {}, b"")},
    )
    yield "a redirect off the origin", _raised(UrllibFetcher().get_text, FEED_URL)

    monkeypatch.undo()
    for label, url in (
        ("an address whose password is a token", USERINFO_URL),
        ("an address with a control character", CONTROL_CHARACTER_URL),
    ):
        yield label, _raised(UrllibFetcher().get_text, url)


def test_no_failure_says_the_address_that_authenticates_by_possession(monkeypatch):
    """`://` is the shape of a whole address, and a whole address is the credential."""
    for label, failure in _each_failure(monkeypatch):
        reason = as_failure("ics-feed", failure).reason

        assert "://" not in str(failure), label
        assert "://" not in reason, label
        assert "s3cr3t-t0ken" not in str(failure), label
        assert "s3cr3t-t0ken" not in reason, label


def test_an_address_holding_a_control_character_is_refused_before_the_request_is_built(
    monkeypatch,
):
    """`urllib` refuses one only once the request line exists, and quotes the path back."""

    def build_a_request(*_args, **_kwargs):
        raise AssertionError("a request was built for an address holding a control character")

    monkeypatch.setattr(urllib.request, "Request", build_a_request)

    failure = _raised(UrllibFetcher().get_text, CONTROL_CHARACTER_URL)

    assert isinstance(failure, UnusableAddress)
    assert as_failure("ics-feed", failure).kind is FailureKind.UNSUPPORTED
    assert "calendar.example.invalid" in str(failure)
    assert "s3cr3t-t0ken" not in str(failure)


def test_a_body_that_is_not_utf8_text_is_a_failure_and_not_a_decode_error(monkeypatch):
    """A feed published in latin-1 is a server still talking, and the decode is ours."""
    _served_by(monkeypatch, {FEED_URL: (200, {}, "Réunion".encode("latin-1"))})

    failure = _raised(UrllibFetcher().get_text, FEED_URL)

    assert isinstance(failure, MalformedPayload)
    assert as_failure("ics-feed", failure).kind is FailureKind.MALFORMED


def test_a_cleartext_address_is_refused_before_the_socket(monkeypatch):
    requested = _served_by(monkeypatch, {})

    with pytest.raises(UnsupportedScheme) as caught:
        UrllibFetcher().get_text(CLEARTEXT_URL)

    assert requested == []
    assert as_failure("ics-feed", caught.value).kind is FailureKind.UNSUPPORTED


def test_a_file_address_is_still_read_because_that_is_how_a_fixture_reaches_a_feed(tmp_path):
    """The nightly suite runs the real fetcher over a recorded `.ics` on disk."""
    feed = tmp_path / "day.ics"
    feed.write_text("BEGIN:VCALENDAR", encoding="utf-8")

    assert UrllibFetcher().get_text(feed.as_uri()) == "BEGIN:VCALENDAR"


@pytest.mark.parametrize(
    "target",
    [
        pytest.param(OTHER_HOST, id="another-host"),
        pytest.param("https://calendar.example.invalid:8443/feed.ics", id="another-port"),
        pytest.param("http://calendar.example.invalid/feed.ics", id="downgrade-to-cleartext"),
    ],
)
def test_a_redirect_off_the_origin_is_refused_without_asking_the_new_host(
    monkeypatch, target
):
    """`urllib` would replay the `Authorization` header at whatever `Location` names."""
    requested = _served_by(
        monkeypatch, {FEED_URL: (302, {"location": target}, b""), target: (200, {}, b"")}
    )

    with pytest.raises(TransportError):
        UrllibFetcher().get_text(FEED_URL)

    assert requested == [FEED_URL]


def test_a_redirect_that_stays_on_the_origin_is_still_followed(monkeypatch):
    moved_to = "https://calendar.example.invalid/moved/priv.ics"
    _served_by(
        monkeypatch,
        {
            FEED_URL: (302, {"location": moved_to}, b""),
            moved_to: (200, {}, b"BEGIN:VCALENDAR"),
        },
    )

    assert UrllibFetcher().get_text(FEED_URL) == "BEGIN:VCALENDAR"


def test_a_body_over_the_bound_fails_rather_than_being_read(monkeypatch):
    _served_by(monkeypatch, {FEED_URL: (200, {}, b"x" * (MAX_RESPONSE_BYTES + 1))})

    failure = _raised(UrllibFetcher().get_text, FEED_URL)

    assert isinstance(failure, MalformedPayload)
    assert as_failure("ics-feed", failure).kind is FailureKind.MALFORMED


def test_a_body_at_the_bound_is_kept(monkeypatch):
    _served_by(monkeypatch, {FEED_URL: (200, {}, b"x" * MAX_RESPONSE_BYTES)})

    assert len(UrllibFetcher().get_text(FEED_URL)) == MAX_RESPONSE_BYTES
