{{- /*
Common labels. `app.kubernetes.io/part-of: forecats` and
`app.kubernetes.io/component: gpu-job` are load-bearing in two directions.

Toward the fleet: the shim's busy-card scan selects pods on
`app.kubernetes.io/component in (model,gpu-job)` and reads the card back out of
the pod's NVIDIA_VISIBLE_DEVICES, so a render pod that is not labelled gpu-job
holds a card that reads as free to the next claim.

Toward monitoring, in the other direction: the ai-fleet ServiceMonitor selects
Services on `component: model` and the llm-log-exporter PodMonitor selects pods
on `part-of: ai` (k8s/apps/monitoring/values/kube-prometheus-stack.yaml). A
render pod carrying either of those would join the model roster and appear in
ai_model_* as a model that never answers. Neither monitor watches this
namespace, so the two selectors are the second line, not the first.
*/ -}}
{{- define "forecats.labels" -}}
app.kubernetes.io/name: forecats
app.kubernetes.io/part-of: forecats
{{- end -}}

{{- define "forecats.renderLabels" -}}
{{ include "forecats.labels" . }}
app.kubernetes.io/component: gpu-job
{{- end -}}

{{- /*
The namespace, or a refusal. The render runs with no --namespace, so
.Release.Namespace answers "default" here and would put a RoleBinding subject in
a namespace the apply pass never creates. nix supplies the value from
`forecatsStorage.namespace`, which is also what the generated PVs' claimRef and
the apply pass's -n read.
*/ -}}
{{- define "forecats.namespace" -}}
{{- required "namespace: set by forecatsStorage in nix/services/k3s.nix, which also generates the PVs' claimRef from it and is the namespace the apply pass creates with -n" .Values.namespace -}}
{{- end -}}

{{- /*
The two names the nightly's own metrics carry, or a refusal.

kube-state-metrics emits no Kubernetes labels for these objects — this cluster
runs it with no `--metric-labels-allowlist`, so `kube_job_labels` and
`kube_cronjob_labels` do not exist — which leaves the object's name as the only
thing its series carries besides the namespace. templates/nightly-alerts.yaml
therefore selects on these two strings, and every other template that names the
same object reads them from here: the CronJob's `metadata.name`, the `--job` flag
the claimer passes, and the `generateName` of the Job a claim creates.

Kubernetes appends to both names — `-<unix schedule time>` behind a CronJob's
Job and five characters behind a `generateName` — so a selector over them is a
prefix match, and the alerts template asserts its own regex against names of both
shapes rather than trusting it to have been written correctly.
*/ -}}
{{- define "forecats.nightlyName" -}}
{{- required "nightly.name: the CronJob's name, which kube_cronjob_status_last_successful_time carries as cronjob and which the Jobs that carry kube_job_status_failed are named from" .Values.nightly.name -}}
{{- end -}}

{{- define "forecats.probeName" -}}
{{- required "probe.name: the probe CronJob's name, which kube_job_status_failed carries on the Jobs the CronJob controller makes from it, and which the probe's alert selector is built from" .Values.probe.name -}}
{{- end -}}

{{- define "forecats.panelAllowlistName" -}}
{{- /* Not a value: the name is chart-internal, and its one fact is that two
sites must agree — the Middleware object and the Ingress annotation that
references it. Traefik silently ignores a middleware reference it cannot
resolve, so a rename that moves one end without the other degrades to no
allowlist; this helper is the single spelling both read. */ -}}
panel-allowlist
{{- end -}}

{{- define "forecats.renderJobGenerateName" -}}
{{- required "nightly.render.jobGenerateName: the generateName prefix of the Job a claim creates; kube_job_status_failed carries that Job's own name, so the failure alert selects on this prefix" .Values.nightly.render.jobGenerateName -}}
{{- end -}}

