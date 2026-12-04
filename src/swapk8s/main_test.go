package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log"
	"maps"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"syscall"
	"testing"
	"time"
)

// The invariant that keeps `kubectl apply` from killing a serving model: the
// update body must never carry .spec.replicas, because the shim owns that field
// and the chart re-applies on every activation.
func TestNormalizeSpecKeepsReplicasOutOfTheUpdate(t *testing.T) {
	in := []byte(`{
	  "apiVersion":"apps/v1","kind":"Deployment",
	  "metadata":{"name":"swift-qwen3-8-27b-g0","namespace":"default",
	    "resourceVersion":"1234","uid":"dead","creationTimestamp":"2026-01-01T00:00:00Z",
	    "labels":{"app":"ai","ai.mestruble.dev/gpu-pool":"0,1","ai.mestruble.dev/gpu-mode":"any","ai.mestruble.dev/reclaim-cost-seconds":"270"}},
	  "spec":{"replicas":7,"template":{"spec":{"containers":[{"name":"llama-server",
	    "env":[{"name":"NVIDIA_VISIBLE_DEVICES","value":"0,1"}]}]}}},
	  "status":{"readyReplicas":1}
	}`)
	_, patch, err := normalizeSpec("default", "swift-qwen3-8-27b-g0", "1", in)
	if err != nil {
		t.Fatalf("normalizeSpec: %v", err)
	}

	var patchObj map[string]any
	if err := json.Unmarshal(patch, &patchObj); err != nil {
		t.Fatal(err)
	}
	if spec, _ := patchObj["spec"].(map[string]any); spec["replicas"] != nil {
		t.Errorf("update body carries replicas: %v", spec["replicas"])
	}
	if patchObj["status"] != nil {
		t.Error("update body carries status")
	}
	if meta, _ := patchObj["metadata"].(map[string]any); meta["resourceVersion"] != nil || meta["uid"] != nil {
		t.Error("update body carries server-set fields")
	}
	meta, _ := patchObj["metadata"].(map[string]any)
	labels, _ := meta["labels"].(map[string]any)
	if labels[managedLabel] != managedBy || labels[modelLabel] != "swift-qwen3-8-27b-g0" {
		t.Errorf("ownership labels not injected: %v", labels)
	}
	if labels["app"] != "ai" {
		t.Error("chart labels were dropped")
	}
	// the transport labels must be consumed, not applied: "0,1" is an invalid
	// label value (commas are rejected), so carrying them is a 422
	if _, ok := labels[gpuPoolLabel]; ok {
		t.Errorf("pool label reached the API: %v", labels[gpuPoolLabel])
	}
	if _, ok := labels[gpuModeLabel]; ok {
		t.Errorf("mode label reached the API: %v", labels[gpuModeLabel])
	}
	// placement: the pool in the spec must be narrowed to the chosen card, in
	// BOTH bodies - a pod created with "0,1" for a one-card model takes both
	// cards while claiming one.
	for i, body := range [][]byte{patch, mustCreateBody(t, "default", "swift-qwen3-8-27b-g0", "1", in)} {
		var obj map[string]any
		if err := json.Unmarshal(body, &obj); err != nil {
			t.Fatal(err)
		}
		env := envOf(obj)
		if got := env[gpuEnv]; got != "1" {
			t.Errorf("body %d: %s = %q, want the chosen card 1", i, gpuEnv, got)
		}
		if i == 0 { // the patch body: replicas must be absent, not resized
			if spec, _ := obj["spec"].(map[string]any); spec["replicas"] != nil {
				t.Errorf("update body carries replicas: %v", spec["replicas"])
			}
		} else { // the create body: it must start the model
			if spec, _ := obj["spec"].(map[string]any); spec["replicas"] != float64(1) {
				t.Errorf("create body should start the model at 1, got %v", spec["replicas"])
			}
			// and still be a whole object, or POST rejects it
			if obj["apiVersion"] != "apps/v1" || obj["kind"] != "Deployment" {
				t.Error("create body lost apiVersion/kind")
			}
		}
	}
}

func envOf(obj map[string]any) map[string]string {
	out := map[string]string{}
	// map[string]any has no dig; walk it explicitly
	spec, _ := obj["spec"].(map[string]any)
	tmpl, _ := spec["template"].(map[string]any)
	pspec, _ := tmpl["spec"].(map[string]any)
	cs, _ := pspec["containers"].([]any)
	if len(cs) == 0 {
		return out
	}
	c0, _ := cs[0].(map[string]any)
	env, _ := c0["env"].([]any)
	for _, e := range env {
		em, ok := e.(map[string]any)
		if !ok {
			continue
		}
		n, _ := em["name"].(string)
		v, _ := em["value"].(string)
		out[n] = v
	}
	return out
}

func mustCreateBody(t *testing.T, ns, name, gpu string, in []byte) []byte {
	t.Helper()
	create, _, err := normalizeSpec(ns, name, gpu, in)
	if err != nil {
		t.Fatalf("normalizeSpec create: %v", err)
	}
	return create
}

// A spec mounted under the wrong name would put one model in another model's
// place, which is the kind of failure that looks like a haunted cluster.
func TestNormalizeSpecRefusesNameMismatch(t *testing.T) {
	in := []byte(`{"apiVersion":"apps/v1","kind":"Deployment","metadata":{"name":"gemma-4-26b-g0"},"spec":{"template":{}}}`)
	_, _, err := normalizeSpec("default", "swift-qwen3-8-27b-g0", "1", in)
	if err == nil || !strings.Contains(err.Error(), "is mounted for") {
		t.Fatalf("want a mount-mismatch refusal, got %v", err)
	}
}

func TestNormalizeSpecRejectsGarbage(t *testing.T) {
	for _, bad := range []string{"", "not json", `{"metadata":{}}`, `{"metadata":{"name":"m"}}`} {
		if _, _, err := normalizeSpec("default", "m", "1", []byte(bad)); err == nil {
			t.Errorf("expected an error for %q", bad)
		}
	}
}

// A spec whose pool never got narrowed must be refused: a pod created with the
// pool pinned takes every card in it while claiming one.
func TestNormalizeSpecRefusesUnresolvedPlacement(t *testing.T) {
	in := []byte(`{"apiVersion":"apps/v1","kind":"Deployment",
	  "metadata":{"name":"m","labels":{}},
	  "spec":{"template":{"spec":{"containers":[{"name":"m","env":[{"name":"NVIDIA_VISIBLE_DEVICES","value":"0,1"}]}]}}}}`)
	if _, _, err := normalizeSpec("default", "m", "", in); err == nil {
		t.Fatal("empty placement must be refused, not created with the pool")
	}
}

// And a spec with no NVIDIA_VISIBLE_DEVICES at all is refused rather than
// scheduled onto whatever the runtime's default visibility is.
func TestNormalizeSpecRefusesSpecWithoutCardEnv(t *testing.T) {
	in := []byte(`{"apiVersion":"apps/v1","kind":"Deployment",
	  "metadata":{"name":"m","labels":{}},
	  "spec":{"template":{"spec":{"containers":[{"name":"m","env":[]}]}}}}`)
	if _, _, err := normalizeSpec("default", "m", "1", in); err == nil {
		t.Fatal("a spec without the card env must be refused")
	}
}

// summonableSpec is the chart-rendered spec of a summonable model: the POOL in the
// labels and in NVIDIA_VISIBLE_DEVICES, and the reclaim cost this host measured -
// or no cost at all when `cost` is empty, which is what an un-priced model renders.
func summonableSpec(t *testing.T, name, cost string) []byte {
	t.Helper()
	pricing := ""
	if cost != "" {
		pricing = fmt.Sprintf("%q:%q,", reclaimCostLabel, cost)
	}
	return []byte(fmt.Sprintf(`{"apiVersion":"apps/v1","kind":"Deployment","metadata":{"name":%q,`+
		`"labels":{%q:%q,%q:"any",%s"app":"ai"}},`+
		`"spec":{"template":{"spec":{"containers":[{"name":"llama-server",`+
		`"env":[{"name":%q,"value":"0,1"}]}]}}}}`, name, gpuPoolLabel, "0,1", gpuModeLabel, pricing, gpuEnv))
}

func bodyLabels(t *testing.T, body []byte) map[string]any {
	t.Helper()
	var obj struct {
		Metadata struct {
			Labels map[string]any `json:"labels"`
		} `json:"metadata"`
	}
	if err := json.Unmarshal(body, &obj); err != nil {
		t.Fatalf("body is not a Deployment: %s", err)
	}
	return obj.Metadata.Labels
}

// The reclaim cost is not a label this binary consumes and discards: the eviction
// ranks a card by the label on the Deployment its delete is about to touch, so a
// Deployment the shim re-created has to carry the figure the spec states. Stripping
// it left every model that had ever been evicted unmeasured for good.
func TestNormalizeSpecCarriesTheReclaimCostOntoBothBodies(t *testing.T) {
	in := summonableSpec(t, "gemma-4-26b-a4b", "110")
	create, patch, err := normalizeSpec("default", "gemma-4-26b-a4b", "0", in)
	if err != nil {
		t.Fatalf("normalizeSpec: %v", err)
	}

	for i, body := range [][]byte{create, patch} {
		if got := bodyLabels(t, body)[reclaimCostLabel]; got != "110" {
			t.Errorf("body %d carries %v under the reclaim-cost label, want the spec's 110", i, got)
		}
	}
}

// A spec that stopped stating a cost takes the label off the live object too, and a
// merge patch removes a key only by naming it null: a figure left behind would rank
// a model this host un-priced as a measured one. A create names no such key - a null
// label is not a label.
func TestNormalizeSpecUnsetsAReclaimCostTheSpecNoLongerStates(t *testing.T) {
	in := summonableSpec(t, "qwen3-6-35b-iq4xs", "")
	create, patch, err := normalizeSpec("default", "qwen3-6-35b-iq4xs", "0", in)
	if err != nil {
		t.Fatalf("normalizeSpec: %v", err)
	}

	stated, named := bodyLabels(t, patch)[reclaimCostLabel]
	if !named || stated != nil {
		t.Errorf("the update body leaves %v under the reclaim-cost label; it must name the key null so the live object drops a stale figure", stated)
	}
	if _, named := bodyLabels(t, create)[reclaimCostLabel]; named {
		t.Error("the create body names a reclaim cost the spec never stated")
	}
}

// The busy-card rules: existence claims (not readiness), only a card-owning
// component claims at all, finished pods release, a terminating card owner holds
// its card until the pod is gone, spanning pods claim every card in their pool,
// empty values claim nothing. Every one of these rules exists because its
// opposite crashloops a pod onto a busy card, or holds a card for a pod that
// will never run again.
func TestCardsFromPods(t *testing.T) {
	cases := []struct {
		name string
		in   string
		want []string
	}{
		{"a running model pod claims its card", pods(model(sref("1"))), []string{"1"}},
		{"a terminating model pod keeps its card until it is gone", pods(podSpec{component: componentModel, env: sref("1"), deleting: true}), []string{"1"}},
		{"a spanning model pod claims every card in its pool", pods(model(sref("0,1"))), []string{"0", "1"}},
		{"an empty value claims nothing", pods(model(sref(""))), []string{}},
		{"two pods claim their own cards", pods(model(sref("0")), model(sref("1"))), []string{"0", "1"}},
		{"a finished model pod releases its card", pods(podSpec{component: componentModel, env: sref("1"), phase: "Failed"}), []string{}},

		// A pod that owns no card is invisible to placement: the head-end pod and
		// every log pod share the namespace with the models.
		{"a pod of another component claims nothing", pods(podSpec{component: "head-end", env: sref("0")}), []string{}},
		{"a pod with no component label claims nothing", pods(podSpec{env: sref("0")}), []string{}},

		// gpu-job: a pod that holds a card and is not a model. It carries only
		// component=gpu-job, which is the point of the category — component=model
		// is what puts a pod in the llama-swap roster, the model dashboards and the
		// ai_model_* metrics.
		{"a gpu-job pod claims its card without being a model", pods(gpuJob(sref("1"))), []string{"1"}},
		{"a gpu-job pod claims every card in its pool", pods(gpuJob(sref("0,1"))), []string{"0", "1"}},
		{"a gpu-job pod that declares only the pool label claims it", pods(podSpec{component: componentGpuJob, pool: "0,1"}), []string{"0", "1"}},
		{"a gpu-job pod narrowed to one card is not charged for its pool", pods(podSpec{component: componentGpuJob, pool: "0,1", env: sref("1")}), []string{"1"}},
		{"a terminating gpu-job pod keeps its card until it is gone", pods(podSpec{component: componentGpuJob, env: sref("1"), deleting: true}), []string{"1"}},
		{"a failed gpu-job pod releases its card", pods(podSpec{component: componentGpuJob, env: sref("1"), phase: "Failed"}), []string{}},
		{"a succeeded gpu-job pod releases its card", pods(podSpec{component: componentGpuJob, env: sref("1"), phase: "Succeeded"}), []string{}},
		// Unknown is a node that stopped reporting, not a pod that finished; the
		// container there may still hold its card.
		{"a gpu-job pod on a silent node keeps its card", pods(podSpec{component: componentGpuJob, env: sref("1"), phase: "Unknown"}), []string{"1"}},
		{"a gpu-job and a model claim their own cards", pods(gpuJob(sref("0")), model(sref("1"))), []string{"0", "1"}},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			got, err := cardsFromPods([]byte(tc.in))
			if err != nil {
				t.Fatal(err)
			}
			if len(got) != len(tc.want) {
				t.Fatalf("busy = %v, want %v", got, tc.want)
			}
			for _, c := range tc.want {
				if !got[c] {
					t.Errorf("card %s not busy in %v", c, got)
				}
			}
		})
	}
}

