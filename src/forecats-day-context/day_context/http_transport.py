"""The one place this module opens a socket.

Providers take an `HttpFetcher` rather than calling urllib themselves so that
every provider test runs against a recorded payload, and so that "no test
requires credentials" is a property of the design rather than of the fixtures.

The fetcher is also the only place the credential rules for an address are
enforced, because a provider that remembered them today is a provider that
forgets them during the next refactor:

* a failure message names the host and never the path or query, which is where
  a feed URL carries its read token (`/public-calendars/<token>`, `?key=<token>`)
  and where a message travels — the provenance sidecar and the nightly log;
* what the client said about an address is treated as if it quoted that address,
  because `urllib` does: a port it cannot parse becomes
  `nonnumeric port: '<token>@host'`. Every reason is therefore scrubbed of every
  part of the address, in both the spelling the client was handed and the one it
  parsed — the scheme excepted, since a fetched scheme is one of a fixed few and
  `file` is an English word in the error text about a missing fixture path. An
  address holding a control character or one `urlsplit` cannot split is refused
  here rather than by `urllib`, whose refusal quotes the path;
* an address is fetched over https, so a token never crosses a network that
  someone else can read; a `file:` address is the one exception, because it is
  how a fixture reaches the code a live feed goes through and it has no host to
  send a credential to;
* a redirect that changes scheme, host or port is refused rather than followed,
  because `urllib` replays the request's `Authorization` header at whatever
  host the `Location` header names;
* a body is read to a bound rather than to the end of whatever a server decides
  to send.
"""

import http.client
import json
import urllib.error
import urllib.request
from collections.abc import Mapping
from typing import Protocol, runtime_checkable
from urllib.parse import SplitResult, unquote, urlsplit

from .contracts import FailureKind, ProviderFailure

__all__ = [
    "FETCHED_SCHEMES",
    "MAX_RESPONSE_BYTES",
    "NAMED_SCHEMES",
    "HttpError",
    "HttpFetcher",
    "MalformedPayload",
    "TransportError",
    "UnsupportedScheme",
    "UnusableAddress",
    "UrllibFetcher",
    "as_failure",
    "as_malformed_failure",
]

DEFAULT_TIMEOUT_SECONDS = 15.0
DEFAULT_USER_AGENT = "nix-config-forecats-day-context"

# A year of calendar entries and a 16-day forecast both sit far under this. A
# body that crosses it is a server still talking, and an unbounded read turns a
# nightly run into an out-of-memory kill on the machine that draws the panel.
MAX_RESPONSE_BYTES = 4 * 1024 * 1024

# `file:` is the scheme the suites read their recorded payloads with, and it
# opens no socket. A scheme absent from this set is refused before the request
# is built, not tried and hoped for.
FETCHED_SCHEMES = frozenset({"https", "file"})

# The scheme names a refusal is allowed to repeat: a fixed vocabulary, so
# naming one says which slot of the address to fix without quoting anything the
# address supplied. `http` is here because a cleartext feed is the refusal an
# operator has to act on.
NAMED_SCHEMES = frozenset({"http", "https", "file"})


def _parse(url: str) -> SplitResult:
    """Split an address for redaction to work from, which must never be what fails.

    An address `urlsplit` refuses has no parts to name, so the whole of it
    becomes the one part that gets replaced. The refusal itself belongs to the
    pre-flight in `UrllibFetcher.get_text`, which has a provider above it to
    hand the failure to; a constructor that raised would turn a leak into a crash.
    """
    try:
        return urlsplit(url)
    except ValueError:  # `UnicodeError` is a `ValueError`: a host that is not ascii.
        return SplitResult("", "", url, "", "")


def _host_of(parts: SplitResult) -> str:
    """The one part of an address that names a source without being one.

    The pipeline keeps the same rule for its provenance labels; the dependency
    runs pipeline -> here, so neither copy can import the other.
    """
    return parts.hostname or "the configured address"


def _port_of(hostport: str) -> str:
    """The port suffix `http.client` reads out of the authority, number or not.

    A bracketed IPv6 host has colons of its own, and the client looks for a port
    only after the closing bracket; the same rule here keeps a bracket from being
    treated as the start of a port and scrubbed out of an unrelated message.
    """
    bracket, colon = hostport.rfind("]"), hostport.rfind(":")
    if colon < 0 or bracket > colon:
        return ""
    return hostport[colon + 1 :]


def _address_components(parts: SplitResult) -> dict[str, str]:
    """Every part of a parsed address, keyed by the name a client may quote it as.

    `userinfo`, `hostport` and `port` are the client's split of the authority and
    not `urlsplit`'s: the client quotes the piece it choked on, so a credential
    left in port position is named by `nonnumeric port: '<token>'` and by no field
    of this parse. `urlsplit.port` raises on exactly those addresses, which is why
    the split here is done on the string.

    The suite builds one address per key of this dict, so a key added here without
    a shape there fails.
    """
    userinfo, _, hostport = parts.netloc.rpartition("@")
    return {
        # No `scheme` key: only a fetched scheme reaches a client, and `file` is
        # an English word inside the `OSError` text about a missing fixture path.
        "netloc": parts.netloc,
        "userinfo": userinfo,
        "hostport": hostport,
        "port": _port_of(hostport),
        "path": parts.path,
        "query": parts.query,
        "fragment": parts.fragment,
        "username": parts.username or "",
        "password": parts.password or "",
    }