{{- /*
The render pod's deadline, or a refusal naming both numbers.

The deadline is not this chart's to size. The pod runs the whole nightly — gather,
both renditions, the publish — and the bound over all of it is the sum of what those
stages spend, which only the pipeline can add: `render_budget.py` sums it from the
constants the stages run on and publishes it in
`src/forecats-pipeline/forecats_pipeline/render-budget.json`, the file nix reads
into `nightly.render.budgetSeconds` beside the deadline it renders from that same
source. A figure restated in a values file is a figure the sampler schedule, the
rendition list or the occasion cap moves without anyone editing it.

Below the budget this deadline is never set, which is what the refusal below
moves from 03:20 to render time; `render_budget.py` states once which layer
refuses what and what a kill costs a refusal, and a green render claims only
that the deadline is not under the budget.
*/ -}}
{{- define "forecats.renderDeadlineSeconds" -}}
{{- $budget := int (required "nightly.render.budgetSeconds: set by services.k3s.appChartValues.forecats in nix/services/k3s.nix, which reads src/forecats-pipeline/forecats_pipeline/render-budget.json — the budget the pipeline computes for one nightly from its own stage constants" .Values.nightly.render.budgetSeconds) -}}
{{- $deadline := int (required "nightly.render.activeDeadlineSeconds: the render pod's own deadline, and a term of one attempt because the run waits for the Job it created; nix renders it from the same render-budget.json that carries nightly.render.budgetSeconds" .Values.nightly.render.activeDeadlineSeconds) -}}
{{- if lt $deadline $budget -}}
{{- fail (printf "nightly.render.activeDeadlineSeconds is %d and the pipeline's budget for one nightly is %d. The pod runs the gather, both renditions and the publish inside the deadline; under the budget it is killed partway into a rendition instead of that rendition refusing with its cause, and the claimer's retry is killed in the same place. The budget is summed in src/forecats-pipeline/forecats_pipeline/render_budget.py and published in render-budget.json beside the published artefact names: raise the deadline to it, or move the constant that lowered it and let the file follow." $deadline $budget) -}}
{{- end -}}
{{- $deadline -}}
{{- end -}}

{{- /*
The nightly's budgets, added in one place.

Four numbers decide whether a night draws: the interval between two schedule
lines, the card wait one attempt gets, the render pod's own deadline, and the
deadline the run inside the claimer stops at. They are not independent and the
relations are what break when one of them moves alone, so each relation is
asserted here, at the addition, and every template that needs a derived number
reads it from here rather than re-adding it:

  - one attempt = the card wait + the pod-claim window + the render's deadline.
    The window is a term because the claimer holds the placement flock for it
    after its command exits, confirming a gpu-job pod carrying the card appeared;
    the render's deadline is a term because the run waits for the Job it created.
    The deadline itself is the pipeline's published budget, refused below it by
    `forecats.renderDeadlineSeconds` above and not re-added here.
  - the run deadline must hold two attempts and the gap between them, or the run
    is a nightly with no retry, and the retry inside the run is the whole reason
    the schedule is one line a day.
  - the missed-start bound plus the run deadline must fit inside the interval,
    or a run that starts late is still running when the next line is due,
    `concurrencyPolicy: Forbid` skips that line, and a skipped line is a day
    without a panel. Asserted by templates/nightly-cronjob.yaml, which owns the
    policy.
  - the ForecatsPanelNotDrawn threshold must clear a whole interval plus a whole
    run, because that is how long a healthy night is silent. Asserted by
    templates/nightly-alerts.yaml, which owns the threshold.
*/ -}}
{{- define "forecats.nightlyAttemptSeconds" -}}
{{- $cardWait := int (required "nightly.claimer.cardWaitSeconds: the card budget one attempt gets" .Values.nightly.claimer.cardWaitSeconds) -}}
{{- $window := int (required "claim.podClaimWindowSeconds: nix renders this from headEnd.podClaimWindowSeconds in the ai chart, because the router's wake deadline is summed from the same number" .Values.claim.podClaimWindowSeconds) -}}
{{- $render := int (include "forecats.renderDeadlineSeconds" .) -}}
{{- add $cardWait (add $window $render) -}}
{{- end -}}

{{- define "forecats.nightlyRunDeadlineSeconds" -}}
{{- $deadline := int (required "nightly.run.deadlineSeconds: the wall-clock bound on one run, inside which every attempt and every gap between them has to fit" .Values.nightly.run.deadlineSeconds) -}}
{{- $attempt := int (include "forecats.nightlyAttemptSeconds" .) -}}
{{- $gap := int (required "nightly.run.attemptGapSeconds: what the run waits after an attempt that got no card or drew nothing" .Values.nightly.run.attemptGapSeconds) -}}
{{- $twoAttempts := add (mul 2 $attempt) $gap -}}
{{- if lt $deadline $twoAttempts -}}
{{- fail (printf "nightly.run.deadlineSeconds is %d, and one attempt costs %d — the card wait, the pod-claim window and the render's deadline, added in templates/_helpers.tpl. Two attempts and the gap between them need %d, so this deadline admits one try and is therefore a nightly with no retry. The retry lives inside the run because the schedule is one line a day; raise the deadline or lower nightly.claimer.cardWaitSeconds." $deadline $attempt $twoAttempts) -}}
{{- end -}}
{{- $deadline -}}
{{- end -}}

