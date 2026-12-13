# forecats — render input runbook

The nightly render is one child process per rendition — the panel and the banner,
two drawings of one scene — inside the pod that holds the card. Each one reads
the weights and the reference photos from mounted volumes and the diffusion
CLI from `PATH`, and it opens no connection to another machine — so a render pod
needs no hostname, no key and no SSH agent, and mounting credentials into one
would be a bug rather than a convenience.

## Where each input comes from

| Input | Read from | Placed by |
| --- | --- | --- |
| The four weight files | `/var/lib/llama-models/h3image` | `forecats-stage-inputs weights`, onto the `forecats-weights` volume |
| One reference photo per pet | `/var/lib/forecats/photos` | `forecats-stage-inputs photos`, onto the `forecats-photos` volume |
| `sd-cli` | `PATH`, which `--sd-cli-binary` defaults to | the render host, which names a CUDA build with `--sd-cli-binary` or puts one first on `PATH`; `packages.forecats-pipeline` carries none |

A volume's mount point is the path the render reads, in the pod and on the host
that fills it. `nix/services/k3s.nix` declares it once, and the host directory it
creates, the local volume over it and the two variables the pipeline wrapper
exports are all read from that one entry — the render holds no path of its own,
so moving a volume is a change to the declaration and to nothing else. A render
aimed at a directory nothing mounts refuses rather than drawing from an empty one.

The two input volumes are read-only in the pod and root-owned on the host,
because nothing in the cluster writes them. The panels volume is the writable
one, owned by uid 982 — the uid the render pod runs as, since the policy that
keeps these pods non-root also forbids the `chown` init container that would
otherwise set that ownership.

## Why a claim and not a host path

The `forecats` namespace carries `pod-security.kubernetes.io/enforce=restricted`,
and restricted refuses a pod that names a host path. `forecats-weights`,
`forecats-photos` and `forecats-panels` are what a restricted pod is allowed
instead: claims pre-bound to local volumes over those same host directories.
`nix/services/k3s.nix` owns the claims, the volumes and the directories; this
file only says what a pod mounts them at.

## Place the weights

17.9 GB, once, and again after any run that stopped halfway.

1. Write the four digests to a manifest. Each value is the sha256 the model hub
   publishes for that file — the LFS oid on the file's page — and not the hash of
   whatever is in the download directory, which proves only that a copy matches
   itself.

   ```json
   {
     "minimax_h3_image_pruned-Q3_K_M.gguf": "<64 hex>",
     "vae_diffusion_pytorch_model.safetensors": "<64 hex>",
     "p-h3-image_text_encoder_int8_convrot.safetensors": "<64 hex>",
     "p-h3-image_tokenizer.json": "<64 hex>"
   }
   ```

2. Place them.

   ```sh
   forecats-stage-inputs weights --from ~/Downloads/h3image --manifest /tmp/h3image.json
   ```

   Check: one line per file with its `sha256=`, and a last line reading
   `4 files verified at /var/lib/llama-models/h3image, N copied`. Nothing is
   copied until every source has been digested, so a refusal — a file whose bytes
   are not the manifest's, or a manifest that leaves one of the four out — leaves
   the volume as it found it and names the file. A render that started and then
   could not find the fourth file would already have paid for the model load.

3. Run the same command again.

   Check: `0 copied` and no file rewritten. That is the retry, and it is what
   makes the step repeatable after a full volume stopped a copy halfway.

`--to` names another directory: the weights a render was told to read elsewhere,
or a second set to compare. Without it the directory comes from
`FORECATS_MODEL_DIRECTORY`, which the wrapper exports from the declaration; run
straight from a shell that has never seen the wrapper, the command refuses and
names that variable.

## Place the reference photos

1. Put the photos the household file names into one directory, under the names
   the file gives them. The file names each photo absolutely, inside the directory
   being filled: the render opens the path as written, wherever it runs.

2. Place them.

   ```sh
   forecats-stage-inputs photos --from ~/Pictures/cats \
     --household-file src/forecats-pipeline/household.yaml
   ```

   Check: one line per photo. A photo the household file names that is not in
   `--from` refuses the run and names it, and so does a `--to` the household file
   does not name — photos staged where the render does not look are photos that do
   not exist.

A photo that is missing at render time is refused there too, before the CLI
starts. With the file absent the model draws the animal from the words alone and
exits 0, so the panel shows a cat that does not live here and nothing downstream
can tell.

## What a render pod has to provide

