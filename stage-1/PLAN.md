# Exposure Stage 1 — PLAN

Spec: D:\Hackathon_Strike_Lab\external\starfield-buildathon-2026\challenges\exposure\spec\stage-1.md (sections 1..14).
Stage dir: D:\Hackathon_Strike_Lab\band-work\exposure-result\stage-1 (no nested .git). No stage-2+ features.

## Layout
stage-1/
- Dockerfile (python:3.12-slim, stdlib only preferred; CMD runs server; honours $PORT; EXPOSE; data dir /data, VOLUME)
- RUN.md (docker build + docker run -e PORT=8080 -p 8080:8080 -v data:/data)
- app/versions.py   parse/compare/inside range, fix_by bands, name/id regexes
- app/store.py      durable state: SQLite WAL, synchronous=FULL, single write lock, BEGIN IMMEDIATE; or fsync'd append-only journal + in-memory state. Every ack'd write committed BEFORE response sent.
- app/domain.py     state transitions: reset, tokens, releases, advisories, exploited, scans, changes, exposures, summary, plans
- app/planner.py    optimizer (see below)
- app/api.py        HTTP server (ThreadingHTTPServer or equivalent), routing, validation, auth, idempotency, error envelope
- app/export.py     export/import (+ validation)
- tests/            pytest unit + HTTP tests; bench/bench.py runs world_1 seeds 1..5
- AUDIT_REPORT.md   (builder/auditor) per-seed scores, mean, slowest latency

