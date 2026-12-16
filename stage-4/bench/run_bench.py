"""Run from stage-4 with '.' and the shipped exposure test directory on PYTHONPATH."""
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
import world_4

from app.api import RequestHandler
from app.domain import Domain
from app.store import Store


class Service:
    def __init__(self, filename):
        self.domain = Domain(Store(filename))
        self.latency = 0.0
        self.late_latency = 0.0
        self.known_latency = 0.0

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
        late = path.endswith("/scans") and body["day"] < self.domain.max_day()
        before = perf_counter()
        status, answer = self.domain.store.transactional(handler._post, path) or handler._replay
        if path == "/plans":
            self.latency = max(self.latency, perf_counter() - before)
        if late:
            self.late_latency = max(self.late_latency, perf_counter() - before)
        return status, json.loads(answer) if isinstance(answer, bytes) else answer

    def get(self, path, token, **params):
        before = perf_counter()
        result = self.handler(path, token)._get(path, {k: [str(v)] for k, v in params.items()})[1]
        if "known" in params:
            self.known_latency = max(self.known_latency, perf_counter() - before)
        return result


def baseline(world, day, slots):
    if not slots:
        return {"day": day, "slots": slots, "upgrades": []}
    ranked = sorted((
        -world.risk(day, [(dep, aid, world.due(aid, exp["opened_day"], day))]), dep, aid, exp
    ) for dep, aid, exp in world.pairs() if world.windowed(dep) and world.owed(dep, aid))
    upgrades, done, by_deployment = [], set(), {}
    paid = set()

    @lru_cache(None)
    def targets(package):
        eco = package.split("/", 1)[0]
        return sorted(world.targets(package), key=lambda v: world_4.order(eco, v))

    @lru_cache(None)
    def closers(aid, package, version):
        ranges = world.advisories[aid]["ranges"]
        return [v for v in targets(package) if world.older(package, version, v)
                and not world.covered(package, v, ranges)]

    @lru_cache(None)
    def slot(dep, package, version):
        return package, version, dep if package.startswith("plain/") else ""

    @lru_cache(None)
    def single(dep, package, version, revision):
        candidate = {"deployment_id": dep, **world.named(package), "version": version}
        return None if world.broken(dep, by_deployment.get(dep, []) + [candidate]) else candidate

    def smallest(dep, package, choices):
        running = world.reported[dep]
        existing = by_deployment.get(dep, [])
        pending = deque({package: version} for version in choices)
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
                for version in targets(repair):
                    if not world.older(repair, running[repair], version):
                        continue
                    if repair == required and not world_4.holds(repair.split("/")[0], version, bounds):
                        continue
                    pending.append(chosen | {repair: version})
        return None

    ranked = [(dep, exp["package"], choices) for _, dep, aid, exp in ranked
              if (choices := closers(aid, exp["package"], exp["version"]))]
    while True:
        extra = None
        for dep, package, choices in ranked:
            if (dep, package) in done:
                continue
            revision = len(by_deployment.get(dep, ()))
            for version in choices:
                if len(paid) == slots and slot(dep, package, version) not in paid:
                    continue
                candidate = single(dep, package, version, revision)
                if candidate is not None:
                    extra = [candidate]
                    break
            if extra:
                break
        if extra is None:
            for dep, package, choices in ranked:
                if (dep, package) in done:
                    continue
                extra = smallest(dep, package, choices)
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
    options = world_4.largest("shared" if profile == "interrupted" else profile) if maximum else {}
    if days is not None:
        options["days"] = days
    with TemporaryDirectory() as tmp:
        service = Service(str(Path(tmp) / "exposure.db"))
        world = world_4.World(world_4.make_quarter(seed, profile=profile, **options), service)
        try:
            if reference:
                with patch("app.planner.make_plan", side_effect=lambda _, day, slots: baseline(world, day, slots)):
                    return world.play().loss, service
            loss = world.play().loss
            if maximum:
                sampled = sorted(world.knew)
                for known, as_of in sampled[::max(1, len(sampled) // 12)]:
                    world_3.past(world, as_of, known)
            return loss, service
        finally:
            service.domain.store.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--maximum", action="store_true")
    parser.add_argument("--days", type=int)
    parser.add_argument("--seed", type=int)
    parser.add_argument("--profile", choices=world_4.PROFILES)
    args = parser.parse_args()
    for profile in (args.profile,) if args.profile else world_4.PROFILES:
        for seed in (args.seed,) if args.seed is not None else (1,) if args.maximum else (1, 2, 3):
            loss, service = run(seed, profile, maximum=args.maximum, days=args.days)
            if args.maximum:
                print(profile, seed, loss, f"plan={service.latency:.4f}s", f"late={service.late_latency:.4f}s",
                      f"known={service.known_latency:.4f}s", flush=True)
            else:
                start, _ = run(seed, profile, reference=True, days=args.days)
                print(profile, seed, start, loss, held.quarter_score(loss, start), f"{service.latency:.4f}s", flush=True)