{{- /*
The seconds between two lines of `nightly.schedule`, or a refusal.

The interval is what the alert threshold and the missed-start bound are measured
against, and a fifth number hand-written next to the schedule to state it is a
number nothing checks. Reading it back out of the schedule is only honest for the
shapes this chart can price: one fixed minute of one fixed hour, every day. A
schedule with a step, a list, a range or a day restriction has an interval this
helper does not compute, and the honest answer for it is a render that names the
file — the alternative is a threshold derived from a guess, which is the alert
that fires every morning, or never.
*/ -}}
{{- define "forecats.nightlyScheduleIntervalSeconds" -}}
{{- $schedule := trim (required "nightly.schedule" .Values.nightly.schedule) -}}
{{- $fields := regexFindAll "[^[:space:]]+" $schedule -1 -}}
{{- if ne (len $fields) 5 -}}
{{- fail (printf "nightly.schedule %q is not five whitespace-separated fields, so its interval cannot be read. The alert threshold that watches this schedule is derived from that interval; refusing the render is cheaper than deriving it from a guess." $schedule) -}}
{{- end -}}
{{- $minute := index $fields 0 -}}
{{- $hour := index $fields 1 -}}
{{- if or (not (regexMatch "^[0-9]+$" $minute)) (not (regexMatch "^[0-9]+$" $hour)) (ne (index $fields 2) "*") (ne (index $fields 3) "*") (ne (index $fields 4) "*") -}}
{{- fail (printf "nightly.schedule %q is not one fixed minute of one fixed hour every day. The interval between two lines is 86400 s only for that shape, and the run deadline, the missed-start bound and the ForecatsPanelNotDrawn threshold are all budgeted against a day. A schedule that runs more or less often means re-deriving those three in this helper's own file and in the two templates that call it — not editing the threshold." $schedule) -}}
{{- end -}}
{{- if or (gt (int $minute) 59) (gt (int $hour) 23) -}}
{{- fail (printf "nightly.schedule %q names a minute or an hour outside a day. The CronJob controller would reject the object and no line would ever run, which no alert below can tell from a namespace that was paused." $schedule) -}}
{{- end -}}
86400
{{- end -}}

{{- /*
One volume from the list nix generates from `forecatsStorage.volumes`, by the
attribute name it was declared under. A chart that named a claim here could name
one that binds nothing; a chart that reads the list cannot, and moving a volume
is a change to the declaration and to nothing else.

The mount path is the host path, which is what the pipeline wrapper's exported
FORECATS_MODEL_DIRECTORY / FORECATS_PHOTO_DIRECTORY are built from — so a render
reads the same directory the host fills, in the pod and out of it.
*/ -}}
{{- define "forecats.volumeFor" -}}
{{- $want := .name -}}
{{- $found := dict -}}
{{- range .ctx.Values.persistence.volumes -}}
{{- if eq $want .name -}}
{{- $found = . -}}
{{- end -}}
{{- end -}}
{{- if not $found -}}
{{- fail (printf "persistence.volumes has no volume named %q. That list is generated from forecatsStorage.volumes in nix/services/k3s.nix; a template asking for a volume the declaration does not have is a template that would mount a claim nothing binds." $want) -}}
{{- end -}}
{{- toYaml $found -}}
{{- end -}}

{{- /*
Pod `volumes:` entries for the declared volumes, plus the emptyDir /tmp every
container in this chart needs: the root filesystem is read-only at PodSecurity
`restricted`, and both the shim's flock and Python's bytecode cache want to write.

Both this helper and the next build a list and emit it with `toYaml`. A helper
that concatenates YAML lines by hand has to place every newline itself, and the
failure is a render that dies on "mapping values are not allowed in this
context" three files away from the line that caused it.
*/ -}}
{{- define "forecats.volumes" -}}
{{- $volumes := list -}}
{{- range .Values.persistence.volumes -}}
{{- $volumes = append $volumes (dict "name" (printf "data-%s" .name) "persistentVolumeClaim" (dict "claimName" (required "persistence.volumes[].claimName is generated from forecatsStorage.volumes in nix/services/k3s.nix" .claimName))) -}}
{{- end -}}
{{- $volumes = append $volumes (dict "name" "tmp" "emptyDir" (dict "sizeLimit" "256Mi")) -}}
{{- toYaml $volumes -}}
{{- end -}}