- The three claims, mounted at the three paths above, the two inputs read-only.
  The wrapper exports the two input mount points, so a pod that mounts one of them
  somewhere else names that path with `FORECATS_MODEL_DIRECTORY` and
  `FORECATS_PHOTO_DIRECTORY`.
- `NVIDIA_VISIBLE_DEVICES` naming the card the job holds. The render inherits it
  rather than naming a card of its own; `--render-gpu` is for a host with no such
  pin, where GPU0 is the owner's live session.
- `FORECATS_CALENDAR_FEEDS`, and the model endpoint or key if an occasion is to
  be asked about, from the namespace's Secret.
- `FORECATS_REPORT_ADDRESS`, the address a viewer reports a suspected violation
  of the model grant to. Nothing in the package defaults it and no panel is
  published without it; the section below is why.
- `forecats-pipeline` from `packages.forecats-pipeline` as the command, and the
  diffusion CLI itself. The package closure carries no `sd-cli`: the only nixpkgs
  build that renders on a card does not evaluate on every host the package is
  built for, and the build that does is the portable one. Name a CUDA build with
  `--sd-cli-binary` or put one first on `PATH`, and it has to be a store path the
  host holds: a binary outside the store loses its glibc to the next garbage
  collection. A render whose log says `CUDA driver is a stub library` found a CPU
  build anyway, and the renderer refuses that render rather than publishing the
  picture it drew. A build swapped in that way is unmeasured until this pipeline has
  drawn with it: the pinned 532d2c1 was measured on a TITAN on 2026-12-07 to write
  exactly the `-W`/`-H` it is handed at both rendition shapes, 800x480 and 1536x512,
  and the publish step refuses a render whose bytes decode to any other shape.
- Nothing else. No host, no key, no agent.

## Taking a day's bytes off the volume

Nothing in this repository deletes a published file: a day is named by its panel and
every later run stops when it finds one, so the way back to a day is this sequence — a
hand, on mjolnir, as root. The redraw below opens with it and the takedown at the end of
this file consists of it; five steps, each with its own check, and both call sites route
here.

It runs as root because the panels directory belongs to uid 982 at mode 0770 — the uid
the render pod writes as, under the policy that forbids the `chown` init container that
would otherwise set it — so the operator's own account is neither owner nor group and
cannot reach a file through it. A shell that cannot open a directory cannot expand a
glob in it either, and the unexpanded pattern goes on as literal text; the globs are
therefore written inside root's shell and expanded there, and `-v` names what was
deleted.

`<date>` is digits and hyphens only — four digits, a hyphen, two, a hyphen, two — and
every command below takes it as an argument to root's shell (`_` is `$0`, so the day
arrives as `$1`) behind a check that refuses anything else. That check is the point of
the shape: each command is a glob with the day in the middle of it, and one substitution
left out turns `panel-<date>*` into `panel-*`, which is every panel this household ever
published. A value of digits and hyphens can neither widen a pattern nor split into
words, so what makes the expansion safe is the check and not the quoting.

Suspend the hourly refresh CronJob before touching the volume. Suspend stops new jobs
from being scheduled; it does not stop one already running or one already created but
not yet started — a refresh that started or was created before the suspend can still be
running or pending when the `rm` runs, and its renames would land the weather variant,
device file and record back onto the volume after the erasure, leaving the day's bytes
on it.

```sh
sudo k3s kubectl -n forecats patch cronjob forecats-hourly -p '{"spec":{"suspend":true}}'
```

Check:

```sh
sudo k3s kubectl -n forecats get cronjob forecats-hourly -o jsonpath='{.spec.suspend}'
```

answers `true`. The last step below re-enables it once the `ls` check has proved the
day's bytes gone; step 3 of the redraw repeats that patch after the redraw.

Then let the controller's in-flight reconciliations land before listing anything: a
reconciliation that read `suspend:false` just before the patch can create its Job
seconds after the patch, and the CronJob controller's reconcile latency is seconds, so
60 seconds is far past the bound on any decision taken before the suspend landed.

```sh
echo "settle: waiting 60s for pre-suspend reconciliations to land"; sleep 60
```

Check: the line prints and the command exits 0 after the minute — the elapsed wait is
the step, and no drain or gate listing may run before it.

Then drain every hourly job the suspend left behind — running, pending, or created
but not yet active. A suspended CronJob names its jobs `forecats-hourly-<seconds>`
and nothing else in the namespace creates that name, so the delete is scoped by that
prefix, and deleting is safe because suspend has stopped the CronJob creating new
ones. The listing and each delete are standalone commands and not a pipeline: a
pipeline lets a failed `get jobs` exit 0 behind `xargs -r`, and a drain that could
not list what it was to delete is not a drain.

