"""The nightly run's zoneinfo guard, as the shell the claimer pod runs it.

The guard is the block the ConfigMap script carries before the loop claims a
card, and what it owes is behaviour: a `FORECATS_PLACE_TIMEZONE` that is empty,
not a plain zone name, or not a readable zone-database file stops the run before
a card is claimed, and the stop names the accepted forms — an IANA zone name, not
a POSIX-form TZ — because `date` answers such a value silently, with UTC for an
empty TZ, and the panel would carry the wrong day.
"""

import os
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).parents[2]
CONFIGMAP = REPO / "k8s/apps/forecats/templates/nightly-run-configmap.yaml"

GUARD_FIRST_LINE = 'zone_ok=no'


def _guard_script(zoneinfo_dir: str) -> str:
    """The guard block lifted out of the template, so the test runs what the pod runs."""
    lines = CONFIGMAP.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if GUARD_FIRST_LINE in line)
    end = next(i for i in range(start, len(lines)) if lines[i].strip() == "fi")
    script = f"zoneinfo_dir='{zoneinfo_dir}'\n" + "\n".join(lines[start : end + 1]) + "\n"
    # The extraction ends at the first `fi`, so a nested if inside the guard would
    # truncate it; asserting the block's `esac` and `exit 1` makes that truncate
    # loudly here instead of leaving the refusal tests passing against a partial script.
    assert "esac" in script and "exit 1" in script, "the guard extraction truncated"
    return script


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


def test_an_empty_timezone_is_refused(tmp_path):
    # The old hole: an empty value names the directory itself, which is readable,
    # so the readability test alone passes it and musl then answers the date in UTC.
    result = _run_guard(str(tmp_path), "")

    assert result.returncode == 1
    assert "IANA" in result.stderr
    assert "zone database" in result.stderr


def test_an_etc_gmt_plus_zone_passes_the_form_check(tmp_path):
    # Etc/GMT+5 is a real IANA zone: the form check must let it reach the file test.
    etc = tmp_path / "Etc"
    etc.mkdir()
    (etc / "GMT+5").write_text("")

    result = _run_guard(str(tmp_path), "Etc/GMT+5")

    assert result.returncode == 0


@pytest.mark.parametrize("timezone", ["../..", "../../etc/passwd", "Europe/", "/Europe"])
def test_a_traversal_timezone_is_refused(tmp_path, timezone):
    # `../..` names a readable directory and `../../etc/passwd` names a readable
    # file, so only the form check stops these reaching the date test; a leading or
    # trailing slash names a readable directory inside the database itself.
    result = _run_guard(str(tmp_path), timezone)

    assert result.returncode == 1
    assert timezone in result.stderr
    assert "IANA" in result.stderr
    assert "zone database" in result.stderr


def test_a_directory_name_timezone_is_refused(tmp_path):
    # `America` is a directory in the zone database, and a directory is readable,
    # so only the file test — not the form check — stops it reaching the date test,
    # which would answer in UTC for a name no tzfile holds.
    (tmp_path / "America").mkdir()

    result = _run_guard(str(tmp_path), "America")

    assert result.returncode == 1
    assert "America" in result.stderr
    assert "IANA" in result.stderr
    assert "zone database" in result.stderr


def test_an_iana_zone_name_with_a_readable_file_passes(tmp_path):
    (tmp_path / "Europe").mkdir()
    (tmp_path / "Europe" / "Paris").write_text("", encoding="utf-8")

    result = _run_guard(str(tmp_path), "Europe/Paris")

    assert result.returncode == 0
