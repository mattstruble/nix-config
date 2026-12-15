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
run rather than being bypassed — except the addresses the client refuses before
it connects, whose own error text is the leak being closed. The one internal this
suite reads is the derivation of an address's parts: a second list of them kept
here is how a part would come to be unguarded.
"""

import email.message
import http.client
import socket
import ssl
import urllib.error
import urllib.request
from collections.abc import Mapping
from typing import Self
from urllib.parse import unquote, urlsplit

import pytest

from day_context import http_transport
from day_context.contracts import FailureKind
from day_context.http_transport import (
    FETCHED_SCHEMES,
    MAX_RESPONSE_BYTES,
    HttpError,
    MalformedPayload,
    TransportError,
    UnsupportedScheme,
    UnusableAddress,
    UrllibFetcher,
    _address_components,
    _scrub,
    as_failure,
)

TOKEN = "s3cr3t-t0ken"
HOST = "calendar.example.invalid"
# The credential spelled the way each of the two parsers writes it: the client
# quotes the address it was handed, `urlsplit` hands on a percent-decoded one.
TOKEN_ENCODED = "s3cr3t%2Bt0ken"
TOKEN_SPELLINGS = (TOKEN, TOKEN_ENCODED, unquote(TOKEN_ENCODED))

FEED_URL = f"https://{HOST}/public-calendars/{TOKEN}/priv.ics"
CLEARTEXT_URL = f"http://{HOST}/public-calendars/{TOKEN}/priv.ics"
OTHER_HOST = "https://somewhere-else.example.org/feed.ics"
CONTROL_CHARACTER_URL = f"https://{HOST}/public-calendars/{TOKEN}/\x01priv.ics"

# One address per part of an address, with the credential in that part. The parts
# are read off the module's own derivation, so a part `_scrub` is handed is a
# shape this suite has to refuse to repeat, and a part added there without an
# address here fails on the lookup instead of passing quietly.
ADDRESS_PARTS = tuple(_address_components(urlsplit(FEED_URL)))
ADDRESS_BY_PART = {
    # The scheme is no longer one of the scrubbed parts; this shape is here for
    # the address whose first slot holds the credential, not for the scrub.
    "scheme": f"{TOKEN}://{HOST}/feed.ics",
    "netloc": f"https://user:{TOKEN}@{HOST}/feed.ics",  # pragma: allowlist secret
    "userinfo": f"https://{TOKEN}@{HOST}/feed.ics",
    "hostport": f"https://{HOST}:{TOKEN}/feed.ics",
    "port": f"https://{HOST}:{TOKEN}/feed.ics",
    "path": FEED_URL,
    "query": f"https://{HOST}/feed.ics?key={TOKEN}",
    "fragment": f"https://{HOST}/feed.ics#{TOKEN}",
    "username": f"https://{TOKEN}:pass@{HOST}/feed.ics",  # pragma: allowlist secret
    "password": f"https://user:{TOKEN}@{HOST}/feed.ics",  # pragma: allowlist secret
}

# The addresses the client refuses for itself, each of which it refuses by
# quoting a piece of the address back. None of them reaches a resolver: the port
# parse, the split and the request line all come before a connection, which is
# why these run with the socket patch lifted.
CLIENT_REFUSED_ADDRESSES = {
    "token_as_scheme": ADDRESS_BY_PART["scheme"],
    "credential_in_port_position": ADDRESS_BY_PART["port"],
    "credential_past_the_port": f"https://{HOST}:443{TOKEN}/feed.ics",
    "encoded_userinfo": f"https://user:{TOKEN_ENCODED}@{HOST}/feed.ics",  # pragma: allowlist secret
    "encoded_file_path": f"file:///feed/{TOKEN_ENCODED}.ics",
    "bracket_host_that_is_not_an_address": f"https://[{TOKEN}@{HOST}/feed.ics",
    "path_that_is_not_ascii": f"https://{HOST}/R\u00e9union/{TOKEN}.ics",
    "control_character": CONTROL_CHARACTER_URL,
}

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

    assert HOST in str(caught.value)
    assert TOKEN not in str(caught.value)


def _each_failure(monkeypatch):
    """One instance of every way the transport can refuse to look at a feed.

    The addresses the client refuses itself come last, with the patch lifted:
    their own error text is what has to stay quiet about the address. The rest
    keep the patch, which is what keeps this suite away from a resolver.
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

    _raising_from(monkeypatch, ConnectionRefusedError, "refused")
    for part, url in ADDRESS_BY_PART.items():
        yield f"the credential in {part} position", _raised(UrllibFetcher().get_text, url)

    monkeypatch.undo()
    for shape, url in CLIENT_REFUSED_ADDRESSES.items():
        yield shape, _raised(UrllibFetcher().get_text, url)


