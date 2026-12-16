# FACTORY.md — VieForge Quad-Seat Autonomous Dark Factory (`v5.3`)

This document explains how our 4-seat autonomous software factory in **BAND Desktop** is designed, how it catches and recovers from defective code, what we tried and changed across iterations, exact measured token/time/USD costs across all four stages, and everything another team needs to stand this factory up on a brand-new problem.

---

## 1. Factory Architecture: Four Independent Seats & Cross-Family Routing

Our factory separates planning, implementation, independent QA, and release governance into **four distinct Band Desktop seats** with strict file-ownership boundaries and **cross-family model diversity** (so the implementer never grades its own code and never shares the same model family as the auditor):

| Seat | Mandate File | Harness & Model (`v5.3`) | Effort | Ownership & Hard Boundaries |
| :--- | :--- | :--- | :---: | :--- |
| **Seat 1: `architect`** | [`mandates/architect.md`](mandates/architect.md) | OpenCode · `openrouter/anthropic/claude-sonnet-5.5` | `high` (low runtime default) | **Lead Coordinator & Spec Architect.** Writes ONLY `PLAN.md`, `DECISIONS.jsonl`, and `STATE.json`. Never writes code, tests, or `Dockerfile`. Pastes complete requirements & workspace paths inline into `@builder PLAN_READY`. |
| **Seat 2: `builder`** | [`mandates/builder.md`](mandates/builder.md) | OpenCode · `openrouter/openai/gpt-6.2-sol` *(Stage 1 used `deepseek/deepseek-v4-pro`)* | `high` *(enabled for Stage 4)* | **Clean-Room Implementer, Optimizer & Git Committer.** Reads `PLAN.md` + active spec, implements 100% of clauses (never writes to sample tests), benchmarks optimizer, passes local + isolated Docker checks, commits cleanly to Git, and hands off `@auditor READY_FOR_AUDIT` with full commit SHA. Never edits `AUDIT_REPORT.md` or earlier finalized stages. |
| **Seat 3: `auditor`** | [`mandates/auditor.md`](mandates/auditor.md) | OpenCode · `openrouter/anthropic/claude-sonnet-5.5` | `high` (low runtime default) | **Independent Read-Only Clean-Room QA.** Inspects exact committed revision, audits every spec clause beyond sample checks, executes pytest + isolated harness independently, records proof and `defect_count` in `AUDIT_REPORT.md`, and emits reciprocal `@governor @builder AUDIT_PASS` or `AUDIT_FAIL`. Never mutates production code. |
| **Seat 4: `governor`** | [`mandates/governor.md`](mandates/governor.md) | OpenCode · `openrouter/deepseek/deepseek-v4.1-flash` | `high` (none runtime default) | **Zero-Defect Release Referee & Loop Breaker.** Fast read-only check (`<= 3` tool calls) of `AUDIT_REPORT.md` and `STATE.json`. Approves (`APPROVED - DONE`) ONLY when `defect_count == 0` with real executed proof; otherwise routes `@builder @auditor CHANGES_REQUESTED` (max 3 cycles) or halts cleanly (`HALTED_GATE - DONE`). |

```mermaid
flowchart LR
    Dispatch["Human Job Dispatch (1 per Stage)"] --> S1["Seat 1: architect\nClaude Sonnet 5.5\nPLAN.md + DECISIONS.jsonl + STATE.json"]
    S1 -->|"PLAN_READY (full inline spec)"| S2["Seat 2: builder\nGPT-6.2-Sol\nCode + Tests + Benchmark + Docker + Git Commit"]
    S2 -->|"READY_FOR_AUDIT (full SHA)"| S3["Seat 3: auditor\nClaude Sonnet 5.5\nRead-Only QA + AUDIT_REPORT.md"]
    S3 -->|"AUDIT_PASS / AUDIT_FAIL"| S4["Seat 4: governor\nDeepSeek V4.1 Flash\nZero-Defect Release Gate"]
    S4 -->|"CHANGES_REQUESTED (cycle < 3)"| S2
    S4 -->|"APPROVED - DONE / HALTED_GATE - DONE"| Done["Finalized Stage Commit"]
```

---

## 2. Core Design Choices & Why They Matter