// podSpec builds a pod for the scan tests; every field left zero is a field the
// API did not send, so a case states only what its scenario is about.
type podSpec struct {
	component string  // app.kubernetes.io/component
	model     string  // app label and pod name: what names the model holding a card
	pool      string  // ai.mestruble.dev/gpu-pool label
	ns        string  // metadata.namespace; "" omits the field
	env       *string // NVIDIA_VISIBLE_DEVICES; nil omits the variable entirely
	phase     string  // status.phase; "" omits the field, which is a pod that has not finished
	deleting  bool
}

// in sets the namespace a pod's JSON reports. An eviction writes its delete to the
// namespace the pod named, so a scenario about taking a card from the fleet has to
// say where the fleet is.
func (s podSpec) in(ns string) podSpec { s.ns = ns; return s }

func model(gpu *string) podSpec  { return podSpec{component: componentModel, env: gpu} }
func gpuJob(gpu *string) podSpec { return podSpec{component: componentGpuJob, env: gpu} }

// loaded is a model pod holding a card, named the way the chart names one: the
// model ID is both its app label and its Deployment's selector, and it is what an
// eviction reads to name the model whose card it is taking - and the name of the
// Deployment it deletes. The fleet lives in `default` in every scenario here, which
// is what makes a claim running in its own namespace a different namespace.
func loaded(id, gpu string) podSpec {
	card := gpu
	return podSpec{component: componentModel, model: id, ns: "default", env: &card}
}

func sref(s string) *string { return &s }

// json renders the pod as the API returns it, so the rules are tested against
// the JSON a cluster sends rather than against a struct the test invented.
func (s podSpec) json() string {
	var labels []string
	if s.component != "" {
		labels = append(labels, fmt.Sprintf("%q:%q", componentLabel, s.component))
	}
	if s.model != "" {
		labels = append(labels, fmt.Sprintf("%q:%q", appNameLabel, s.model))
	}
	if s.pool != "" {
		labels = append(labels, fmt.Sprintf("%q:%q", gpuPoolLabel, s.pool))
	}
	dt := "null"
	if s.deleting {
		dt = `"2026-10-12T00:00:00Z"`
	}
	env := ""
	if s.env != nil {
		env = fmt.Sprintf(`"env":[{"name":%q,"value":%q}]`, gpuEnv, *s.env)
	}
	phase := ""
	if s.phase != "" {
		phase = fmt.Sprintf(`"phase":%q`, s.phase)
	}
	name := "p"
	if s.model != "" {
		name = s.model + "-pod"
	}
	ns := ""
	if s.ns != "" {
		ns = fmt.Sprintf(`"namespace":%q,`, s.ns)
	}
	return fmt.Sprintf(`{"metadata":{%s"name":%q,"labels":{%s},"deletionTimestamp":%s},`+
		`"spec":{"containers":[{%s}]},"status":{%s}}`, ns, name, strings.Join(labels, ","), dt, env, phase)
}

func pods(specs ...podSpec) string {
	items := make([]string, 0, len(specs))
	for _, s := range specs {
		items = append(items, s.json())
	}
	return `{"items":[` + strings.Join(items, ",") + `]}`
}

// ---- the busy-card query ---------------------------------------------------

// testClient points a client at a test server: what the scan sends is only
// observable at the HTTP boundary, and that query is the half of the busy-card
// scan no pod list can stand in for.
func testClient(srv *httptest.Server) *client { return &client{base: srv.URL, hc: srv.Client()} }

// The selector is pinned as the value the API receives, decoded from the request
// the scan really makes. An equality form, a dropped member, a missing space or a
// label constant rename that did not reach this line is a query the API accepts
// and answers with an empty list; an empty list is not an error, it is zero busy
// cards, a card handed to a second job, and a suite that stayed green.
func TestBusyCardsSendsTheCardOwnerSelector(t *testing.T) {
	var selector string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		selector = r.URL.Query().Get("labelSelector")
		fmt.Fprint(w, pods())
	}))
	defer srv.Close()

	if _, err := testClient(srv).busyCards(context.Background(), []string{"ai"}); err != nil {
		t.Fatalf("busyCards: %v", err)
	}
	const want = "app.kubernetes.io/component in (model,gpu-job)"
	if selector != want {
		t.Errorf("labelSelector = %q, want %q", selector, want)
	}
}

// The members are cardOwnerComponents, not a second list that happens to match it
// today: a third kind of card holder added to that list and not to the selector is
// a pod placement never sees, which is the bug component=gpu-job was added for.
func TestBusyCardSelectorMembersAreCardOwnerComponents(t *testing.T) {
	selector := busyCardSelector()
	_, members, set := strings.Cut(selector, " in (")
	if !set || !strings.HasSuffix(members, ")") {
		t.Fatalf("selector %q is not the set form the card owners go into", selector)
	}
	got := strings.Split(strings.TrimSuffix(members, ")"), ",")
	if !slices.Equal(got, cardOwnerComponents) {
		t.Errorf("selector selects %v; cardOwnerComponents is %v", got, cardOwnerComponents)
	}
}

// A scan the API refused arrives with no pods in it, exactly like a namespace in
// which nothing holds a card. Read as the second, the first hands out a card a
// running pod owns, so the distinction the caller has to be able to make is the
// error.
func TestBusyCardsSeparatesAnEmptyListFromAFailedScan(t *testing.T) {
	rejected := `{"kind":"Status","status":"Failure","message":"the label selector is invalid"}`
	cases := []struct {
		name    string
		status  int
		body    string
		wantErr bool
	}{
		{"an empty list is a scan that found nothing", http.StatusOK, pods(), false},
		{"a rejected selector is a failure", http.StatusBadRequest, rejected, true},
		{"a scan the ServiceAccount is not allowed to make is a failure", http.StatusForbidden, rejected, true},
		{"a body that is not a pod list is a failure", http.StatusOK, `{"items":[`, true},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
				w.WriteHeader(tc.status)
				fmt.Fprint(w, tc.body)
			}))
			defer srv.Close()

			busy, err := testClient(srv).busyCards(context.Background(), []string{"ai"})
			if !tc.wantErr {
				if err != nil {
					t.Fatalf("a namespace with no card holders must scan clean, got %v", err)
				}
				if len(busy) != 0 {
					t.Errorf("busy = %v, want no card held", busy)
				}
				return
			}
			if err == nil {
				t.Fatalf("a scan that failed returned busy=%v and no error; the caller reads that as every card free", busy)
			}
		})
	}
}

// And the error is what a placement does with: a claim whose scan failed must not
// reach the command that starts the pod, and the API's answer has to survive to
// whoever reads the failure.
func TestClaimRefusesWhenTheBusyScanFails(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(http.StatusBadRequest)
		fmt.Fprint(w, `{"kind":"Status","status":"Failure","message":"the label selector is invalid"}`)
	}))
	defer srv.Close()

	claimed := false
	card, err := claimJob(t, t.TempDir()+"/cards.lock", testClient(srv).scanCards([]string{"ai"}), "1", "any",
		func(string) error { claimed = true; return nil })
	if err == nil {
		t.Fatalf("a claim whose scan failed reported card %q", card)
	}
	if claimed {
		t.Error("a claim whose scan failed handed the card to the command it runs")
	}
	if !strings.Contains(err.Error(), "400") {
		t.Errorf("err = %v; want the API's answer, which is the diagnosis", err)
	}
}

// A card held by a gpu-job refuses a wake exactly as a card held by a model
// does: chooseCard reads the busy set and cannot tell which kind of pod put the
// card in it. Both busy sets below come from cardsFromPods, so the chain from
// scan to decision is covered without a cluster; wake() wraps the decision in
// the flock and the card-wait loop, so a refusal here is a wait there.
func TestChooseCardRefusesCardsHeldByGpuJobs(t *testing.T) {
	busy := func(spec podSpec) map[string]bool {
		t.Helper()
		got, err := cardsFromPods([]byte(pods(spec)))
		if err != nil {
			t.Fatalf("cardsFromPods: %v", err)
		}
		return got
	}
	heldByJob, heldByModel := busy(gpuJob(sref("1"))), busy(model(sref("1")))

	cases := []struct {
		name  string
		busy  map[string]bool
		cards []string
		pool  string
		mode  string
		want  string
	}{
		{"a one-card pool held by a gpu-job is refused", heldByJob, []string{"1"}, "1", "any", ""},
		{"a one-card pool held by a model is refused", heldByModel, []string{"1"}, "1", "any", ""},
		{"an any-mode wake takes the free card of its pool", heldByJob, []string{"0", "1"}, "0,1", "any", "0"},
		{"a spanning wake is refused when a gpu-job holds one of its cards", heldByJob, []string{"0", "1"}, "0,1", "all", ""},
		{"a spanning wake takes its pool when a gpu-job holds another card",
			busy(gpuJob(sref("2"))), []string{"0", "1"}, "0,1", "all", "0,1"},
		{"an unheld card is free", busy(gpuJob(sref("2"))), []string{"1"}, "1", "any", "1"},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			if got := chooseCard(tc.busy, tc.cards, tc.pool, tc.mode); got != tc.want {
				t.Errorf("chooseCard = %q, want %q", got, tc.want)
			}
		})
	}
}

// ---- claiming a card for a job ---------------------------------------------

// scanOf is the cluster placement reads: the same cardsFromPods the shim runs
// against a pod list, so a claim test covers the chain from "a pod holds this
// card" to "the job is refused it" without an API server.
func scanOf(specs ...podSpec) busyScan {
	raw := []byte(pods(specs...))
	return func(context.Context) (map[string]bool, error) { return cardsFromPods(raw) }
}

// refusalBudget is a card-wait short enough that a refusal is a test result and
// not a wait; the cycle is the same one a five-minute wake runs.
const refusalBudget = 50 * time.Millisecond

// claimJob is the cycle a job claim runs, with the claim moment hidden: which
// card a round lands on does not depend on when it got the flock, and only a
// wake bounds anything after the claim by it.
func claimJob(t *testing.T, lockPath string, scan busyScan, pool, mode string, onClaim func(string) error) (string, error) {
	t.Helper()
	return claimCycle(context.Background(), lockPath, scan, splitCards(pool), pool, mode,
		refusalBudget, time.Millisecond, nil, func(card string, _ time.Time) error { return onClaim(card) }, nil)
}

// A job asks for a card and is told which one it got. The busy set below is a
// model holding card 1, so the job lands on 0 of its pool and is never handed
// the card the model is serving on.
func TestClaimCycleHandsTheJobAFreeCard(t *testing.T) {
	claimed := ""
	card, err := claimJob(t, t.TempDir()+"/cards.lock", scanOf(model(sref("1"))), "0,1", "any",
		func(c string) error { claimed = c; return nil })
	if err != nil {
		t.Fatalf("claim: %v", err)
	}
	if card != "0" || claimed != "0" {
		t.Errorf("claim = %q, the command was told %q; want the free card 0 in both", card, claimed)
	}
}

// A card a model serves on is refused, not shared: the refusal is the whole
// reason a job goes through the shim instead of naming a card in its own
// manifest, and the command must never see a card the cycle refused.
func TestClaimCycleRefusesACardAModelHolds(t *testing.T) {
	claimed := ""
	_, err := claimJob(t, t.TempDir()+"/cards.lock", scanOf(model(sref("1"))), "1", "any",
		func(c string) error { claimed = c; return nil })
	if err == nil || !strings.Contains(err.Error(), `no free card in pool "1"`) {
		t.Fatalf("want a refusal naming the pool, got %v", err)
	}
	if claimed != "" {
		t.Errorf("the command was handed a refused card: %q", claimed)
	}
}

// A card another gpu-job holds is refused exactly the same way: the two
// categories differ in who created them, not in what they block.
func TestClaimCycleRefusesACardAnotherJobHolds(t *testing.T) {
	claimed := ""
	_, err := claimJob(t, t.TempDir()+"/cards.lock", scanOf(gpuJob(sref("1"))), "1", "any",
		func(c string) error { claimed = c; return nil })
	if err == nil {
		t.Fatal("a card another job holds must be refused")
	}
	if claimed != "" {
		t.Errorf("the command was handed a refused card: %q", claimed)
	}
}

// A spanning job is refused unless every card of its pool is free, whoever holds
// one of them.
func TestClaimCycleRefusesASpanningJobWhenAModelHoldsOneOfItsCards(t *testing.T) {
	_, err := claimJob(t, t.TempDir()+"/cards.lock", scanOf(model(sref("1"))), "0,1", "all",
		func(string) error { t.Error("a spanning claim must not be handed a partial pool"); return nil })
	if err == nil {
		t.Fatal("a spanning job must be refused a pool one of whose cards is held")
	}
}

