"""In-process benchmark: optimized planner vs spec-14 reference policy.

Drives the domain directly with a world_1 quarter's events (no HTTP), carrying out each
day's plan against the "truth" and summing the quarter loss per spec 11. Runs both the
optimized planner and the reference planner on the same quarter, so the only difference is
the plan each returns.

Reports per-seed loss (both), the score (`held.quarter_score`), and the plan latency.
"""
import os
import sys
import time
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

from app.store import Store
from app.domain import Domain, Exposure
from app import planner

BANDS = ((90, 7), (70, 30), (40, 90), (0, 180))


def _fix_by(day, severity):
    return day + next(d for f, d in BANDS if severity >= f)


def _weight(crit, severity, exploited_day, day, due):
    exploited = exploited_day is not None and exploited_day <= day
    late = day > due
    return crit * severity * (10 if exploited else 1) * (5 if late else 1)


def play(seed, use_ref):
    quarter = sim.make_quarter(seed)
    # fresh domain + store per run (temp dir)
    os.environ["EXPOSURE_DATA_DIR"] = os.environ["TEMP"] + f"\\bench_{seed}_{'ref' if use_ref else 'opt'}"
    import shutil
    shutil.rmtree(os.environ["EXPOSURE_DATA_DIR"], ignore_errors=True)
    if use_ref:
        os.environ["EXPOSURE_PLANNER"] = "reference"
    else:
        os.environ.pop("EXPOSURE_PLANNER", None)

    store = Store()
    domain = Domain(store)
    domain.reset(quarter["reset"])

    truth = {d["deployment_id"]: dict(quarter["initial"].get(d["deployment_id"], {}))
             for d in quarter["reset"]["deployments"]}
    tokens = {t["team_id"]: t["token"] for t in quarter["reset"]["teams"]}
    feed = quarter["reset"]["feed_token"]
    scanner = quarter["reset"]["scanner_token"]
    ops = quarter["reset"]["ops_token"]
    settings = {d["deployment_id"]: (d["criticality"], list(d["windows"]))
                for d in quarter["reset"]["deployments"]}
    began = {}   # (dep, advisory) -> opened day (true)
    by_package = {}

    max_plan_latency = 0.0
    loss = 0

    for events in quarter["days"]:
        day = events["day"]

        for rel in events["releases"]:
            domain.add_release(rel["package"], rel["version"], day)
        for adv in events["advisories"]:
            domain.add_advisory(adv["advisory_id"], adv["package"], adv["ranges"],
                                adv["severity"], adv["likelihood"], day)
            by_package.setdefault(adv["package"], []).append(adv["advisory_id"])
        for aid in events["exploited"]:
            domain.exploit_advisory(aid, day)
        for ch in events.get("changes", ()):
            domain.change_deployment(ch["deployment_id"], day,
                                     ch.get("criticality"), ch.get("windows"))
            settings[ch["deployment_id"]] = (
                ch.get("criticality", settings[ch["deployment_id"]][0]),
                ch.get("windows", settings[ch["deployment_id"]][1]))
        for tk in events.get("tokens", ()):
            if "role" in tk:
                domain.add_token(True, tk["token"], day, kind=tk["role"])
                if tk["role"] == "feed":
                    feed = tk["token"]
                else:
                    scanner = tk["token"]
            else:
                domain.add_token(tk["team_id"], tk["token"], day, kind="team")
                tokens[tk["team_id"]] = tk["token"]
        for dep in events["deploys"]:
            r = truth[dep["deployment_id"]]
            for p, v in dep["packages"].items():
                if v is None:
                    r.pop(p, None)
                else:
                    r[p] = v

        # report (scan) changed deployments
        reported = getattr(domain, "_scans", {})
        for did, running in truth.items():
            last = None
            for s in reported.get(did, []):
                if s[0] <= day:
                    last = s[2]
            if last != running:
                domain.scan_deployment(did, day,
                                       [{"package": p, "version": v} for p, v in sorted(running.items())])

        # plan
        t = time.time()
        plan = domain.add_plan(day, events["slots"])
        max_plan_latency = max(max_plan_latency, time.time() - t)

        # carry out upgrades
        for u in plan["upgrades"]:
            truth[u["deployment_id"]][u["package"]] = u["version"]

        # compute loss: exposures holding after plan
        day_loss = 0
        for did, running in truth.items():
            crit, _ = settings[did]
            for pkg, ver in running.items():
                for aid in by_package.get(pkg, ()):
                    adv = domain._advisories.get(aid)
                    if adv is None:
                        continue
                    if sim.inside(ver, adv["ranges"]):
                        due = _fix_by(began.get((did, aid), day), adv["severity"])
                        day_loss += _weight(crit, adv["severity"],
                                            adv.get("exploited_day"), day, due)

        # update began for exposures holding today (for future fix_by)
        held_now = []
        for did, running in truth.items():
            for pkg, ver in running.items():
                for aid in by_package.get(pkg, ()):
                    adv = domain._advisories.get(aid)
                    if adv and sim.inside(ver, adv["ranges"]):
                        held_now.append((did, aid))
        for pair in held_now:
            began.setdefault(pair, day)

        loss += day_loss

    return loss, max_plan_latency


def main():
    seeds = [1, 2, 3, 4, 5]
    rows = []
    for seed in seeds:
        opt_loss, opt_lat = play(seed, use_ref=False)
        ref_loss, _ = play(seed, use_ref=True)
        score = held.quarter_score(opt_loss, ref_loss)
        rows.append((seed, opt_loss, ref_loss, score, round(opt_lat, 3)))
        print(f"seed {seed}: loss={opt_loss} ref={ref_loss} score={score} "
              f"max_plan_latency={opt_lat:.3f}s", flush=True)

    mean_loss = round(sum(r[1] for r in rows) / len(rows), 1)
    mean_score = round(sum(r[3] for r in rows) / len(rows), 1)
    slowest = max(r[4] for r in rows)

    report = HERE.parent / "AUDIT_REPORT.md"
    lines = [
        "# Exposure Stage 1 — Benchmark",
        "",
        "world_1 quarters (seeds 1..5, default sizes) played against the optimized planner and ",
        "the spec-14 starting policy. `score` is `held.quarter_score` (share of the way from the ",
        "reference loss toward none).",
        "",
        "| seed | loss | reference | score | max plan latency (s) |",
        "|---|---|---|---|---|",
    ]
    for seed, loss, ref, score, lat in rows:
        lines.append(f"| {seed} | {loss} | {ref} | {score} | {lat} |")
    lines += [
        "",
        f"**mean loss**: {mean_loss}",
        f"**mean score**: {mean_score}",
        f"**slowest plan**: {slowest} s",
        "",
    ]
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {report}")


if __name__ == "__main__":
    main()