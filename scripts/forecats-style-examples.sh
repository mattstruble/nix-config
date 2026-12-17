#!/usr/bin/env bash
# Style example gallery: one canonical-day render per art_styles entry, through
# the nightly code path, from a source-checkout build — for owner curation.
#
#   ssh mjolnir 'cd ~/nix-config && \
#     LITELLM_API_KEY="$(cat /var/tmp/.forecats-gateway-key)" \
#     scripts/forecats-style-examples.sh'
#
# It operationalizes household.yaml's own rule — prune the style list by looking
# at the outputs, not at the wording. Every style draws the SAME fixed day
# (default 2026-12-18, snow, -2/-7), so the only variable between pictures is the
# style, and the difference between styles — or between re-runs after a prompt
# change — is the change itself.
#
# This is NOT the nightly, and it does not become one. It builds
# packages.forecats-pipeline from the working tree and runs that wrapper directly;
# the nightly CronJob stays on the deployed package throughout, so nothing here
# deploys unreviewed code. Output is a scratch directory on the render host for
# review by copy — never the published panels volume, never the viewer, and no
# card is claimed through the shim. The checkout this builds from must already
# carry the change under review; the gallery shows what that tree draws.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REPO_ROOT"

# --- the canonical day + place, overridable so examples stay comparable ---
DAY=2026-12-18
WEATHER=snow
HIGH=-2
LOW=-7
TIMEZONE=America/New_York
LATITUDE=40.7128
LONGITUDE=-74.006
HOUSEHOLD_FILE="src/forecats-pipeline/household.yaml"
RENDER_GPU=1
SD_CLI_BINARY=sd-cli
RUN_TIMEOUT=60m
OUTDIR=""

usage() { sed -n '2,21p' "$0"; }

while [ "$#" -gt 0 ]; do
  case "$1" in
    --household-file) HOUSEHOLD_FILE="$2"; shift 2 ;;
    --day)            DAY="$2"; shift 2 ;;
    --weather)        WEATHER="$2"; shift 2 ;;
    --high)           HIGH="$2"; shift 2 ;;
    --low)            LOW="$2"; shift 2 ;;
    --render-gpu)     RENDER_GPU="$2"; shift 2 ;;
    --sd-cli-binary)  SD_CLI_BINARY="$2"; shift 2 ;;
    --timeout)        RUN_TIMEOUT="$2"; shift 2 ;;
    --outdir)         OUTDIR="$2"; shift 2 ;;
    -h|--help)        usage; exit 0 ;;
    *) echo "unknown flag: $1" >&2; usage >&2; exit 2 ;;
  esac
done

# Scratch output under the render host's var/tmp, never the published volume.
[ -n "$OUTDIR" ] || OUTDIR="/var/tmp/forecats-style-examples-$(date -u +%Y%m%d)"
LOGDIR="$OUTDIR/logs"
OUT="$OUTDIR/out"
mkdir -p "$OUT" "$LOGDIR"