{{- /*
Pod `volumeMounts:` for the named volumes only. Pass (dict "ctx" $ "names"
(list "panels" "weights")), and optionally "readOnly" true to force the mounts
read-only for a pod that must not write even a volume its claim would allow. A
name the declaration does not have fails the render rather than silently mounting
less than the pod needs.
*/ -}}
{{- define "forecats.volumeMounts" -}}
{{- $mounts := list -}}
{{- $mounted := list -}}
{{- range .ctx.Values.persistence.volumes -}}
{{- if has .name $.names -}}
{{- $mounted = append $mounted .name -}}
{{- $readonly := .readOnly -}}
{{- if $.readOnly -}}
{{- $readonly = true -}}
{{- end -}}
{{- $mounts = append $mounts (dict "name" (printf "data-%s" .name) "mountPath" (required "persistence.volumes[].mountPath is the host path forecatsStorage declares, and the path the render reads" .mountPath) "readOnly" $readonly) -}}
{{- end -}}
{{- end -}}
{{- range $.names -}}
{{- if not (has . $mounted) -}}
{{- fail (printf "a forecats pod asks for the volume %q and forecatsStorage.volumes does not declare it." .) -}}
{{- end -}}
{{- end -}}
{{- $mounts = append $mounts (dict "name" "tmp" "mountPath" "/tmp") -}}
{{- toYaml $mounts -}}
{{- end -}}

{{- /*
Where a container's C library looks a zone name up. It is compiled into musl, so
it is a fact about the base image rather than a choice here, and it is the one
path two templates have to agree on: templates/nightly-cronjob.yaml mounts the
store's zone database there and templates/nightly-run-configmap.yaml refuses a
run whose place zone is not a readable file under it. A name the directory does
not hold is answered as UTC with no error, which is why neither side may guess.
*/ -}}
{{- define "forecats.zoneinfoDir" -}}
/usr/share/zoneinfo
{{- end -}}

{{- /*
Where the shim reads a model's pod spec from when the Deployment does not exist.
The flag and the mount are one path in two templates — templates/nightly-cronjob.yaml
mounts the fleet's spec ConfigMap here and templates/nightly-run-configmap.yaml
hands the same string to `swapk8s start --spec-dir` — and the shim's own default is
this same path, so a wake that looked somewhere else answers "no deployment and no
spec" for a model whose spec is mounted two directories away.
*/ -}}
{{- define "forecats.specsDir" -}}
/etc/swapk8s/specs
{{- end -}}

{{- /*
The gateway model the render asks, in one definition. Two templates name it and they
must name the same thing: templates/render-job-configmap.yaml writes it into the
render pod's environment, where the pipeline looks it up by variable, and
templates/nightly-run-configmap.yaml passes it to `swapk8s start --model` under the
job's name. Two `required`s reading the same key would already agree, but a helper
is the one place the name exists, so a wake cannot warm a model no render asks and
leave the one it does ask cold.
*/ -}}
{{- define "forecats.researchModel" -}}
{{- required "nightly.researchModel: the gateway model the render's scene brief and occasion research are asked of, and the model the claim wakes under its own job name" .Values.nightly.researchModel -}}
{{- end -}}

{{- /*
The address a viewer reports a suspected violation of the MiniMax H3 grant to.
It is required by the render and by the pipeline's publish stage, and it is the
one value in this chart that an obligation, rather than a preference, put there.
*/ -}}
{{- define "forecats.reportAddress" -}}
{{- required "report.address: set by services.k3s.forecats.reportAddress, which the grant obliges; the render refuses a publish without it and the viewer refuses to render without it" .Values.report.address -}}
{{- end -}}