def test_no_failure_says_the_address_that_authenticates_by_possession(monkeypatch):
    """`://` is the shape of a whole address, and a whole address is the credential."""
    for label, failure in _each_failure(monkeypatch):
        reason = as_failure("ics-feed", failure).reason

        assert "://" not in str(failure), label
        assert "://" not in reason, label
        for spelling in TOKEN_SPELLINGS:
            assert spelling not in str(failure), label
            assert spelling not in reason, label


@pytest.mark.parametrize("part", ADDRESS_PARTS)
def test_every_part_of_the_address_is_in_the_set_a_failure_is_scrubbed_of(part):
    """The scrub set is the address: one of its parts survives in neither spelling.

    The text being scrubbed is the client's habit of quoting back one part of the
    address it was given, which is the whole reason the set exists.
    """
    url = ADDRESS_BY_PART[part]
    parts = urlsplit(url)
    component = _address_components(parts)[part]

    assert TOKEN in component, url

    for quoted in (component, unquote(component)):
        scrubbed = _scrub(parts, f"the client said: {quoted}")
        for spelling in TOKEN_SPELLINGS:
            assert spelling not in scrubbed, f"{part}: {scrubbed}"


def test_a_percent_escape_that_is_not_utf8_is_replaced_not_raised(monkeypatch):
    """The scrub must not lean on the decoder's default: a raise here turns a bad feed into a crashed night."""

    def decode(component, **kwargs):
        # Stands in for a decoder that refuses undecodable bytes unless replacement is asked for.
        return unquote(component, errors=kwargs.get("errors", "strict"))

    monkeypatch.setattr(http_transport, "unquote", decode)
    url = f"https://{HOST}/public-calendars/%ff{TOKEN}.ics"

    failure = HttpError(url, f"the client said: {url}")

    assert TOKEN not in str(failure)
    assert "%ff" not in str(failure)


@pytest.mark.parametrize(
    ("scheme", "url"),
    [
        pytest.param("ftp", f"ftp://{HOST}/feed.ics", id="a-real-scheme"),
        pytest.param("ws", f"ws://{HOST}/feed.ics", id="a-nearly-real-scheme"),
        pytest.param("httos", f"httos://{HOST}/feed.ics", id="a-typo-for-https"),
        pytest.param(
            TOKEN,
            CLIENT_REFUSED_ADDRESSES["token_as_scheme"],
            id="the-credential-in-scheme-position",
        ),
        pytest.param(
            TOKEN.upper(), f"{TOKEN.upper()}://{HOST}/feed.ics", id="the-credential-uppercased"
        ),
    ],
)
def test_a_scheme_outside_the_named_set_is_refused_by_naming_what_is_fetched(scheme, url):
    """A scheme the fetcher has no name for is refused without being classified.

    `ftp`, `ws` and a typo are scheme names and a token matches the scheme
    grammar too, so no test on the text separates them and the refusal states
    only what is true of all of them: the set this fetcher opens. The host
    prefix still names the feed, and the scheme-position text reaches no reason.
    """
    failure = _raised(UrllibFetcher().get_text, url)
    reason = as_failure("ics-feed", failure).reason

    assert isinstance(failure, UnsupportedScheme)
    assert failure.reason == (
        "the address's scheme is not one this fetcher opens; it opens "
        + " and ".join(sorted(FETCHED_SCHEMES))
    )
    assert scheme not in failure.reason
    assert scheme not in reason
    for spelling in TOKEN_SPELLINGS:
        assert spelling not in str(failure), url
        assert spelling not in reason, url


