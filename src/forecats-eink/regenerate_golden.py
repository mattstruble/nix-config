"""Rewrite the golden reference that `test_golden_panel_reference` compares against.

Run it only after a render change you intend to keep. The test failing first is
the point: a regenerated reference erases the difference rather than explaining
it, so read the diff before running this.
"""

from pathlib import Path

from image_processing import PANEL_SIZE, SPECTRA6, recolor_image
from test_image_processing import synthetic_source

GOLDEN = Path(__file__).parent / "reference" / "golden-panel.png"

# The same source and the same single pass the test runs: a panel-shaped source and
# the dither, with no crop in front of either.
device = recolor_image(synthetic_source(PANEL_SIZE.width, PANEL_SIZE.height), SPECTRA6)
GOLDEN.parent.mkdir(parents=True, exist_ok=True)
device.save(GOLDEN)
print(GOLDEN)