def _scrub(parts: SplitResult, text: str) -> str:
    """Replace every part of `parts` that `text` may be quoting.

    A client's own error text is the one reason this module does not write, and
    `urllib` writes the address into it: `nonnumeric port: '<token>@host'`,
    `No such file or directory: '<path>'`. It writes the address it was handed and
    the one it parsed, and `urlsplit` percent-decodes the userinfo and the path on
    the way, so both spellings of every part are replaced — longest first, so
    that `netloc` goes before the `username` and `password` that are substrings of
    it. A part shorter than two characters cannot carry a token and `/` is in
    every message, so those are left alone.
    """
    components = {
        spelling
        for component in _address_components(parts).values()
        # errors="replace" asked for by name: the stdlib default is already
        # replace and this call never raised; naming it keeps the scrub total if
        # that default ever moves.
        for spelling in (component, unquote(component, errors="replace"))
    }
    for component in sorted((c for c in components if len(c) > 1), key=len, reverse=True):
        text = text.replace(component, "<redacted>")
    return text


def _origin(url: str) -> tuple[str, str | None, int | None]:
    """What two addresses share for a redirect to stay on the same service.

    The port is part of the identity: `host:8080` and `host:9000` are two
    programs and only one of them was handed the token. An address this code
    cannot split is not an address to hand a credential to, so it compares
    equal to nothing.
    """
    try:
        parts = urlsplit(url)
        return (parts.scheme.lower(), parts.hostname, parts.port)
    except ValueError:
        return ("", None, None)


class HttpError(Exception):
    """Base for anything that went wrong between us and a provider.

    Subclasses keep the full `url` on the instance for the caller that has to
    ask again, and keep it out of the message, which is what gets logged. This
    is the one place a reason becomes a message, so it is the one place a reason
    is scrubbed: a subclass cannot forget to be redacted.
    """

    def __init__(self, url: str, reason: str) -> None:
        parts = _parse(url)
        scrubbed = _scrub(parts, reason)
        super().__init__(f"{_host_of(parts)}: {scrubbed}")
        self.url = url
        self.reason = scrubbed


class TransportError(HttpError):
    """The request did not produce a body worth parsing.

    `status` is present only when a server answered; its absence means nothing
    answered at all, which is a different thing to tell an operator.
    """

    def __init__(self, url: str, reason: str, status: int | None = None) -> None:
        super().__init__(url, reason)
        self.status = status


class MalformedPayload(HttpError):
    """Something answered, but not in the shape the provider expects."""


class UnsupportedScheme(HttpError):
    """The configured address names a transport this fetcher will not use.

    Neither an outage nor worth retrying: the configuration is what has to
    change, which is why it is not folded into `TransportError`. The reason
    names the scheme only when it is one of `NAMED_SCHEMES`; outside that set
    the scheme's text is not repeated at all, because quoting arbitrary
    scheme-position text is how a credential would reach the reason — the host
    prefix already names the feed. What such a refusal says instead is the set
    this fetcher opens, spelled from `FETCHED_SCHEMES` itself: the one thing
    true of every scheme outside the set, and a sentence naming the members by
    hand is a second copy of it that goes stale the day the set changes.
    """

    def __init__(self, url: str, scheme: str) -> None:
        if scheme in NAMED_SCHEMES:
            reason = f"a {scheme} address is never fetched, because the address is a credential"
        else:
            opened = " and ".join(sorted(FETCHED_SCHEMES))
            reason = f"the address's scheme is not one this fetcher opens; it opens {opened}"
        super().__init__(url, reason)
        self.scheme = scheme


class UnusableAddress(HttpError):
    """The configured address cannot be turned into a request at all.

    `urllib` refuses a control character only once the request line exists, and
    says so by quoting the address back — the one way a failure gets to repeat
    the token a feed path carries. `urlsplit` refuses an address whose bracketed
    host never closes, and a reason about that names the bracket it found. Both
    are refused here, and neither reason quotes the address. Like a refused
    scheme this is the configuration talking and not the network, so it is
    neither an outage nor worth retrying.
    """


