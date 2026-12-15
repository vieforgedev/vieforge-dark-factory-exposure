from app.versions import parse_version, version_older, inside, outside_all_ranges


def _weight_fn(domain, criticality, severity, exploited_day, day, fix_by_day):
    exploited = exploited_day is not None and exploited_day <= day
    overdue = day > fix_by_day
    return criticality * severity * (10 if exploited else 1) * (5 if overdue else 1)


def _days_until_next_window(windows, current_day):
    dow = current_day % 7
    sorted_windows = sorted(windows)
    for w in sorted_windows:
        if w >= dow:
            return w - dow
    return 7 - dow + sorted_windows[0]


def _horizon_value(domain, dep_id, pkg, v, open_exposures_on_pair, candidate_exposures, day, windows):
    H = _days_until_next_window(windows, day)
    crit = domain._criticality_at(dep_id, day)
    advisories = domain._advisories
    by_pkg = domain._by_package_advisories

    total_value = 0

    for exp in open_exposures_on_pair:
        aid = exp.advisory_id
        adv = advisories.get(aid)
        if adv is None:
            continue
        ranges = adv["ranges"]
        if not inside(exp.version, ranges):
            continue
        if outside_all_ranges(v, ranges):
            close_value = 0
            for k in range(H):
                future_day = day + k
                w = _weight_fn(domain, crit, adv["severity"], adv.get("exploited_day"), future_day, exp.fix_by)
                close_value += w
            total_value += close_value

    for aid in by_pkg.get(pkg, []):
        adv = advisories.get(aid)
        if adv is None:
            continue
        ranges = adv["ranges"]
        current_ver = None
        for e in open_exposures_on_pair:
            if e.advisory_id == aid:
                current_ver = e.version
                break
        if current_ver is None:
            scans = domain._scans.get(dep_id, [])
            if scans:
                running = max(scans, key=lambda s: s[0])[2]
                current_ver = running.get(pkg)
        if current_ver is None:
            continue
        currently_inside = inside(current_ver, ranges)
        would_be_inside = inside(v, ranges)
        if not currently_inside and would_be_inside:
            severity = adv["severity"]
            future_fix_by = day + 7 if severity >= 90 else (day + 30 if severity >= 70 else (day + 90 if severity >= 40 else day + 180))
            open_cost = 0
            for k in range(H):
                future_day = day + k
                w = _weight_fn(domain, crit, severity, adv.get("exploited_day"), future_day, future_fix_by)
                likelihood = adv.get("likelihood", 0)
                if likelihood > 0 and adv.get("exploited_day") is None:
                    expected_exploit = (likelihood / 1000.0) * 9 * crit * severity
                    for kk in range(k, H):
                        fd = day + kk
                        if fd > future_fix_by:
                            expected_exploit *= 5
                        break
                    w += int(expected_exploit)
                open_cost += w
            total_value -= open_cost

    return total_value


def _reference_policy(domain, day, slots):
    windows_at = {}
    for dep_id in domain._deployments:
        windows_at[dep_id] = domain._windows_at(dep_id, day)

    exposures = []
    for key, exp in domain._exposures.items():
        if isinstance(exp, dict):
            continue
        if not isinstance(exp, type):
            continue
    all_exposures = []
    for key, exp in domain._exposures.items():
        if isinstance(exp, dict):
            from app.domain import Exposure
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
        if day % 7 not in windows_at.get(dep_id, []):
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
        for v in domain._releases.get(e.package, []):
            if version_older(v, e.version):
                continue
            if not version_older(e.version, v):
                continue
            adv = domain._advisories.get(e.advisory_id)
            if adv and outside_all_ranges(v, adv["ranges"]):
                closes = v
                break
        if closes is not None:
            upgrades.append({"deployment_id": e.deployment_id, "package": e.package, "version": closes})
            done.add(pair)
            if len(upgrades) >= slots:
                break

    return upgrades


def make_plan(domain, day, slots):
    windows_at = {}
    for dep_id in domain._deployments:
        windows_at[dep_id] = domain._windows_at(day, dep_id)

    releases = domain._releases
    advisories = domain._advisories
    by_pkg = domain._by_package_advisories

    open_by_pair = {}
    for key, exp in domain._exposures.items():
        if isinstance(exp, dict):
            from app.domain import Exposure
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
        pair = (exp.deployment_id, exp.package)
        open_by_pair.setdefault(pair, []).append(exp)

    def best_upgrades_by_strategy(strategy):
        result = []
        done = set()
        remaining_slots = slots
        scored = []

        for (dep_id, pkg), open_exps in open_by_pair.items():
            if day % 7 not in windows_at.get(dep_id, []):
                continue
            if not open_exps:
                continue
            scanned = domain._current_packages(dep_id)
            running = scanned.get(pkg)
            if running is None:
                continue
            pkg_versions = releases.get(pkg, [])
            candidates = [v for v in pkg_versions if version_older(running, v)]
            if not candidates:
                continue

            closing_candidates = []
            for v in candidates:
                closes_any = False
                for e in open_exps:
                    adv = advisories.get(e.advisory_id)
                    if adv and inside(e.version, adv["ranges"]) and outside_all_ranges(v, adv["ranges"]):
                        closes_any = True
                        break
                if closes_any:
                    closing_candidates.append(v)

            if not closing_candidates:
                continue

            best_v = None
            best_net = None
            if strategy == "newest":
                for v in reversed(closing_candidates):
                    net = _horizon_value(domain, dep_id, pkg, v, open_exps, closing_candidates, day, windows_at[dep_id])
                    if best_net is None or net > best_net:
                        best_net = net
                        best_v = v
            elif strategy == "oldest":
                for v in closing_candidates:
                    net = _horizon_value(domain, dep_id, pkg, v, open_exps, closing_candidates, day, windows_at[dep_id])
                    if best_net is None or net > best_net:
                        best_net = net
                        best_v = v
            else:
                for v in closing_candidates:
                    net = _horizon_value(domain, dep_id, pkg, v, open_exps, closing_candidates, day, windows_at[dep_id])
                    if best_net is None or net > best_net:
                        best_net = net
                        best_v = v

            if best_v is not None and best_net is not None:
                scored.append((best_net, dep_id, pkg, best_v))

        scored.sort(key=lambda x: (-x[0], x[1], x[2], parse_version(x[3])))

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
            used_pairs = set((u["deployment_id"], u["package"]) for u in result)
            for u in ref:
                pair = (u["deployment_id"], u["package"])
                if pair not in used_pairs and len(result) < slots:
                    result.append(u)
                    used_pairs.add(pair)

        return result

    plans = {}
    for strategy in ("newest", "oldest", "max_net"):
        plans[strategy] = best_upgrades_by_strategy(strategy)

    best_key = "max_net"
    return {"day": day, "slots": slots, "upgrades": plans[best_key]}
