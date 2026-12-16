"""Run from stage-3 with the shipped exposure test directory on PYTHONPATH."""
import argparse
from collections import deque
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch
from functools import lru_cache

import held
import world_3

from app.api import RequestHandler
from app.domain import Domain
from app.store import Store


class Service:
    def __init__(self, filename):
        self.domain = Domain(Store(filename))
        self.latency = 0.0

    def reset(self, body):
        self.domain.reset(body)

    def handler(self, path, token, key=None):
        handler = object.__new__(RequestHandler)
        handler.domain = self.domain
        handler.path = path
        handler.headers = {"Authorization": f"Bearer {token}", "Idempotency-Key": key}
        return handler

    def post(self, path, token, body, key):
        handler = self.handler(path, token, key)
        handler._raw_body = json.dumps(body).encode()
        before = perf_counter()
        status, answer = self.domain.store.transactional(handler._post, path) or handler._replay
        if path == "/plans":
            self.latency = max(self.latency, perf_counter() - before)
        return status, json.loads(answer) if isinstance(answer, bytes) else answer

    def get(self, path, token, **params):
        return self.handler(path, token)._get(path, {k: [str(v)] for k, v in params.items()})[1]


def baseline(world, day, slots):
    if not slots:
        return {"day": day, "slots": slots, "upgrades": []}
    ranked = sorted((
        -world.risk(day, [(dep, aid, world.due(aid, exp["opened_day"], day))]), dep, aid, exp
    ) for dep, aid, exp in world.pairs() if world.windowed(dep) and world.owed(dep, aid))
    upgrades, done, by_deployment = [], set(), {}
    paid = set()

    @lru_cache(None)
    def closers(aid, package, version):
        return world.closers(aid, {"package": package, "version": version})

    def slot(dep, package, version):
        return package, version, dep if package.startswith("plain/") else ""

    def smallest(dep, package, targets):
        running = world.reported[dep]
        existing = by_deployment.get(dep, [])
        pending = deque({package: version} for version in targets)
        seen = set()
        while pending:
            chosen = pending.popleft()
            signature = frozenset(chosen.items())
            if signature in seen:
                continue
            seen.add(signature)
            if len(paid | {slot(dep, p, v) for p, v in chosen.items()}) > slots:
                continue
            bundle = [{"deployment_id": dep, **world.named(p), "version": v} for p, v in chosen.items()]
            problem = world.broken(dep, existing + bundle)
            if problem is None:
                return bundle
            owner, _, required, bounds, _ = problem
            for repair in (required, owner):
                if repair in chosen or (dep, repair) in done or repair not in running:
                    continue
                for version in world.targets(repair):
                    if not world.older(repair, running[repair], version):
                        continue
                    if repair == required and not world_3.holds(repair.split("/")[0], version, bounds):
                        continue
                    pending.append(chosen | {repair: version})
        return None

    while True:
        extra = None
        for _, dep, aid, exp in ranked:
            package = exp["package"]
            if (dep, package) in done:
                continue
            for version in closers(aid, package, exp["version"]):
                if len(paid) == slots and slot(dep, package, version) not in paid:
                    continue
                candidate = [{"deployment_id": dep, **world.named(package), "version": version}]
                if not world.broken(dep, by_deployment.get(dep, []) + candidate):
                    extra = candidate
                    break
            if extra:
                break
        if extra is None:
            for _, dep, aid, exp in ranked:
                package = exp["package"]
                if (dep, package) in done:
                    continue
                extra = smallest(dep, package, closers(aid, package, exp["version"]))
                if extra:
                    break
        if not extra:
            break
        upgrades.extend(extra)
        paid.update(slot(u["deployment_id"], world.key_of(u), u["version"]) for u in extra)
        by_deployment.setdefault(extra[0]["deployment_id"], []).extend(extra)
        done.update((u["deployment_id"], world.key_of(u)) for u in extra)
    return {"day": day, "slots": slots, "upgrades": upgrades}


def run(seed, profile, reference=False, maximum=False, days=None):
    options = world_3.largest(profile) if maximum else {}
    if days is not None:
        options["days"] = days
    with TemporaryDirectory() as tmp:
        service = Service(str(Path(tmp) / "exposure.db"))
        world = world_3.World(world_3.make_quarter(seed, profile=profile, **options), service)
        try:
            if reference:
                with patch("app.planner.make_plan", side_effect=lambda _, day, slots: baseline(world, day, slots)):
                    return world.play().loss, service.latency
            return world.play().loss, service.latency
        finally:
            service.domain.store.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--maximum", action="store_true")
    parser.add_argument("--days", type=int)
    parser.add_argument("--seed", type=int)
    parser.add_argument("--profile", choices=("standard", "shared", "staggered"))
    args = parser.parse_args()
    for profile in (args.profile,) if args.profile else ("standard", "shared", "staggered"):
        for seed in (args.seed,) if args.seed is not None else (1,) if args.maximum else (1, 2, 3):
            loss, seconds = run(seed, profile, maximum=args.maximum, days=args.days)
            if args.maximum:
                print(profile, seed, loss, f"{seconds:.4f}s", flush=True)
            else:
                start, _ = run(seed, profile, reference=True, days=args.days)
                print(profile, seed, start, loss, held.quarter_score(loss, start), f"{seconds:.4f}s", flush=True)