// A job that finished releases its card, and the claim is what proves the
// release means something: the nightly that failed last night must not be the
// reason tonight's render waits five minutes and gives up.
func TestClaimCycleClaimsTheCardAFailedJobReleased(t *testing.T) {
	card, err := claimJob(t, t.TempDir()+"/cards.lock",
		scanOf(podSpec{component: componentGpuJob, env: sref("1"), phase: "Failed"}), "1", "any",
		func(string) error { return nil })
	if err != nil {
		t.Fatalf("a failed job holds nothing: %v", err)
	}
	if card != "1" {
		t.Errorf("claim = %q, want the card the failed job released", card)
	}
}

// A busy card is a temporary condition: the job waits under the flock for the
// holder to finish rather than failing on the first scan, which is the same
// bargain a model wake makes.
func TestClaimCycleWaitsForAHeldCardToRelease(t *testing.T) {
	rounds := 0
	scan := func(ctx context.Context) (map[string]bool, error) {
		rounds++
		if rounds < 3 {
			return cardsFromPods([]byte(pods(gpuJob(sref("1")))))
		}
		return cardsFromPods([]byte(pods()))
	}
	card, err := claimCycle(context.Background(), t.TempDir()+"/cards.lock", scan, []string{"1"}, "1", "any",
		5*time.Second, time.Millisecond, nil, func(string, time.Time) error { return nil }, nil)
	if err != nil {
		t.Fatalf("claim: %v", err)
	}
	if rounds < 3 {
		t.Errorf("the cycle claimed after %d scan(s) of a held card", rounds)
	}
	if card != "1" {
		t.Errorf("claim = %q, want the card once it released", card)
	}
}

// The flock is never held past one cycle, on any way out of it. A claim that
// died holding it would wedge every wake in the fleet, and flock is the
// mechanism that promises it cannot: the kernel drops it with the process.
func TestClaimCycleNeverOutlivesTheFlock(t *testing.T) {
	failingClaim := func(string) error { return errors.New("the command that creates the pod failed") }
	cases := []struct {
		name    string
		scan    busyScan
		pool    string
		onClaim func(string) error
	}{
		{"after the card was claimed", scanOf(), "1", func(string) error { return nil }},
		{"after every card was held", scanOf(model(sref("1"))), "1", func(string) error { return nil }},
		{"after the claim's command failed", scanOf(), "1", failingClaim},
		{"after the scan failed", func(context.Context) (map[string]bool, error) {
			return nil, errors.New("api unavailable")
		}, "1", func(string) error { return nil }},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			lock := t.TempDir() + "/cards.lock"
			// The outcome is not what this test is about: only that every way out of
			// the cycle leaves the lock alone.
			_, _ = claimJob(t, lock, tc.scan, tc.pool, "any", tc.onClaim)
			if !flockIsFree(t, lock) {
				t.Error("the placement lock is still held; every wake in the fleet now waits on a dead claim")
			}
		})
	}
}

// The release assertions are only evidence if two opens of one file do conflict,
// which flock guarantees because its lock belongs to the open file description
// and not the process. This is the assumption they rest on, so it is asserted.
func TestAFlockHolderIsVisibleToAnotherOpen(t *testing.T) {
	lock := t.TempDir() + "/cards.lock"
	held, err := cardLock(lock)
	if err != nil {
		t.Fatal(err)
	}
	if flockIsFree(t, lock) {
		cardUnlock(held)
		t.Fatal("a held lock read as free: every release assertion is vacuous")
	}
	cardUnlock(held)
	if !flockIsFree(t, lock) {
		t.Error("cardUnlock did not release the lock")
	}
}

// A claim whose pod never started holds nothing: the create command failed, so
// nothing was written to the cluster, and the card must read as free again to
// the next scan and to the next claim.
func TestClaimCycleReleasesTheCardWhenThePodNeverStarted(t *testing.T) {
	lock := t.TempDir() + "/cards.lock"
	_, err := claimJob(t, lock, scanOf(), "1", "any", func(string) error {
		return fmt.Errorf("kubectl apply: %w", errors.New("job spec rejected"))
	})
	if err == nil {
		t.Fatal("a claim whose command failed must not report success")
	}
	if !flockIsFree(t, lock) {
		t.Error("the placement lock is still held")
	}
	busy, err := cardsFromPods([]byte(pods()))
	if err != nil {
		t.Fatal(err)
	}
	if busy["1"] {
		t.Error("a pod that never existed is holding the card")
	}
	again, err := claimJob(t, lock, scanOf(), "1", "any", func(string) error { return nil })
	if err != nil || again != "1" {
		t.Errorf("the next claim after a failed one: %q, %v; want card 1", again, err)
	}
}

// flockIsFree reports whether nothing holds the placement lock, taken the way
// cardLock takes it. A blocking LOCK_EX would hang the suite instead of failing
// this test, so the assertion takes the non-blocking form.
func flockIsFree(t *testing.T, path string) bool {
	t.Helper()
	f, err := os.OpenFile(path, os.O_CREATE|os.O_RDWR, 0o644)
	if err != nil {
		t.Fatal(err)
	}
	defer f.Close()
	if err := syscall.Flock(int(f.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		return false
	}
	syscall.Flock(int(f.Fd()), syscall.LOCK_UN)
	return true
}

// The card reaches the job's pod as the pin the ai chart already uses, and the
// pool the caller's own env carries must not survive into it: a pod rendered
// with "0,1" takes both cards while claiming one.
func TestPinChildEnvPinsTheChosenCardNotThePool(t *testing.T) {
	got := pinChildEnv([]string{"PATH=/usr/bin", gpuEnv + "=0,1", jobNameEnv + "=stale"}, "1", "forecats-nightly")
	if values := envValues(got, gpuEnv); len(values) != 1 || values[0] != "1" {
		t.Errorf("%s = %v, want exactly the chosen card", gpuEnv, values)
	}
	if values := envValues(got, jobNameEnv); len(values) != 1 || values[0] != "forecats-nightly" {
		t.Errorf("%s = %v, want the job name once", jobNameEnv, values)
	}
	if values := envValues(got, "PATH"); len(values) != 1 || values[0] != "/usr/bin" {
		t.Errorf("the caller's environment did not survive the pin: %v", values)
	}
}

func envValues(env []string, key string) []string {
	var out []string
	for _, kv := range env {
		if v, ok := strings.CutPrefix(kv, key+"="); ok {
			out = append(out, v)
		}
	}
	return out
}

// A claim is durable when its pod exists, and not before: this is what the cycle
// holds the flock for. A model on the card says the card is taken, not that the
// job's pod appeared, so it is not a yes here.
func TestGpuJobPodCarryingTheCardIsTheClaim(t *testing.T) {
	cases := []struct {
		name string
		in   string
		want bool
	}{
		{"a live gpu-job pod on the card", pods(gpuJob(sref("1"))), true},
		{"a gpu-job pod that declared only the pool label", pods(podSpec{component: componentGpuJob, pool: "0,1"}), true},
		{"a gpu-job pod on another card", pods(gpuJob(sref("0"))), false},
		{"a model pod on the card", pods(model(sref("1"))), false},
		{"a terminating gpu-job pod", pods(podSpec{component: componentGpuJob, env: sref("1"), deleting: true}), true},
		{"a succeeded gpu-job pod", pods(podSpec{component: componentGpuJob, env: sref("1"), phase: "Succeeded"}), false},
		{"no pods at all", pods(), false},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			pl := &podList{}
			if err := json.Unmarshal([]byte(tc.in), pl); err != nil {
				t.Fatal(err)
			}
			if got := pl.gpuJobHolds("1"); got != tc.want {
				t.Errorf("gpuJobHolds(1) = %v, want %v", got, tc.want)
			}
		})
	}
}

// A panic inside the claim must not leave the flock held by a process that is
// still running: flock belongs to the open file, so only the holder's death would
// give it back, and a live holder wedges every placement in the fleet.
func TestClaimCycleReleasesTheFlockWhenTheClaimPanics(t *testing.T) {
	lock := t.TempDir() + "/cards.lock"
	func() {
		defer func() {
			if recover() == nil {
				t.Error("the panic never reached the caller; the cycle swallowed it")
			}
		}()
		_, _ = claimJob(t, lock, scanOf(), "1", "any", func(string) error {
			panic("the exec machinery blew up")
		})
	}()
	if !flockIsFree(t, lock) {
		t.Error("a panic inside the claim left the placement lock held")
	}
}

// The pin reaches the command through the real exec path and not just the env
// builder: that value is what the caller renders into the pod spec, and the pod
// spec is where the nvidia runtime hook reads it.
func TestRunClaimedPinsTheCardForTheCommandItRuns(t *testing.T) {
	cardFile := filepath.Join(t.TempDir(), "card")
	o := &options{job: "forecats-nightly", jobCmd: []string{
		"sh", "-c", `printf '%s' "$NVIDIA_VISIBLE_DEVICES" >"$1"`, "sh", cardFile,
	}}

	if err := runClaimed(context.Background(), o, "1"); err != nil {
		t.Fatalf("runClaimed: %v", err)
	}

	got, err := os.ReadFile(cardFile)
	if err != nil {
		t.Fatal(err)
	}
	if string(got) != "1" {
		t.Errorf("the command ran with %s=%q, want the chosen card", gpuEnv, got)
	}
}

// A claim's command failing is the job failing, and its exit code is the thing
// the caller acts on: main hands it back as the process's own, so a nightly that
// found no card and one whose apply was rejected stay different incidents.
func TestRunClaimedHandsBackTheCommandsExitCode(t *testing.T) {
	o := &options{job: "forecats-nightly", jobCmd: []string{"sh", "-c", "exit 3"}}

	err := runClaimed(context.Background(), o, "1")

	var ee *exec.ExitError
	if !errors.As(err, &ee) || ee.ExitCode() != 3 {
		t.Fatalf("runClaimed = %v, want the command's exit code 3", err)
	}
}

// A command that never started is a refusal, not a hang: Start fails before there
// is a process for anyone to wait on.
func TestRunClaimedReportsACommandThatNeverStarted(t *testing.T) {
	o := &options{job: "forecats-nightly", jobCmd: []string{"/does/not/exist/forecats-render"}}

	err := runClaimed(context.Background(), o, "1")

	if err == nil || !strings.Contains(err.Error(), "start") {
		t.Fatalf("runClaimed = %v, want a start failure", err)
	}
}

// ---- releasing a card a wake claimed ---------------------------------------

// fakeCluster is the state a release changes: the replica count of every
// Deployment in the namespace, and the error the API answers a write with. A
// release is only observable through the cluster, so this is the fake that
// answers "did the card come back" — and a refused write is a different incident
// from a release, which is why it is a field and not a separate type.
type fakeCluster struct {
	replicas map[string]int
	refuse   error
}

func (f fakeCluster) scale(ns, name string, replicas int) (bool, error) {
	if f.refuse != nil {
		return false, f.refuse
	}
	cur, ok := f.replicas[name]
	if !ok {
		return false, fmt.Errorf("deployments.apps %q not found in namespace %q", name, ns)
	}
	f.replicas[name] = replicas
	return cur != replicas, nil
}

// The pod-visibility window is bounded by the card-wait budget counted from the
// claim and not only by its own window: a wake that fell through to the readiness
// wait after its budget ran out holds the card for the whole startup timeout,
// which on a two-card host is half the fleet.
func TestPodVisibilityWindowEndsWithTheCardWaitBudget(t *testing.T) {
	cases := []struct {
		name                      string
		window, poll, budgetLeft  time.Duration
		appears                   bool
		probeErr                  error
		cancel                    bool
		wantAppeared, wantRelease bool
		maxElapsed                time.Duration
	}{
		{
			name:   "the pod appeared, so the flock can go back",
			window: 10 * time.Second, poll: 5 * time.Millisecond, budgetLeft: 10 * time.Second,
			appears: true, wantAppeared: true, maxElapsed: time.Second,
		},
		{
			name:   "the window ended with budget left: waitReady reports the cluster problem",
			window: 20 * time.Millisecond, poll: 5 * time.Millisecond, budgetLeft: time.Hour,
		},
		{
			name:   "the card-wait budget ended the window: the card goes back",
			window: 10 * time.Second, poll: 5 * time.Millisecond, budgetLeft: 20 * time.Millisecond,
			wantRelease: true, maxElapsed: 2 * time.Second,
		},
		{
			// A cancelled context is this process dying, not this model being
			// stopped: the Deployment keeps what it reached and the next wake
			// adopts it.
			name:   "the caller went away after the scale: the card stays claimed",
			window: 10 * time.Second, poll: 5 * time.Millisecond, budgetLeft: 10 * time.Second,
			cancel: true, maxElapsed: time.Second,
		},
		{
			// An unreachable API must not be read as a pod that will never appear:
			// the card of a pod that is coming must not be handed to a second owner.
			name:   "an unreachable API is not a release",
			window: 20 * time.Millisecond, poll: 5 * time.Millisecond, budgetLeft: time.Hour,
			probeErr: errors.New("connection refused"),
		},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			ctx := context.Background()
			if tc.cancel {
				var cancel context.CancelFunc
				ctx, cancel = context.WithCancel(ctx)
				cancel()
			}

			started := time.Now()
			w := awaitPodVisible(ctx, tc.window, tc.poll, time.Now().Add(tc.budgetLeft),
				func() (bool, error) { return tc.appears, tc.probeErr })
			elapsed := time.Since(started)

			if w.appeared != tc.wantAppeared {
				t.Errorf("appeared = %v, want %v", w.appeared, tc.wantAppeared)
			}
			if (w.release != nil) != tc.wantRelease {
				t.Errorf("release = %v, want a release: %v", w.release, tc.wantRelease)
			}
			// The window is longer than the budget in the releasing cases, so a
			// wait past the bound means it ignored the budget and waited anyway.
			if tc.maxElapsed > 0 && elapsed > tc.maxElapsed {
				t.Errorf("the window took %s (budget %s, window %s)", elapsed, tc.budgetLeft, tc.window)
			}
		})
	}
}