1. **100% Generic Mandates (Zero Track Vocabulary):**
   Every file under `mandates/` describes *how* the factory plans, builds, audits, and gates software — never *what* domain it is solving. Zero track endpoints, field names, or error codes appear in any mandate (verified offline by `python -m harness check`). Any team can drop these four mandates onto an unrelated backend, CLI, or distributed systems problem unchanged.
2. **Rule-0 Silent Ping-Pong Shield:**
   Multi-agent chat rooms frequently burn budget on polite acknowledgments ("Got it, stopping silently!") that wake other seats back up. Every mandate starts with **RULE 0**: if an incoming message does not match that seat's trigger token (`PLAN_READY`, `READY_FOR_AUDIT`, `AUDIT_PASS`/`AUDIT_FAIL`, `CHANGES_REQUESTED`), the seat terminates immediately with zero tool calls and zero output characters.
3. **Strict File-Ownership Separation:**
   - `architect` never touches source files.
   - `builder` never touches `AUDIT_REPORT.md` or previously finalized stage folders.
   - `auditor` and `governor` never mutate production code.
   This guarantees that every `AUDIT_REPORT.md` and `APPROVED - DONE` verdict represents independent verification of an immutable Git commit SHA.
4. **Sequential Stage Isolation & Zero-Overshoot Discipline:**
   Each stage is built in its own self-contained folder (`stage-1/`..`stage-4/`) from the previous stage's code, deleting any nested `.git` directory immediately and never editing earlier finalized stages once a later specification is opened.
5. **Deterministic 0-Token Operational Hygiene (Outside the Room):**
   - **Pre-run Zombie-Session & Inbox Guard:** Before starting a fresh stage room, we detach any lingering OpenCode sessions bound to prior rooms and drain stale inbox items so old sessions never co-run or corrupt the workspace.
   - **Observe-Only Room Watchdog:** During official competition runs, our local watchdog polls the room strictly in `--observe-only` mode (never injecting human steering messages) and stops seats cleanly once `APPROVED - DONE` or a runaway loop is detected.

---

## 3. How the Factory Catches & Recovers From Bad Work (Real Evidence)

Our cross-family review gate is not decorative — it caught a real, score-destroying bug in **Stage 1 (`room-1.json`)**:

- **Cycle 1 Failure Caught by `auditor` (Defect `D1`):**
  In Stage 1 Cycle 1 (`commit 649180e`), `builder` (`deepseek-v4-pro`) passed all functional unit tests, but Seat 3 (`auditor`, `claude-sonnet-5.5`) inspected the optimizer and discovered **Defect `D1`**: an argument-order bug in `planner.py` caused the optimizer's window calculation to fall back silently to the baseline starting policy (`Exposure score = 0.0 / 100`), AND `builder` had written its benchmark numbers into `AUDIT_REPORT.md` (violating Seat 3's exclusive ownership).
- **Governor Loop & Scoped Fix (Cycle 2):**
  `auditor` emitted `AUDIT_FAIL (defect_count=1)` → `governor` routed `CHANGES_REQUESTED (Cycle 2)` back to `@builder` → `builder` fixed the window argument order and optimizer (`9c5b7ee`), moved benchmark output to `stage-1/bench/BENCHMARK.md` (`6f2588c`), and re-verified (`69/69` pytest PASS, isolated Docker `claims stage 1`).
- **Outcome:** Stage 1 Exposure score jumped from **`0.0` → `45.2 / 100`** (peak **`53.3`**), `auditor` independently re-verified `6f2588c` (`defect_count=0`), and `governor` emitted `APPROVED - DONE`.

---

## 4. Factory Evolution: What We Tried, What Failed & Why We Changed It

Building this factory took concrete engineering iterations backed by measured failures:

1. **Pre-Kickoff Local Open-Weight Rehearsals (`v4.7–v4.8`, `$0` cloud spend):**
   - *Tried:* Running all 4 seats locally on `ollama/qwen3-coder:30b` (MoE) + `ollama/qwen3:8b` on Dual Xeon / 128 GB RAM / RTX 3060 Ti 8 GB across Levels 1–6 generic rehearsal tasks (CLI tools, DAG schedulers, WAL KV store, double-entry ledger API, persistent cron queue).
   - *Result:* Proved 100% handoff reliability and zero-steering autonomy on Levels 1–5, but hit a hard wall-clock ceiling on Level 6 multi-module tasks (>20 min per build). That proved local 30B was too slow for a 4-stage timed competition, motivating our clean switch to OpenRouter API models while keeping the exact same 4-seat OpenCode architecture.
