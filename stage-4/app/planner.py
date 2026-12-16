from bisect import bisect_left
from collections import defaultdict
from heapq import heapify, heappop, heappush

from app.domain import package_fields
from app.versions import fix_by, parse_ranges, parse_version


def release_profiles(domain, package):
    eco = package_fields(package)["ecosystem"]
    releases = sorted((parse_version(v, eco), v) for v in domain._releases.get(package, ())
                      if v not in domain._yanks.get(package, {}))
    keys = [key for key, _ in releases]
    advisories = [domain._advisories[aid] for aid in domain._by_package_advisories.get(package, ())
                  if domain._advisories[aid]["withdrawn_day"] is None]
    events = defaultdict(list)
    for i, adv in enumerate(advisories):
        for lo, hi in parse_ranges(adv["ranges"], eco):
            start = 0 if lo is None else bisect_left(keys, lo)
            end = len(keys) if hi is None else bisect_left(keys, hi)
            if start < end:
                events[start].append((i, 1))
                events[end].append((i, -1))
    mask = 0
    counts = [0] * len(advisories)
    profiles = []
    for j, (key, spelling) in enumerate(releases):
        for i, delta in events.get(j, ()):
            counts[i] += delta
            if counts[i] > 0:
                mask |= 1 << i
            else:
                mask &= ~(1 << i)
        profiles.append((key, spelling, mask))
    return eco, advisories, profiles


def _days_until_next_window(windows, day):
    return min((w - day - 1) % 7 + 1 for w in windows)


def horizon(domain, dep, day, windows):
    future = day + _days_until_next_window(windows, day)
    while True:
        future += min((w - future) % 7 for w in windows)
        until = max((r["until"] for r in domain._freezes.get(dep, ())
                     if r["from"] <= future <= r["until"]), default=None)
        if until is None:
            return future - day
        future = until + 1


def risk(adv, crit, day, duration, due, accepted_until=None):
    if accepted_until is not None:
        delay = accepted_until + 1 - day
        day += delay
        duration = max(0, duration - delay)
    late = min(duration, max(0, day + duration - due - 1))
    exploit = 10000 if adv["exploited_day"] is not None else 1000 + 9 * adv["likelihood"]
    return crit * adv["severity"] * (duration + 4 * late) * exploit


def mask_value(mask, values):
    total = 0
    while mask:
        lowest = mask & -mask
        total += values[lowest.bit_length() - 1]
        mask ^= lowest
    return total