def test_the_refusal_of_an_unnamed_scheme_follows_the_fetched_set(monkeypatch):
    """The sentence is read off `FETCHED_SCHEMES`, not written down beside it.

    The literal this replaces named `https` as the only fetched scheme at the
    same time as `file:` was being read, and no assertion on a substring of it
    could see that. Growing the set here and watching the sentence grow with it
    is the one check that separates a derived message from a second copy.
    """
    refused = f"ftp://{HOST}/feed.ics"
    refused_before = _raised(UrllibFetcher().get_text, refused).reason
    monkeypatch.setattr(http_transport, "FETCHED_SCHEMES", FETCHED_SCHEMES | {"gopher"})

    refused_after = _raised(UrllibFetcher().get_text, refused).reason

    assert refused_after != refused_before
    assert "gopher" in refused_after


def test_a_missing_file_address_keeps_the_words_the_operating_system_used(tmp_path):
    """`file` is an English word, and it sits inside `No such file or directory`.

    A scrub set holding the scheme redacts that sentence into nonsense on the one
    failure whose whole job is to say which fixture path is missing. The path
    itself still goes, because a path is where a feed carries a token.
    """
    failure = _raised(UrllibFetcher().get_text, (tmp_path / f"{TOKEN}.ics").as_uri())

    assert isinstance(failure, TransportError)
    assert "No such file or directory" in failure.reason
    for spelling in TOKEN_SPELLINGS:
        assert spelling not in failure.reason


def test_an_address_that_cannot_be_split_is_refused_without_being_repeated():
    """`urlsplit` refuses an unclosed IPv6 bracket by naming what it found in it."""
    failure = _raised(
        UrllibFetcher().get_text,
        CLIENT_REFUSED_ADDRESSES["bracket_host_that_is_not_an_address"],
    )

    assert isinstance(failure, UnusableAddress)
    assert as_failure("ics-feed", failure).kind is FailureKind.UNSUPPORTED
    assert str(failure) == "the configured address: the address cannot be parsed"


def test_an_address_the_client_cannot_encode_is_a_failure_and_not_a_codec_error():
    """A path outside ascii is a feed that will not answer, not a crashed night."""
    failure = _raised(UrllibFetcher().get_text, CLIENT_REFUSED_ADDRESSES["path_that_is_not_ascii"])

    assert isinstance(failure, TransportError)
    assert as_failure("ics-feed", failure).kind is FailureKind.UNREACHABLE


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
    assert HOST in str(failure)
    assert TOKEN not in str(failure)


def test_a_body_that_is_not_utf8_text_is_a_failure_and_not_a_decode_error(monkeypatch):
    """A feed published in latin-1 is a server still talking, and the decode is ours."""
    _served_by(monkeypatch, {FEED_URL: (200, {}, "Réunion".encode("latin-1"))})

    failure = _raised(UrllibFetcher().get_text, FEED_URL)

    assert isinstance(failure, MalformedPayload)
    assert as_failure("ics-feed", failure).kind is FailureKind.MALFORMED


def test_a_cleartext_address_is_refused_before_the_socket(monkeypatch):
    """The refusal names `http`, because the scheme is the thing to go and fix."""
    requested = _served_by(monkeypatch, {})

    with pytest.raises(UnsupportedScheme) as caught:
        UrllibFetcher().get_text(CLEARTEXT_URL)

    assert requested == []
    assert "a http address is never fetched" in caught.value.reason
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
