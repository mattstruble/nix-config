"""The nightly's wall clock, added up by the stages that spend it.

The render pod's `activeDeadlineSeconds` is the one bound over a whole nightly —
the gather, both renditions, the publish — and it is the one number in the chain a
chart cannot size: a helm render imports no Python, and every term of the sum is a
constant a stage runs on. So the sum is made here and written to
`render-budget.json` beside `published-artefacts.json`, the file nix reads into
the chart's values (`nix/services/k3s.nix`) exactly as it reads the published
names.

The alternative this replaces is a figure restated beside the chart value. Every
term below moves on an ordinary change — the sampler schedule, a third surface, one
more occasion a prompt may name — and a restated sum moves with nothing going red.
What that costs is not a number that is merely wrong: below the sum the pod is
killed partway into a rendition instead of that rendition returning a
`PipelineRefusal` that names its cause, and the claimer's retry, same
configuration, is killed in the same place.

The timeouts this adds up are named here rather than at the call sites so the sum
reads from the number the calls actually run with; `pipeline._researcher` and
`pipeline._generator` take `MODEL_CALL_TIMEOUT_SECONDS` from this module. What
crosses the boundary into nix is the total and nothing else — the terms stay
Python's, so no JSON field restates a constant and drifts from it.

Regenerate the file after moving any term:

    python -m forecats_pipeline.render_budget
"""

import json
import math
from pathlib import Path

from forecats_pipeline.activity_stage import BRIEF_OCCASIONS
from forecats_pipeline.render_stage import RENDITIONS, RENDER_TIMEOUT_SECONDS

__all__ = [
    "BUDGET_FILE_NAME",
    "GATHER_HTTP_SECONDS",
    "GATHER_SECONDS",
    "MODEL_CALLS_PER_NIGHTLY",
    "MODEL_CALL_TIMEOUT_SECONDS",
    "PUBLISH_MARGIN_SECONDS",
    "RENDITION_SECONDS",
    "RENDER_POD_BUDGET_SECONDS",
    "budget_document",
    "budget_text",
    "write_budget_file",
]

# What one model call may take on the nightly path. The 03:00 model is asleep: a
# wake is a card claim plus a cold MTP load, ~150 s measured. The stage defaults of
# 60 s and 120 s expired mid-wake and the brief that followed timed out against a
# model still loading — two silent fallbacks a night. Both stages that ask a model
# are built with this number, so the gather is priced at the timeout the calls run
# with and not at one remembered here.
MODEL_CALL_TIMEOUT_SECONDS = 300.0

# The gather's other HTTP: the sky, the calendar feeds, the fetches the day-context
# stage makes. An estimate, and the only term here that is not a timeout some call
# carries; it is what separates the stages before the first rendition from the
# model calls alone.
GATHER_HTTP_SECONDS = 45.0

# What the pod counts before the pipeline starts and after the last rendition
# returns. `activeDeadlineSeconds` runs from the pod's own startTime and not from
# the pipeline's, so the container start is inside this bound, and the publish step
# dithers the device file inside it too.
PUBLISH_MARGIN_SECONDS = 115.0

# One scene brief, plus one research call for each occasion a prompt is written to
# name. The research loop caps itself on `BRIEF_OCCASIONS` for exactly this reason:
# an occasion past the cap costs a model call no caption can use.
MODEL_CALLS_PER_NIGHTLY = 1 + BRIEF_OCCASIONS

GATHER_SECONDS = MODEL_CALLS_PER_NIGHTLY * MODEL_CALL_TIMEOUT_SECONDS + GATHER_HTTP_SECONDS

# One render timeout per rendition: the pod draws them in turn, and the timeout is
# per call and not per night.
RENDITION_SECONDS = len(RENDITIONS) * RENDER_TIMEOUT_SECONDS

# The budget the pod gets. Rounded up: a deadline is a whole number of seconds, and
# a truncated one is a deadline under the sum it prices.
RENDER_POD_BUDGET_SECONDS = math.ceil(
    GATHER_SECONDS + RENDITION_SECONDS + PUBLISH_MARGIN_SECONDS
)

BUDGET_FILE_NAME = "render-budget.json"


def budget_document() -> dict[str, int]:
    """The file's whole content: the one number nix renders into the chart."""
    return {"render_pod_budget_seconds": RENDER_POD_BUDGET_SECONDS}


def budget_text() -> str:
    """The file as it is checked in, so the writer and the file differ by nothing."""
    return json.dumps(budget_document(), indent=2, sort_keys=True) + "\n"


def write_budget_file(directory: Path | None = None) -> Path:
    """Rewrite the budget file beside this module, and return it.

    `directory` is for a test; the default is the tree nix reads the file out of,
    where the write fails inside a built closure. That failure is the point: the
    file nix reads is a source file, and the suite asserts it still holds the sum.
    """
    target = (directory or Path(__file__).parent) / BUDGET_FILE_NAME
    target.write_text(budget_text(), encoding="utf-8")
    return target


if __name__ == "__main__":
    print(write_budget_file())