2. **Stage 1 (`v5.1` — `deepseek/deepseek-v4-pro` as `builder`):**
   - *Tried:* Using `deepseek-v4-pro` as Seat 2 (`builder`) to keep API costs low.
   - *What went wrong:* Although it eventually completed Stage 1 after `auditor` caught `D1`, `deepseek-v4-pro` burned **311 turns and `$14.02`** (over 94% of Stage 1 cost) due to repeated patch retries and verbose file re-reads.
   - *Fix (`v5.3`, commit `e57f278`):* Upgraded Seat 2 (`builder`) to **`openai/gpt-6.2-sol`** while keeping `anthropic/claude-sonnet-5.5` on `architect` + `auditor` and `deepseek/deepseek-v4.1-flash` on `governor`, and tightened `builder.md` to forbid nested `task` subagent detours and enforce fast `py_compile` checks before full test/Docker runs.
   - *Measured impact:* Cost per stage plummeted by **`>90%`** — Stage 2 dropped from `$14.02` → **`$1.31`** (`33.0 min`, **0 human steering**), and Stage 3 cost only **`$1.05`**!
3. **Stage 4 (`reasoning_effort=low` → `high` discovery):**
   - *What went wrong:* In our first Stage 4 attempt, `builder` (`openai/gpt-6.2-sol`) ran with OpenCode's default `reasoning_effort=null` (resolved to `variant=low`, emitting `0–12` reasoning tokens). Facing Stage 4's largest architectural shift (moment-based `(day, acceptance_sequence)` timeline replay, `known` + `as_of` reads, late scans up to 14 days back, amendments/withdrawals, accepted risk), the low-effort builder hesitated and terminated turns early after 1–2 file reads.
   - *Fix:* Reset the uncommitted partial directory, detached stale sessions, opened a clean room (`Exposure Stage 4 Clean`, saved as `room-4.json`), and explicitly set `band runtime settings --as <owner>/builder --effort high`.
   - *Measured impact:* `builder` immediately engaged full chain-of-thought (`7,764` reasoning tokens across `65` uninterrupted turns, **`$1.72` total stage spend**), refactored the timeline cleanly into `stage-4/app/timeline.py`, passed isolated Docker on the first attempt (`98/98` pytest, `claims stage 4`), and scored **`51.2 / 66.0 / 66.6 / 61.2`** across all 4 `world_4` profiles (`< 0.74 s` at max scale `300 × 180`).

---

## 5. Measured Time, Token Usage & Model Spend

All numbers below were extracted directly from OpenCode's local SQLite session store (`opencode.db`) for the four submitted rooms (`room-1.json` through `room-4.json`), cross-checked against OpenRouter billing (`/api/v1/credits`).

### Per-Stage Summary (Submitted 4-Stage Chain)

| Stage | Room Export | Builder Model & Effort | Active Wall-Clock | Total Turns (4 Seats) | Total Output + Reasoning Tokens | Cache Read Tokens | Measured Cost (USD) |
| :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: |
| **Stage 1** | `room-1.json` | `deepseek/deepseek-v4-pro` (`none`) | `831.4 min`* | `359` | `179,163` | `61,010,824` | **`$14.02`** |
| **Stage 2** | `room-2.json` | `openai/gpt-6.2-sol` (`low`) | **`33.0 min`** | `89` | `39,543` | `4,699,470` | **`$1.31`** |
| **Stage 3** | `room-3.json` | `openai/gpt-6.2-sol` (`low`) | `106.6 min` | `97` | `27,783` | `4,301,187` | **`$1.05`** |
| **Stage 4** | `room-4.json` | `openai/gpt-6.2-sol` (`high`) | `79.9 min` | `90` | `51,824` | `6,617,725` | **`$1.72`** |
| **Total (4 Submitted Stages)** | `room-1..4.json` | Cross-family 4-seat band | — | **`635`** | **`298,313`** | **`76,629,206`** | **`$18.09`** |

