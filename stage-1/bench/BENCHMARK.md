# Exposure Stage 1 — Benchmark

world_1 quarters (seeds 1..5, default sizes) played against the optimized planner and 
the spec-14 starting policy. `score` is `held.quarter_score` (share of the way from the 
reference loss toward none).

| seed | loss | reference | score | max plan latency (s) |
|---|---|---|---|---|
| 1 | 44708532 | 73003740 | 38.8 | 0.049 |
| 2 | 40708948 | 72565301 | 43.9 | 0.085 |
| 3 | 41576546 | 80355270 | 48.3 | 0.049 |
| 4 | 38825399 | 66550060 | 41.7 | 0.056 |
| 5 | 32975502 | 70641159 | 53.3 | 0.066 |

**mean loss**: 39758985.4
**mean score**: 45.2
**slowest plan**: 0.085 s

