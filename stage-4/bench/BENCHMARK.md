# Stage 4 planner benchmark

Compared full 90-day `world_4` quarters against the Stage 4 starting policy: rank unaccepted exposures by current weight, use the oldest legal single upgrade, and use a smallest legal deployment bundle when a pass adds no single upgrade. Both runs use the same generated quarter, with outcome-dependent late reports, accepted risk, and failed upgrades. The simulator checks Rules 3 and 4 and compares the reported fleet each day. Score is `held.quarter_score(loss, starting_loss)`; lower loss is better.

| Profile | Seed | Starting loss | Stage 4 loss | Score | Slowest plan |
|---|---:|---:|---:|---:|---:|
| standard | 1 | 264,684,883 | 128,748,785 | 51.4 | 0.3483 s |
| standard | 2 | 188,157,319 | 104,163,758 | 44.6 | 0.4371 s |
| standard | 3 | 179,363,138 | 75,893,989 | 57.7 | 0.3708 s |
| shared | 1 | 357,566,545 | 139,965,024 | 60.9 | 0.4028 s |
| shared | 2 | 321,633,953 | 114,184,839 | 64.5 | 0.5244 s |
| shared | 3 | 273,666,227 | 75,195,361 | 72.5 | 0.4142 s |
| staggered | 1 | 341,455,425 | 131,023,873 | 61.6 | 0.3425 s |
| staggered | 2 | 299,624,404 | 103,779,037 | 65.4 | 0.5150 s |
| staggered | 3 | 256,219,026 | 69,596,079 | 72.8 | 0.3008 s |
| interrupted | 1 | 377,832,213 | 168,083,265 | 55.5 | 0.4232 s |
| interrupted | 2 | 347,379,680 | 132,951,695 | 61.7 | 0.9077 s |
| interrupted | 3 | 296,759,874 | 99,803,239 | 66.4 | 0.4060 s |

| Profile | Mean score | Mean loss / starting loss |
|---|---:|---:|
| standard | 51.2 | 48.8% |
| shared | 66.0 | 34.0% |
| staggered | 66.6 | 33.4% |
| interrupted | 61.2 | 38.8% |

Maximum-size quarters (300 deployments, 180 days, seed 1):

| Profile | Loss | Slowest plan | Slowest late scan | Slowest sampled `as_of` + `known` read |
|---|---:|---:|---:|---:|
| standard | 500,022,210 | 0.6419 s | 0.0218 s | 0.1195 s |
| shared | 322,607,778 | 0.6677 s | 0.0359 s | 0.1116 s |
| staggered | 321,060,833 | 0.6131 s | 0.0387 s | 0.1157 s |
| interrupted | 399,944,199 | 0.7302 s | 0.0343 s | 0.1175 s |

Times are maxima for in-process HTTP handlers on the Windows workspace host. Write timings include the SQLite commit; transport is excluded. Maximum-size runs check historical results against sampled simulator snapshots after the quarter.

The planner compares expected risk over the next maintenance interval, including freezes, overdue and exploitation multipliers, and acceptance expiry. It groups compatible bundles by their marginal shared-slot cost, discounts recent unconfirmed attempts, and searches exactly for a legal addition before returning a plan with spare slots.

To reproduce, use Python 3.13 from `stage-4`, set `PYTHONHASHSEED=0`, and put `.` and the shipped `challenges/exposure/test` directory on `PYTHONPATH`. Run `python bench/run_bench.py --profile <profile>` for the three standard-size seeds, or add `--maximum` for the seed-1 maximum-size quarter. `--seed` runs one seed.
