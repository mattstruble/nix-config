"""The nightly run's zoneinfo guard, as the shell the claimer pod runs it.

The guard is the block the ConfigMap script carries before the loop claims a
card, and what it owes is behaviour: a `FORECATS_PLACE_TIMEZONE` that is not
a readable zone-database file stops the run before a card is claimed, and the
stop names the accepted forms — an IANA zone name, not a POSIX-form TZ —
because `date` answers a POSIX form silently and the panel would carry the
wrong day.
"""

import os
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).parents[2]
CONFIGMAP = REPO / "k8s/apps/forecats/templates/nightly-run-configmap.yaml"

GUARD_CONDITION = '[ ! -r "$zoneinfo_dir/$FORECATS_PLACE_TIMEZONE" ]'


def _guard_script(zoneinfo_dir: str) -> str:
    """The guard block lifted out of the template, so the test runs what the pod runs."""
    lines = CONFIGMAP.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if GUARD_CONDITION in line)
    end = next(i for i in range(start, len(lines)) if lines[i].strip() == "fi")
    return f"zoneinfo_dir='{zoneinfo_dir}'\n" + "\n".join(lines[start : end + 1]) + "\n"


def _run_guard(zoneinfo_dir: str, timezone: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["sh", "-c", _guard_script(zoneinfo_dir)],
        capture_output=True,
        text=True,
        env={**os.environ, "FORECATS_PLACE_TIMEZONE": timezone},
    )


@pytest.mark.parametrize("timezone", ["EST5EDT", "UTC+5"])
def test_a_posix_form_timezone_is_refused_naming_the_zone_database(tmp_path, timezone):
    result = _run_guard(str(tmp_path), timezone)

    assert result.returncode == 1
    assert timezone in result.stderr
    assert "IANA" in result.stderr
    assert "zone database" in result.stderr


def test_an_iana_zone_name_with_a_readable_file_passes(tmp_path):
    (tmp_path / "Europe").mkdir()
    (tmp_path / "Europe" / "Paris").write_text("", encoding="utf-8")

    result = _run_guard(str(tmp_path), "Europe/Paris")

    assert result.returncode == 0