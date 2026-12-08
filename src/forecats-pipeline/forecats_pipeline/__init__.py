"""Nightly forecats pipeline: day context to published panel.

Public interface, one callable per stage boundary so an n8n node can wrap each
one without reaching inside:

  build_day_context(day, location, ...)  -> DayContext | PipelineRefusal
  draft_caption(context, household, scene, rendition=...) -> Caption
  renderer.render(caption, rendition, ...) -> Rendered | PipelineRefusal
  overlay_forecast(panel, weather, ...)  -> bytes
  publish_panel(...)                     -> Published | PipelineRefusal

`run_nightly` is the one entry point that chains them, and it is idempotent per
date: the second run for a date finds the panel and skips.

Nothing here reaches a model or a GPU on its own, and no stage performs a
network call at import time. The caption stage makes no model call: it renders
the prompt from the scene it is handed, and the two stages that do ask a model —
the occasion researcher and the activity inventor — are optional collaborators
that `run_nightly` goes without. The renderer behind the `Renderer` protocol has
a fake, so the whole chain runs with no GPU.
"""

from forecats_pipeline.calendar_feeds import MultiFeedCalendarProvider
from forecats_pipeline.caption_stage import draft_caption
from forecats_pipeline.contracts import (
    Caption,
    DayContext,
    Household,
    Occasion,
    Pet,
    PipelineRefusal,
    Published,
    Staleness,
    WeatherToday,
)
from forecats_pipeline.day_context_stage import build_day_context
from forecats_pipeline.household import load_household
from forecats_pipeline.overlay_stage import overlay_forecast
from forecats_pipeline.pipeline import Skipped, run_nightly
from forecats_pipeline.publish_stage import publish_panel, read_freshness
from forecats_pipeline.render_stage import (
    PANEL,
    RENDITIONS,
    FakeRenderer,
    Rendition,
    Renderer,
    SdCliRenderer,
)

__all__ = [
    "PANEL",
    "Caption",
    "DayContext",
    "FakeRenderer",
    "Household",
    "MultiFeedCalendarProvider",
    "Occasion",
    "Pet",
    "PipelineRefusal",
    "Published",
    "RENDITIONS",
    "Renderer",
    "Rendition",
    "SdCliRenderer",
    "Skipped",
    "Staleness",
    "WeatherToday",
    "build_day_context",
    "draft_caption",
    "load_household",
    "overlay_forecast",
    "publish_panel",
    "read_freshness",
    "run_nightly",
]
