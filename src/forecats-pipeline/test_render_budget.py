"""The budget file is a boundary: Python writes it, nix reads it, the chart renders it."""

import json
import math
from pathlib import Path

from forecats_pipeline import render_budget
from forecats_pipeline.activity_stage import BRIEF_OCCASIONS, SCENE_CALLS_PER_NIGHTLY
from forecats_pipeline.gateway import MODEL_CALL_TIMEOUT_SECONDS, WAKE_RETRY_WAIT_SECONDS
from forecats_pipeline.render_budget import (
    BUDGET_FILE_NAME,
    GATHER_HTTP_SECONDS,
    HEADROOM_SECONDS,
    PUBLISH_MARGIN_SECONDS,
)
from forecats_pipeline.render_stage import RENDITIONS, RENDER_TIMEOUT_SECONDS

CHECKED_IN = Path(render_budget.__file__).with_name(BUDGET_FILE_NAME)


def test_the_published_budget_is_the_sum_of_the_constants_it_names():
    """A stale budget is a render pod killed mid-rendition, identically on the retry.

    Nothing but this file crosses into nix, so the sum on disk is the deadline the
    pod gets. The terms are re-added here from the primitives rather than read off
    `RENDER_POD_BUDGET_SECONDS`, because what breaks is a constant moving and the
    file not following; the key is asserted with the value because it is the key
    `nix/services/k3s.nix` looks up.

    The headroom is one of the terms and not a rounding of the others: a budget
    equal to the sum of the self-timeouts puts the pipeline's refusal at the instant
    the pod dies, which is the failure this file exists to prevent being caught by.
    """
    on_disk = json.loads(CHECKED_IN.read_text(encoding="utf-8"))

    expected = math.ceil(
        (SCENE_CALLS_PER_NIGHTLY + BRIEF_OCCASIONS) * MODEL_CALL_TIMEOUT_SECONDS
        + WAKE_RETRY_WAIT_SECONDS
        + MODEL_CALL_TIMEOUT_SECONDS
        + GATHER_HTTP_SECONDS
        + len(RENDITIONS) * RENDER_TIMEOUT_SECONDS
        + HEADROOM_SECONDS
        + PUBLISH_MARGIN_SECONDS
    )

    assert on_disk == {"render_pod_budget_seconds": expected}


def test_the_writer_rewrites_what_is_checked_in(tmp_path: Path):
    """The regeneration command is the only thing that may produce the file.

    `python -m forecats_pipeline.render_budget` is what a term of the budget is
    moved with, so the bytes it writes are the bytes the suite just certified; a
    writer that drifted from the checked-in file would leave the regeneration
    itself the thing that changes what nix renders.
    """
    written = render_budget.write_budget_file(tmp_path)

    assert written.read_bytes() == CHECKED_IN.read_bytes()
