{
  "epic": "nix-config-vew \u2014 the nightly under contention",
  "outcome": "The contested nightly is LIVE-VERIFIED: the render published a generated panel while one card served.",
  "commits": 7,
  "tickets": 7,
  "live_test": "2026-12-03 backfill under serving load = generated panel",
  "mechanism": "claim takes GPU1, job-scoped wake evicts flash-next by the ranked rules, gemma wakes, render publishes",
  "key_rule": "a job's budget pays for the eviction its wake makes; two MODELS still never evict each other"
}