// A wake whose pod never becomes ready must give the card back: a Deployment
// left at one replica with a pod in ImagePullBackOff holds its card until someone
// notices it and scales it by hand, and nothing in the process ever notices.
func TestWakeReleasesTheCardOfAPodThatNeverBecomesReady(t *testing.T) {
	cluster := fakeCluster{replicas: map[string]int{"swift-qwen3-8-27b-g0": 1}}

	cause := fmt.Errorf("%w after 10m0s: pod swift-qwen3-7d4 container llama-server waiting: ImagePullBackOff", errStartupTimeout)
	err := giveBackCard(cluster, "default", "swift-qwen3-8-27b-g0", "1", cause)

	if cluster.replicas["swift-qwen3-8-27b-g0"] != 0 {
		t.Errorf("gpu 1 is still claimed: the Deployment is at %d replicas",
			cluster.replicas["swift-qwen3-8-27b-g0"])
	}
	// Whoever reads the log has to know which card came back and why it went.
	for _, want := range []string{"gpu 1", "swift-qwen3-8-27b-g0", "ImagePullBackOff"} {
		if !strings.Contains(err.Error(), want) {
			t.Errorf("the release error does not name %q: %v", want, err)
		}
	}
}

// The line an operator reads when a readiness wait ends in a timeout says what
// the last poll actually saw, because the two readings are different incidents
// debugged by different people: "pod x waiting: ImagePullBackOff" is the pod, and
// "cannot read pods: 503" is a cluster that stopped answering, which the pod knows
// nothing about.
func TestTheReadinessTimeoutSaysWhatTheLastPollSaw(t *testing.T) {
	o := &options{namespace: "default", poll: time.Millisecond, startupTimeout: 20 * time.Millisecond}
	sel := map[string]string{modelLabel: "swift-qwen3-8-27b"}

	cases := []struct {
		name    string
		answers []readyAnswer
		wants   []string
		not     string
	}{
		{
			name:    "a pod the API has described as stuck",
			answers: []readyAnswer{{reason: "pod swift-qwen3-7d4 container llama-server waiting: ImagePullBackOff"}},
			wants:   []string{"startup timeout", "ImagePullBackOff"},
			not:     "cannot read pods",
		},
		{
			name:    "an API that never answered the last poll",
			answers: []readyAnswer{{err: errors.New("503 Service Unavailable: apiserver is restarting")}},
			wants:   []string{"startup timeout", "cannot read pods", "503"},
			not:     "ImagePullBackOff",
		},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			err := waitReady(context.Background(), &fakeWake{answers: tc.answers}, o, sel)
			if !errors.Is(err, errStartupTimeout) {
				t.Fatalf("waitReady = %v, want a startup timeout", err)
			}
			for _, want := range tc.wants {
				if !strings.Contains(err.Error(), want) {
					t.Errorf("the timeout does not say %q: %v", want, err)
				}
			}
			if strings.Contains(err.Error(), tc.not) {
				t.Errorf("the timeout claims %q as well: %v", tc.not, err)
			}
		})
	}
}

// A release the API refused leaves the card held, and the only way back is a
// human with a kubectl: the error has to say the card is still held and what to
// do, or the operator reads a release that never happened.
func TestAReleaseTheAPIRefusedSaysTheCardIsStillHeld(t *testing.T) {
	cluster := fakeCluster{
		replicas: map[string]int{"gemma-4-26b-g0": 1},
		refuse:   errors.New("403 deployments/scale is forbidden"),
	}

	err := giveBackCard(cluster, "default", "gemma-4-26b-g0", "0",
		fmt.Errorf("%w after 10m0s: pod gemma-4-26b-9x2f waiting: CreateContainerConfigError", errStartupTimeout))

	for _, want := range []string{"gpu 0", "still held", "403", "by hand"} {
		if !strings.Contains(err.Error(), want) {
			t.Errorf("the error does not say %q: %v", want, err)
		}
	}
}

// ---- what a wake does to the cluster ----------------------------------------

// wakeModel is the model every wake test names: the 27B coder, whose startup is
// long enough that a readiness wait is thousands of polls.
const wakeModel = "swift-qwen3-8-27b"

// readyAnswer is one readiness poll: the IP of a Ready pod, the reason there is
// no such pod yet, or the fault the API answered with.
type readyAnswer struct {
	ip     string
	reason string
	err    error
}

// fakeWake is the cluster a wake talks to, and the only place a wake's decision
// is observable: the replica count the Deployment ends at. The readiness answers
// are a queue because the rule at issue is what a wake does with a fault in the
// middle of a wait of thousands of polls; the last answer repeats once the queue
// runs out, so a scenario states only the polls it cares about, and one entry is
// an API that never recovers.
//
// It answers the eviction too, so a contention scenario declares one fleet — the
// pods that hold the cards — and reads back the writes the shim made against it.
//
// Every test reads this state after the wake it started has returned.
type fakeWake struct {
	// replicas is the state a release changes. A Deployment absent from the map
	// does not exist yet, which is where a fresh placement starts.
	replicas map[string]int
	// podAppearsAtProbe is the visibility probe at which the Deployment's pod
	// becomes visible. A scaled Deployment takes seconds to produce one, so a
	// window that ends on its first probe has not looked yet. Zero, the zero value,
	// means the pod never appears.
	podAppearsAtProbe int
	// answers is what readyPod replies, one entry per poll.
	answers []readyAnswer

	// probes and visits count the polls the wake made: whether a second visibility
	// probe happened at all is what says whether its window ran.
	probes int
	visits int

	// fleet is the pod list the whole placement reads: which card every holder owns,
	// and in which namespace. Empty, it is the empty namespace every wake test below
	// places against.
	fleet []podSpec
	// costs is the reclaim-cost label on each model's Deployment, which is what an
	// eviction ranks a card by.
	costs map[string]string
	// linger is what a delete leaves behind: the evicted model's pod terminating
	// rather than gone, which is the case the release wait exists for.
	linger bool
	// deletes and placedOn are the writes this cluster took — which model's
	// Deployment an eviction removed, and which card the wake resolved.
	deletes  []string
	placedOn string
}

func (f *fakeWake) getDeployment(ns, name string) (*deployment, error) {
	r, ok := f.replicas[name]
	if !ok {
		return nil, nil
	}
	d := &deployment{Name: name, Replicas: r, Selector: map[string]string{modelLabel: name}}
	if cost, stated := f.costs[name]; stated {
		d.Labels = map[string]string{reclaimCostLabel: cost}
	}
	return d, nil
}

func (f *fakeWake) podsForDeployment(ns string, sel map[string]string) (bool, error) {
	f.probes++
	return f.podAppearsAtProbe > 0 && f.probes >= f.podAppearsAtProbe, nil
}

func (f *fakeWake) readyPod(ns string, sel map[string]string) (string, string, error) {
	if len(f.answers) == 0 {
		return "", "no pods", nil
	}
	i := min(f.visits, len(f.answers)-1)
	f.visits++
	return f.answers[i].ip, f.answers[i].reason, f.answers[i].err
}

// applyDeployment creates the Deployment at one replica, which is what the create
// body normalizeSpec emits carries; an update leaves the count alone, because that
// is the write the ConfigMap indirection exists to keep from the chart.
func (f *fakeWake) applyDeployment(ns, name, gpu string, spec []byte, existing *deployment) error {
	f.placedOn = gpu
	if f.replicas == nil {
		f.replicas = map[string]int{}
	}
	if existing == nil {
		f.replicas[name] = 1
	}
	return nil
}

func (f *fakeWake) scale(ns, name string, replicas int) (bool, error) {
	cur, ok := f.replicas[name]
	if !ok {
		return false, fmt.Errorf("deployments.apps %q not found in namespace %q", name, ns)
	}
	f.replicas[name] = replicas
	return cur != replicas, nil
}

// decodedPods renders the scenario's pods and reads them back the way the API's
// body is read, so the fake answers with the struct the shim really parses.
func decodedPods(specs ...podSpec) []podItem {
	pl := &podList{}
	if err := json.Unmarshal([]byte(pods(specs...)), pl); err != nil {
		panic(err)
	}
	return pl.Items
}

// cardOwnerPods is the fleet the scenario declared, in the namespaces the placement
// scans: an eviction names the namespace the pod reported, not the wake's own.
func (f *fakeWake) cardOwnerPods(namespaces []string) (*podList, error) {
	pl := &podList{}
	for _, p := range f.fleet {
		for _, ns := range namespaces {
			if p.ns == ns {
				pl.Items = append(pl.Items, decodedPods(p)...)
			}
		}
	}
	return pl, nil
}

// pods answers a selector the API would have answered: every label the caller
// named has to match the pod's own.
func (f *fakeWake) pods(ns string, sel map[string]string) (*podList, error) {
	pl := &podList{}
	for _, p := range f.fleet {
		if p.ns != ns {
			continue
		}
		if v, named := sel[componentLabel]; named && p.component != v {
			continue
		}
		if v, named := sel[appNameLabel]; named && p.model != v {
			continue
		}
		pl.Items = append(pl.Items, decodedPods(p)...)
	}
	return pl, nil
}

// deleteDeployment is the eviction's one write, and the fleet's answer is what the
// release wait polls for: the model's pods gone, or — with linger — one still
// terminating and still holding its card.
func (f *fakeWake) deleteDeployment(ns, name string) error {
	f.deletes = append(f.deletes, ns+"/"+name)
	var kept []podSpec
	for _, p := range f.fleet {
		switch {
		case p.model != name:
			kept = append(kept, p)
		case f.linger:
			p.deleting = true
			kept = append(kept, p)
		}
	}
	f.fleet = kept
	return nil
}

// scanCards reads the fleet the scenario declared: a card a live pod names is busy
// here for the reason it is busy in a cluster. With no fleet it is the empty
// namespace, and every wake test that says nothing about placement says it here.
func (f *fakeWake) scanCards(namespaces []string) busyScan {
	return func(ctx context.Context) (map[string]bool, error) {
		pl, err := f.cardOwnerPods(namespaces)
		if err != nil {
			return nil, err
		}
		return busyFromPods(pl), nil
	}
}

// replicasOf is the assertion every wake test makes: which replica count the
// Deployment ended at.
func (f *fakeWake) replicasOf(name string) int { return f.replicas[name] }

// visibilityProbes counts the polls the pod-visibility window made: a second one
// is a window that waited, and one is a window that gave up.
func (f *fakeWake) visibilityProbes() int { return f.probes }

// wakeSpec writes the chart-rendered spec a fresh placement reads: the POOL in the
// labels and in NVIDIA_VISIBLE_DEVICES, which is what the shim narrows to a card.
func wakeSpec(t *testing.T, dir, name, pool string) {
	t.Helper()
	spec := fmt.Sprintf(`{"apiVersion":"apps/v1","kind":"Deployment",`+
		`"metadata":{"name":%q,"labels":{%q:%q,%q:"any"}},`+
		`"spec":{"template":{"spec":{"containers":[{"name":"llama-server",`+
		`"env":[{"name":%q,"value":%q}]}]}}}}`, name, gpuPoolLabel, pool, gpuModeLabel, gpuEnv, pool)
	if err := os.WriteFile(filepath.Join(dir, name+".json"), []byte(spec), 0o644); err != nil {
		t.Fatal(err)
	}
}

// wakeOptions is the flag set a wake test runs with: budgets short enough that a
// timeout is a test result and not a wait. The pod-claim window is the value the
// chart renders, because none of these wakes is bounded by it - the two budgets
// above are what the test is measuring.
func wakeOptions(dir, lock string, cardWait, startupTimeout time.Duration) *options {
	return &options{namespace: "default", model: wakeModel, specDir: dir, cardLock: lock,
		poll: 5 * time.Millisecond, cardWait: cardWait, startupTimeout: startupTimeout,
		podClaimWindow: time.Minute}
}

// A 429 from API priority-and-fairness, a 500 or 503 during a k3s apiserver
// restart, a connection reset, this client's own 30s timeout: a readiness wait
// polls once a second for the whole startup timeout, so one blip in thousands of
// calls is routine. A failed poll is the API, not the pod, and the pod behind it
// is nearly ready — ending the wait on the blip would scale that pod to zero and
// log the pod as the culprit.
func TestWakeTreatsAFailedPollAsNotReadyYet(t *testing.T) {
	dir := t.TempDir()
	wakeSpec(t, dir, wakeModel, "1")
	kc := &fakeWake{podAppearsAtProbe: 1, answers: []readyAnswer{
		{err: errors.New("429 Too Many Requests: global rate limit exceeded")},
		{err: errors.New("read tcp 10.43.0.1:443: connection reset by peer")},
		{ip: "10.42.0.17"},
	}}

	if _, err := wake(context.Background(), kc, wakeOptions(dir, dir+"/cards.lock", time.Minute, time.Minute), nil); err != nil {
		t.Fatalf("wake: %v", err)
	}
	if got := kc.replicasOf(wakeModel); got != 1 {
		t.Errorf("gpu 1 is gone: the Deployment is at %d replicas after two failed polls", got)
	}
}

