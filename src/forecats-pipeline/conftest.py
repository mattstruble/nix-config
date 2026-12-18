"""Doubles shared by the stage suites.

Nothing here reaches a network, starts a process or touches a GPU. The one
socket it opens is a loopback listener that answers a model call at a chosen
speed, because a wall-clock bound is only proved against a peer that keeps
sending bytes. The weather providers are replaced by stubs because their own
translation is what is under test; the calendar is the real
`IcsCalendarProvider` over the real fixture, because recurrence expansion is
exactly where a pipeline integration breaks.
"""

import http
import http.server
import socketserver
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path

# The e-ink tree, named once. The publish stage imports the Spectra6 pass by
# package name, and the command that runs this suite names the two pipeline trees
# on PYTHONPATH and no third, so the tree is reached the way the calendar fixture
# below is: by a path relative to these files, which is the same path in a checkout
# and in the installed tree whose install check runs this suite. It goes on the
# path before the imports that need it, which is the one reason this sits above
# them, and the subprocess tests import it to put the same path in a child.
EINK_ROOT = str(Path(__file__).parents[1] / "forecats-eink")
sys.path.insert(0, EINK_ROOT)

from datetime import UTC, date, datetime
from io import BytesIO

import pytest
from day_context import Location, WeatherCondition, WeatherHour
from forecats_pipeline.contracts import Household, Pet
from PIL import Image

DAY_ICS = Path(__file__).parents[1] / "forecats-day-context" / "fixtures" / "day.ics"
FEED_URL = "https://example.invalid/ics/day.ics"
DAY = date(2026, 3, 8)
MORNING = datetime(2026, 3, 8, 7, 30, tzinfo=UTC)

# The inbox a viewer reports a panel to, published in every provenance sidecar.
# A fixture address on a domain reserved for documentation, because the real one
# is personal data and the sidecar carrying it is served beside the picture.
REPORT_INBOX = "owner@example.invalid"


def gradient_png(width: int, height: int) -> bytes:
    """A decodable PNG whose every row differs from the row above it.

    The publish step cuts the gallery tile out of a panel's own bytes and moves the
    banner render's bytes to their published name, so a stand-in for a drawn picture
    has to be a picture Pillow can open, and a flat field could not tell a tile of
    it from a redraw of something else. The two sizes are separate arguments because
    the day's two drawings are not square, and which one a fixture stands for is
    what its tests read off the aspect ratio.
    """
    buffer = BytesIO()
    Image.linear_gradient("L").resize((width, height)).convert("RGB").save(buffer, format="PNG")
    return buffer.getvalue()


class StubFeed:
    """An `HttpFetcher` for a feed whose text was written down beforehand."""

    def __init__(self, text: str | None = None, error: Exception | None = None) -> None:
        self._text = text
        self._error = error

    def get_text(self, url: str, headers: dict | None = None) -> str:
        if self._error is not None:
            raise self._error
        assert self._text is not None, "this stub was asked for text it does not hold"
        return self._text

    def get_json(self, url: str, headers: dict | None = None) -> dict:
        raise AssertionError("a calendar feed is read as text, never as json")


class _TrickleHandler(http.server.BaseHTTPRequestHandler):
    """An endpoint whose answer never finishes arriving.

    One chunk every `interval` seconds, which is what makes this a trickle and
    not a stall: a client whose timeout is rearmed by every successful receive
    is never cut off by it, and the body is never completed, so a client that
    keeps waiting keeps reading. It gives up after `seconds` and closes, so a
    suite that lost its wall-clock bound fails an assertion rather than hanging.
    """

    protocol_version = "HTTP/1.1"
    interval = 0.05
    seconds = 5.0

    def do_POST(self) -> None:
        self.send_response(http.HTTPStatus.OK)
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        stop = time.monotonic() + self.seconds
        try:
            while time.monotonic() < stop:
                self.wfile.write(b'5\r\n{"cho\r\n')
                time.sleep(self.interval)
        except OSError:
            pass  # the client stopped reading, which is the outcome asked for

    def log_message(self, *args) -> None:
        pass  # a test's gateway has no business in the log the nightly writes


@pytest.fixture
def trickle_gateway() -> Iterator[str]:
    """The address of `_TrickleHandler`, listening on a port of the kernel's choice."""
    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _TrickleHandler)
    server.daemon_threads = True
    accepting = threading.Thread(target=server.serve_forever, daemon=True)
    accepting.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/v1/chat/completions"
    finally:
        server.shutdown()
        server.server_close()
        accepting.join(timeout=10)


def hourly_shape(
    day: date,
    *,
    condition: WeatherCondition = WeatherCondition.RAIN,
    precipitation_mm: float = 0.0,
    precipitation_probability_pct: int = 0,
) -> tuple[WeatherHour, ...]:
    """One row per hour of the day, the day's precipitation spread evenly over them.

    The stage reads only whether a series arrived at all; the rows carry the
    day's own numbers so a stub sky is not contradicting itself.
    """
    per_hour = precipitation_mm / 24
    return tuple(
        WeatherHour(
            at=datetime(day.year, day.month, day.day, hour, tzinfo=UTC),
            condition=condition,
            precipitation_mm=per_hour,
            precipitation_probability_pct=precipitation_probability_pct,
        )
        for hour in range(24)
    )


class StubWeatherProvider:
    """A `WeatherProvider` whose answer was written down before the test ran."""

    def __init__(self, name: str, answer: object) -> None:
        self.name = name
        self._answer = answer

    def fetch_weather(self, location: Location, day: date) -> object:
        return self._answer


@pytest.fixture
def new_york() -> Location:
    return Location("New York", 40.7128, -74.006, "America/New_York")


def two_pets() -> Household:
    """The two subjects, in the order the prompt numbers them.

    Both ginger, because that is what they are: an earlier version of this
    fixture called Mochi a tuxedo, matching the invented description that was
    breaking the renders, and the fixture then agreed with the bug.
    """
    return Household(
        pets=(
            Pet(
                "Milo",
                "cat",
                "orange-and-white tabby, white muzzle, chest and paws, copper eyes",
                Path("/refs/milo.jpg"),
                personality="Brave, curious, protective of Mochi.",
                signature_details=(
                    "Carries a sparkling ball toy everywhere.",
                    "Investigates a strange noise with an intensely curious stare.",
                    "Sleeps curled against his brother.",
                ),
            ),
            Pet(
                "Mochi",
                "cat",
                "ginger-orange tabby, no white markings, huge dilated copper eyes",
                Path("/refs/mochi.jpg"),
                personality="Playful, talkative, timid.",
                signature_details=(
                    "Rolls onto his back for belly rubs.",
                    "Hangs upside down off a ledge to look at the camera.",
                ),
            ),
        ),
        relationship=("Biological brothers who sleep snuggled together.",),
        consistency_rules=("Never give Mochi Milo's white facial and chest markings.",),
        # Three, so that a month of days is a rotation and not one style wearing
        # three names. The shipped list is longer than this one.
        art_styles=(
            "flat cartoon, bold outlines, saturated colour",
            "risograph print, two-colour grain, offset edges",
            "ukiyo-e woodblock, flat planes of colour, firm outlines",
        ),
    )
