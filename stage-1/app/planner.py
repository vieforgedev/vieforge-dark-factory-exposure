import os
from app.versions import (
    parse_version, version_older, inside, outside_all_ranges,
    inside_parsed, outside_parsed, parse_ranges,
)


def _weight_fn(domain, criticality, severity, exploited_day, day, fix_by_day):
    exploited = exploited_day is not None and exploited_day <= day
    overdue = day > fix_by_day
    return criticality * severity * (10 if exploited else 1) * (5 if overdue else 1)


def _days_until_next_window(windows, current_day):
    dow = current_day % 7
    sorted_windows = sorted(windows)
    for w in sorted_windows:
        if w > dow:
            return w - dow
    return 7 - dow + sorted_windows[0]


def _reference_policy(domain, day, slots):
    """The spec-14 starting policy: rank open exposures by weight, close with the oldest
    released newer version outside the advisory's ranges. One upgrade per (dep, package)."""
    from app.domain import Exposure

    all_exposures = []
    for key, exp in domain._exposures.items():
        if isinstance(exp, dict):
            e = Exposure(
                deployment_id=exp["deployment_id"], advisory_id=exp["advisory_id"],
                package=exp["package"], version=exp["version"],
                opened_day=exp["opened_day"], fix_by_day=exp["fix_by"],
            )
            adv = domain._advisories.get(e.advisory_id)
            if adv and adv.get("exploited_day") is not None:
                e.exploited = True
            domain._exposures[key] = e
            exp = e
        all_exposures.append(exp)

    weighted = []
    for e in all_exposures:
        dep_id = e.deployment_id
        if day % 7 not in domain._windows_at(dep_id, day):
            continue
        crit = domain._criticality_at(dep_id, day)
        adv = domain._advisories.get(e.advisory_id)
        if adv is None:
            continue
        w = _weight_fn(domain, crit, adv["severity"], adv.get("exploited_day"), day, e.fix_by)
        weighted.append((w, e))

    weighted.sort(key=lambda x: (-x[0], x[1].deployment_id, x[1].advisory_id))

    upgrades = []
    done = set()
    for _, e in weighted:
        pair = (e.deployment_id, e.package)
        if pair in done:
            continue
        closes = None
        adv = domain._advisories.get(e.advisory_id)
        for v in domain._releases.get(e.package, []):
            if version_older(e.version, v) and adv and outside_all_ranges(v, adv["ranges"]):
                closes = v
                break
        if closes is not None:
            upgrades.append({"deployment_id": e.deployment_id, "package": e.package, "version": closes})
            done.add(pair)
            if len(upgrades) >= slots:
                break

    return upgrades


def _optimized_plan(domain, day, slots):
    from app.domain import Exposure

    advisories = domain._advisories
    by_pkg = domain._by_package_advisories
    releases = domain._releases

    open_by_pair = {}
    for key, exp in domain._exposures.items():
        if isinstance(exp, dict):
            e = Exposure(
                deployment_id=exp["deployment_id"], advisory_id=exp["advisory_id"],
                package=exp["package"], version=exp["version"],
                opened_day=exp["opened_day"], fix_by_day=exp["fix_by"],
            )
            adv = advisories.get(e.advisory_id)
            if adv and adv.get("exploited_day") is not None:
                e.exploited = True
            domain._exposures[key] = e
            exp = e
        open_by_pair.setdefault((exp.deployment_id, exp.package), []).append(exp)

    windows = {dep_id: domain._windows_at(dep_id, day) for dep_id in domain._deployments}
    crits = {dep_id: domain._criticality_at(dep_id, day) for dep_id in domain._deployments}

    scored = []
    for (dep_id, pkg), open_exps in open_by_pair.items():
        ws = windows.get(dep_id, [])
        if day % 7 not in ws:
            continue
        running = domain._current_packages(dep_id).get(pkg)
        if running is None:
            continue
        pkg_releases = releases.get(pkg, [])
        candidates = [v for v in pkg_releases if version_older(running, v)]
        if not candidates:
            continue

        crit = crits.get(dep_id, 3)
        H = _days_until_next_window(ws, day)
        running_t = parse_version(running)

        open_info = {}
        for e in open_exps:
            adv = advisories.get(e.advisory_id)
            if adv is not None:
                open_info[e.advisory_id] = (adv, e, parse_version(e.version),
                                            parse_ranges(adv["ranges"]))

        pkg_advisories = by_pkg.get(pkg, [])
        other_info = []
        for aid in pkg_advisories:
            if aid in open_info:
                continue
            adv = advisories.get(aid)
            if adv is None:
                continue
            rparsed = parse_ranges(adv["ranges"])
            other_info.append((adv, rparsed))

        best_v = None
        best_net = None
        for v in candidates:
            v_t = parse_version(v)
            net = 0
            closes_any = False
            for aid, (adv, e, e_t, rparsed) in open_info.items():
                if inside_parsed(e_t, rparsed) and outside_parsed(v_t, rparsed):
                    closes_any = True
                    for k in range(H):
                        net += _weight_fn(domain, crit, adv["severity"],
                                          adv.get("exploited_day"), day + k, e.fix_by)

            for adv, rparsed in other_info:
                if not inside_parsed(running_t, rparsed) and inside_parsed(v_t, rparsed):
                    severity = adv["severity"]
                    future_fix_by = day + (7 if severity >= 90 else 30 if severity >= 70
                                           else 90 if severity >= 40 else 180)
                    likelihood = adv.get("likelihood", 0)
                    exploited_day = adv.get("exploited_day")
                    for k in range(H):
                        exp_add = _weight_fn(domain, crit, severity, exploited_day,
                                             day + k, future_fix_by)
                        if exploited_day is None and likelihood > 0:
                            exp_add += int((likelihood / 1000.0) * crit * severity * 10)
                        net -= exp_add

            if not closes_any:
                continue
            if best_v is None or net > best_net or \
                    (net == best_net and version_older(best_v, v)):
                best_net = net
                best_v = v

        if best_v is not None:
            scored.append((best_net, dep_id, pkg, best_v))

    scored.sort(key=lambda x: (-x[0], x[1], x[2], parse_version(x[3])))

    result = []
    done = set()
    for net, dep_id, pkg, v in scored:
        pair = (dep_id, pkg)
        if pair in done:
            continue
        if len(result) >= slots:
            break
        result.append({"deployment_id": dep_id, "package": pkg, "version": v})
        done.add(pair)

    if len(result) < slots:
        ref = _reference_policy(domain, day, slots)
        used = set((u["deployment_id"], u["package"]) for u in result)
        for u in ref:
            pair = (u["deployment_id"], u["package"])
            if pair not in used and len(result) < slots:
                result.append(u)
                used.add(pair)

    return result


def make_plan(domain, day, slots):
    mode = os.environ.get("EXPOSURE_PLANNER", "optimized")
    if mode == "reference":
        upgrades = _reference_policy(domain, day, slots)
    else:
        upgrades = _optimized_plan(domain, day, slots)
    return {"day": day, "slots": slots, "upgrades": upgrades}