*\*Stage 1 wall-clock spans an overnight pause between Cycle 1 and Cycle 2 audit recovery. Total OpenRouter account spend across the entire hackathon including pre-submission aborted/tuning runs was `$19.34` (`$1.25` overhead outside the 4 submitted rooms).*

### Per-Seat Breakdown Across All 4 Submitted Stages

| Stage | Seat | Provider / Model ID | Effort | Turns | Input | Output | Reasoning | Cache Read | Cache Write | Cost (USD) |
| :--- | :--- | :--- | :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Stage 1 | `architect` | `openrouter/anthropic/claude-sonnet-5.5` | `low` | 8 | 22 | 7,212 | 126 | 150,595 | 115,368 | `$0.3769` |
| Stage 1 | `builder` | `openrouter/deepseek/deepseek-v4-pro` | `none` | 311 | 1,055,219 | 161,772 | 0 | 60,003,328 | 0 | `$13.1774` |
| Stage 1 | `auditor` | `openrouter/anthropic/claude-sonnet-5.5` | `low` | 25 | 56 | 7,320 | 1,219 | 661,355 | 121,709 | `$0.4560` |
| Stage 1 | `governor` | `openrouter/deepseek/deepseek-v4.1-flash` | `none` | 15 | 31,289 | 1,264 | 0 | 195,456 | 0 | `$0.0057` |
| Stage 2 | `architect` | `openrouter/anthropic/claude-sonnet-5.5` | `low` | 5 | 14 | 8,045 | 203 | 99,476 | 72,684 | `$0.2742` |
| Stage 2 | `builder` | `openrouter/openai/gpt-6.2-sol` | `low` | 69 | 207 | 26,157 | 2,313 | 4,309,199 | 90,156 | `$0.9414` |
| Stage 2 | `auditor` | `openrouter/anthropic/claude-sonnet-5.5` | `low` | 12 | 32 | 2,332 | 103 | 260,715 | 15,495 | `$0.0892` |
| Stage 2 | `governor` | `openrouter/deepseek/deepseek-v4.1-flash` | `none` | 3 | 12,620 | 390 | 0 | 30,080 | 0 | `$0.0014` |
| Stage 3 | `architect` | `openrouter/anthropic/claude-sonnet-5.5` | `low` | 4 | 12 | 6,911 | 161 | 77,767 | 34,863 | `$0.1657` |
| Stage 3 | `builder` | `openrouter/openai/gpt-6.2-sol` | `low` | 80 | 240 | 16,649 | 1,215 | 4,009,593 | 73,839 | `$0.7647` |
| Stage 3 | `auditor` | `openrouter/anthropic/claude-sonnet-5.5` | `low` | 8 | 16 | 2,133 | 210 | 155,075 | 32,277 | `$0.1197` |
| Stage 3 | `governor` | `openrouter/deepseek/deepseek-v4.1-flash` | `none` | 5 | 13,156 | 504 | 0 | 58,752 | 0 | `$0.0020` |
| Stage 4 | `architect` | `openrouter/anthropic/claude-sonnet-5.5` | `low` | 4 | 12 | 6,595 | 116 | 81,612 | 36,206 | `$0.1658` |
| Stage 4 | `builder` | `openrouter/openai/gpt-6.2-sol` | `low`→`high` | 70 | 210 | 34,957 | 7,776 | 6,237,599 | 153,490 | `$1.4353` |
| Stage 4 | `auditor` | `openrouter/anthropic/claude-sonnet-5.5` | `low` | 11 | 30 | 1,414 | 105 | 241,426 | 30,044 | `$0.1145` |
| Stage 4 | `governor` | `openrouter/deepseek/deepseek-v4.1-flash` | `none` | 5 | 16,151 | 861 | 0 | 57,088 | 0 | `$0.0022` |

Notice how lean the governance layer is: **`governor` (`deepseek-v4.1-flash`) cost only `$0.0113` total across all 4 stages**, and **`auditor` (`claude-sonnet-5.5`) cost `$0.78` total across all 4 stages** while catching Defect `D1` and independently verifying 325+ unit tests and 4 isolated Docker builds.

---

## 6. How to Stand Up This Factory Yourself (5-Minute Quickstart)

Any team can stand up this exact 4-seat factory for any software project:

