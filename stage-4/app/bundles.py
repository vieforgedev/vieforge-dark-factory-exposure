from collections import defaultdict
from functools import lru_cache

from app.batches import Batches
from app.domain import identity, package_fields
from app.versions import fix_by, inside_parsed, parse_ranges, parse_version


def optimize(domain, day, slots):
    from app.planner import horizon, mask_value, release_profiles, reliability, risk

    exposures = defaultdict(list)
    windowed = [dep for dep in domain._deployments
                if day % 7 in domain._windows_at(dep, day) and not domain.frozen(dep, day)]
    for exp in domain.exposure_snapshot(day, windowed):
        exposures[exp.deployment_id].append(exp)
    releases = {}
    release_masks = {}
    prepared = {}
    selected = defaultdict(dict)
    paid = set()
    confidence = reliability(domain, day)

    @lru_cache(None)
    def slot(dep, package, version):
        return package, version, "" if ":" in package else dep

    @lru_cache(None)
    def needs(package, version, eco):
        return tuple((identity(eco, req["package"]), parse_ranges([req["range"]], eco), eco)
                     for req in domain.requirements(package, version))

    @lru_cache(None)
    def holds(version, bounds, ecosystem):
        return inside_parsed(parse_version(version, ecosystem), bounds)

    @lru_cache(None)
    def available(package, current):
        eco, _, options = releases[package]
        start = parse_version(current, eco)
        return [v for key, v, _ in options if key > start]

    @lru_cache(None)
    def contacts(package, current):
        eco = releases[package][0]
        return {dep for version in (current, *available(package, current))
                for dep, _, _ in needs(package, version, eco)}

    def prepare(dep, exposed):
        running = domain._current_packages(dep)
        versions = {}
        users = defaultdict(set)
        for package, current in running.items():
            if package not in releases:
                releases[package] = release_profiles(domain, package)
                _, _, options = releases[package]
                release_masks[package] = {version: mask for _, version, mask in options}
            versions[package] = available(package, current)
            for dependency in contacts(package, current):
                users[dependency].add(package)
        windows = domain._windows_at(dep, day)
        duration = horizon(domain, dep, day, windows)
        crit = domain._criticality_at(dep, day)
        current = {}
        for exp in exposed:
            current[exp.advisory_id] = exp
        scores, targets = {}, []
        for package in running:
            _, advisories, _ = releases[package]
            if not advisories or not versions[package]:
                continue
            open_mask = 0
            total_open = 0
            costs = []
            for i, adv in enumerate(advisories):
                aid = adv["advisory_id"]
                exp = current.get(aid)
                due = exp.fix_by if exp else fix_by(day, adv["severity"])
                until = exp.accepted_until if exp else domain.timeline.accepted_until(f"{dep}/{aid}", day)
                value = risk(adv, crit, day, duration, due, until)
                costs.append(value)
                if exp:
                    total_open += value
                    if until is None:
                        open_mask |= 1 << i
            chance = confidence(dep, package)
            mask_scores = {}
            for version in reversed(versions[package]):
                item = package, version
                mask = release_masks[package][version]
                if mask not in mask_scores:
                    mask_scores[mask] = (total_open - mask_value(mask, costs)) * chance
                scores[item] = mask_scores[mask]
                if open_mask & ~mask:
                    targets.append(item)
        targets.sort(key=scores.__getitem__, reverse=True)
        return running, versions, users, scores, targets

    def solve(dep, exposed, limit, exhaustive=False):
        if dep not in prepared:
            prepared[dep] = prepare(dep, exposed)
        running, versions, users, scores, targets = prepared[dep]
        chosen = selected[dep]
        seen = set()
        found = []

        def search(changes):
            if not exhaustive and len(seen) >= 160:
                return False
            key = tuple(sorted(changes.items()))
            if key in seen:
                return False
            keys = frozenset(slot(dep, p, v) for p, v in key)
            if len(keys - paid) > limit:
                return False
            seen.add(key)
            affected = set(changes).union(*(users[p] for p in changes))
            for owner in sorted(affected):
                version = changes.get(owner) or chosen.get(owner) or running[owner]
                for dependency, bounds, ecosystem in needs(owner, version, releases[owner][0]):
                    if owner not in changes and dependency not in changes:
                        continue
                    current = changes.get(dependency) or chosen.get(dependency) or running.get(dependency)
                    if current is not None and holds(current, bounds, ecosystem):
                        continue
                    for repair in (dependency, owner):
                        if repair in chosen or repair in changes:
                            continue
                        for candidate in versions.get(repair, ()):
                            if repair == dependency and not holds(candidate, bounds, ecosystem):
                                continue
                            if search(changes | {repair: candidate}) and exhaustive:
                                return True
                    return False
            value = sum(scores.get(item, 0) for item in key)
            priority = tuple((p, parse_version(v, releases[p][0])) for p, v in key)
            found.append((key, value, priority, keys))
            return True

        for package, version in targets:
            if package not in chosen:
                if search({package: version}) and exhaustive:
                    break
        return found

    eligible = {dep: rows for dep, rows in exposures.items() if any(e.accepted_until is None for e in rows)}
    batches = Batches()

    def enqueue(dep, options):
        for bundle, value, priority, full_keys in options:
            batches.add(dep, full_keys - paid, (value, priority, bundle))

    # Search against the full budget initially, then refresh only the deployment
    # whose running version assignment changes after accepting a bundle.
    for dep, rows in sorted(eligible.items()):
        enqueue(dep, solve(dep, rows, slots))
    while True:
        batch = batches.choose(slots - len(paid))
        if batch is None:
            if len(paid) == slots:
                break
            for dep, rows in eligible.items():
                extra = solve(dep, rows, slots - len(paid), exhaustive=True)
                if extra:
                    enqueue(dep, extra)
                    break
            else:
                break
            continue
        keys, choices = batch
        chosen = sorted(choices.items())
        for dep, _ in chosen:
            batches.remove(dep)
        paid.update(keys)
        batches.pay(keys)
        for dep, (_, _, bundle) in chosen:
            selected[dep].update(bundle)
            enqueue(dep, solve(dep, eligible[dep], slots - len(paid)))
    return {"day": day, "slots": slots, "upgrades": [
        {"deployment_id": dep, **package_fields(package), "version": version}
        for dep, changes in sorted(selected.items()) for package, version in sorted(changes.items())
    ]}