```sh
sudo sh -c 'set -e; jobs=$(k3s kubectl -n forecats get jobs -o name); for j in $jobs; do case $j in */forecats-hourly-*) k3s kubectl -n forecats delete "$j" ;; esac; done'
```

Check: one `deleted` line per hourly job the listing named, or kubectl's own error
and a non-zero exit — nothing stands between a failed listing or a failed delete and
the operator, and the command exits 0 with no output when the listing named none.

Then prove the drain immediately before the `rm` may follow. A deleted job's pod is
deleted with it and takes time to go — a pod still terminating is a refresh that can
still rename its files — and a job created but not yet active has no pod at all, so a
check on pods alone answers "no resources" for a refresh that can still start. Both
listings are the gate, and either one non-empty fails it. The gate runs twice, 30
seconds apart: one empty pass proves only the instant it looked, and two empty passes
with a named gap between them prove that nothing appeared in between.

```sh
sudo sh -c 'set -e; check() { jobs=$(k3s kubectl -n forecats get jobs -o name); pods=$(k3s kubectl -n forecats get pods -l app.kubernetes.io/component=hourly --no-headers); case $jobs in *forecats-hourly-*) printf "drain: an hourly job still exists; the rm must not run:\n" >&2; printf "%s\n" "$jobs" | grep forecats-hourly- >&2; exit 1 ;; esac; if [ -n "$pods" ]; then printf "drain: an hourly pod still exists; the rm must not run:\n" >&2; printf "%s\n" "$pods" >&2; exit 1; fi; printf "drain: no hourly jobs and no hourly pods remain\n"; }; check; sleep 30; check; printf "drain: empty on both passes 30s apart; the rm may follow\n"'
```

Check: it answers `drain: no hourly jobs and no hourly pods remain` twice, 30 seconds
apart, then `drain: empty on both passes 30s apart; the rm may follow`, and exits 0.
Any other answer is a failed gate: a line naming an hourly job or an hourly pod is a
refresh that can still start, or still rename, after the erasure — and with the settle
above and the suspend answering `true`, one appearing here is unexpected, so run the
delete again and start the two-pass gate over from its first pass. Only the final line
may the `rm` follow.

```sh
sudo sh -c 'd=$1; case $d in [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]) ;; *) printf "erase: %s is not a YYYY-MM-DD date; refusing to touch the volume\n" "$d" >&2; exit 1 ;; esac; rm -v /var/lib/forecats/panels/panel-$d* /var/lib/forecats/panels/render-$d-*' _ <date>
```

Check: the same command with `ls` for `rm -v` answers `No such file or directory` for
both patterns and names no file — an answer that comes from a shell which could have
listed the directory, and the answer step 2 of the redraw waits on.

```sh
sudo sh -c 'd=$1; case $d in [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]) ;; *) printf "erase: %s is not a YYYY-MM-DD date; refusing to touch the volume\n" "$d" >&2; exit 1 ;; esac; ls /var/lib/forecats/panels/panel-$d* /var/lib/forecats/panels/render-$d-*' _ <date>
```

A glob that matched nothing costs one `cannot remove` line from `rm` and is not a failed
step; the `ls` is the check.

Two globs because the day leaves its picture under two families of name.
`panel-<date>*` is the published set — every name `published-artefacts.json` stamps
for the day — together with the staged scratch a save killed by the pod deadline leaves
of the very picture being taken down:
the published name, some characters nobody predicted, and `.tmp`, since a killed process
runs no rollback. `render-<date>-*` is the bytes a rendition keeps under the scratch
name the render drew them at: a run killed outright leaves them, and every refusal the
publish step answers with — the refusal only the decode finds, a whole picture at the
wrong shape, either of those met on the panel — takes them back on the way out. Neither
name is served: the viewer answers the published names anchored at both ends, so a
`.tmp` suffix and a `render-` prefix are refused. Both are the day's bytes on a volume
the household keeps, so erasure wins and the takedown retains nothing — no "keep the
scratch copy until the reply is sent", because the record a report needs is the reply,
not the file.

`gallery.json` is rewritten by the next publish and by every successful hourly
refresh, and lists only the days whose panel is still on the volume. Deleting the base
render (`panel-<date>.png`) stops the next refresh and not the one already on the
glass: e-ink holds a picture with no power, so the owner takes the display off the
wall or pushes a blank over it.

Re-enable the hourly refresh CronJob that the suspend above stopped.