// The other end of the same rule: a fault is never a reason to take a card away,
// but a startup timeout spent entirely without an answer still ends the wait.
// Somebody has to notice an API that stopped answering, and the line says the wait
// last saw a fault rather than a pod in a bad state, because that is all it saw.
func TestWakeReleasesTheCardOnATimeoutItCouldNotSeePast(t *testing.T) {
	dir := t.TempDir()
	wakeSpec(t, dir, wakeModel, "1")
	kc := &fakeWake{podAppearsAtProbe: 1, answers: []readyAnswer{
		{err: errors.New("503 Service Unavailable: etcdserver: request timed out")},
	}}

	_, err := wake(context.Background(), kc, wakeOptions(dir, dir+"/cards.lock", time.Minute, 30*time.Millisecond), nil)

	if !errors.Is(err, errStartupTimeout) {
		t.Fatalf("wake = %v, want a startup timeout", err)
	}
	if got := kc.replicasOf(wakeModel); got != 0 {
		t.Errorf("gpu 1 is still claimed: the Deployment is at %d replicas", got)
	}
	for _, want := range []string{"gpu 1", "cannot read pods"} {
		if !strings.Contains(err.Error(), want) {
			t.Errorf("the release does not say %q: %v", want, err)
		}
	}
}

// A pod the API has described as not-ready for its whole startup timeout is not
// coming, and a Deployment left at one replica holds that card until a human
// scales it by hand: this is the one ending a wake gives the card back for.
func TestWakeReleasesTheCardWhenTheStartupTimeoutExpires(t *testing.T) {
	dir := t.TempDir()
	wakeSpec(t, dir, wakeModel, "1")
	kc := &fakeWake{podAppearsAtProbe: 1, answers: []readyAnswer{
		{reason: "pod swift-qwen3-7d4 container llama-server waiting: ImagePullBackOff"},
	}}

	_, err := wake(context.Background(), kc, wakeOptions(dir, dir+"/cards.lock", time.Minute, 30*time.Millisecond), nil)

	if err == nil {
		t.Fatal("a pod that never became ready is not a successful wake")
	}
	if got := kc.replicasOf(wakeModel); got != 0 {
		t.Errorf("gpu 1 is still claimed: the Deployment is at %d replicas", got)
	}
	for _, want := range []string{"gpu 1", wakeModel, "ImagePullBackOff"} {
		if !strings.Contains(err.Error(), want) {
			t.Errorf("the release does not name %q: %v", want, err)
		}
	}
}

// A wake that adopted a pod it did not place leaves the Deployment alone however
// the pod is doing: the pod predates the wake, and putting a model to sleep is
// cmdStop's and cmdReap's job. Evicting an adopted pod turns a slow load into an
// eviction, killing the pod that was loading.
func TestAWakeThatAdoptedAPodLeavesTheDeploymentAtOne(t *testing.T) {
	dir := t.TempDir()
	kc := &fakeWake{
		replicas:          map[string]int{wakeModel: 1},
		podAppearsAtProbe: 1,
		answers:           []readyAnswer{{reason: "pod swift-qwen3-7d4 phase=Pending"}},
	}

	if _, err := wake(context.Background(), kc, wakeOptions(dir, dir+"/cards.lock", time.Minute, 30*time.Millisecond), nil); err == nil {
		t.Error("a model that never became ready is not a successful wake")
	}
	if got := kc.replicasOf(wakeModel); got != 1 {
		t.Errorf("the adopted pod was evicted: the Deployment is at %d replicas, want 1", got)
	}
}

// SIGTERM means llama-swap is going away, not that this model should be: cmdServe
// says so, and cmdStop is what stops a model. A wake cancelled mid-flight
// therefore leaves the Deployment at whatever it reached. Scaling on the way out
// is how a head-end container restart kills a model mid-wake, racily, in exactly
// the case the adoption path exists to survive.
func TestACancelledWakeLeavesTheDeploymentAtOne(t *testing.T) {
	cases := []struct {
		name              string
		podAppearsAtProbe int
		answers           []readyAnswer
	}{
		{"cancelled while waiting for the pod to appear", 0, nil},
		{"cancelled while waiting for readiness", 1, []readyAnswer{{reason: "pod swift-qwen3-7d4 phase=Pending"}}},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			dir := t.TempDir()
			wakeSpec(t, dir, wakeModel, "1")
			kc := &fakeWake{podAppearsAtProbe: tc.podAppearsAtProbe, answers: tc.answers}
			ctx, cancel := context.WithCancel(context.Background())
			go func() {
				time.Sleep(50 * time.Millisecond)
				cancel()
			}()

			_, err := wake(ctx, kc, wakeOptions(dir, dir+"/cards.lock", time.Minute, time.Minute), nil)

			if !errors.Is(err, context.Canceled) {
				t.Errorf("wake = %v, want the cancellation reported", err)
			}
			if got := kc.replicasOf(wakeModel); got != 1 {
				t.Errorf("gpu 1 was released on the way out: the Deployment is at %d replicas", got)
			}
		})
	}
}

// A round that queued behind another shim's hold on the flock starts its
// visibility window when it got the card, not when the wake began. A scaled
// Deployment takes seconds to produce a pod, so a window's first answer is normally
// "not yet" and the pod turns up on a later poll; anchored at the wake, a round
// that got the flock after the card-wait budget had been spent ends on that first
// answer and hands the card back blaming a pod it never looked at twice. Not a
// race: two shims on one host do this whenever one holds the flock for its own
// visibility window.
func TestAWakeThatQueuedForTheCardStillGetsItsWindow(t *testing.T) {
	dir := t.TempDir()
	wakeSpec(t, dir, wakeModel, "1")
	lock := dir + "/cards.lock"
	anotherShim, err := cardLock(lock)
	if err != nil {
		t.Fatal(err)
	}

	// The pod is there for the window's second probe, one podClaimPoll after the
	// first. Only a window that started at the claim has that much budget left: the
	// flock goes back to this wake a whole card-wait after its budget was spent.
	kc := &fakeWake{podAppearsAtProbe: 2, answers: []readyAnswer{{ip: "10.42.0.17"}}}
	done := make(chan error, 1)
	go func() {
		_, err := wake(context.Background(), kc, wakeOptions(dir, lock, time.Second, 50*time.Millisecond), nil)
		done <- err
	}()

	// The other shim lets go only after the wake's whole card-wait budget is spent.
	time.Sleep(1100 * time.Millisecond)
	cardUnlock(anotherShim)

	if err := <-done; err != nil {
		t.Errorf("wake: %v", err)
	}
	if got := kc.visibilityProbes(); got < 2 {
		t.Errorf("the window probed %d time(s) and gave up: it was anchored at the wake, not at the claim", got)
	}
	if got := kc.replicasOf(wakeModel); got != 1 {
		t.Errorf("gpu 1 was handed back unseen: the Deployment is at %d replicas, want 1", got)
	}
}

// The pod-visibility window re-checks the card-wait budget instead of falling
// through to the readiness wait: a Deployment that has produced no pod when the
// budget runs out is a card this wake holds for nothing, and the wake fails with
// the card named.
func TestClaimReleasesTheCardWhenNoPodAppearedWithinTheBudget(t *testing.T) {
	lock := t.TempDir() + "/cards.lock"
	cluster := fakeCluster{replicas: map[string]int{"swift-qwen3-8-27b-g0": 0}}

	_, err := claimCycle(context.Background(), lock, scanOf(), []string{"1"}, "1", "any",
		time.Minute, time.Millisecond, nil, func(card string, _ time.Time) error {
			if _, err := cluster.scale("default", "swift-qwen3-8-27b-g0", 1); err != nil {
				t.Error(err)
			}
			// The wake's card-wait is shorter than the pod-visibility window, so the
			// budget — counted from the claim — ends the window before the window does.
			w := awaitPodVisible(context.Background(), 30*time.Second, time.Millisecond,
				time.Now().Add(20*time.Millisecond), func() (bool, error) { return false, nil })
			if w.release == nil {
				t.Error("the window fell through to the readiness wait instead of ending with the budget")
				return nil
			}
			return giveBackCard(cluster, "default", "swift-qwen3-8-27b-g0", card, w.release)
		}, nil)

	if err == nil || !strings.Contains(err.Error(), "gpu 1") {
		t.Fatalf("want a failure naming the released card, got %v", err)
	}
	if cluster.replicas["swift-qwen3-8-27b-g0"] != 0 {
		t.Errorf("gpu 1 is still claimed: the Deployment is at %d replicas",
			cluster.replicas["swift-qwen3-8-27b-g0"])
	}
	if !flockIsFree(t, lock) {
		t.Error("the placement lock is still held")
	}

	again, err := claimJob(t, lock, scanOf(), "1", "any", func(string) error { return nil })
	if err != nil || again != "1" {
		t.Errorf("the next wake after the release got %q (%v); want card 1", again, err)
	}
}

// ---- taking a card from the model that holds it ----------------------------

// costTable is the spec dir planEvict reads: `measured` is what each model stated
// in seconds, `unmeasured` names the models whose spec states a reason instead, and
// a model in neither has no spec file at all.
func costTable(measured map[string]int64, unmeasured map[string]string) map[string]reclaimCost {
	out := map[string]reclaimCost{}
	for name, seconds := range measured {
		out[name] = reclaimCost{seconds: seconds}
	}
	for name, reason := range unmeasured {
		out[name] = reclaimCost{reason: reason}
	}
	return out
}

// heldBy is a holders map for the plan tests: each entry names the model holding
// that card, in the fleet's namespace.
func heldBy(entries map[string]string) map[string]cardHolder {
	out := map[string]cardHolder{}
	for card, model := range entries {
		out[card] = cardHolder{namespace: "default", model: model}
	}
	return out
}

// The eviction decision, without a cluster. What is not in this table is the whole
// point of the reversal: no column asks what the model is doing. A card one named
// model holds is a candidate warm, loading, or mid-request, and the only thing that
// orders the candidates is what bringing each one back costs.
func TestPlanEvict(t *testing.T) {
	cases := []struct {
		name                string
		holders             map[string]string
		costs               map[string]reclaimCost
		wantModel, wantCard string
		wantReason          string
		wantRefused         string
	}{
		{
			name:      "the card that costs least to bring back is taken",
			holders:   map[string]string{"0": "swift-qwen3-8-27b", "1": "gemma-4-26b-a4b"},
			costs:     costTable(map[string]int64{"swift-qwen3-8-27b": 270, "gemma-4-26b-a4b": 110}, nil),
			wantModel: "gemma-4-26b-a4b", wantCard: "1",
		},
		{
			// The case the last design refused: the model is serving a request, and
			// the render takes the card anyway. Nothing here reads a router, because
			// nothing here needs one.
			name:      "a model holding a card is a candidate whatever it is doing",
			holders:   map[string]string{"0": "gemma-4-26b-a4b"},
			costs:     costTable(map[string]int64{"gemma-4-26b-a4b": 110}, nil),
			wantModel: "gemma-4-26b-a4b", wantCard: "0",
		},
		{
			// An unmeasured card is not an un-takeable card. Refusing it would put
			// the render behind a figure nobody wrote down.
			name:      "a model with no measured cost is taken, and says why it has none",
			holders:   map[string]string{"1": "qwen3-6-35b-iq4xs"},
			costs:     costTable(nil, map[string]string{"qwen3-6-35b-iq4xs": "spec qwen3-6-35b-iq4xs.json declares no reclaim cost"}),
			wantModel: "qwen3-6-35b-iq4xs", wantCard: "1",
			wantReason: "declares no reclaim cost",
		},
		{
			name:      "a measured card goes before an unmeasured one held earlier in the pool",
			holders:   map[string]string{"0": "qwen3-6-35b-iq4xs", "1": "gemma-4-26b-a4b"},
			costs:     costTable(map[string]int64{"gemma-4-26b-a4b": 900}, map[string]string{"qwen3-6-35b-iq4xs": "no spec file names it"}),
			wantModel: "gemma-4-26b-a4b", wantCard: "1",
		},
		{
			name:      "two unmeasured cards go to the earlier one of the pool",
			holders:   map[string]string{"0": "qwen3-6-35b-iq4xs", "1": "gemma-4-26b-a4b"},
			costs:     costTable(nil, map[string]string{"qwen3-6-35b-iq4xs": "declares nothing", "gemma-4-26b-a4b": "unreadable spec"}),
			wantModel: "qwen3-6-35b-iq4xs", wantCard: "0",
		},
		{
			name:      "a tie goes to the earlier card of the pool",
			holders:   map[string]string{"0": "gemma-4-26b-a4b", "1": "swift-qwen3-8-27b"},
			costs:     costTable(map[string]int64{"gemma-4-26b-a4b": 110, "swift-qwen3-8-27b": 110}, nil),
			wantModel: "gemma-4-26b-a4b", wantCard: "0",
		},
		{
			// A claim evicting a claim is two renders killing each other until one
			// of them stops; a model is the only thing a claim takes a card from.
			name:        "a card a job holds is not a model to evict",
			holders:     map[string]string{"1": ""},
			costs:       costTable(map[string]int64{"some-render": 1}, nil),
			wantRefused: "not one named model",
		},
		{
			name:        "a free card is not an eviction",
			holders:     map[string]string{},
			costs:       costTable(map[string]int64{"gemma-4-26b-a4b": 110}, nil),
			wantRefused: "gpu 1 is free",
		},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			plan := planEvict([]string{"0", "1"}, heldBy(tc.holders), tc.costs)
			if tc.wantModel == "" {
				if plan.ok {
					t.Fatalf("planned to take gpu %s from %s; want no candidate", plan.target.card, plan.target.model)
				}
				if reasons := strings.Join(plan.refused, "; "); !strings.Contains(reasons, tc.wantRefused) {
					t.Errorf("refused for %q, want it to say %q", reasons, tc.wantRefused)
				}
				return
			}
			if !plan.ok {
				t.Fatalf("no card taken (%v); want gpu %s from %s", plan.refused, tc.wantCard, tc.wantModel)
			}
			if plan.target.model != tc.wantModel || plan.target.card != tc.wantCard {
				t.Errorf("want gpu %s from %s, got gpu %s from %s",
					tc.wantCard, tc.wantModel, plan.target.card, plan.target.model)
			}
			if !strings.Contains(plan.target.reason, tc.wantReason) {
				t.Errorf("reason = %q, want it to say %q", plan.target.reason, tc.wantReason)
			}
		})
	}
}