{{- /*
The published names the viewer answers, or a refusal.

`viewer.published` is not this chart's to write. nix renders it from
`src/forecats-pipeline/forecats_pipeline/published-artefacts.json`, the same file
the publish step names its own writes with, and this helper renders the whole
vocabulary of the viewer out of it: the whitelist `server.py` matches a request
against, the two names `index.html` fetches before it knows a date, the two lists
that decide what the page does with a variant — `viewer.pictureVariants`, which it
draws, and `viewer.published.device_variants`, which it links — and the two named
variants that say which picture the day is and which is its gallery tile,
`panel_variant` and `tile_variant`. A path the page asks for that the publish step
does not write is therefore not a bug this chart can introduce — it has no other
source for a name — which is why there is no checker for the agreement and a great
deal of refusal here.

What is refused is what a name could otherwise be: a path (`../`, a slash), a
dot-prefixed name (nothing the publish step finishes writing is named that way,
and the readiness probe `server.py` resolves a dot-prefixed name inside the
published directory on the strength of that), a variant with no date in it (one
file the next day overwrote), a fixed name with a date in it (the page fetches it
before it knows a date), two artefacts answering one path, or a private name that
walked into the served list. The last of those is the boundary the tailnet-only
decision rests on: the provenance sidecar carries the reference photo paths, the
weight paths and the report address, and it is served to nobody.

A scratch name is not on that list because no list of names could hold one: the
publish step stages every artefact under the published name, some characters
nobody predicted, and a `.tmp` suffix, and renames it onto the published name once
the write is whole. What keeps that file — and the `render-` scratch a refused
rendition keeps — unserved is the anchor at both ends of every pattern below,
which admits one finished published name; this list decides that a name is served
at all, the anchor decides that a name beside one is not.

The two classification lists are refused unless between them they split the
published variants exactly. A name in both is a dither drawn as a picture, where
the clean render it was dithered from is the one the wall has; a name in neither
is a served file the page would have to guess a place for. `index.html` makes an
`<img>` only for a name it was handed as a picture, so this split is what keeps a
dither off the wall — and what a green render does not claim is that the gallery
index names no variant outside it, which is the publish step's file to say. The
render refuses the drawn list at both of its ends too, because the page reads a
position out of each: its head must be the variant named `panel_variant`, its tail
the one named `tile_variant`. Run the render once with a device variant moved into
the drawn list: it fails, and names the name:

    helm template forecats k8s/apps/forecats -f k8s/apps/forecats/values.yaml \
      -f <(nix eval --raw .#nixosConfigurations.mjolnir.config.services.k3s.appChartValues.forecats) \
      --set 'viewer.published.device_variants[0]=banner'
*/ -}}
{{- define "forecats.publishedArtefacts" -}}
{{- $published := required "viewer.published: set by services.k3s.appChartValues.forecats in nix/services/k3s.nix, which reads src/forecats-pipeline/forecats_pipeline/published-artefacts.json — the names the publish step writes and the names the page fetches are that one file, and a copy of it here is the drift this excludes" .Values.viewer.published -}}
{{- $variants := required "viewer.published.variants: the public variant names and the files each is written under. Every one of them is served; the two lists below are what decides whether the page draws it or links it, and neither of them is this chart's to invent" $published.variants -}}
{{- $deviceVariants := required "viewer.published.device_variants: the variants the publish step writes for a piece of hardware rather than for a reader — DEVICE_VARIANTS in publish_stage.py, carried in the file nix reads because the chart imports no Python. The page links these names and never draws them" $published.device_variants -}}
{{- $pictureVariants := required "viewer.pictureVariants: the variants the page draws, in the order they are worth seeing, in k8s/apps/forecats/values.yaml. Which of them are device files is the publish step's list, not this one" .Values.viewer.pictureVariants -}}
{{- range $variant := $deviceVariants -}}
{{- if not (hasKey $variants $variant) -}}
{{- fail (printf "viewer.published.device_variants names %q and viewer.published.variants has no such variant: the page would link a file the whitelist refuses, and a variant renamed on one side of published-artefacts.json is a variant nothing classifies" $variant) -}}
{{- end -}}
{{- end -}}
{{- range $variant := $pictureVariants -}}
{{- if not (hasKey $variants $variant) -}}
{{- fail (printf "viewer.pictureVariants names %q and viewer.published.variants has no such variant: the page would tell every day that it holds no %q, because nothing publishes one under that name" $variant $variant) -}}
{{- end -}}
{{- if has $variant $deviceVariants -}}
{{- fail (printf "viewer.pictureVariants draws %q and viewer.published.device_variants says it is a device file: a browser would be shown the dither the hardware is fed, which is a worse picture of the same art than the clean render it was dithered from. Take %q out of one of the two lists" $variant $variant) -}}
{{- end -}}
{{- end -}}
{{- /*
Pinning the head is what makes the page's reverse walk for a tile total without a
check of its own: the gallery index lists the days whose panel file is on the volume,
not the renditions that survived the nightly, so the rendition the walk falls back to
is one every listed day holds, and a day whose smaller renditions were refused still
gets a tile. What a green render does not claim is that the names in between run from
the bigger to the smaller, which no manifest can measure.
*/ -}}
{{- $panelVariant := required "viewer.published.panel_variant: which variant is the day's own picture — PANEL_VARIANT in publish_stage.py reads the same field of the same file, and the page draws this variant above the day's name" $published.panel_variant -}}
{{- $tileVariant := required "viewer.published.tile_variant: which variant is the gallery tile — THUMB_VARIANT in publish_stage.py reads the same field of the same file, and `_write_thumb` cuts the tile from the panel's bytes to be it" $published.tile_variant -}}
{{- range $named := list (dict "what" "viewer.published.panel_variant" "variant" $panelVariant) (dict "what" "viewer.published.tile_variant" "variant" $tileVariant) -}}
{{- if not (hasKey $variants $named.variant) -}}
{{- fail (printf "%s names %q and viewer.published.variants has no such variant: the publish step writes no file a page could fetch for it, and published-artefacts.json has named a variant in one field and dropped the key it names in the other" $named.what $named.variant) -}}
{{- end -}}
{{- end -}}
{{- $head := default "nothing" (first $pictureVariants) -}}
{{- if ne $head $panelVariant -}}
{{- fail (printf "viewer.pictureVariants heads with %q and the day's own panel is the variant named by viewer.published.panel_variant, %q: the page draws the first name above the day's name and walks the list in reverse for the gallery tile, so a list headed by anything else draws the day's own picture in the list beside it and ends the tile walk at a rendition a day may not hold. Head viewer.pictureVariants in k8s/apps/forecats/values.yaml with %s" $head $panelVariant $panelVariant) -}}
{{- end -}}
{{- $tail := default "nothing" (last $pictureVariants) -}}
{{- if ne $tail $tileVariant -}}
{{- fail (printf "viewer.pictureVariants ends with %q and the gallery tile is the variant named by viewer.published.tile_variant, %q: the page takes the tile as the last name a day holds, and %q is the file the publish step cuts from the panel to be that tile, so a list ending with anything else hangs a bigger picture on the wall and never shows the tile that was cut for it. Put %s last in k8s/apps/forecats/values.yaml, or change the rendition the publish step cuts the tile from" $tail $tileVariant $tileVariant $tileVariant) -}}
{{- end -}}
{{- range $variant := keys $variants | sortAlpha -}}
{{- if and (not (has $variant $pictureVariants)) (not (has $variant $deviceVariants)) -}}
{{- fail (printf "viewer.published.variants serves %q and neither list classifies it: viewer.pictureVariants in k8s/apps/forecats/values.yaml is where a variant is drawn, viewer.published.device_variants in published-artefacts.json is where one is linked, and a served name in neither is a name the page would have to guess a place for" $variant) -}}
{{- end -}}
{{- end -}}
{{- $items := list
      (dict "what" "viewer.published.manifest" "name" $published.manifest "dated" false)
      (dict "what" "viewer.published.freshness" "name" $published.freshness "dated" false)
      (dict "what" "viewer.published.prompt" "name" $published.prompt "dated" true) -}}
{{- range $variant, $name := $variants -}}
{{- $items = append $items (dict "what" (printf "viewer.published.variants.%s" $variant) "name" $name "dated" true) -}}
{{- end -}}
{{- $served := list -}}
{{- $seen := dict -}}
{{- range $item := $items -}}
{{- $name := include "forecats.publishedArtefactName" $item -}}
{{- if hasKey $seen $name -}}
{{- fail (printf "%s is %q, which another published name already is; one request would answer two artefacts and one of them would be the one nobody meant" $item.what $name) -}}
{{- end -}}
{{- $_ := set $seen $name true -}}
{{- $served = append $served (dict "name" $name "pattern" (include "forecats.publishedArtefactPattern" $item) "contentType" (include "forecats.publishedArtefactType" $name)) -}}
{{- end -}}
{{- $private := required "viewer.published.private: the names the publish step writes and the viewer never serves — the provenance sidecar among them, which carries the reference photo paths, the weight paths and the report address" $published.private -}}
{{- /* The two private keys must name distinct templates: both writers stage onto their published names and rename over them, so one name shared by both is a provenance sidecar the hourly refresh overwrites with a weather record, with nothing failing. */ -}}
{{- $provenanceName := required "viewer.published.provenance: the nightly provenance sidecar's name, which the chart's private list must carry so the viewer never serves it" $published.provenance -}}
{{- $weatherRecordName := required "viewer.published.weather_record: the hourly weather record's name, which the chart's private list must carry so the viewer never serves it" $published.weather_record -}}
{{- if eq $provenanceName $weatherRecordName -}}
{{- fail (printf "viewer.published.provenance and viewer.published.weather_record both name %q: the two private writers stage onto that one path, so an hourly refresh would replace the nightly provenance sidecar with its weather record and destroy the provenance document with nothing failing anywhere. Give the two keys distinct names" $provenanceName) -}}
{{- end -}}
{{- $privateNames := list -}}
{{- $privateSeen := dict -}}
{{- range $entry := $private -}}
{{- $name := include "forecats.publishedArtefactName" (dict "what" "viewer.published.private" "name" $entry "dated" true) -}}
{{- if hasKey $seen $name -}}
{{- fail (printf "viewer.published.private names %q and the same name is in the served list; the private artefacts are the ones the panel's privacy argument says are not published, and a whitelist that answers one is not a boundary" $name) -}}
{{- end -}}
{{- if hasKey $privateSeen $name -}}
{{- fail (printf "viewer.published.private names %q twice: the private list is read as a set of distinct names, and an entry entered twice is a malformed list, refused here rather than read through. What a duplicate proves is the malformed list and nothing more — two private writers staging onto one path is provenance against weather_record, the collision the check above refuses — so the fix is to remove the duplicate entry" $name) -}}
{{- end -}}
{{- $_ := set $privateSeen $name true -}}
{{- $privateNames = append $privateNames $name -}}
{{- end -}}
{{- dict "manifest" $published.manifest "freshness" $published.freshness "variants" $variants "served" $served "pictureVariants" $pictureVariants "deviceVariants" $deviceVariants "panelVariant" $panelVariant "tileVariant" $tileVariant "private" $privateNames | toYaml -}}
{{- end -}}

