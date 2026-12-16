# Exposure Stage 2 benchmark

`bench.py` plays the shipped `world_2.make_quarter` simulator over loopback HTTP, checks the result with the shipped audit, and compares the planner to the Stage 2 starting policy using `held.quarter_score`.

| Seed | Planner loss | Starting-policy loss | Score | Slowest planner-run HTTP request |
|---:|---:|---:|---:|---:|
| 1 | 42,407,963 | 86,292,676 | 50.9 | 0.035 s |
| 2 | 16,202,837 | 33,545,621 | 51.7 | 0.034 s |
| 3 | 21,567,744 | 54,541,659 | 60.5 | 0.033 s |
| 4 | 18,402,001 | 59,667,185 | 69.2 | 0.040 s |
| 5 | 24,249,728 | 59,748,301 | 59.4 | 0.039 s |

Mean score: **58.3**. Slowest quarter request: **0.040 s**.

At 300 deployments, 30 packages per deployment, 3,000 releases and 600 advisories, the synthetic `/plans` request returned 6,775 upgrades using 100 slots in **0.226 s**, against the 1 s limit.
