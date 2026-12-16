from collections import defaultdict
from functools import lru_cache

from app.domain import identity, package_fields
from app.versions import inside_parsed, parse_ranges, parse_version


def optimize(domain, day, slots):
    from app.planner import horizon, release_profiles, risk

    exposures = defaultdict(list)
    for exp in domain._exposures.values():
        exposures[exp.deployment_id].append(exp)
    releases = {}
    advisory_bits = {}
    release_masks = {}
    prepared = {}
    solutions = {}
    selected = defaultdict(dict)
    paid = set()

    @lru_cache(None)
    def slot(dep, package, version):
        return package, version, dep if package_fields(package)["ecosystem"] == "plain" else ""

    @lru_cache(None)
    def needs(package, version, eco):
        return tuple((identity(eco, req["package"]), parse_ranges([req["range"]], eco), eco)
                     for req in domain.requirements(package, version))

    @lru_cache(None)
    def holds(version, bounds, ecosystem):
        return inside_parsed(parse_version(version, ecosystem), bounds)

    def prepare(dep, exposed):
        running = domain._current_packages(dep)
        versions = {}
        requirements = {}
        users = defaultdict(set)
        for package, current in running.items():
            if package not in releases:
                releases[package] = release_profiles(domain, package)
                _, advisories, options = releases[package]
                advisory_bits[package] = {adv["advisory_id"]: 1 << i for i, adv in enumerate(advisories)}
                release_masks[package] = {version: mask for _, version, mask in options}
            eco, _, options = releases[package]
            versions[package] = [v for key, v, _ in options if key > parse_version(current, eco)]
            for version in [current, *versions[package]]:
                requirements[package, version] = needs(package, version, eco)
                for dependency, _, _ in requirements[package, version]:
                    users[dependency].add(package)
        windows = domain._windows_at(dep, day)
        duration = horizon(domain, dep, day, windows)
        crit = domain._criticality_at(dep, day)
        targets = defaultdict(dict)
        for exp in exposed:
            adv = domain._advisories[exp.advisory_id]
            bit = advisory_bits[exp.package][exp.advisory_id]
            value = risk(adv, crit, day, duration, exp.fix_by)
            for version in versions[exp.package]:
                if not release_masks[exp.package][version] & bit:
                    key = exp.package, version
                    targets[key][exp.advisory_id] = value
        return running, versions, requirements, users, {key: sum(values.values()) for key, values in targets.items()}

    def solve(dep, exposed, limit, exhaustive=False):
        if dep not in prepared:
            prepared[dep] = prepare(dep, exposed)
        running, versions, requirements, users, targets = prepared[dep]
        seen = set()
        found = []

        def search(changes):
            if not exhaustive and len(seen) >= 160:
                return False
            key = tuple(sorted(changes.items()))
            if key in seen or len({slot(dep, p, v) for p, v in key} - paid) > limit:
                return False
            seen.add(key)
            after = running | selected[dep] | changes
            upgraded = selected[dep].keys() | changes.keys()
            affected = upgraded.union(*(users[p] for p in upgraded))
            for owner, version in after.items():
                if owner not in affected:
                    continue
                for dependency, bounds, ecosystem in requirements[owner, version]:
                    if owner not in upgraded and dependency not in upgraded:
                        continue
                    if dependency in after and holds(after[dependency], bounds, ecosystem):
                        continue
                    for repair in (dependency, owner):
                        if repair in upgraded:
                            continue
                        for candidate in versions.get(repair, ()):
                            if repair == dependency and not holds(candidate, bounds, ecosystem):
                                continue
                            if search(changes | {repair: candidate}) and exhaustive:
                                return True
                    return False
            value = sum(targets.get(item, 0) for item in key)
            found.append((key, value, frozenset(slot(dep, p, v) for p, v in key)))
            return True

        order = sorted(targets, key=targets.__getitem__, reverse=True)
        for package, version in order:
            if package not in selected[dep]:
                if search({package: version}) and exhaustive:
                    break
        return found

    eligible = {dep: rows for dep, rows in exposures.items()
                if day % 7 in domain._windows_at(dep, day) and not domain.frozen(dep, day)}
    # Search against the full budget initially, then refresh only the deployment
    # whose running version assignment changes after accepting a bundle.
    for dep, rows in sorted(eligible.items()):
        solutions[dep] = solve(dep, rows, slots)
    while True:
        groups = defaultdict(dict)
        for dep, options in solutions.items():
            for bundle, value, full_keys in options:
                keys = full_keys - paid
                if len(paid) + len(keys) > slots:
                    continue
                candidate = value, bundle
                current = groups[keys].get(dep)
                if current is None or candidate > current:
                    groups[keys][dep] = candidate
        if not groups:
            if len(paid) == slots:
                break
            for dep, rows in eligible.items():
                extra = solve(dep, rows, slots - len(paid), exhaustive=True)
                if extra:
                    solutions[dep] = extra
                    break
            else:
                break
            continue
        keys = min(groups, key=lambda k: (bool(k), -sum(v for v, _ in groups[k].values()) / max(1, len(k)),
                                          len(k), sorted(k)))
        paid.update(keys)
        for dep, (_, bundle) in groups[keys].items():
            selected[dep].update(bundle)
            solutions[dep] = solve(dep, eligible[dep], slots - len(paid))
    return {"day": day, "slots": slots, "upgrades": [
        {"deployment_id": dep, **package_fields(package), "version": version}
        for dep, changes in sorted(selected.items()) for package, version in sorted(changes.items())
    ]}