{{- /*
One published name, checked for the shape a name has to keep for the server to be
able to serve it safely, and returned unchanged.
*/ -}}
{{- define "forecats.publishedArtefactName" -}}
{{- $name := required (printf "%s: the publish step writes no file under this name, so there is nothing for the page to fetch" .what) .name -}}
{{- if not (regexMatch "^[A-Za-z0-9._-]+$" (replace "{date}" "0" $name)) -}}
{{- fail (printf "%s is %q: a published name is letters, digits, dots, dashes and underscores around the one variable {date}. A name carrying a slash is a path, and this server resolves names inside the published directory and nothing else." .what $name) -}}
{{- end -}}
{{- if or (hasPrefix "." $name) (contains ".." $name) -}}
{{- fail (printf "%s is %q: a published name never begins with a dot. The publish step stages under a `.tmp` suffix and never a dot prefix, and the readiness probe `server.py` resolves a dot-prefixed name inside the published directory precisely because nothing served begins that way." .what $name) -}}
{{- end -}}
{{- if and .dated (not (contains "{date}" $name)) -}}
{{- fail (printf "%s is %q and carries no {date}: a published artefact named for no day is one file every nightly overwrites, and a gallery in which every date is the same picture." .what $name) -}}
{{- end -}}
{{- if and (not .dated) (contains "{date}" $name) -}}
{{- fail (printf "%s is %q and carries {date}: the page fetches this name before it knows a date, because it is the artefact that tells the page what dates there are." .what $name) -}}
{{- end -}}
{{- $name -}}
{{- end -}}