# --- the tools the run needs, checked before a single render is attempted ---
date -d "$DAY" +%Y-%m-%d >/dev/null 2>&1 || { echo "not a date: --day $DAY" >&2; exit 1; }
command -v yq      >/dev/null 2>&1 || { echo "yq is required to read the style list" >&2; exit 1; }
command -v python3 >/dev/null 2>&1 || { echo "python3 is required to synthesize the scratch households" >&2; exit 1; }
python3 -c "import yaml" 2>/dev/null || {
  echo "python3 has no yaml (PyYAML); the scratch households cannot be synthesized." >&2
  echo "Run this on a host whose python3 carries PyYAML, or via the pipeline devshell." >&2
  exit 1
}
case "$SD_CLI_BINARY" in
  */*) [ -x "$SD_CLI_BINARY" ] || { echo "not executable: $SD_CLI_BINARY" >&2; exit 1; } ;;
  *)   command -v "$SD_CLI_BINARY" >/dev/null 2>&1 || { echo "sd-cli not found: $SD_CLI_BINARY" >&2; exit 1; } ;;
esac

# --- the generator, or the refusal that its absence misrepresents every style ---
# The gallery compares styles as the nightly draws them, and the nightly draws
# them through the generator. Without the gateway key the pipeline falls back to
# the table — a few dozen recycled scenes that carry no art style at all — so a
# gallery run without it would be the same picture six times. Refuse rather than
# spend hours rendering that.
if [ -z "${LITELLM_API_KEY:-}" ]; then
  echo "LITELLM_API_KEY is not set." >&2
  echo "Without it the pipeline falls back to table scenes, which carry no art style:" >&2
  echo "every example would misrepresent what the nightly actually draws. Set the key" >&2
  echo "(e.g. LITELLM_API_KEY=\$(cat /var/tmp/.forecats-gateway-key)) and re-run." >&2
  exit 1
fi
export FORECATS_RESEARCH_MODEL="${FORECATS_RESEARCH_MODEL:-gemma-4-26b-a4b}"
# The gallery is about style, not occasions or reports: a discard-address feed and
# a placeholder report address satisfy the nightly path's two requirements without
# a real calendar or a real inbox — the same shapes the 2026-12 trial batch used.
export FORECATS_CALENDAR_FEEDS="${FORECATS_CALENDAR_FEEDS:-gallery=http://127.0.0.1:9/none.ics}"
export FORECATS_REPORT_ADDRESS="${FORECATS_REPORT_ADDRESS:-style-gallery@forecats.invalid}"

# --- build the pipeline from the working tree, not from any deployed package ---
echo "building packages.forecats-pipeline from the working tree..."
nix build .#forecats-pipeline
BIN="$REPO_ROOT/result/bin/forecats-pipeline"
[ -x "$BIN" ] || { echo "build produced no wrapper: $BIN" >&2; exit 1; }

# --- the style loop: the list is read, never enumerated here ---
# yq reads the styles; python synthesizes each single-entry scratch household from
# the same file, so a --household-file draft previews candidate names without the
# shipped file being touched. The style is passed as an argv, never interpolated
# into an expression, because the descriptive entries carry commas. The reference
# photos are absolute paths, so a household written beside the output still opens.
[ -r "$HOUSEHOLD_FILE" ] || { echo "household file not readable: $HOUSEHOLD_FILE" >&2; exit 1; }
mapfile -t STYLES < <(yq '.art_styles[]' "$HOUSEHOLD_FILE")
[ "${#STYLES[@]}" -gt 0 ] || { echo "no art_styles in $HOUSEHOLD_FILE" >&2; exit 1; }

echo "gallery: ${#STYLES[@]} styles, day $DAY ($WEATHER $HIGH/$LOW), card $RENDER_GPU"
echo "output:  $OUT"

declare -A seen=()
failures=0
i=0
for style in "${STYLES[@]}"; do
  i=$((i + 1))
  slug=$(printf '%s' "$style" | tr '[:upper:]' '[:lower:]' | tr -cs '[:alnum:]' '-' | sed 's/^-*//; s/-*$//')
  # two entries that normalise to one slug would silently overwrite each
  # other's household and day, so a draft list is refused, not truncated
  if [ -n "${seen[$slug]:-}" ]; then
    echo "duplicate slug '$slug' ('${seen[$slug]}' and '$style'); rename one entry" >&2
    exit 1
  fi
  seen[$slug]="$style"
  household_scratch="$OUT/$slug.household.yaml"
  python3 - "$HOUSEHOLD_FILE" "$household_scratch" "$style" <<'PY'
import sys, yaml

src, dst, style = sys.argv[1], sys.argv[2], sys.argv[3]
with open(src, encoding="utf-8") as fh:
    doc = yaml.safe_load(fh)
doc["art_styles"] = [style]
with open(dst, "w", encoding="utf-8") as fh:
    yaml.safe_dump(doc, fh, allow_unicode=True, sort_keys=False)
PY

  run_dir="$OUT/$slug"
  mkdir -p "$run_dir"
  started=$SECONDS
  echo "== [$i/${#STYLES[@]}] $style — start $(date -Is)"

  # setsid puts the render in its own process group and the recorded PID is that
  # group's leader, so the stop path is `kill -TERM -- -<pid>` (then -KILL after a
  # grace): a `pkill -f` on the script name neither reaches the render children —
  # their cmdlines lack the script name — nor avoids orphaning one mid-render on
  # the card. The timeout bound is per run and outlasts the slowest render.
  setsid timeout "$RUN_TIMEOUT" "$BIN" \
    --day "$DAY" \
    --timezone "$TIMEZONE" --latitude "$LATITUDE" --longitude "$LONGITUDE" \
    --output-dir "$run_dir" \
    --household-file "$household_scratch" \
    --renderer sd-cli --sd-cli-binary "$SD_CLI_BINARY" \
    --render-gpu "$RENDER_GPU" \
    --weather "$WEATHER" --high "$HIGH" --low "$LOW" \
    > "$LOGDIR/$slug.log" 2>&1 &
  render_pid=$!
  printf '%s\n' "$render_pid" > "$run_dir/pid"
  # a bare `wait` is a simple command under set -e, so a failed render would
  # abort the gallery before rc was ever read; the || puts wait outside errexit
  rc=0
  wait "$render_pid" || rc=$?

  if [ "$rc" -eq 0 ]; then
    echo "== [$i] done in $((SECONDS - started))s: $(tail -1 "$LOGDIR/$slug.log")"
  else
    failures=$((failures + 1))
    echo "== [$i] FAILED (rc=$rc) in $((SECONDS - started))s: $(tail -1 "$LOGDIR/$slug.log")" >&2
  fi
done

echo "== gallery complete $(date -Is), failures: $failures"
echo "review by copy: $OUT — the published panels volume was never touched."
[ "$failures" -eq 0 ]