// Which model a card belongs to, and which namespace to take it back in, are both
// read off the pod that holds it: the Deployment carries the pool, not the resolved
// card. And only a single named model is a card that can be given back - a job's own
// card is not a model to remove, and two pods on one card have no single owner.
func TestEvictHoldersNamesOneModelPerCard(t *testing.T) {
	cases := []struct {
		name string
		in   []podSpec
		want map[string]cardHolder
	}{
		{"a model pod names its model and its namespace",
			[]podSpec{loaded("gemma-4-26b-a4b", "1")},
			map[string]cardHolder{"1": {namespace: "default", model: "gemma-4-26b-a4b"}}},
		{"a gpu-job holds a card and names no model",
			[]podSpec{gpuJob(sref("1")).in("forecats")},
			map[string]cardHolder{"1": {namespace: "forecats"}}},
		{
			// A model pod with no app label is a card the eviction cannot name a
			// model for, and it is refused rather than guessed at from the pod's
			// generated name.
			name: "a model pod carrying no app label names no model",
			in:   []podSpec{model(sref("1"))},
			want: map[string]cardHolder{"1": {}},
		},
		{"a card two model pods hold has no single owner",
			[]podSpec{loaded("gemma-4-26b-a4b", "1"), loaded("swift-qwen3-8-27b", "1")},
			map[string]cardHolder{"1": {}}},
		{
			// The same model's two pods - a rollout mid-flight - is still one
			// model, and deleting its Deployment ends both.
			name: "two pods of one model name one model",
			in:   []podSpec{loaded("gemma-4-26b-a4b", "1"), loaded("gemma-4-26b-a4b", "1")},
			want: map[string]cardHolder{"1": {namespace: "default", model: "gemma-4-26b-a4b"}},
		},
		{
			// A finished pod is out of the accounting the same way the busy-card
			// scan puts it out: the card is free, not held by nobody.
			name: "a finished pod gives its card up",
			in:   []podSpec{podSpec{component: componentModel, ns: "default", model: "gemma-4-26b-a4b", phase: "Succeeded", env: sref("1")}},
			want: map[string]cardHolder{},
		},
		{"a spanning model pod owns every card it holds",
			[]podSpec{loaded("flash-next-strata-iq4xs-2gpu", "0,1")},
			map[string]cardHolder{"0": {namespace: "default", model: "flash-next-strata-iq4xs-2gpu"},
				"1": {namespace: "default", model: "flash-next-strata-iq4xs-2gpu"}}},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			pl := &podList{}
			if err := json.Unmarshal([]byte(pods(tc.in...)), pl); err != nil {
				t.Fatal(err)
			}
			if got := evictHolders(pl); !maps.Equal(got, tc.want) {
				t.Errorf("holders = %v, want %v", got, tc.want)
			}
		})
	}
}

// ---- the namespaces one placement spans -----------------------------------

// cardNamespaces is the whole of what a placement sees, so both halves of it are
// asserted here: its own namespace always, every fleet namespace once, and its own
// namespace not twice because the chart named it in both places.
func TestCardNamespacesIsOwnPlusTheFleetOnceEach(t *testing.T) {
	cases := []struct {
		own, fleet string
		want       []string
	}{
		{"forecats", "", []string{"forecats"}},
		{"forecats", "default", []string{"forecats", "default"}},
		{"forecats", "default,forecats", []string{"forecats", "default"}},
		{"default", "forecats,gpu", []string{"default", "forecats", "gpu"}},
	}
	for _, tc := range cases {
		if got := cardNamespaces(tc.own, tc.fleet); !slices.Equal(got, tc.want) {
			t.Errorf("cardNamespaces(%q, %q) = %v, want %v", tc.own, tc.fleet, got, tc.want)
		}
	}
}

// A scan of one namespace is what let a model and a render take the same card: the
// scan answered "free" for a card a pod in the other namespace already owned, and an
// eviction that cannot see the fleet has nothing to evict. Both namespaces are
// listed, and one namespace the API refused is an error rather than a fleet with no
// models in it.
func TestCardOwnerPodsListsEveryNamespaceAndFailsOnOne(t *testing.T) {
	var paths []string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		paths = append(paths, r.URL.Path)
		if strings.Contains(r.URL.Path, "/gpu/") {
			w.WriteHeader(http.StatusForbidden)
			fmt.Fprint(w, `{"kind":"Status","status":"Failure","message":"forbidden"}`)
			return
		}
		fmt.Fprint(w, pods())
	}))
	defer srv.Close()
	c := testClient(srv)

	if _, err := c.cardOwnerPods([]string{"forecats", "default"}); err != nil {
		t.Fatalf("cardOwnerPods: %v", err)
	}
	if want := []string{"/api/v1/namespaces/forecats/pods", "/api/v1/namespaces/default/pods"}; !slices.Equal(paths, want) {
		t.Errorf("listed %v, want %v", paths, want)
	}

	if _, err := c.cardOwnerPods([]string{"forecats", "gpu"}); err == nil {
		t.Error("a namespace whose list was refused read as a namespace with no card holders")
	} else if !strings.Contains(err.Error(), "gpu") {
		t.Errorf("the failure does not name the namespace that failed: %v", err)
	}
}

// ---- the evicting claim ----------------------------------------------------

// fakeFleet is the kube API an eviction reads and writes. The card-owner scan
// answers from `scans` and the "has that model's pod finished dying yet" poll from
// `remaining`, each once per look with the last entry repeating. Every write is
// recorded in full and every read path is kept: the delete is the whole of what the
// eviction does, so a claim that wrote somewhere else - scaled a Deployment, deleted
// a pod in the claim's own namespace, asked some third process for a card - is what
// these assertions catch.
type fakeFleet struct {
	scans     []string
	remaining []int
	looks     int
	polls     int
	// podDiesAt is when the polled pod disappears, for a scenario about a pod that
	// outlives the release wait: `remaining` answers until that much time has passed
	// since the first poll, so the pod's death is a moment and not a count of how
	// many looks the shim happened to make.
	podDiesAt time.Duration
	polledAt  time.Time
	reads     []string
	writes    []string
	// deploymentLabels is the eviction's cost source: the labels on the
	// Deployment each model's delete is about to touch. A model the map does not
	// name reads as a 404, which is a deployment that is already gone.
	deploymentLabels map[string]string
	// terminating answers the card-owner scan once the shim has deleted something:
	// the evicted model's pod carrying a deletionTimestamp. The API makes the pod
	// terminating because the Deployment is gone, so the fake ties the two together
	// rather than guessing how many looks the shim would need to get to the delete.
	// The answer ends when podDiesAt has passed since the delete: a pod that dies
	// is no longer terminating, and the card-owner scan is the thing that sees it.
	terminating string
	deletedAt   time.Time
	// live holds the labels of a Deployment this test's shim itself wrote, and
	// outranks deploymentLabels: a wake that re-created a Deployment is then read
	// back as the object the next eviction ranks on, not as the scenario seeded.
	live map[string]map[string]any
}

// deploymentsPath is the collection the eviction deletes and the wake creates. The
// fleet of every scenario here is `default`, which is what makes the claim's own
// namespace a different one.
const deploymentsPath = "/apis/apps/v1/namespaces/default/deployments"

// record applies a write to the live object, merge-patch included: a key named null
// is gone. A create names the object in its body, an update and a delete in the
// path. Without this the fake would keep answering a cost read from the seed and
// never show what the shim's own create left on the object.
func (f *fakeFleet) record(r *http.Request) {
	name, inCollection := strings.CutPrefix(r.URL.Path, deploymentsPath+"/")
	if !strings.HasPrefix(r.URL.Path, deploymentsPath) || (inCollection && strings.Contains(name, "/")) {
		return
	}
	if r.Method == http.MethodDelete {
		if inCollection {
			delete(f.live, name)
			f.deletedAt = time.Now()
		}
		return
	}
	var body struct {
		Metadata struct {
			Name   string         `json:"name"`
			Labels map[string]any `json:"labels"`
		} `json:"metadata"`
	}
	if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
		return
	}
	if !inCollection {
		name = body.Metadata.Name
	}
	if name == "" {
		return
	}
	if f.live == nil {
		f.live = map[string]map[string]any{}
	}
	stored, seen := f.live[name]
	if !seen {
		stored = map[string]any{}
		f.live[name] = stored
	}
	for key, value := range body.Metadata.Labels {
		if value == nil {
			delete(stored, key)
			continue
		}
		stored[key] = value
	}
}

func (f *fakeFleet) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		f.writes = append(f.writes, r.Method+" "+r.URL.Path)
		f.record(r)
		w.WriteHeader(http.StatusOK)
		return
	}
	f.reads = append(f.reads, r.URL.Path)
	// The two queries share a path: the set-form selector is the card-owner scan,
	// the equality pair is the poll for one model's pods.
	if strings.Contains(r.URL.Query().Get("labelSelector"), " in (") {
		defer func() { f.looks++ }()
		answer := f.scans[min(f.looks, len(f.scans)-1)]
		if f.terminating != "" && !f.deletedAt.IsZero() && (f.podDiesAt == 0 || time.Since(f.deletedAt) < f.podDiesAt) {
			answer = f.terminating
		} else if f.terminating != "" && !f.deletedAt.IsZero() && f.podDiesAt > 0 {
			answer = `{"items":[]}` // the pod is gone; the card-owner scan is what sees it
		}
		fmt.Fprint(w, answer)
		return
	}
	// A bare deployment read is the eviction's cost lookup: the label the ai chart
	// renders onto the Deployment the delete is about to touch.
	if name, found := strings.CutPrefix(r.URL.Path, deploymentsPath+"/"); found && !strings.Contains(r.URL.RawQuery, "labelSelector") {
		labels, ok := f.deploymentLabels[name]
		if stored, written := f.live[name]; written {
			asJSON, _ := json.Marshal(stored)
			labels, ok = string(asJSON), true
		}
		if !ok {
			w.WriteHeader(http.StatusNotFound)
			return
		}
		fmt.Fprintf(w, `{"metadata":{"name":%q,"labels":%s},"spec":{"selector":{"matchLabels":{}},"replicas":1},"status":{}}`, name, labels)
		return
	}
	defer func() { f.polls++ }()
	held := f.remaining[min(f.polls, len(f.remaining)-1)]
	if f.podDiesAt > 0 {
		if f.polledAt.IsZero() {
			f.polledAt = time.Now()
		} else if time.Since(f.polledAt) >= f.podDiesAt {
			held = 0
		}
	}
	fmt.Fprint(w, podsStillThere(held))
}

// logged runs fn with the package logger redirected into a buffer and returns what
// it wrote. An eviction's one log line is the operator's only view of why a card
// went the way it did, so its shape is behavior a test has to hold.
func logged(t *testing.T, fn func()) string {
	t.Helper()
	var buf bytes.Buffer
	out, flags := log.Writer(), log.Flags()
	log.SetOutput(&buf)
	log.SetFlags(0)
	defer func() { log.SetOutput(out); log.SetFlags(flags) }()
	fn()
	return buf.String()
}

// podsStillThere is a pod list of n pods.
func podsStillThere(n int) string {
	if n <= 0 {
		return `{"items":[]}`
	}
	item := `{"metadata":{"name":"dying"},"status":{"phase":"Running"}}`
	return `{"items":[` + strings.TrimSuffix(strings.Repeat(item+",", n), ",") + `]}`
}

// evictOptions is the flag set an eviction test runs with: the namespaces a claim
// spans and budgets short enough that a timeout is a test result and not a wait.
// The spec dir is gone from the eviction: the cost is the label on the Deployment.
func evictOptions(fleet string, window time.Duration) *options {
	return &options{namespace: "forecats", fleetNamespace: fleet,
		poll: time.Millisecond, evictDeadline: window}
}

// evictPool is the pool every eviction scenario is handed: the host's two cards,
// which is what leaves one of them takeable while the other is not.
var evictPool = []string{"0", "1"}