{{- /*
The name as the server matches it: anchored, escaped, and with the date left as
the one open variable. Escaped before the date is substituted, so the only
metacharacters in the result are the ones the date pattern brings with it — the
same order `artefact_pattern` in the publish step uses, because a whitelist that
matched something other than what the publish step wrote would be a whitelist
that serves a file no page links.
*/ -}}
{{- define "forecats.publishedArtefactPattern" -}}
{{- $name := include "forecats.publishedArtefactName" . -}}
{{- $pattern := replace "." "\\." $name -}}
{{- printf "\\A/%s\\Z" (replace "{date}" "[0-9]{4}-[0-9]{2}-[0-9]{2}" $pattern) -}}
{{- end -}}

{{- /*
The content type a published name is served as, from its suffix. A name with no
suffix the viewer knows is refused rather than guessed at: a panel served as
`text/plain` is a broken picture and a prompt served as `image/png` is a broken
prompt, and neither says what it was served as.
*/ -}}
{{- define "forecats.publishedArtefactType" -}}
{{- if hasSuffix ".png" . -}}
image/png
{{- else if hasSuffix ".json" . -}}
application/json
{{- else -}}
{{- fail (printf "%q is a published name with no suffix this viewer knows a content type for; the server answers a published name as the type its suffix names and nothing else" .) -}}
{{- end -}}
{{- end -}}

