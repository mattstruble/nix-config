# Provider A/B: what was measured, and which way it fell

The candidates below were run against each other rather than reasoned about.
Where a number below is a measurement it says how it was taken.

## The metric that matters here, and the one that does not

This deploys through nix, so the cost of a dependency is "is it in nixpkgs,
and what does it add to the store closure" — not "how many distributions does
pip install". The pip count was measured first and it ranked the calendar
candidates 7 against 22. That ranking is wrong and is recorded here only so
nobody re-derives it.

Measured against the nixpkgs pinned by `flake.lock` (rev `4975466d3247`,
python 3.14.7), as the set of python packages in the runtime closure of
`python3.withPackages [ <candidate> ]`:

| candidate | nix python-package closure | all present in the pinned nixpkgs |
|---|---|---|
| standard library only | 0 | — |
| `recurring-ical-events` 3.9.0 | 7 | yes |
| `google-api-python-client` 2.192.0 | 20 | yes |
| `requests` | 5 | yes |

Both calendar candidates are fully packaged, including the parts with native
builds (`cryptography`, `protobuf`). **Closure size does not separate the two
calendar candidates.**

## Calendar: ICS feed over the Google Events API

**ICS + `recurring-ical-events` wins. `GoogleEventsCalendarProvider` is kept
as the named fallback.**

Neither candidate was rejected on dependencies; both are packaged. They were
separated on credential surface and on where recurrence expansion happens.

| axis | ICS feed + `recurring-ical-events` | Events API, `singleEvents=true` |
|---|---|---|
| secret stored | one URL. It is a bearer secret: whoever holds it can read the calendar. It does not expire and has no scope | an OAuth client plus a refresh token, with a consent screen behind it |
| revocation | delete the URL, or unpublish the calendar | revoke the grant, and survive the window until it takes effect |
| lifetime | indefinite | a refresh token that Google may retire; nightly job, so this is a nightly failure mode |
| where recurrence is expanded | here | on a Google server |
| nix closure | 7 | 20 |

The `singleEvents=true` axis cuts both ways and the trade is worth stating
without a favourite side. Expanding server-side deletes the code that could
be wrong about daylight saving and about the 31st — and with it the test that
could have caught the error. The acceptance criteria for this ticket are
behavioural: a DST case, a month-end case, an all-day case. Under the API
route those cases are Google's behaviour, not this module's, and there is no
fixture that can assert them. Under the ICS route they are this module's, and
`test_schedule_ics.py` is what they look like when they break.

**Why the API route is kept rather than deleted:** it is the only candidate
that works for a calendar whose owner will not publish a feed, and it removes
the recurrence engine from the trusted computing base. If the recurrence
fixtures ever disagree with a real calendar more than once, that is the
argument that flips, and the code to flip back is here.

## What the fixture taught, in the order it was found

These are constraints from outside this repository. Each is the reason a line
of this module exists.

1. **Subtracting two aware datetimes that share a `tzinfo` object answers in
   wall clock.** On 2026-03-08 in America/New_York, `03:30 - 01:30` answers
   2h30m; 90 minutes of that day happened. Comparison uses instants and is
   fine; only subtraction short-circuits. Every duration and overlap in this
   module routes through UTC.
2. **`astimezone(zone)` is a no-op when the zone is already attached.** A
   recurring 02:30 occurrence on a spring-forward day arrives from the library
   stamped 02:30, which is not a time anyone can look at. Normalising it means
   leaving the zone and coming back.
3. **A DST gap can invert an event.** A weekly 02:30–03:00 occurrence on the
   day 02:30 does not exist expands to a start after its end. The start is the
   event's identity, so it wins and the end takes the stated length rather
   than the stated wall clock time.
4. **`UNTIL` is compared in UTC.** A monthly-on-the-31st rule written
   `UNTIL=20261231T235959Z` silently drops the 31 December occurrence, because
   31 December 20::00 New York is 1 January 01:00 UTC. The fixture's first
   version had this bug and the month-end test caught it.
5. **`DTEND` on an all-day event is exclusive.** A trip dated 07 to 09 is on
   the calendar for the 7th and the 8th and not for the 9th.
6. **Open-Meteo answers an out-of-range window with HTTP 400 and a `reason`.**
   An early reading of this as a silent empty response was wrong, and was
   wrong because the HTTP status was not checked before parsing the body. The
   lesson is the provider's rule: a status that is not 2xx is a failure with
   the server's reason, and a response with no row for the requested day is a
   failure too.