// Two cards, both full, one of them serving a request: the job takes the card whose
// model would be cheapest to bring back, and there is nobody else to ask. This is
// the case the last design waited out forever - it asked a router whether the model
// was idle, and a model with a request in flight is never idle.
func TestEvictTakesTheCheapestCardAndWritesOnlyTheDelete(t *testing.T) {
	fleet := &fakeFleet{
		scans:     []string{pods(loaded("gemma-4-26b-a4b", "0"), loaded("swift-qwen3-8-27b", "1"))},
		remaining: []int{1, 0},
		deploymentLabels: map[string]string{
			"gemma-4-26b-a4b":   `{"ai.mestruble.dev/reclaim-cost-seconds":"110"}`,
			"swift-qwen3-8-27b": `{"ai.mestruble.dev/reclaim-cost-seconds":"270"}`,
		},
	}
	srv := httptest.NewServer(fleet)
	defer srv.Close()

	err := newEvictor(testClient(srv), evictOptions("default", time.Minute), evictPool, "any").
		try(context.Background(), time.Minute)
	if err != nil {
		t.Fatalf("evict: %v", err)
	}
	// Exactly one card is taken: the fleet runs two models on two cards and the
	// render needs one, so one Deployment dies and it is the cheap one, in the
	// namespace the pod reported rather than the claim's own.
	want := []string{"DELETE /apis/apps/v1/namespaces/default/deployments/gemma-4-26b-a4b"}
	if !slices.Equal(fleet.writes, want) {
		t.Errorf("the cluster was written %v, want %v", fleet.writes, want)
	}
}

// A card another job holds is refused, and the model beside it is left alone: a
// claim that evicted a claim is two renders killing each other until one stops.
func TestEvictTakesTheModelBesideAJobAndNeverTheJob(t *testing.T) {
	fleet := &fakeFleet{
		deploymentLabels: map[string]string{
			"gemma-4-26b-a4b": `{"ai.mestruble.dev/reclaim-cost-seconds":"110"}`,
		},
		scans:     []string{pods(gpuJob(sref("0")).in("forecats"), loaded("gemma-4-26b-a4b", "1"))},
		remaining: []int{0},
	}
	srv := httptest.NewServer(fleet)
	defer srv.Close()

	err := newEvictor(testClient(srv), evictOptions("default", time.Minute), evictPool, "any").
		try(context.Background(), time.Minute)
	if err != nil {
		t.Fatalf("evict: %v", err)
	}
	want := []string{"DELETE /apis/apps/v1/namespaces/default/deployments/gemma-4-26b-a4b"}
	if !slices.Equal(fleet.writes, want) {
		t.Errorf("the cluster was written %v, want %v", fleet.writes, want)
	}
}

// Every card held by a job is a claim that waits. Nothing is deleted, and the
// refusal says so - the alternative is a nightly that takes the card out from under
// the only other render on the host.
func TestEvictRefusesToChooseBetweenTwoJobs(t *testing.T) {

	fleet := &fakeFleet{
		scans:     []string{pods(gpuJob(sref("0")).in("forecats"), gpuJob(sref("1")).in("forecats"))},
		remaining: []int{1},
	}
	srv := httptest.NewServer(fleet)
	defer srv.Close()

	err := newEvictor(testClient(srv), evictOptions("default", time.Minute), evictPool, "any").
		try(context.Background(), time.Minute)
	if err == nil || !strings.Contains(err.Error(), "not one named model") {
		t.Fatalf("want the refusal that names the job's card, got %v", err)
	}
	if len(fleet.writes) != 0 {
		t.Errorf("the eviction wrote %v to a fleet holding no model", fleet.writes)
	}
}

// A spec dir in which nothing can be read is a claim that still takes a card. The
// file will still be corrupt on the next attempt, so an attempt that failed over it
// would leave every card in the pool un-takeable forever, and a corrupt ConfigMap
// key is a static condition a fleet sits in every night until a human fixes it.
func TestEvictStillTakesACardBesideACorruptCostLabel(t *testing.T) {
	fleet := &fakeFleet{
		scans:     []string{pods(loaded("gemma-4-26b-a4b", "0"), loaded("qwen3-6-35b-iq4xs", "1"))},
		remaining: []int{1, 0},
		deploymentLabels: map[string]string{
			// A figure that is not a number: unmeasured, taken last, not refused.
			"gemma-4-26b-a4b":   `{"ai.mestruble.dev/reclaim-cost-seconds":"soon"}`,
			"qwen3-6-35b-iq4xs": `{"ai.mestruble.dev/reclaim-cost-seconds":"230"}`,
		},
	}
	srv := httptest.NewServer(fleet)
	defer srv.Close()

	err := newEvictor(testClient(srv), evictOptions("default", time.Minute), evictPool, "any").
		try(context.Background(), time.Minute)
	if err != nil {
		t.Fatalf("evict: %v", err)
	}
	// Which card is the whole assertion: a figure that is not a number leaves the
	// model unmeasured, and unmeasured ranks behind the card this host priced.
	want := []string{"DELETE /apis/apps/v1/namespaces/default/deployments/qwen3-6-35b-iq4xs"}
	if !slices.Equal(fleet.writes, want) {
		t.Errorf("the cluster was written %v, want the priced card only: %v", fleet.writes, want)
	}
}

// The line an eviction leaves in the log is the only record of why a card went the
// way it did, and it has to say what the ranking knew. A model nothing measured is
// taken for the reason it has no figure; printing "costs least to bring back (0s)"
// for it claims a measurement this host never took, and sends whoever reads the log
// looking for a cost of zero instead of for the missing label.
func TestEvictLogsTheReasonForAnUnmeasuredCard(t *testing.T) {
	fleet := &fakeFleet{
		scans:     []string{pods(loaded("gemma-4-26b-a4b", "0"))},
		remaining: []int{0},
		deploymentLabels: map[string]string{
			// A Deployment the chart rendered with no cost at all: un-priced,
			// which is not the same fact as zero.
			"gemma-4-26b-a4b": `{}`,
		},
	}
	srv := httptest.NewServer(fleet)
	defer srv.Close()

	var err error
	lines := logged(t, func() {
		err = newEvictor(testClient(srv), evictOptions("default", time.Minute), evictPool, "any").
			try(context.Background(), time.Minute)
	})
	if err != nil {
		t.Fatalf("evict: %v", err)
	}
	for _, want := range []string{"no measured cost", "no reclaim-cost label on the deployment"} {
		if !strings.Contains(lines, want) {
			t.Errorf("the eviction never said %q: %s", want, lines)
		}
	}
	for _, never := range []string{"costs least", "(0s)"} {
		if strings.Contains(lines, never) {
			t.Errorf("the eviction logged %q for a model nothing measured: %s", never, lines)
		}
	}
}

// The eviction ranks on the Deployment its delete touches, and a wake re-creates
// that very object from the spec the chart rendered. Measured 2026-12-03: the
// re-created Deployment carried no reclaim-cost label, so every model that had ever
// been evicted ranked unmeasured for the rest of its life - and a nightly whose one
// eviction woke nothing could not get a card all night.
func TestARewokenDeploymentStillCarriesTheCostTheEvictionRanksOn(t *testing.T) {
	fleet := &fakeFleet{
		scans:     []string{pods(loaded("gemma-4-26b-a4b", "0"))},
		remaining: []int{0},
	}
	srv := httptest.NewServer(fleet)
	defer srv.Close()
	c := testClient(srv)
	spec := summonableSpec(t, "gemma-4-26b-a4b", "110")

	// Wake, evict, wake again: the second wake is the re-creation that used to lose
	// the label, and the eviction after it is what reads the label back.
	for wake := 1; wake <= 2; wake++ {
		if err := c.applyDeployment("default", "gemma-4-26b-a4b", "0", spec, nil); err != nil {
			t.Fatalf("wake %d: %v", wake, err)
		}
		var err error
		lines := logged(t, func() {
			err = newEvictor(c, evictOptions("default", time.Minute), evictPool, "any").try(context.Background(), time.Minute)
		})
		if err != nil {
			t.Fatalf("evict after wake %d: %v", wake, err)
		}
		if !strings.Contains(lines, "costs least to bring back (110s)") {
			t.Errorf("after wake %d the eviction ranked on something other than the spec's figure: %s", wake, lines)
		}
	}
}

// A delete the API accepted is not the card coming back: the pods go the way their
// owner's garbage collector takes them, and one still terminating still holds its
// VRAM. So the eviction confirms against the pod, and when the pod never goes it
// says who has to decide about the card - a human, not a claim that waited two
// minutes and is not feeling forceful.
func TestEvictDoesNotTakeACardOnTheDeleteResponseAlone(t *testing.T) {
	fleet := &fakeFleet{
		scans:     []string{pods(loaded("gemma-4-26b-a4b", "0"))},
		remaining: []int{1}, // still there on every look
		deploymentLabels: map[string]string{
			"gemma-4-26b-a4b": `{"ai.mestruble.dev/reclaim-cost-seconds":"110"}`,
		},
	}
	srv := httptest.NewServer(fleet)
	defer srv.Close()

	err := newEvictor(testClient(srv), evictOptions("default", 20*time.Millisecond), evictPool, "any").
		try(context.Background(), time.Minute)
	if err == nil {
		t.Fatal("the eviction reported a card the pod never gave up")
	}
	for _, want := range []string{"gemma-4-26b-a4b", "gpu 0", "delete pod", "--force"} {
		if !strings.Contains(err.Error(), want) {
			t.Errorf("the failure does not say %s: %v", want, err)
		}
	}
	if len(fleet.writes) != 1 {
		t.Errorf("the cluster was written %d times; one delete is the bound: %v", len(fleet.writes), fleet.writes)
	}
}

// A spanning claim wants every card of its pool at once. Evicting one model gets it
// no closer, and evicting several to race for the pool is not one decision, so the
// attempt is not made and nothing is written.
func TestEvictNeverUnloadsAFleetForASpanningClaim(t *testing.T) {

	fleet := &fakeFleet{scans: []string{pods(loaded("gemma-4-26b-a4b", "0"))}, remaining: []int{1}}
	srv := httptest.NewServer(fleet)
	defer srv.Close()

	o := evictOptions("default", time.Minute)
	err := newEvictor(testClient(srv), o, evictPool, "all").try(context.Background(), time.Minute)
	if err == nil || !strings.Contains(err.Error(), "spanning") {
		t.Fatalf("want the refusal for a spanning claim, got %v", err)
	}
	if len(fleet.writes) != 0 {
		t.Errorf("the eviction wrote %v without a card to take", fleet.writes)
	}
}

// ---- the claim around the eviction -----------------------------------------

// An eviction that frees a card is followed by the claim that takes it: the cycle
// re-scans after the attempt instead of going back to sleep on the poll.
func TestClaimCycleClaimsTheCardAnEvictionFreed(t *testing.T) {
	looks := 0
	scan := func(context.Context) (map[string]bool, error) {
		looks++
		if looks == 1 {
			return map[string]bool{"1": true}, nil
		}
		return map[string]bool{}, nil
	}
	claimed := ""
	card, err := claimCycle(context.Background(), t.TempDir()+"/cards.lock", scan, []string{"1"}, "1", "any",
		refusalBudget, time.Millisecond,
		func(context.Context, time.Duration) error { return nil },
		func(card string, _ time.Time) error { claimed = card; return nil }, nil)
	if err != nil {
		t.Fatalf("claim: %v", err)
	}
	if card != "1" || claimed != "1" {
		t.Errorf("claim = %q, the command was told %q; want the evicted card 1", card, claimed)
	}
}

// A card that is already free is claimed without asking anyone to give anything up:
// the eviction belongs to the round that found nothing, and a claim that evicted on
// the way to a free card would put a model to sleep for a card it never needed.
func TestClaimCycleNeverEvictsWhenACardIsAlreadyFree(t *testing.T) {
	evictions := 0
	claimed := ""
	card, err := claimCycle(context.Background(), t.TempDir()+"/cards.lock", scanOf(),
		[]string{"0", "1"}, "0,1", "any", refusalBudget, time.Millisecond,
		func(context.Context, time.Duration) error {
			evictions++
			return nil
		},
		func(card string, _ time.Time) error { claimed = card; return nil }, nil)
	if err != nil {
		t.Fatalf("claim: %v", err)
	}
	if card != "0" || claimed != "0" {
		t.Errorf("claim = %q, the command was told %q; want the free card 0", card, claimed)
	}
	if evictions != 0 {
		t.Errorf("evictions = %d, want 0: a free card is claimed, not taken from a model", evictions)
	}
}

// An eviction that takes nothing is neither a failure nor a second attempt: the
// claim waits under the flock and the card-wait budget exactly as it did before
// eviction existed, and it asks once rather than working down the fleet.
func TestClaimCycleWaitsWhenTheEvictionTakesNothing(t *testing.T) {
	attempts := 0
	claimed := false
	_, err := claimCycle(context.Background(), t.TempDir()+"/cards.lock", scanOf(model(sref("1"))),
		[]string{"1"}, "1", "any", refusalBudget, 5*time.Millisecond,
		func(context.Context, time.Duration) error { attempts++; return errors.New("nothing to take") },
		func(string, time.Time) error { claimed = true; return nil }, nil)
	if err == nil || !strings.Contains(err.Error(), `no free card in pool "1"`) {
		t.Fatalf("want the ordinary refusal to wait, got %v", err)
	}
	if attempts != 1 {
		t.Errorf("the eviction was attempted %d times; a second attempt is a second model put to sleep for one card", attempts)
	}
	if claimed {
		t.Error("the command was handed a card nobody released")
	}
}