{{- /*
PodSecurity `restricted` at container level, for every container in this chart.

k3s v1.35.8+k3s1 drops `readOnlyRootFilesystem` from the POD-level
securityContext as an unknown field — and `kubectl patch` strips it silently — so
setting it once above the containers would leave every container with a writable
root and no error anywhere. It is repeated per container because that is the only
level the API keeps it at.
*/ -}}
{{- define "forecats.containerSecurityContext" -}}
allowPrivilegeEscalation: false
readOnlyRootFilesystem: true
capabilities:
  drop: ["ALL"]
{{- end -}}

{{- /*
The ids every pod in this chart runs as, and the pod securityContext around them.

The uid is not this chart's to choose. The panels volume is a bind mount of a host
directory nix creates 0770 owned by `forecatsStorage.uid`, and a pod that is
neither that uid nor that group reaches it as "other", which has no bits: every
read of the mount answers EACCES, and no event, condition or log line says so. The
viewer keeps serving the page it mounts from its ConfigMap, so it is Ready through
a panel that cannot be read, and the nightly's dedup test answers "not published"
forever.

So the relationship is asserted here rather than trusted: every declared volume
must be reachable by the uid and group below, as its owner, as its group, or
because the declaration made it readable by everyone. The modes that declaration
produces give the group the owner's bits, so reaching a volume as its group is also
reaching it for writing. A volume declared under a third owner fails the render,
and the failure names the file that owns the id.
*/ -}}
{{- define "forecats.podSecurityContext" -}}
{{- $uid := int (required "pod.uid: set by forecatsStorage in nix/services/k3s.nix, which also owns the host directory the writable volume is a bind mount of" .Values.pod.uid) -}}
{{- $gid := int (required "pod.gid: set by forecatsStorage in nix/services/k3s.nix, which also owns the host directory the writable volume is a bind mount of" .Values.pod.gid) -}}
{{- range .Values.persistence.volumes -}}
{{- $ownerUid := int (required "persistence.volumes[].ownerUid is generated from forecatsStorage in nix/services/k3s.nix, beside the tmpfiles rule that creates the host directory with that owner" .ownerUid) -}}
{{- $ownerGid := int (required "persistence.volumes[].ownerGid is generated from forecatsStorage in nix/services/k3s.nix, beside the tmpfiles rule that creates the host directory with that group" .ownerGid) -}}
{{- if not (has .readableByAll (list true false)) -}}
{{- fail "persistence.volumes[].readableByAll is generated from the mode forecatsStorage's host directory is created with, and it is what lets a pod that is neither the owner nor the group read the volume. It is missing, so the render cannot tell whether the uid below reaches this volume." -}}
{{- end -}}
{{- $reaches := or (eq $uid $ownerUid) (or (eq $gid $ownerGid) .readableByAll) -}}
{{- if not $reaches -}}
{{- fail (printf "the pods of this chart run as uid %d group %d, and the volume %q is a bind mount of a host directory that is %s owned by %d:%d, which gives neither. A local PV passes the host's modes into the pod unchanged, so every read of the mount answers EACCES with nothing on any object to say so. Move the uid in forecatsStorage in nix/services/k3s.nix, or the mode the same declaration creates the host directory with." $uid $gid .name (default "?" .mode) $ownerUid $ownerGid) -}}
{{- end -}}
{{- end -}}
runAsUser: {{ $uid }}
runAsGroup: {{ $gid }}
runAsNonRoot: true
seccompProfile:
  type: RuntimeDefault
{{- end -}}
