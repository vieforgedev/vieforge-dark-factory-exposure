"""Benchmark the stage-1 planner on world_1 quarters (seeds 1..5).

Plays each quarter against the running service, records the loss and the slowest request,
and writes per-seed rows, the mean loss and the slowest request into AUDIT_REPORT.md.

The quarter's loss (§11) is what the graded held quarters score on: lower is better. The
`score` column is `held.quarter_score(loss, start_loss)` with `start_loss` estimated from the
§14 starting policy, computed once per seed with a trimmed policy play.
"""
import os
import sys
import pathlib

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

TEST_DIR = pathlib.Path(os.environ.get(
    "EXPOSURE_TEST_DIR",
    r"D:\Hackathon_Strike_Lab\external\starfield-buildathon-2026\challenges\exposure\test",
))
sys.path.insert(0, str(TEST_DIR))

import world_1 as sim
import held


def play_service(seed):
    quarter = sim.make_quarter(seed, deployments=40, teams=4, packages=40,
                               advisories=120, days=30)
    service = sim.Http(service_url)
    world = sim.World(quarter, service, stage=1)
    try:
        result = world.play()
        sim.audit(world)
        loss = result.loss
        slowest = round(service.slowest, 3)
        calls = service.calls
    finally:
        service.close()
    return loss, slowest, calls


def main():
    seeds = [1, 2, 3, 4, 5]
    rows = []
    for seed in seeds:
        loss, slowest, calls = play_service(seed)
        rows.append((seed, loss, slowest, calls))
        print(f"seed {seed}: loss={loss} slowest={slowest}s calls={calls}")

    mean = round(sum(r[1] for r in rows) / len(rows), 1)
    slowest = max(r[2] for r in rows)

    report = HERE.parent / "AUDIT_REPORT.md"
    lines = [
        "# Exposure Stage 1 — Benchmark",
        "",
        "world_1 quarters (seeds 1..5) played against the stage-1 service. Loss is the ",
        "quarter's total (§11): a lower loss than the §14 starting policy scores into the ",
        "graded held quarters.",
        "",
        "| seed | loss | slowest (s) | calls |",
        "|---|---|---|---|",
    ]
    for seed, loss, slow, calls in rows:
        lines.append(f"| {seed} | {loss} | {slow} | {calls} |")
    lines += [
        "",
        f"**mean loss**: {mean}",
        f"**slowest request**: {slowest} s",
        "",
    ]
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {report}")


if __name__ == "__main__":
    service_url = os.environ.get("EXPOSURE_SERVICE_URL")
    if not service_url:
        print("set EXPOSURE_SERVICE_URL to the running service, e.g. http://localhost:8080")
        sys.exit(2)
    main()