// A wake waiting for a card whose model gains a pod mid-wait adopts it instead:
// a concurrent wake of the same model placed it, so waiting on - and evicting
// for - a card the model no longer needs is the burn the 2026-12-03 review
// caught. Convergence is one poll: the round after the pod appears adopts it,
// with no card claimed. An eviction spent on an earlier round stays spent - the
// pod did not exist when it was attempted - so the bound asserted here is "at
// most one", the same once-only bound the eviction attempt carries.
func TestClaimCycleAdoptsTheModelAConcurrentWakePlaced(t *testing.T) {
	rounds := 0
	attempts := 0
	claimed := false
	podUp := func() bool { rounds++; return rounds >= 2 }
	_, err := claimCycle(context.Background(), t.TempDir()+"/cards.lock", scanOf(model(sref("1"))),
		[]string{"1"}, "1", "any", refusalBudget, time.Millisecond,
		func(context.Context, time.Duration) error { attempts++; return nil },
		func(string, time.Time) error { claimed = true; return nil }, podUp)
	if !errors.Is(err, errAdopted) {
		t.Fatalf("want the adopted ending, got %v", err)
	}
	if attempts > 1 {
		t.Errorf("the eviction was attempted %d times for a model whose pod had appeared after the first", attempts)
	}
	if claimed {
		t.Error("the wake claimed a card for a pod that already exists")
	}
}

// claimAgainstFleet is the wiring a claim runs: one evictor, its scan correction
// around the fleet scan, and itself as the claim's one eviction attempt. The lost
// night of 2026-12-03 sat between the two halves, so a test of try() alone or of
// claimCycle() alone stayed green over it.
func claimAgainstFleet(t *testing.T, c *client, pool string, window, budget time.Duration) (string, bool, error) {
	t.Helper()
	o := evictOptions("default", window)
	ev := newEvictor(c, o, splitCards(pool), "any") // one pool for both halves, as in cmdClaim
	claimed := false
	card, err := claimCycle(context.Background(), t.TempDir()+"/cards.lock",
		ev.holdUnreleased(c.scanCards(cardNamespaces(o.namespace, o.fleetNamespace))),
		splitCards(pool), pool, "any", budget, time.Millisecond, ev.try,
		func(string, time.Time) error { claimed = true; return nil }, nil)
	return card, claimed, err
}

// The 2026-12-03 nightly's attempt 1: the eviction deleted the Deployment, the
// model's llama-server spent the pod's whole termination grace in SIGTERM cleanup,
// and the release wait expired one second before the pod died. The card was free one
// second later and the claim was gone, and the next attempt waited 15 minutes for a
// card nobody held. A card freed late is a card this claim can still take.
func TestClaimTakesTheCardWhosePodDiedAfterTheReleaseWait(t *testing.T) {
	dying := loaded("gemma-4-26b-a4b", "0")
	dying.deleting = true // the API's own answer once the Deployment is gone
	fleet := &fakeFleet{
		scans:       []string{pods(loaded("gemma-4-26b-a4b", "0"))},
		terminating: pods(dying),
		remaining:   []int{1},
		podDiesAt:   40 * time.Millisecond,
		deploymentLabels: map[string]string{
			"gemma-4-26b-a4b": `{"ai.mestruble.dev/reclaim-cost-seconds":"110"}`,
		},
	}
	srv := httptest.NewServer(fleet)
	defer srv.Close()

	var card string
	var claimed bool
	var err error
	lines := logged(t, func() {
		card, claimed, err = claimAgainstFleet(t, testClient(srv), "0", 20*time.Millisecond, 2*time.Second)
	})

	if err != nil || !claimed || card != "0" {
		t.Fatalf("claim = %q, command ran=%v, err = %v; want the card whose pod died after the wait", card, claimed, err)
	}
	if !strings.Contains(lines, "is still held by gemma-4-26b-a4b") {
		t.Errorf("the release wait never expired, so this never reached the case it is about: %s", lines)
	}
	// The order is the behavior: the wait expired, the claim kept the card out of its
	// rounds, and only a confirmed-gone pod let the next round place on it. Placing on
	// the strength of the scan alone puts the render on a card still holding VRAM.
	if expired, freed := strings.Index(lines, "is still held by"), strings.Index(lines, "gpu 0 is free"); freed < 0 || freed < expired {
		t.Errorf("the claim placed before it saw the pod go: %s", lines)
	}
	want := []string{"DELETE /apis/apps/v1/namespaces/default/deployments/gemma-4-26b-a4b"}
	if !slices.Equal(fleet.writes, want) {
		t.Errorf("the cluster was written %v, want the one delete: %v", fleet.writes, want)
	}
}

// A pod that never dies is a card this claim waits out and never takes: that is what
// the release wait's failure line promises, and placing anyway is a render sitting in
// cudaMalloc on a card whose process still holds the VRAM. The claimer still deletes
// exactly one object, and it is the Deployment.
func TestClaimNeverPlacesOnACardWhosePodNeverWent(t *testing.T) {
	dying := loaded("gemma-4-26b-a4b", "0")
	dying.deleting = true
	fleet := &fakeFleet{
		scans:       []string{pods(loaded("gemma-4-26b-a4b", "0"))},
		terminating: pods(dying),
		remaining:   []int{1}, // still there on every look, forever
		deploymentLabels: map[string]string{
			"gemma-4-26b-a4b": `{"ai.mestruble.dev/reclaim-cost-seconds":"110"}`,
		},
	}
	srv := httptest.NewServer(fleet)
	defer srv.Close()

	var card string
	var claimed bool
	var err error
	lines := logged(t, func() {
		card, claimed, err = claimAgainstFleet(t, testClient(srv), "0", 20*time.Millisecond, refusalBudget)
	})

	if err == nil || !strings.Contains(err.Error(), `no free card in pool "0"`) {
		t.Fatalf("claim = %q, err = %v; want the refusal that names the pool", card, err)
	}
	if claimed {
		t.Errorf("the command was handed gpu %q while its pod still held the VRAM", card)
	}
	for _, want := range []string{"is still held by gemma-4-26b-a4b", "will not place on the card"} {
		if !strings.Contains(lines, want) {
			t.Errorf("the claim never said %q: %s", want, lines)
		}
	}
	want := []string{"DELETE /apis/apps/v1/namespaces/default/deployments/gemma-4-26b-a4b"}
	if !slices.Equal(fleet.writes, want) {
		t.Errorf("the cluster was written %v; the claimer deletes the Deployment once and never the pod", fleet.writes)
	}
}

// Waiting the evicted pod out is not the same as parking on it: the corrected scan
// holds one card, and a second card that frees itself while the pod is still dying is
// taken by the next round. The shape this replaces - spending the rest of --card-wait
// inside the release wait - loses that card.
func TestClaimTakesAnotherCardWhileTheEvictedPodIsStillDying(t *testing.T) {
	dying := loaded("gemma-4-26b-a4b", "0")
	dying.deleting = true
	fleet := &fakeFleet{
		// Card 0 is the model the eviction takes; card 1 is a render that finishes.
		scans:       []string{pods(loaded("gemma-4-26b-a4b", "0"), gpuJob(sref("1")).in("forecats"))},
		terminating: pods(dying),
		remaining:   []int{1}, // the evicted pod never goes
		deploymentLabels: map[string]string{
			"gemma-4-26b-a4b": `{"ai.mestruble.dev/reclaim-cost-seconds":"110"}`,
		},
	}
	srv := httptest.NewServer(fleet)
	defer srv.Close()

	var card string
	var claimed bool
	var err error
	lines := logged(t, func() {
		card, claimed, err = claimAgainstFleet(t, testClient(srv), "0,1", 20*time.Millisecond, refusalBudget)
	})

	if err != nil || !claimed || card != "1" {
		t.Fatalf("claim = %q, command ran=%v, err = %v; want the card that freed itself: %s", card, claimed, err, lines)
	}
	if !strings.Contains(lines, "is still held by gemma-4-26b-a4b") {
		t.Errorf("the eviction never went waiting, so this never reached the case it is about: %s", lines)
	}
}

// ---- the wake that carries a job's allowance --------------------------------

// The 2026-12-03 nightly's second failure: the render held one card, a coding
// session served on the other, and the render's own research call woke a model that
// could get neither, so the nightly drew the table it falls back to when the model
// never comes. A wake made in the job's name takes the card the job's budget already
// pays for — from the model, and never from the render beside it — and the render
// gets the answer that draws the panel.
func TestAWakeMadeForAJobTakesTheCardTheJobPaysFor(t *testing.T) {
	dir := t.TempDir()
	wakeSpec(t, dir, wakeModel, "0,1")
	kc := &fakeWake{
		replicas:          map[string]int{"gemma-4-26b-a4b": 1},
		costs:             map[string]string{"gemma-4-26b-a4b": "110"},
		fleet:             []podSpec{loaded("gemma-4-26b-a4b", "0"), gpuJob(sref("1")).in("forecats")},
		podAppearsAtProbe: 1,
		answers:           []readyAnswer{{ip: "10.42.0.17"}},
	}
	o := wakeOptions(dir, dir+"/cards.lock", time.Minute, time.Minute)
	o.fleetNamespace = "forecats"
	o.evictDeadline = time.Minute
	o.job = "forecats-nightly"

	if _, err := wake(context.Background(), kc, o, jobWakeFor(kc, o)); err != nil {
		t.Fatalf("wake: %v", err)
	}
	if kc.placedOn != "0" {
		t.Errorf("the wake placed on gpu %q, want the card the model held", kc.placedOn)
	}
	want := []string{"default/gemma-4-26b-a4b"}
	if !slices.Equal(kc.deletes, want) {
		t.Errorf("the fleet was written %v, want %v: a card a job holds is never a model to evict",
			kc.deletes, want)
	}
}

// The same fleet, and the rule that survives it: a wake that names no job — every
// wake the router runs — waits for a card instead of taking one. Two models
// evicting each other is the swap storm, and nothing about this fleet lets one
// model's wake delete another's Deployment.
func TestAWakeByAModelNeverEvictsAnotherModel(t *testing.T) {
	dir := t.TempDir()
	wakeSpec(t, dir, wakeModel, "0,1")
	kc := &fakeWake{
		replicas: map[string]int{"gemma-4-26b-a4b": 1, "qwen3-6-35b-iq4xs": 1},
		costs:    map[string]string{"gemma-4-26b-a4b": "110", "qwen3-6-35b-iq4xs": "90"},
		fleet:    []podSpec{loaded("gemma-4-26b-a4b", "0"), loaded("qwen3-6-35b-iq4xs", "1")},
	}
	o := wakeOptions(dir, dir+"/cards.lock", 30*time.Millisecond, time.Minute)
	o.fleetNamespace = "forecats"
	o.evictDeadline = time.Minute

	_, err := wake(context.Background(), kc, o, jobWakeFor(kc, o))

	if err == nil || !strings.Contains(err.Error(), `no free card in pool "0,1"`) {
		t.Fatalf("wake = %v, want the wait that spends the card-wait budget", err)
	}
	if len(kc.deletes) != 0 {
		t.Errorf("a model wake deleted %v; a wake by one model never touches another model's Deployment",
			kc.deletes)
	}
	if kc.placedOn != "" {
		t.Errorf("the wake placed on gpu %q while every card of its pool was held", kc.placedOn)
	}
}

// The wake's eviction is the claim's, corrections included: a pod that outlives its
// Deployment keeps its card out of this wake's rounds, and the wake waits out its
// budget rather than placing a model on a card whose VRAM is still spoken for.
func TestAWakeMadeForAJobNeverPlacesOnACardWhosePodNeverWent(t *testing.T) {
	dir := t.TempDir()
	wakeSpec(t, dir, wakeModel, "0,1")
	kc := &fakeWake{
		replicas:          map[string]int{"gemma-4-26b-a4b": 1},
		costs:             map[string]string{"gemma-4-26b-a4b": "110"},
		fleet:             []podSpec{loaded("gemma-4-26b-a4b", "0"), gpuJob(sref("1")).in("forecats")},
		linger:            true,
		podAppearsAtProbe: 1,
		answers:           []readyAnswer{{ip: "10.42.0.17"}},
	}
	o := wakeOptions(dir, dir+"/cards.lock", 200*time.Millisecond, time.Minute)
	o.fleetNamespace = "forecats"
	o.evictDeadline = 20 * time.Millisecond
	o.job = "forecats-nightly"

	var err error
	lines := logged(t, func() { _, err = wake(context.Background(), kc, o, jobWakeFor(kc, o)) })

	if err == nil || !strings.Contains(err.Error(), `no free card in pool "0,1"`) {
		t.Fatalf("wake = %v, want the refusal that names the pool", err)
	}
	if kc.placedOn != "" {
		t.Errorf("the wake placed on gpu %q, whose pod still holds the VRAM", kc.placedOn)
	}
	if !strings.Contains(lines, "will not place on the card") {
		t.Errorf("the wake never said it would not place on the card: %s", lines)
	}
	want := []string{"default/gemma-4-26b-a4b"}
	if !slices.Equal(kc.deletes, want) {
		t.Errorf("the fleet was written %v, want the one Deployment delete: %v", kc.deletes, want)
	}
}