class _SameOriginRedirects(urllib.request.HTTPRedirectHandler):
    """Follow a redirect only while it stays on the scheme, host and port asked for.

    `urllib` sends the original request's headers again at the new host, so a
    feed — or anything between here and it — could move a Home Assistant bearer
    token to a host of its choosing with one `Location` header.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if _origin(newurl) != _origin(req.full_url):
            raise TransportError(
                req.full_url,
                f"{code} redirected to another origin: {_host_of(_parse(newurl))}",
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def as_failure(source: str, error: HttpError) -> ProviderFailure:
    """Turn a transport error into the reason a provider could not answer.

    A 401 is not worth retrying and a refused connection is; the distinction
    is only recoverable if it survives the trip into the returned value.
    """
    if isinstance(error, (UnsupportedScheme, UnusableAddress)):
        return ProviderFailure(source, FailureKind.UNSUPPORTED, error.reason)
    if isinstance(error, MalformedPayload):
        return ProviderFailure(source, FailureKind.MALFORMED, error.reason)
    status = error.status
    if status in (401, 403):
        kind = FailureKind.UNAUTHORIZED
    elif status is not None:
        kind = FailureKind.REJECTED
    else:
        kind = FailureKind.UNREACHABLE
    return ProviderFailure(source, kind, error.reason)


def as_malformed_failure(source: str, reason: str) -> ProviderFailure:
    return ProviderFailure(source, FailureKind.MALFORMED, reason)


@runtime_checkable
class HttpFetcher(Protocol):
    def get_json(self, url: str, headers: Mapping[str, str] | None = None) -> dict[str, object]: ...

    def get_text(self, url: str, headers: Mapping[str, str] | None = None) -> str: ...


class UrllibFetcher:
    """`HttpFetcher` over the standard library.

    The weather and calendar providers deliberately depend on this instead of
    on `requests`: the whole standard-library route costs zero extra packages,
    and a bearer token in a header is not a reason to take on a dependency.

    It owns its opener rather than calling `urllib.request.urlopen`, because
    the redirect policy above is this module's contract and `install_opener`
    would impose it on every other caller in the process.
    """

    def __init__(
        self, timeout: float = DEFAULT_TIMEOUT_SECONDS, user_agent: str = DEFAULT_USER_AGENT
    ) -> None:
        self._timeout = timeout
        self._user_agent = user_agent
        self._opener = urllib.request.build_opener(_SameOriginRedirects())

    def get_json(self, url: str, headers: Mapping[str, str] | None = None) -> dict[str, object]:
        body = self.get_text(url, headers)
        try:
            payload = json.loads(body)
        except json.JSONDecodeError as error:
            raise MalformedPayload(url, f"body is not JSON: {error}") from error
        if not isinstance(payload, dict):
            raise MalformedPayload(url, f"expected a JSON object, got {type(payload).__name__}")
        return payload

    def get_text(self, url: str, headers: Mapping[str, str] | None = None) -> str:
        try:
            parts = urlsplit(url)
        except ValueError as error:
            raise UnusableAddress(url, "the address cannot be parsed") from error
        control = next((found for found in url if ord(found) < 0x20 or ord(found) == 0x7F), None)
        if control is not None:
            raise UnusableAddress(url, f"the address contains a control character ({control!r})")
        scheme = parts.scheme.lower()
        if scheme not in FETCHED_SCHEMES:
            raise UnsupportedScheme(url, scheme)
        request = urllib.request.Request(
            url, headers={"User-Agent": self._user_agent, **(headers or {})}
        )
        try:
            with self._opener.open(request, timeout=self._timeout) as response:
                # One byte more than the bound is the difference between "at
                # the limit" and "over it", without reading the body twice.
                body = response.read(MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as error:
            raise TransportError(
                url, error.reason or "server rejected the request", error.code
            ) from error
        # OSError is required and not redundant with URLError: urllib raises bare
        # ConnectionResetError, ConnectionRefusedError and ssl.SSLError — all OSError
        # subclasses — when a peer resets mid-response or the handshake fails, and
        # does not wrap them in URLError. Without OSError in this tuple those escape
        # as exceptions instead of a ProviderFailure, so a nightly run would crash
        # rather than record that the calendar was unreachable. `UnicodeError` is
        # not a `URLError` either: the client encodes the request line as ascii, so
        # a path outside ascii raises from inside it. `http.client.InvalidURL` —
        # the refusal of a port that is not a number — is already an
        # `HTTPException` and needs no entry of its own.
        except (
            urllib.error.URLError,
            OSError,
            UnicodeError,
            http.client.HTTPException,
        ) as error:
            raise TransportError(url, f"no usable response: {error}") from error
        if len(body) > MAX_RESPONSE_BYTES:
            raise MalformedPayload(url, f"body is larger than the {MAX_RESPONSE_BYTES} byte limit")
        # The decode is a failure of the feed and not of the night: a body in
        # someone else's encoding is what a calendar published in latin-1 sends,
        # and a `UnicodeDecodeError` escaping here is raised through a provider
        # that catches only `HttpError`, so it blanks every feed and the day.
        try:
            return body.decode("utf-8")
        except UnicodeDecodeError as error:
            raise MalformedPayload(url, "body is not utf-8 text") from error