### Prerequisites
- [Band Desktop](https://docs.band.ai/band-desktop) (`band` CLI on `PATH`, daemon running)
- [OpenCode](https://opencode.ai/) installed globally (`opencode` on `PATH`)
- An OpenRouter API key stored in your user environment (`OPENROUTER_API_KEY`, never committed to Git)
- Docker daemon (or Linux Docker VM) for isolated verification

### Step 1: Configure OpenCode Provider (`~/.config/opencode/opencode.json`)
```json
{
  "$schema": "https://opencode.ai/config.json",
  "provider": {
    "openrouter": {
      "options": { "apiKey": "{env:OPENROUTER_API_KEY}", "timeout": 300000 },
      "models": {
        "anthropic/claude-sonnet-5.5": { "name": "Claude Sonnet 5.5", "limit": { "context": 1000000, "output": 16384 } },
        "openai/gpt-6.2-sol": { "name": "GPT-6.2 Sol", "limit": { "context": 1050000, "output": 16384 } },
        "deepseek/deepseek-v4.1-flash": { "name": "DeepSeek V4.1 Flash", "limit": { "context": 1048576, "output": 8192 } }
      }
    }
  }
}
```

### Step 2: Create 4 Band Desktop Seats & Load Generic Mandates
In Band Desktop, create four OpenCode-backed seats (`architect`, `builder`, `auditor`, `governor`) pointed at your empty target result repository, replace `@vieforge.ai` in `mandates/*.md` with your Band handle, and apply instructions + per-seat models/effort:

```sh
OWNER="your-band-handle"

for seat in architect builder auditor governor; do
  sed "s/vieforge\.ai/${OWNER}/g" "mandates/${seat}.md" \
    | band agent instructions set --as "${OWNER}/${seat}" --instructions-stdin
done

band runtime settings --as "${OWNER}/architect" --model "openrouter/anthropic/claude-sonnet-5.5" --approval approve-all
band runtime settings --as "${OWNER}/builder"   --model "openrouter/openai/gpt-6.2-sol" --effort high --approval approve-all
band runtime settings --as "${OWNER}/auditor"   --model "openrouter/anthropic/claude-sonnet-5.5" --approval approve-all
band runtime settings --as "${OWNER}/governor"  --model "openrouter/deepseek/deepseek-v4.1-flash" --approval approve-all
```

### Step 3: Open a Clean Room & Dispatch One Job
Create a room containing all four seats plus your human account, then send a single dispatch message tagging `@${OWNER}/architect` with your repository path, target stage folder, specification file path, and verification command. The band executes `architect → builder → auditor → governor` autonomously until `APPROVED - DONE`.

---

## 7. Pre-Built & Reused Components Disclosure

In full compliance with Starfield Labs × BAND Hackathon rules, we transparently disclose what existed before kickoff versus what the factory built after kickoff:

1. **Designed Before Kickoff (100% Generic Factory Infrastructure — MIT):**
   - Generic 4-seat role mandate templates (`architect`, `builder`, `auditor`, `governor`), containing zero track-specific endpoints, field names, or error codes.
   - Generic operational helper scripts (used outside the submission repo): preflight zombie-session/inbox cleaner, observe-only Band room watchdog, crash recovery helper, and MIT credential/leak scanner.
2. **Third-Party Tools, Runtimes & Models:**
   - **Band Desktop & CLI** (multi-agent room runtime), **OpenCode** (coding-agent harness), **OpenRouter API** (`anthropic/claude-sonnet-5.5`, `openai/gpt-6.2-sol`, `deepseek/deepseek-v4-pro`, `deepseek/deepseek-v4.1-flash`).
   - **Python 3 Standard Library** for the generated services (`http.server`, `sqlite3`, `json`, `threading`), **pytest** + **httpx** for unit tests, and **Docker** (inside an isolated Ubuntu 24.04 Linux VM) for `--mode isolated` verification.
3. **Produced Strictly After Kickoff Inside the Band Rooms:**
   - All four stage directories (`stage-1/` through `stage-4/`: `PLAN.md`, `DECISIONS.jsonl`, `STATE.json`, `app/`, `tests/`, `bench/`, `Dockerfile`, `RUN.md`), all Git commits in this repository (`43b5fd0` → `7756fc9`), all Band room exports (`room-1.json`..`room-4.json`), this `README.md` and `FACTORY.md`, demo video, and PDF presentation.