```sh
sudo k3s kubectl -n forecats patch cronjob forecats-hourly -p '{"spec":{"suspend":false}}'
```

Check:

```sh
sudo k3s kubectl -n forecats get cronjob forecats-hourly -o jsonpath='{.spec.suspend}'
```

answers `false`, or nothing at all — a CronJob with no `suspend` key is unsuspended.
Re-enabling is safe: the drain above settled any job the suspend left behind, and the
erased day's base render is gone, so any refresh of it skips.

## Redrawing a day

A day the volume holds a panel file for is never drawn again. The nightly looks for
`panel-<date>.png` before it claims a card and exits 0 when it is there, the publish
step skips on the same file, and a backfill is that code with the day exported — so
no later run, however it is told, redraws a day that has a panel. The erasure procedure
above is the only way back to such a day. It is also how a flat panel an older nightly
left on the volume is taken back: nothing publishes one any more, and nothing will
redraw it.

A banner that refused for a cause a second attempt could change — the render timed out,
no card was pinned, a weight or reference photo was absent, the model fell back to the
CPU, the diffusion CLI exited non-zero — fails the attempt, so the claimer's next
attempt redraws the whole day and no step here is involved. Three states outlive the
run's last attempt, and which one the volume is in decides what an operator does,
because the panel is drawn first and the panel is the day:

- **Both renditions, from a child that never started** — the CLI is not a path this host
  holds, or is one it holds and is not executable; both renditions spawn the same
  binary. The day is refused and nothing is published, so the date stays unwritten and a
  later run draws it. The fix is on the host: a runnable CLI on `PATH`, or
  `--sd-cli-binary` naming a store path the host holds. Step 1 has nothing to delete,
  and its `ls` answers `No such file or directory` for both patterns.
- **The banner alone, from a child that never started** — the panel drew, so the flat
  band is published beside it and the day closes: `panel-<date>.png` is on the volume
  and no later run redraws it. Step 1 is the only way back. `freshness.json` names which
  of the day's renditions are drawings and the page says so beside the flat one.
- **Either rendition, from its own bytes** — both children exited 0 and the publish step
  refuses the bytes it was handed: they do not decode, or they decode to a shape the
  render was not asked to draw. This is a refused day and not a half-published one:
  nothing is written, the Job fails, and `freshness.json` still names the day before,
  which is what the staleness alert reads, so the date stays unwritten and a later run
  draws it. Step 1 costs nothing — a refusal met on the panel takes both renditions'
  scratch bytes back with it, so there is nothing there to clear — and step 2 redraws.
  The fix is on the host again — the measured build named above, because a build that
  rounds to another grid draws the same wrong shape every night and every redraw answers
  the same line.

No rendition is ever dropped and the day published without it: a panel with no banner is
a day no later run finishes, and a missing rendition that is not a failed night is one
nothing alerts on. So the publish refuses the day instead, and a day on the volume is
either complete or carries a flat band that says so beside it — there is no published
state whose symptom is a rendition the records name and the volume does not hold.

Nothing the nightly runs reaches the banner-alone branch on its own: a CLI that cannot be
run is met on the panel, which is the first spawn. A day published with a flat band had a
CLI that ran for the panel and could not be run for the banner, so the host changed
under the run — the path the CLI was named by removed, or made non-executable, between
the two spawns.

Both steps run on mjolnir, the host the cluster and the volumes are on. k3s writes its
admin kubeconfig to `/etc/rancher/k3s/k3s.yaml`, root-only, and the only RBAC subject in
the `forecats` namespace is the claimer's ServiceAccount — so an operator has no cluster
credential to use and every cluster command below is `sudo k3s kubectl`.

1. Take the day's bytes off the volume by the procedure above, and read its check before
   going on: a day that is still on the volume is a day step 2 will not redraw.

