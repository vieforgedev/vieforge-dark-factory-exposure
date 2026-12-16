"""Play Stage 2 simulator quarters against both planners over loopback HTTP."""
import argparse
import http.client
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from time import perf_counter
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, os.environ.get("EXPOSURE_TEST_DIR", str(
    Path(__file__).resolve().parents[4] / "external/starfield-buildathon-2026/challenges/exposure/test")))

import held
import world_2

from app import planner
from app.api import create_server
from app.domain import Domain, Exposure, identity
from app.store import Store
from app.versions import ECOSYSTEMS, fix_by


def reference(domain, day, slots):
    return {"day": day, "slots": slots, "upgrades": planner._reference_policy(domain, day, slots)}


def play(quarter, policy):
    with TemporaryDirectory() as folder:
        store = Store(str(Path(folder) / "bench.db"))
        server = create_server(Domain(store), 0)
        thread = Thread(target=server.serve_forever)
        thread.start()
        service = world_2.Http(f"http://127.0.0.1:{server.server_port}")
        try:
            with patch.object(planner, "make_plan", policy):
                world = world_2.World(quarter, service)
                world.play()
                world_2.audit(world)
            return world.result.loss, service.slowest
        finally:
            service.close()
            server.shutdown()
            thread.join()
            server.server_close()
            store.close()


def stress():
    """Time one /plans request at the Stage 2 data limits with all deployments eligible."""
    with TemporaryDirectory() as folder:
        store = Store(str(Path(folder) / "stress.db"))
        domain = Domain(store)
        ids = [f"d{i:03d}" for i in range(300)]
        domain.reset({"teams": [{"team_id": "t", "token": "team"}], "feed_token": "feed",
                      "scanner_token": "scanner", "ops_token": "ops", "deployments": [
                          {"deployment_id": d, "team_id": "t", "criticality": i % 5 + 1, "windows": [0]}
                          for i, d in enumerate(ids)]})
        fleet = {d: {} for d in ids}
        for p in range(100):
            eco, name = ECOSYSTEMS[p % 4], f"p{p}"
            key = identity(eco, name)
            versions = [str(i) if eco in ("crane", "heron") else f"{i}.0.0" for i in range(30)]
            domain._releases[key] = versions
            for j in range(6):
                aid = f"a{p}-{j}"
                severity = 70 + 5 * j
                domain._advisories[aid] = {"advisory_id": aid, "ecosystem": eco, "package": name,
                    "ranges": [{"introduced": versions[0], "fixed": versions[6 + j * 3]}],
                    "severity": severity, "likelihood": 50 * j, "published_day": 0, "exploited_day": None}
                domain._by_package_advisories.setdefault(key, []).append(aid)
                for i, d in enumerate(ids):
                    if (p - i) % 100 < 30:
                        fleet[d][key] = versions[0]
                        domain._exposures[f"{d}/{aid}"] = Exposure(d, aid, key, versions[0], 0, fix_by(0, severity))
        domain._scans = {d: [(0, 0, packages)] for d, packages in fleet.items()}
        server = create_server(domain, 0)
        thread = Thread(target=server.serve_forever)
        thread.start()
        client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=1)
        try:
            started = perf_counter()
            client.request("POST", "/plans", '{"day":14,"slots":100}',
                           {"Authorization": "Bearer ops", "Idempotency-Key": "stress"})
            response = client.getresponse()
            data = json.loads(response.read())
            elapsed = perf_counter() - started
            assert response.status == 201 and data["plan"]["upgrades"] and elapsed < 1, (response.status, elapsed)
            return elapsed, len(data["plan"]["upgrades"])
        finally:
            client.close()
            server.shutdown()
            thread.join()
            server.server_close()
            store.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("seeds", nargs="*", type=int, default=[1, 2, 3, 4, 5])
    parser.add_argument("--stress-only", action="store_true")
    args = parser.parse_args()
    scores, latencies = [], []
    for seed in [] if args.stress_only else args.seeds:
        quarter = world_2.make_quarter(seed)
        optimized, latency = play(quarter, planner.make_plan)
        baseline, _ = play(quarter, reference)
        score = held.quarter_score(optimized, baseline)
        scores.append(score)
        latencies.append(latency)
        print(f"| {seed} | {optimized} | {baseline} | {score:.1f} | {latency:.3f} s |", flush=True)
    if scores:
        print(f"Mean score: {sum(scores) / len(scores):.1f}; slowest request: {max(latencies):.3f} s")
    latency, upgrades = stress()
    print(f"Stress /plans: {latency:.3f} s, {upgrades} upgrades")


if __name__ == "__main__":
    main()