## Validation precedence (every endpoint)
token(401) -> caller permission(403) -> path ids(404; team vs other team's deployment = 404) -> body (422; unknown fields at any object level = 422; wrong types incl. bool-as-int rejected) -> Idempotency-Key header (422 missing/invalid 1..200 chars; replay if same caller+key: same path+body -> stored status+body, else 409 idempotency_key_reuse) -> stale_time(409; day < max accepted) -> state checks (409 already_released/already_exists/already_exploited/unknown_release/token_taken/already_planned, 404 etc.).
Note: header validity is a 422 but ordering vs body: body first, then key (per §4). Replay lookup occurs after body validation and before stale_time. Refusals (4xx from stale_time/state) are stored and replayed; 401/403/404/422 are not stored.
Highest accepted day rises only with 200/201. Day is int>=0 (bool rejected).
Idempotency scope: caller identity (feed/scanner/ops/team:<id>), not token. Fingerprint = method+path+canonical body. Persisted durably, included in export.

## AC
AC-1 /health 200 when ready (<60s start). PORT env respected.
AC-2 Error envelope exact; unknown field/missing/wrong type/out of range = 422 validation_failed.
AC-3 Version strict: ^(0|[1-9]\d{0,8})\.(same)\.(same)$, numeric compare. Ranges: 1..10, introduced/fixed both keys required (null ok), introduced<fixed if both else 422. Inside logic per §3.
AC-4 Names ^[a-z0-9][a-z0-9-]{0,63}$; ids ^[A-Za-z0-9_.:-]{1,64}$ (use fullmatch; beware trailing newline `$`).
AC-5 /_test/reset: validates (unique non-empty ids and tokens across all teams+feed/scanner/ops tokens, criticality 1..5, windows non-empty distinct 0..6, team refs valid, unknown fields 422), replaces everything incl. idempotency history, max day 0, 204; invalid changes nothing. 10s timeout.
AC-6 Auth: /health and /_test/* need no token; others Bearer; 401 missing/unknown; 403 known-not-allowed; roles per §5 table. Team reading another team's deployment/exposures filter = 404.
AC-7 POST /tokens (ops): exactly one of role|feed|scanner plus team_id... interpret: body = {team_id, token, day} for team token, or {feed:true? }. Builder: body keys allowed {"token","day"} + exactly one of "team_id" / "feed" / "scanner" (feed/scanner as true/ truthy marker; accept `role` also per spec wording "exactly one of role, feed or scanner"). Decide: exactly one of team_id(string) | feed(bool true) | scanner(bool true); unknown/ambiguous = 422; unknown team 404; token held now or ever by anyone (incl. reset tokens, rotated-away tokens) = 409 token_taken. Old token becomes unknown. Response {"token":{"team_id":..,"day":..}} (for feed/scanner echo the selector key analogously, no token). Keep rotation history in state and export. Builder must read §5 carefully and pick the most literal reading, accepting both `role` ("feed"/"scanner"/"team"?) if unambiguous.
AC-8 POST /releases: 201 {"release":{package,version,day}}; duplicate (package,version) 409 already_released.
AC-9 POST /advisories: validations, 409 already_exists, 201 with published_day, exploited_day null; opens exposures for all deployments currently running the package inside ranges, opened_day = request day. POST exploited: 200, 409 already_exploited, 404 unknown advisory. GET /advisories/{id} ops 200/404.
AC-10 POST scans: replace package list; duplicates 422; unreleased 409 unknown_release; sets last_scan_day=day; closes exposures no longer holding (closed on that day), opens new ones (opened_day=day, fix_by immutable); an exposure still holding stays with original opened_day/fix_by even if version changed within range. Packages output sorted by package name. Response {"deployment":{...}}.
AC-11 GET /deployments/{id}: team own / ops; 404 otherwise.
AC-12 POST changes: day + >=1 of criticality/windows; updates record; weights use value in effect on day; fix_by unchanged.
AC-13 GET /exposures: filters, sort by (deployment_id, advisory_id) string order, limit 1..500 default 100, after "<dep>/<adv>" (split on '/', both valid ids, ids cannot contain '/'), has_more correct; unknown/other team's deployment_id 404; fields exactly as §9; overdue = maxday > fix_by.
AC-14 GET /summary ops: day,open_exposures,overdue,exploited_open,risk (weights on max accepted day).
AC-15 POST /plans: day,slots 0..1000; one plan per day (409 already_planned, checked after stale_time); obeys rules 3&4 (windows contain day%7, runs package, version released & newer, <=slots, <=1 per (dep,pkg), fewer than slots only if no further allowed upgrade would close an open exposure => when slots remain, keep adding upgrades that close >=1 open exposure until none remain). Plan does not change running state. Plan day also accepted as day for stale_time/max day.
AC-16 Idempotency per §12 on the 7 POST endpoints; replays include refusals; survive restart & import/export; key reuse mismatch 409.
AC-17 Durability: SIGKILL safe; ack only after fsync commit; startup recovers. Concurrency 50 in flight, each <1s; serialize writes with a lock, reads cheap; /plans must finish well under 1s with 300 deployments x 30 pkgs x 3000 releases x 600 advisories (precompute indexes).
AC-18 /_test/export & import: full state (config incl. tokens, rotated tokens/history, releases, advisories, scans/deployment state, changes, exposures with opened_day/fix_by, plans, max day, idempotency records). Import validates a versioned self-produced doc (e.g. top-level marker + checksum/schema validation); foreign/malformed -> 422, no mutation; atomic replace; 204. After import behaviour identical to exporter. Both open (no token required). 10s timeout.
AC-19 Dockerfile self-contained, no runtime network, data dir persists in volume; RUN.md has build+run commands.
AC-20 Only stage 1 behaviour (no stage 2 features).

## Planner (maximize exposure score; world_1 simulator)
Constraints are hard rules 3 & 4; reward = lower sum of weights after each day's plan is carried out.
Per plan day d (windows must include d%7):
1. Candidate set per (deployment, package) running version v: released versions w > v (numeric). Useful upgrade = closes >=1 open exposure on that pair (some open advisory for that pair has w outside all its ranges).
2. For each candidate w compute: closed_weight = sum of current weights (on d) of exposures it closes; new_exposure_cost = for advisories on that package (any, not just open) whose ranges contain w but not v: weight that would open (fix_by from d). Net = closed - opened plus horizon terms.
3. Horizon: H = days until deployment's next window after d (1..7). Value of fixing now vs next window = per-day weight * H, with weight modified over the horizon (5x when d+k > fix_by, 10x when exploited; expected exploit: likelihood/1000 * 9x extra weight probability). Slots are scarce, so rank by net value per slot; prefer deployments with sparse windows (larger H) first; greedy with reselect: pick the best (dep,pkg,version) overall, one per pair.
4. Version choice per pair: pick w maximizing net value; tie-break: prefer the newest version that closes the max (fewer future exposures as advisories arrive), else oldest; deterministic final tiebreak by deployment_id, package, version. Consider also avoiding versions in ranges whose `introduced` is null-bounded open ranges (likelihood of future advisory) lightly: prefer older closing version vs newest? Builder to benchmark both (oldest-closing vs newest-closing vs max-net) on seeds 1..5 and keep the best.
5. Rule 4 fill: after greedy by net value, if slots remain, add any remaining upgrade that closes >=1 open exposure (even if net negative), until slots exhausted or none left.
6. Performance: indexes package->sorted released versions, package->advisories, deployment->open exposures; cache per request; must be well <1s.
Benchmark: bench script drives world_1.make_quarter(seed) for seeds 1..5 via held.quarter_score(loss,start_loss) (start_loss from the starting policy implemented in the bench or reference); record per-seed score, mean, slowest request in AUDIT_REPORT.md. Target mean significantly >0 (beat the §14 policy on every seed); plan latency <1.0s.

## Verification commands
- Unit: D:\Hackathon_Strike_Lab\external\starfield-buildathon-2026\.venv\Scripts\python.exe -m pytest stage-1\tests
- Harness (one at a time): powershell -ExecutionPolicy Bypass -File D:\Hackathon_Strike_Lab\scripts\run_harness_isolated_vm.ps1 -Track exposure -RepoDir D:\Hackathon_Strike_Lab\band-work\exposure-result -Stage 1
  PASS: "claimed stage: 1 (100% of its suites)" and HARNESS_EXIT_CODE=0 (stage-2 fail is expected). Logs: D:\Hackathon_Strike_Lab\band-work\checks\<runId>\<runId>\stage-1.log
- Manual: kill -9 test (kill process after 201, restart, GET shows state), 50-concurrent test.