2. Re-run the day through the nightly, so the card is claimed the same way. The
   day a run draws is one variable, `FORECATS_FOR_DAY` on the claimer container;
   the claim hands it to the render pod beside the card, so nothing else takes
   it. It has to be in the Job before the Job exists: a Job's pod template is
   immutable once created, so `k3s kubectl set env job/redraw-<date> …` is refused,
   and the Job it refused is already running for today.

   The Job travels as a file and not through a pipe: `sudo` and a piped stdin
   disagree on who owns it, so `… | sudo k3s kubectl create -f -` fails at the
   create. `-o json` because the file is read back with `json.load`, and `python3`
   because that is what `scripts/forecats-backfill.sh` patches with — one transport
   for the one day and for a backfill of thirty. The day is written once, as `$d`,
   and the create carries the same check the erasure procedure states: a Job named
   `redraw-` for a day that is not one is a card claimed for nothing.

   ```sh
   d=<date>
   tmp=$(mktemp)
   sudo sh -c 'd=$1; case $d in [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]) ;; *) printf "redraw: %s is not a YYYY-MM-DD date; refusing to create a job for it\n" "$d" >&2; exit 1 ;; esac; k3s kubectl -n forecats create job "redraw-$d" --from=cronjob/forecats-nightly --dry-run=client -o json >"$2"' \
     _ "$d" "$tmp"
   python3 - "$d" "$tmp" <<'PY'
   import json, sys
   day, path = sys.argv[1], sys.argv[2]
   job = json.load(open(path))
   env = job["spec"]["template"]["spec"]["containers"][0].setdefault("env", [])
   env[:] = [e for e in env if e.get("name") != "FORECATS_FOR_DAY"]
   env.append({"name": "FORECATS_FOR_DAY", "value": day})
   json.dump(job, open(path, "w"))
   PY
   sudo k3s kubectl -n forecats apply -f "$tmp"
   rm -f "$tmp"
   ```

   Check the day survived the trip before a card is claimed for it:

   ```sh
   sudo k3s kubectl -n forecats get job "redraw-$d" -o \
     jsonpath='{.spec.template.spec.containers[0].env[?(@.name=="FORECATS_FOR_DAY")].value}'
   ```

   answers `<date>`. Then `sudo k3s kubectl -n forecats logs "job/redraw-$d"`
   ends with the day that was asked for:

   ```
   forecats-nightly: attempt N published panel-<date>.png
   ```

   With the override missing the claimer recomputes today, finds today's panel,
   prints `forecats-nightly: panel-<today>.png is already published; no card
   claimed` and exits 0, so the Job reports `Complete` with the requested day
   untouched. Both lines hold the word `published`; the check is the whole line
   and the date in it.

   `scripts/forecats-backfill.sh <date> …` is this step over a list of days, run on
   mjolnir as `sudo /var/lib/llama-models/backfill.sh <date> …`. Its days are the same
   `<date>`, and it refuses the whole batch, before it creates a Job for any of them, on
   an argument it cannot read as a date; it waits for each day and stops the batch when
   one fails.

3. Re-enable the hourly refresh CronJob that step 1 suspended.

   ```sh
   sudo k3s kubectl -n forecats patch cronjob forecats-hourly -p '{"spec":{"suspend":false}}'
   ```

   Check:

   ```sh
   sudo k3s kubectl -n forecats get cronjob forecats-hourly -o jsonpath='{.spec.suspend}'
   ```

   answers `false`.

The seed is the date, so unless the caption or the reference photo changed, the
redraw draws the picture that was there.

## Reporting a panel that should not exist

The four weight files are the MiniMax H3 model, licensed to the owner rather than
owned. The grant permits the render on two conditions this repository carries: a
reasonably accessible mechanism for reporting a suspected violation of the
agreement or its acceptable use policy, and prompt action once a report arrives.
For a display on a household wall, proportionate means a named address a viewer
can find — not a ticket queue, not a form, not an inbox nobody watches.

The address is `services.k3s.forecats.reportAddress`, it reaches the render as
`FORECATS_REPORT_ADDRESS`, and it is written into every panel's provenance sidecar
as `report_address` — beside the seed, the weights and the reference photos that
made the picture, which is what a report is about. The mechanism fails loudly in
both directions: a render with no address refuses before it draws, and a publish
with no address refuses before it writes. The nix default is a placeholder on a
domain reserved for documentation, because the real address is personal data and
this repository is public; the owner sets it in config that is not pushed here.

**On notice, the owner takes that day's panel off the wall before anything else:
delete every byte that day left on the panels volume, then answer the person who
reported it and say that it is down.** The banner is the same scene drawn again for
a wider surface, the thumbnail is the panel smaller, the weather variant is the
panel with the card composited onto it, and the device file is that composite
dithered for the e-ink hardware, so they come down with it — which is why the
takedown is the erasure procedure above and nothing of its own: command, check and
reason are stated there once, for `<date>`, and a day published whole leaves the
second glob matching nothing.

What prompt action cannot mean is deleting the file and expecting the picture to
stay gone. The seed is the date and the caption is built from the household file,
so a re-render of a taken-down day draws the same two pictures from the same
inputs; what changes is the caption, the reference photo, or the decision not to
render that day again.
