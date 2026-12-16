# VieForge Quad-Seat Dark Factory — Exposure Track (Stages 1–4 Complete)

**Team:** VieForge  
**Track:** Exposure (`starfield-buildathon-2026`)  
**Result:** **4 / 4 Stages Claimed (`stage-1/` through `stage-4/`)** — verified in isolated offline Docker (`--mode isolated --all`, `HARNESS_EXIT_CODE=0`), with zero overshoot and full cross-stage upgrade compatibility (`1→2`, `2→3`, `3→4`).

---

## 1. Repository Layout

```text
.
├── README.md          # Overview, stage chain, verification commands, and benchmark summary
├── FACTORY.md         # Full 4-seat factory design, setup guide, measured costs/tokens, and failure recovery
├── LICENSE            # MIT License
├── mandates/          # 4 generic, track-agnostic seat mandates (Gate 1 & Gate 4 compliant)
│   ├── architect.md   # Seat 1: Planner & Acceptance-Criteria Architect (Claude Sonnet 5.5)
│   ├── builder.md     # Seat 2: Clean-Room Implementer, Optimizer & Git Committer (GPT-6.2-Sol)
│   ├── auditor.md     # Seat 3: Independent Read-Only Spec & QA Auditor (Claude Sonnet 5.5)
│   └── governor.md    # Seat 4: Zero-Defect Release Gate & Loop Breaker (DeepSeek V4.1 Flash)
├── room-1.json        # Unchanged Band full-session export for Stage 1 (includes Cycle 1→2 defect catch)
├── room-2.json        # Unchanged Band full-session export for Stage 2 (zero human steering)
├── room-3.json        # Unchanged Band full-session export for Stage 3
├── room-4.json        # Unchanged Band full-session export for Stage 4
├── stage-1/           # Stage 1 service: fleet, feed, scans, exposures, fix-by, daily planner
├── stage-2/           # Stage 2 service: 4 ecosystems, yanks, freezes, shared slots, offline /dashboard
├── stage-3/           # Stage 3 service: release requires, via attribution, atomic bundles, as_of reads
└── stage-4/           # Stage 4 service: amendments/withdrawals, late scans, known+as_of, accepted risk
```

> **Note on `usage.json`:** All four seats ran on **OpenCode** (via OpenRouter API) rather than Claude Code or Codex. Per the Participant Guide (*"`harness usage` reads only Claude Code and Codex session logs. A seat on another harness (OpenCode, …) does not appear in `usage.json`: report its model, tokens or time, and spend in `FACTORY.md`"*), exact per-seat, per-stage model IDs, turn counts, token counts, wall-clock durations, and USD spend extracted directly from OpenCode's session database are reported in full in [`FACTORY.md`](FACTORY.md#5-measured-time-token-usage--model-spend).

---

## 2. Stage Completion Chain & Benchmark Summary

Every stage folder was built strictly in order (`stage-1` → `stage-2` → `stage-3` → `stage-4`) from its own specification without modifying finalized earlier folders. Each stage contains its own self-contained Python 3 standard-library HTTP + SQLite WAL service, `Dockerfile` (runs with `--network none`), `RUN.md`, unit/regression tests, and simulator benchmark report.

