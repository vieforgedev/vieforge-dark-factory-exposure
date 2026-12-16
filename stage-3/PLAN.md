# Stage 3 PLAN — Exposure: dependencies, `via`, atomic bundles, `as_of`

Repo: D:\Hackathon_Strike_Lab\band-work\exposure-result ; stage dir: ...\stage-3
Specs (authoritative; builder must read stage-1.md, stage-2.md, stage-3.md fully):
D:\Hackathon_Strike_Lab\external\starfield-buildathon-2026\challenges\exposure\spec\
Sim/scoring: ...\challenges\exposure\test\world_3.py, held.py. Venv: ...\external\starfield-buildathon-2026\.venv\Scripts\python.exe

## Layout
stage-3/{app/ (copied from stage-2/app then extended), tests/, Dockerfile, RUN.md, bench/BENCHMARK.md, bench/run_bench.py}
Copy ONLY stage-2/app, tests, Dockerfile, RUN.md. Never touch stage-1/, stage-2/, AUDIT_REPORT.md, PLAN/DECISIONS/STATE.

## Acceptance criteria
- AC-1 Release `requires`: optional list 0..10 of {package, range{introduced,fixed}} (exactly these keys; unknown fields at any level -> 422 validation_failed). Same ecosystem implied. Reject self-requirement, duplicate required package, >10, non-list, invalid versions/ranges (A3 range rules in ecosystem order; introduced<fixed when both set). Required package need not have a release. Keep Stage 1/2 validation precedence unchanged; requires validated at the same stage as other release body fields.
- AC-2 Every release response (create, replay, list/get, export) always includes `requires` ([] when none). Idempotent replay returns stored response verbatim.
- AC-3 `via` on every exposure object: for deployment, running packages P; edge A->B when A's running release requires B (regardless of whether it holds; the spec says "requires"). Top-level = running packages not required by any other running package. via(x) = sorted (package order) distinct top-level packages that reach x via edges among running packages, including x if top-level; [] otherwise (pure cycle). Compute with reverse BFS per exposure's package; cache per deployment state.
- AC-4 `as_of` on GET /exposures, GET /summary, GET /deployments/{id}. Integer (reject bool, floats, strings, negatives, empty) with min_as_of <= as_of <= max_day; else 422 validation_failed. On /exposures validated AFTER limit and after (so bad limit wins). min_as_of = 0 after reset, = imported max day after Stage-2 import (Stage-3 import: restore stored min_as_of / history, see AC-6). Other query params still apply with as_of.
- AC-5 Historical reconstruction: state at end of day as_of = after all requests with day <= as_of (and nothing later). Implement by event-sourcing: every state-changing record (scan, release, yank, advisory, criticality, window, freeze, plan/apply, etc.) already carries a `day`; keep an append-only per-day-tagged history (or snapshots at end of each day) and replay to day as_of. Exposure open at end of as_of with then-version, via, opened_day, fix_by, exploited = exploited_day <= as_of, overdue = as_of > fix_by. Summary day = as_of, counts+risk using weights on that day (A11). Deployment: criticality & windows as then, latest scan <= as_of, last_scan_day (null if none). Ordering of events within the same day is by arrival sequence. Ensure a late-arriving request with a lower day (if allowed by earlier stages) is handled per stage-1/2 day rules (read them).
- AC-6 `POST /_test/import` accepts Stage-3 export AND Stage-2 export (detect by absence of requires/stage marker; do not trust a version flag alone). Stage-2 import: releases get requires [], ecosystems preserved, quarter continues from the export (day, ids, counters), every prior idempotency response repeated verbatim, min_as_of = highest day recorded by document (as_of below -> 422). Stage-3 export must include everything needed to round-trip (history, requires, min_as_of, idempotency store). Explicit regression test: Stage-2 export -> Stage-3 import -> as_of floor check, replay verbatim, requires [] in releases.
- AC-7 Plans Rule 3 (bundle atomicity): after a deployment's upgrades in a plan are applied together on `day`, every requirement of each upgraded package holds (against post-upgrade versions of the deployment), and every requirement ON an upgraded package holds (every running package that requires it, using its post-upgrade version). Previously-broken requirements untouched by the upgrade need not hold? -> Only requirements of/on upgraded packages are checked. All earlier rules (newer, non-yanked, windows, freeze, slots, one-per-package, A1 rules 1,2,5...) remain.
- AC-8 Rule 4: plan uses fewer than `slots` slots only if NO set of upgrades of one deployment, that Rule 3 allows to add to the plan together (incl. shared-slot accounting), would close an open exposure. Completeness pass is mandatory after optimization.
- AC-9 Starting policy (stage-3 "A starting policy") is the baseline used by simulator/benchmarks; implemented in bench harness only if needed (the world_3 module likely supplies it).
- AC-10 All Stage 1/2 behavior intact: 4 ecosystems & version orders, yanks, freezes, offline GET /dashboard (self-contained, no external assets, show via/as_of optional), SIGKILL durability (fsync'd WAL/atomic write, replay on boot), 50 concurrent requests < 1.0s (single lock or ordered writer), /plans latency < 1.0s at max scale.

## Validation precedence / strict rules
Keep stage-1/2 order (auth/shape -> query params -> body fields -> existence -> state conflicts). Unknown fields => 422 validation_failed everywhere new (release body, requires items, range). 404 vs 422 ordering for GET /deployments/{id}?as_of: follow stage-1 convention for existing endpoints (validate query then lookup unless stage spec says otherwise; builder documents choice in DECISIONS comments in RUN.md).

## Durability & concurrency
Reuse stage-2 storage. Extend persisted records with requires and per-event day/seq. Single global lock around mutations; reads on snapshot copies. as_of replay cached per (as_of, seq) invalidated by mutation counter.

## Optimizer (/plans)
Goal: beat starting policy across world_3 profiles standard/shared/staggered while strictly rule-compliant and deterministic.
1. For each eligible non-frozen deployment (window open on day) and open exposure, enumerate minimal atomic bundles: choose target version for exposed package (newer, non-yanked, closes exposure — outside advisory range), then close requirement violations by co-upgrading required packages (to versions in range) and requiring packages (to newer releases whose requires hold), iterating to a fixed point with small bounded search (DFS, depth/branch caps, pick minimal count; deterministic tie-breaks by version order then name). Validate full Rule 3 on the resulting set.
2. Slot accounting: slot key = (ecosystem, package, version) shared across fleet (verify exact sharing semantics in stage-1/2 A1 rules); bundle cost = number of keys not already in today's plan.
3. Value = sum of marginal avoided expected risk of exposures closed (freeze-aware horizon, 5x overdue, 10x exploited, criticality weights A11, per held.py/world_3 loss model). Greedy by value / max(incremental_slots, eps); zero-incremental-slot bundles taken first and re-scanned after every addition (closure loop).
4. After greedy, apply zero-cost sweep: for every deployment, any upgrade of an already-paid key that closes/benefits and passes Rule 3 is added (also fixes Rule 4 intent, and avoids breaking later bundles).
5. Rule 4 completeness: while slots remain, add best remaining valid single-deployment bundle that closes >=1 open exposure if its incremental cost <= remaining slots; if cost > remaining, a cheaper bundle must be tried; repeat to fixed point.
6. Respect time budget (<1.0s at max scale): precompute per-package release index, memoize bundles per (deployment state signature), cap search.
7. Plans must remain a valid output even where bundles interact within the same deployment (merge bundles of one deployment and re-validate Rule 3 on the union; reject merge if fails).

## Benchmark (bench/BENCHMARK.md)
Script bench/run_bench.py: for profile in standard, shared, staggered and seeds 1..3 run world_3.make_quarter(seed, profile=...) against the app, compute held.quarter_score(loss, start_loss); record per-run score, mean per profile, and max-scale /plans latency. Must be > start policy loss (score > 0) on all profiles; report honestly. Never write AUDIT_REPORT.md.

## Tests (tests/)
Stage-1/2 tests carried over and passing; new: requires validation matrix; always-present requires; via (diamond, shared dep, cycle -> [], top-level self, no-release required); as_of matrix (bounds, precedence after limit/after, past reconstruction for exposures/summary/deployment, exploited/overdue flips, windows/criticality history, last_scan_day null); import Stage-2 -> Stage-3 incl floor; Stage-3 export/import round trip; plan Rule 3 spec example (3 slots closes with bundle libz 1.1.0 + api 2.0.0 + worker 2.0.0; 2 slots leaves open; libz 2.0.0 never chosen); Rule 4 completeness; shared-slot dedupe; SIGKILL durability; 50 concurrent < 1s.

## Verification
cd stage-3; <venv python> -m pytest tests -q
Harness (one at a time): powershell -ExecutionPolicy Bypass -File D:\Hackathon_Strike_Lab\scripts\run_harness_isolated_vm.ps1 -Track exposure -RepoDir D:\Hackathon_Strike_Lab\band-work\exposure-result -Stage 3
Pass: stage 1/2/3 pass, claimed stage 3, HARNESS_EXIT_CODE=0, stage-1 & stage-2 untouched (stage-4 fail is expected). Logs: D:\Hackathon_Strike_Lab\band-work\checks\<runId>\<runId>\stage-3.log.
Commit to git (stage-3 files only, after verification).
