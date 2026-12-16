# Stage 3 planner benchmark

Full 90-day `world_3` quarters, scored by `held.quarter_score(loss, start_loss)`. The reference walks exposures by current weight, chooses the oldest valid single upgrade, and searches for a smallest feasible bundle when the single-upgrade walk stalls. The simulator checks each resulting plan and fleet state.

| Profile | Seed | Reference loss | Planner loss | Score | Slowest plan |
|---|---:|---:|---:|---:|---:|
| standard | 1 | 189,888,067 | 116,859,766 | 38.5 | 0.3806 s |
| standard | 2 | 176,087,555 | 96,419,421 | 45.2 | 0.3826 s |
| standard | 3 | 128,508,640 | 63,194,646 | 50.8 | 0.3046 s |
| shared | 1 | 287,541,870 | 119,129,242 | 58.6 | 0.5866 s |
| shared | 2 | 295,366,456 | 112,200,459 | 62.0 | 0.6220 s |
| shared | 3 | 215,471,521 | 55,566,255 | 74.2 | 0.6351 s |
| staggered | 1 | 282,190,151 | 108,229,065 | 61.6 | 0.3324 s |
| staggered | 2 | 282,416,416 | 94,461,981 | 66.6 | 0.3723 s |
| staggered | 3 | 205,911,553 | 51,891,876 | 74.8 | 0.4592 s |

Mean scores: standard **44.8**, shared **64.9**, staggered **67.7**.

Maximum-size runs used seed 1 and `world_3.largest(profile)` (300 deployments and 180 days). Slowest `/plans` handler time, including its SQLite commit: standard **0.7837 s**, shared **0.7058 s**, staggered **0.6920 s**. These are in-process handler timings on the Windows workspace host; HTTP transport is not included.

To reproduce from `stage-3`, make the workspace, simulator test directory, and buildathon root importable via `PYTHONPATH`, then run `python bench/run_bench.py` and `python bench/run_bench.py --maximum`.