| Stage | Git Commit | Shipped Isolated Docker Harness | Unit / Regression Tests | Exposure Score (`held.quarter_score`) | Slowest Latency (Limit `< 1.0 s`) |
| :--- | :--- | :--- | :---: | :--- | :--- |
| **Stage 1** | `6f2588c` | `claims stage 1` (`stage 1: pass`, `stage 2: fail`) | `69 / 69` PASS | **45.2 / 100** mean across 5 seeds (peak **53.3**) | `0.085 s` |
| **Stage 2** | `9c2cec4` | `claims stage 2` (`stages 1–2: pass`, `stage 3: fail`, upgrade `1→2` + Playwright `/dashboard` PASS) | `78 / 78` PASS | **58.3 / 100** mean across 5 seeds (peak **69.2**) | `0.040 s` (max-scale `0.226 s`) |
| **Stage 3** | `9a93d83` | `claims stage 3` (`stages 1–3: pass`, `stage 4: fail`, upgrade `2→3` PASS) | `80 / 80` PASS | `standard` **44.8** · `shared` **64.9** · `staggered` **67.7** (peak **74.8**) | `0.635 s` (max-scale `0.69–0.78 s`) |
| **Stage 4** | `7756fc9` | `claims stage 4` (`stages 1–4: pass`, upgrade `3→4` PASS) | `98 / 98` PASS | `standard` **51.2** · `shared` **66.0** · `staggered` **66.6** · `interrupted` **61.2** (12-quarter mean **61.25**, peak **72.8**) | max-scale `300×180`: `/plans` **0.61–0.73 s**, late scan **0.022–0.039 s**, `known+as_of` **0.112–0.120 s** |

Detailed per-seed tables and reproduction commands live in each stage's `bench/BENCHMARK.md`:
- [`stage-1/bench/BENCHMARK.md`](stage-1/bench/BENCHMARK.md)
- [`stage-2/bench/BENCHMARK.md`](stage-2/bench/BENCHMARK.md)
- [`stage-3/bench/BENCHMARK.md`](stage-3/bench/BENCHMARK.md)
- [`stage-4/bench/BENCHMARK.md`](stage-4/bench/BENCHMARK.md)

---

## 3. Highlights of What the Factory Built

- **Zero-Dependency Runtime (`--network none` safe):** Pure Python 3 standard library HTTP server + SQLite WAL durability (`fsync` per committed write, single serialized writer lock, crash-safe `SIGKILL` recovery, 50 concurrent requests well below `1.0 s`).
- **Exact Multi-Ecosystem Semantics (Stage 2+):** Full parsers and semantic equivalence for `plain`, `wren` (SemVer), `heron` (PEP-400/PEP-440), and `crane` (Debian version ordering) preserving original request spelling.
- **Offline Operations Dashboard (`GET /dashboard`, Stage 2+):** Responsive, self-contained HTML/CSS/JS with zero external hosts/CDNs, verified via Playwright in isolated containers.
- **Moment-Based Timeline & `known` + `as_of` Reads (Stage 3–4):** Ordered `(day, acceptance_sequence)` exposure timelines supporting late scans (up to 14 days back), dynamic `fix_by` recalculation on severity amendments, withdrawals, accepted risk (`accepted_until`, weight `0`, Rule 4 exclusion), and backward-compatible state import (`stage-1 → stage-2 → stage-3 → stage-4`).
- **Deterministic Multi-Stage Planner:** Freeze-aware horizon risk pricing (`5×` overdue cliffs, `10×` exploitation multipliers, expected exploit probability, acceptance expiry), shared-slot batching across ecosystems, atomic dependency-bundle resolution (Rule 3), failed-attempt discounting (`interrupted` profile), and exact Rule 4 completeness fallback.

---

## 4. How to Verify & Run

### Offline Submission Check (Gates 1, 2, 4 & Credential Scan)
From the `starfield-buildathon-2026` harness checkout:
```sh
python -m harness check /path/to/this-repo --track exposure
```

### Full Isolated Docker Verification (Gate 3 + Stages 1–4 Chain)
```sh
python -m harness run --track exposure --repo /path/to/this-repo --all --mode isolated
```

### Run Any Individual Stage Container Directly
Each stage folder has its own `Dockerfile` and `RUN.md`. For example, to run Stage 4 completely offline:
```sh
cd stage-4
docker build -t exposure-stage-4 .
docker run --rm --name exposure-stage-4 --network none -e PORT=8080 -v exposure-stage-4-data:/data exposure-stage-4
```

---

## 5. License

Released under the [MIT License](LICENSE).