def reliability(domain, day):
    """Use recent unconfirmed attempts as a soft discount, allowing time for late reports."""
    pending = defaultdict(int)
    teams = defaultdict(lambda: [0, 0])
    for prior in range(max(0, day - 7), day):
        plan = domain._plans.get(str(prior))
        for row in plan["upgrades"] if plan else ():
            dep, eco, name, target = (row[k] for k in ("deployment_id", "ecosystem", "package", "version"))
            package = name if eco == "plain" else f"{eco}:{name}"
            _, running, _ = domain.timeline.view(dep)
            current = running.get(package)
            if current is None:
                continue
            team = domain._deployments[dep]["team_id"]
            teams[team][0] += 1
            if parse_version(current, eco) < parse_version(target, eco):
                pending[dep, package] += 1
                teams[team][1] += 1

    def confidence(dep, package):
        total, missed = teams[domain._deployments[dep]["team_id"]]
        return max(65, 100 - 6 * min(3, pending.get((dep, package), 0)) - 15 * missed // (total + 5))

    return confidence


def candidates(domain, day):
    eligibility = {}
    for dep in domain._deployments:
        windows = domain._windows_at(dep, day)
        if day % 7 in windows and not domain.frozen(dep, day):
            eligibility[dep] = domain._criticality_at(dep, day), horizon(domain, dep, day, windows)
    pairs = defaultdict(dict)
    for exp in domain.exposure_snapshot(day, eligibility):
        pairs[exp.package, exp.deployment_id][exp.advisory_id] = exp

    profiles = {}
    confidence = reliability(domain, day)
    for (package, dep), exposures in sorted(pairs.items()):
        if all(exp.accepted_until is not None for exp in exposures.values()):
            continue
        if package not in profiles:
            eco, advisories, releases = release_profiles(domain, package)
            # Among equal advisory profiles the newest version can serve every
            # member an older one could serve, at the same risk and slot cost.
            by_mask = {mask: (key, version, mask) for key, version, mask in releases}
            profiles[package] = eco, advisories, sorted(by_mask.values())
        eco, advisories, releases = profiles[package]
        running = parse_version(next(iter(exposures.values())).version, eco)
        crit, duration = eligibility[dep]
        open_mask = 0
        costs = []
        total_open = 0
        for i, adv in enumerate(advisories):
            exp = exposures.get(adv["advisory_id"])
            if exp is not None:
                if exp.accepted_until is None:
                    open_mask |= 1 << i
                value = risk(adv, crit, day, duration, exp.fix_by, exp.accepted_until)
                costs.append(value)
                total_open += value
            else:
                until = domain.timeline.accepted_until(f"{dep}/{adv['advisory_id']}", day)
                costs.append(risk(adv, crit, day, duration, fix_by(day, adv["severity"]), until))
        best = None
        previous = target_cost = 0
        for key, version, mask in releases:
            if key <= running:
                continue
            # Moving through releases only changes costs at range boundaries.
            if mask != previous:
                target_cost += mask_value(mask & ~previous, costs) - mask_value(previous & ~mask, costs)
                previous = mask
            if not open_mask & ~mask:
                continue
            value = (total_open - target_cost) * confidence(dep, package)
            if eco == "plain":
                if best is None or value >= best[0]:
                    best = value, version
            else:
                yield (package, version, ""), dep, value
        if best is not None:
            yield (package, best[1], dep), dep, best[0]


def make_plan(domain, day, slots):
    if slots and domain._requirements:
        from app.bundles import optimize
        return optimize(domain, day, slots)
    upgrades = []
    if slots:
        batches = defaultdict(list)
        for batch, dep, value in candidates(domain, day):
            batches[batch].append((dep, value))
        heap = [(-sum(max(0, value) for _, value in members), batch) for batch, members in batches.items()]
        heapify(heap)
        done = set()
        for _ in range(slots):
            while heap:
                previous, batch = heappop(heap)
                package, version, _ = batch
                available = [(dep, value) for dep, value in batches[batch] if (package, dep) not in done]
                if not available:
                    continue
                marginal = -sum(max(0, value) for _, value in available)
                if marginal != previous:
                    heappush(heap, (marginal, batch))
                    continue
                for dep, _ in available:
                    done.add((package, dep))
                    upgrades.append({"deployment_id": dep, **package_fields(package), "version": version})
                break
            else:
                break
    return {"day": day, "slots": slots, "upgrades": upgrades}


def _reference_policy(domain, day, slots):
    profiles = {}
    ranked = []
    for exp in domain.exposure_snapshot(day):
        dep = exp.deployment_id
        if exp.accepted_until is None and day % 7 in domain._windows_at(dep, day) and not domain.frozen(dep, day):
            adv = domain._advisories[exp.advisory_id]
            weight = domain._weight(domain._criticality_at(dep, day), adv["severity"],
                                    adv["exploited_day"], day, exp.fix_by)
            ranked.append((-weight, dep, exp.advisory_id, exp))
    used, done, upgrades = set(), set(), []
    for _, dep, aid, exp in sorted(ranked):
        package = exp.package
        if (dep, package) in done:
            continue
        if package not in profiles:
            eco, advs, releases = release_profiles(domain, package)
            profiles[package] = eco, {a["advisory_id"]: 1 << i for i, a in enumerate(advs)}, releases
        eco, bits, releases = profiles[package]
        running = parse_version(exp.version, eco)
        for key, version, mask in releases:
            slot = package, version, dep if eco == "plain" else ""
            if key > running and not mask & bits[aid] and (len(used) < slots or slot in used):
                used.add(slot)
                done.add((dep, package))
                upgrades.append({"deployment_id": dep, **package_fields(package), "version": version})
                break
    return upgrades
