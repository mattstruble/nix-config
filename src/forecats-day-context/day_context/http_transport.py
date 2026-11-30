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
from urllib.parse import urlsplit

from .contracts import FailureKind, ProviderFailure

__all__ = [
    "FETCHED_SCHEMES",
    "MAX_RESPONSE_BYTES",
    "HttpError",
    "HttpFetcher",
    "MalformedPayload",
    "TransportError",
    "UnsupportedScheme",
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


def _host_of(url: str) -> str:
    """The one part of an address that names a source without being one.

    The pipeline keeps the same rule for its provenance labels; the dependency
    runs pipeline -> here, so neither copy can import the other.
    """
    return urlsplit(url).hostname or "the configured address"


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
    ask again, and keep it out of the message, which is what gets logged.
    """


class TransportError(HttpError):
    """The request did not produce a body worth parsing.

    `status` is present only when a server answered; its absence means nothing
    answered at all, which is a different thing to tell an operator.
    """

    def __init__(self, url: str, reason: str, status: int | None = None) -> None:
        super().__init__(f"{_host_of(url)}: {reason}")
        self.url = url
        self.reason = reason
        self.status = status


class MalformedPayload(HttpError):
    """Something answered, but not in the shape the provider expects."""

    def __init__(self, url: str, reason: str) -> None:
        super().__init__(f"{_host_of(url)}: {reason}")
        self.url = url
        self.reason = reason


class UnsupportedScheme(HttpError):
    """The configured address names a transport this fetcher will not use.

    Neither an outage nor worth retrying: the configuration is what has to
    change, which is why it is not folded into `TransportError`.
    """

    def __init__(self, url: str, scheme: str) -> None:
        named = scheme or "scheme-less"
        super().__init__(f"{_host_of(url)}: refused a {named} address")
        self.url = url
        self.scheme = scheme
        self.reason = f"a {named} address is never fetched, because the address is a credential"


class _SameOriginRedirects(urllib.request.HTTPRedirectHandler):
    """Follow a redirect only while it stays on the scheme, host and port asked for.

    `urllib` sends the original request's headers again at the new host, so a
    feed — or anything between here and it — could move a Home Assistant bearer
    token to a host of its choosing with one `Location` header.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if _origin(newurl) != _origin(req.full_url):
            raise TransportError(
                req.full_url, f"{code} redirected to another origin: {_host_of(newurl)}"
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def as_failure(source: str, error: HttpError) -> ProviderFailure:
    """Turn a transport error into the reason a provider could not answer.

    A 401 is not worth retrying and a refused connection is; the distinction
    is only recoverable if it survives the trip into the returned value.
    """
    if isinstance(error, UnsupportedScheme):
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
        scheme = urlsplit(url).scheme.lower()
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
        # rather than record that the calendar was unreachable.
        except (urllib.error.URLError, OSError, http.client.HTTPException) as error:
            raise TransportError(url, f"no usable response: {error}") from error
        if len(body) > MAX_RESPONSE_BYTES:
            raise MalformedPayload(url, f"body is larger than the {MAX_RESPONSE_BYTES} byte limit")
        return body.decode("utf-8")
