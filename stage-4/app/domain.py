from app.versions import (
    parse_version, valid_version, valid_range, inside, ID_RE, PACKAGE_NAME_RE,
)
from app.timeline import Timeline


def identity(ecosystem, package):
    return package if ecosystem == "plain" else f"{ecosystem}:{package}"


def package_fields(key):
    ecosystem, sep, package = key.partition(":")
    return {"ecosystem": ecosystem, "package": package} if sep else {"ecosystem": "plain", "package": key}


class DomainError(Exception):
    def __init__(self, status, code, message):
        self.status = status
        self.code = code
        self.message = message


class Domain:
    def __init__(self, store):
        self.store = store
        self._max_day = None
        self._tokens = None
        self._token_history = None
        self._releases = None
        self._advisories = None
        self._deployments = None
        self._settings = None
        self._plans = None
        self._by_package_advisories = None
        self._loaded = False
        self._pending_idem = None

    def _load(self):
        if self._loaded:
            return
        self._max_day = self.store.get_state("max_day") or 0
        self._tokens = self.store.get_state("tokens") or {}
        self._token_history = self.store.get_state("token_history") or {}
        self._releases = self.store.get_state("releases") or {}
        self._requirements = self.store.get_state("requirements") or {}
        self._min_as_of = self.store.get_state("min_as_of") or 0
        self._floor = self.store.get_state("floor") or 0
        self._advisories = self.store.get_state("advisories") or {}
        self._deployments = self.store.get_state("deployments") or {}
        self._settings = self.store.get_state("settings") or {}
        self.timeline = Timeline(self.store.events(), self.store.state_with_prefix("scan/"),
                                 self.store.state_with_prefix("revision/"),
                                 self.store.state_with_prefix("flag/"),
                                 self.store.state_with_prefix("acceptance/"), self._advisories)
        self._plans = self.store.get_state("plans") or {}
        self._by_package_advisories = self.store.get_state("by_package_advisories") or {}
        self._yanks = self.store.get_state("yanks") or {}
        self._freezes = self.store.get_state("freezes") or {}
        for token, info in list(self._token_history.items()):
            self.store.add_token_history(token, info.get("kind", ""), info.get("team_id"))
        self._loaded = True

    def max_day(self):
        self._load()
        return self._max_day

    def _txn(self, fn_fn, idemp=None):
        self._pending_idem = idemp

        def wrapped():
            fn_fn()
            if self._pending_idem is not None:
                self.store.idempotency_store(*self._pending_idem)
                self._pending_idem = None

        try:
            self.store.transactional(wrapped)
        finally:
            self._pending_idem = None

    def _record(self, day, kind, subject=None):
        self.store.append_event(self.timeline.next_seq, day, kind, subject)
        self.timeline.append(day, kind, subject)
        if day > self._max_day:
            self._max_day = day
            self.store.set_state("max_day", day)

    def _resolve(self, token):
        while token in self._token_history and self._token_history[token].get("replaced_by"):
            token = self._token_history[token]["replaced_by"]
        return token

    def caller_for(self, token_input):
        for kind, info in self._tokens.items():
            if isinstance(info, dict) and info.get("token") == token_input:
                if kind.startswith("team:"):
                    return f"team:{info['team_id']}", info["team_id"]
                return kind, None
            elif isinstance(info, str) and info == token_input:
                return kind, None
        return None, None

    def auth(self, token_input):
        caller, team = self.caller_for(token_input)
        if caller is None:
            raise DomainError(401, "unauthenticated", "unknown token")
        return caller, team

    def auth_team_or_ops(self, token, deployment_id):
        caller, team = self.auth(token)
        if caller == "ops":
            return caller, None
        if caller.startswith("team:"):
            dep = self._deployments.get(deployment_id)
            if dep is None:
                raise DomainError(404, "not_found", "deployment not found")
            if dep["team_id"] != team:
                raise DomainError(404, "not_found", "deployment not found")
            return caller, team
        raise DomainError(403, "forbidden", "not allowed")

    def require_role(self, token, role):
        caller, team = self.auth(token)
        if caller == role:
            return caller, team
        if role == "ops" and caller == "ops":
            return caller, team
        raise DomainError(403, "forbidden", "not allowed")

    def reset(self, body):
        self._load()
        teams = body.get("teams", [])
        deployments = body.get("deployments", [])
        feed_token = body.get("feed_token")
        scanner_token = body.get("scanner_token")
        ops_token = body.get("ops_token")

        team_ids = set()
        all_tokens = set()
        for t in teams:
            tid = t.get("team_id")
            tok = t.get("token")
            if not tid or not isinstance(tid, str) or not ID_RE.fullmatch(tid):
                raise DomainError(422, "validation_failed", "invalid team_id")
            if tid in team_ids:
                raise DomainError(422, "validation_failed", "duplicate team_id")
            if not tok or not isinstance(tok, str):
                raise DomainError(422, "validation_failed", "invalid token")
            if tok in all_tokens:
                raise DomainError(422, "validation_failed", "duplicate token")
            team_ids.add(tid)
            all_tokens.add(tok)

        for token_val in (feed_token, scanner_token, ops_token):
            if not token_val or not isinstance(token_val, str):
                raise DomainError(422, "validation_failed", "invalid token")
            if token_val in all_tokens:
                raise DomainError(422, "validation_failed", "duplicate token")
            all_tokens.add(token_val)

        dep_ids = set()
        for d in deployments:
            did = d.get("deployment_id")
            if not did or not isinstance(did, str) or not ID_RE.fullmatch(did):
                raise DomainError(422, "validation_failed", "invalid deployment_id")
            if did in dep_ids:
                raise DomainError(422, "validation_failed", "duplicate deployment_id")
            if d["team_id"] not in team_ids:
                raise DomainError(422, "validation_failed", "unknown team_id")
            crit = d.get("criticality")
            if not isinstance(crit, int) or isinstance(crit, bool) or crit < 1 or crit > 5:
                raise DomainError(422, "validation_failed", "criticality must be int 1..5")
            windows = d.get("windows")
            if not isinstance(windows, list) or len(windows) == 0:
                raise DomainError(422, "validation_failed", "windows must be non-empty list")
            if len(set(windows)) != len(windows):
                raise DomainError(422, "validation_failed", "windows must be distinct")
            for w in windows:
                if not isinstance(w, int) or isinstance(w, bool) or w < 0 or w > 6:
                    raise DomainError(422, "validation_failed", "window must be int 0..6")
            dep_ids.add(did)

        new_tokens = {}
        for t in teams:
            new_tokens[f"team:{t['team_id']}"] = {"token": t["token"], "team_id": t["team_id"]}
        new_tokens["feed"] = feed_token
        new_tokens["scanner"] = scanner_token
        new_tokens["ops"] = ops_token

        new_deployments = {}
        new_settings = {}
        for d in deployments:
            new_deployments[d["deployment_id"]] = {
                "deployment_id": d["deployment_id"],
                "team_id": d["team_id"],
                "criticality": d["criticality"],
                "windows": list(d["windows"]),
            }
            new_settings[d["deployment_id"]] = [(0, d["criticality"], list(d["windows"]))]

        new_token_history = {}
        for key, info in new_tokens.items():
            token_str = info["token"] if isinstance(info, dict) else info
            kind = key
            team_id = info["team_id"] if isinstance(info, dict) and "team_id" in info else None
            new_token_history[token_str] = {"kind": kind, "team_id": team_id}

        def do_reset():
            self.store.clear_all()
            self.store.set_state("max_day", 0)
            self.store.set_state("tokens", new_tokens)
            self.store.set_state("deployments", new_deployments)
            self.store.set_state("settings", new_settings)
            self.store.set_state("releases", {})
            self.store.set_state("advisories", {})
            self.store.set_state("plans", {})
            self.store.set_state("by_package_advisories", {})
            self.store.set_state("token_history", new_token_history)
            for tok, info in new_token_history.items():
                self.store.add_token_history(tok, info["kind"], info.get("team_id"))

        self.store.transactional(do_reset)
        self._max_day = 0
        self._tokens = new_tokens
        self._token_history = new_token_history
        self._releases = {}
        self._requirements = {}
        self._min_as_of = 0
        self._floor = 0
        self.timeline = Timeline()
        self._advisories = {}
        self._deployments = new_deployments
        self._settings = new_settings
        self._plans = {}
        self._by_package_advisories = {}
        self._yanks = {}
        self._freezes = {}

    def _weight(self, criticality, severity, exploited_day, day, fix_by_day):
        exploited = exploited_day is not None and exploited_day <= day
        overdue = day > fix_by_day
        return criticality * severity * (10 if exploited else 1) * (5 if overdue else 1)

    def _criticality_at(self, deployment_id, day):
        if deployment_id not in self._settings:
            return 3
        settings = self._settings[deployment_id]
        return [c for d, c, _ in settings if d <= day][-1]

    def _windows_at(self, deployment_id, day):
        if deployment_id not in self._settings:
            return []
        settings = self._settings[deployment_id]
        return [w for d, _, w in settings if d <= day][-1]

    def _current_packages(self, deployment_id, as_of=None):
        return self.timeline.view(deployment_id, as_of)[1]

    def get_deployment(self, deployment_id, as_of=None):
        self._load()
        dep = self._deployments.get(deployment_id)
        if dep is None:
            return None
        day = self._max_day if as_of is None else as_of
        last_scan_day, packages, _ = self.timeline.view(deployment_id, as_of)
        crit = self._criticality_at(deployment_id, day)
        windows = self._windows_at(deployment_id, day)
        return {
            "deployment_id": dep["deployment_id"],
            "team_id": dep["team_id"],
            "criticality": crit,
            "windows": list(windows),
            "packages": sorted(({**package_fields(p), "version": v} for p, v in packages.items()),
                               key=lambda p: (p["ecosystem"], p["package"])),
            "last_scan_day": last_scan_day,
        }

    def released(self, key, version):
        eco = package_fields(key)["ecosystem"]
        target = parse_version(version, eco)
        return next((v for v in self._releases.get(key, ()) if parse_version(v, eco) == target), None)

    def requirements(self, key, version):
        rows = self._requirements.get(key)
        if not rows:
            return ()
        if version in rows:
            return rows[version]
        if version in self._releases[key]:
            return ()
        return rows.get(self.released(key, version), ())

    def attribution(self, running):
        parents = {key: set() for key in running}
        for key, version in running.items():
            ecosystem = package_fields(key)["ecosystem"]
            for requirement in self.requirements(key, version):
                dependency = identity(ecosystem, requirement["package"])
                if dependency in parents:
                    parents[dependency].add(key)
        return parents

    @staticmethod
    def via(parents, target):
        pending, seen, roots = [target], set(), set()
        while pending:
            key = pending.pop()
            if key in seen:
                continue
            seen.add(key)
            upstream = parents.get(key, ())
            if upstream:
                pending.extend(upstream)
            else:
                roots.add(package_fields(key)["package"])
        return sorted(roots)

    def add_release(self, package, version, day, idemp=None, ecosystem="plain", requirements=None):
        self._load()
        if day < self._max_day:
            raise DomainError(409, "stale_time", f"day {day} is before max accepted day {self._max_day}")
        if not isinstance(package, str) or not PACKAGE_NAME_RE.fullmatch(package):
            raise DomainError(422, "validation_failed", "invalid package name")
        if not valid_version(version, ecosystem):
            raise DomainError(422, "validation_failed", "invalid version")
        key = identity(ecosystem, package)
        if self.released(key, version) is not None:
            raise DomainError(409, "already_released", "already released")
        self._releases.setdefault(key, []).append(version)
        requirements = requirements or []
        if requirements:
            self._requirements.setdefault(key, {})[version] = requirements

        def do_release():
            self.store.set_state("releases", self._releases)
            if requirements:
                self.store.set_state("requirements", self._requirements)
            self._record(day, "release", key)

        self._txn(do_release, idemp)
        return {"ecosystem": ecosystem, "package": package, "version": version, "day": day,
                "requires": requirements}

    def yank(self, ecosystem, package, version, day):
        key = identity(ecosystem, package)
        released = self.released(key, version)
        if released is None:
            raise DomainError(409, "unknown_release", "unknown release")
        yanks = self._yanks.setdefault(key, {})
        if released in yanks:
            raise DomainError(409, "already_yanked", "already yanked")
        yanks[released] = day
        self.store.set_state("yanks", self._yanks)
        self._record(day, "yank", key)
        return {"ecosystem": ecosystem, "package": package, "version": released, "day": day}

    def freeze(self, deployment_id, start, until, day):
        record = {"deployment_id": deployment_id, "from": start, "until": until, "day": day}
        self._freezes.setdefault(deployment_id, []).append(record)
        self.store.set_state("freezes", self._freezes)
        self._record(day, "freeze", deployment_id)
        return record

    def frozen(self, deployment_id, day):
        return any(row["from"] <= day <= row["until"] for row in self._freezes.get(deployment_id, ()))

    def add_advisory(self, advisory_id, package, ranges, severity, likelihood, day, idemp=None, ecosystem="plain"):
        self._load()
        if not isinstance(advisory_id, str) or not ID_RE.fullmatch(advisory_id):
            raise DomainError(422, "validation_failed", "invalid advisory_id")
        if advisory_id in self._advisories:
            raise DomainError(409, "already_exists", "advisory already exists")
        if not isinstance(package, str) or not PACKAGE_NAME_RE.fullmatch(package):
            raise DomainError(422, "validation_failed", "invalid package name")
        if not isinstance(ranges, list) or len(ranges) < 1 or len(ranges) > 10:
            raise DomainError(422, "validation_failed", "ranges must be 1..10")
        for r in ranges:
            if not valid_range(r, ecosystem):
                raise DomainError(422, "validation_failed", "invalid range")
        if not isinstance(severity, int) or isinstance(severity, bool) or severity < 0 or severity > 100:
            raise DomainError(422, "validation_failed", "severity must be int 0..100")
        if not isinstance(likelihood, int) or isinstance(likelihood, bool) or likelihood < 0 or likelihood > 1000:
            raise DomainError(422, "validation_failed", "likelihood must be int 0..1000")

        advisory = {
            "advisory_id": advisory_id,
            "ecosystem": ecosystem,
            "package": package,
            "ranges": ranges,
            "severity": severity,
            "likelihood": likelihood,
            "published_day": day,
            "exploited_day": None,
            "amended_day": None,
            "withdrawn_day": None,
        }
        self._advisories[advisory_id] = advisory
        package = identity(ecosystem, package)
        self._by_package_advisories.setdefault(package, []).append(advisory_id)

        def do_advisory():
            self.store.set_state("advisories", self._advisories)
            self.store.set_state("by_package_advisories", self._by_package_advisories)
            self.store.set_state("revision/" + advisory_id, self.timeline.revise(advisory, day))
            self._record(day, "advisory", advisory_id)

        self._txn(do_advisory, idemp)
        return advisory

    def get_advisory(self, advisory_id):
        self._load()
        adv = self._advisories.get(advisory_id)
        if adv is None:
            raise DomainError(404, "not_found", "advisory not found")
        return adv

    def active_advisory(self, advisory_id):
        adv = self.get_advisory(advisory_id)
        if adv["withdrawn_day"] is not None:
            raise DomainError(409, "withdrawn", "advisory withdrawn")
        return adv

    def revise_advisory(self, advisory_id, day, updates=None):
        adv = self.active_advisory(advisory_id)
        withdrawn = updates is None

        def revise():
            if withdrawn:
                adv["withdrawn_day"] = day
            else:
                adv.update(updates, amended_day=day)
            rows = self.timeline.revise(adv, day, withdrawn)
            self.store.set_state("revision/" + advisory_id, rows)
            self.store.set_state("advisories", self._advisories)
            self._record(day, "withdrawal" if withdrawn else "amendment", advisory_id)

        self._txn(revise)
        return adv

    def exploit_advisory(self, advisory_id, day, idemp=None, *, since=None):
        adv = self.active_advisory(advisory_id)
        since = day if since is None else since
        if since < adv["published_day"]:
            raise DomainError(409, "before_publication", "exploitation before publication")
        if adv.get("exploited_day") is not None:
            raise DomainError(409, "already_exploited", "already exploited")

        def do_exploit():
            adv["exploited_day"] = since
            seq = self.timeline.next_seq
            self.timeline.flags[advisory_id] = seq
            self.store.set_state("flag/" + advisory_id, seq)
            self.store.set_state("advisories", self._advisories)
            self._record(day, "exploited", advisory_id)

        self._txn(do_exploit, idemp)
        return adv

    def scan_deployment(self, deployment_id, day, packages, idemp=None):
        self._load()
        self.check_stale(day, scan=True)
        if not isinstance(packages, list):
            raise DomainError(422, "validation_failed", "packages must be a list")
        seen = set()
        for p in packages:
            pkg_name = p.get("package")
            pkg_ver = p.get("version")
            if not isinstance(pkg_name, str) or not PACKAGE_NAME_RE.fullmatch(pkg_name):
                raise DomainError(422, "validation_failed", "invalid package name")
            ecosystem = p.get("ecosystem", "plain")
            if not valid_version(pkg_ver, ecosystem):
                raise DomainError(422, "validation_failed", "invalid version")
            key = identity(ecosystem, pkg_name)
            if key in seen:
                raise DomainError(422, "validation_failed", "duplicate package")
            seen.add(key)
            if self.released(key, pkg_ver) is None:
                raise DomainError(409, "unknown_release", f"unknown release {pkg_name} {pkg_ver}")

        running = {identity(p.get("ecosystem", "plain"), p["package"]): p["version"] for p in packages}

        def do_scan():
            scans = self.timeline.scan(deployment_id, day, running)
            self.store.set_state("scan/" + deployment_id, scans)
            self._record(day, "scan", deployment_id)

        self._txn(do_scan, idemp)
        return self.get_deployment(deployment_id)

    def check_stale(self, day, scan=False):
        maximum = self.max_day()
        minimum = max(self._floor, maximum - 14) if scan else maximum
        if day < minimum:
            raise DomainError(409, "stale_time", f"day {day} is before max accepted day {maximum}")

    def accept(self, deployment, advisory, day, until, team=None):
        dep = self._deployments.get(deployment)
        if dep is None or (team is not None and dep["team_id"] != team):
            raise DomainError(404, "not_found", "deployment not found")
        adv = self._advisories.get(advisory)
        if adv is not None and adv["withdrawn_day"] is None:
            version = self._current_packages(deployment).get(identity(adv["ecosystem"], adv["package"]))
            if version is not None and inside(version, adv["ranges"], adv["ecosystem"]):
                key = f"{deployment}/{advisory}"

                def record():
                    rows = self.timeline.acceptances.setdefault(key, [])
                    rows.append((day, self.timeline.next_seq, until))
                    self.store.set_state("acceptance/" + key, rows)
                    self._record(day, "acceptance", key)

                self._txn(record)
                return {"deployment_id": deployment, "advisory_id": advisory, "from": day, "until": until}
        raise DomainError(409, "not_exposed", "deployment is not exposed to advisory")

    def change_deployment(self, deployment_id, day, criticality=None, windows=None, idemp=None):
        self._load()
        dep = self._deployments.get(deployment_id)
        if dep is None:
            raise DomainError(404, "not_found", "deployment not found")

        if criticality is not None:
            if not isinstance(criticality, int) or isinstance(criticality, bool) or criticality < 1 or criticality > 5:
                raise DomainError(422, "validation_failed", "criticality must be int 1..5")
            dep["criticality"] = criticality
        if windows is not None:
            if not isinstance(windows, list) or len(windows) == 0:
                raise DomainError(422, "validation_failed", "windows must be non-empty list")
            if len(set(windows)) != len(windows):
                raise DomainError(422, "validation_failed", "windows must be distinct")
            for w in windows:
                if not isinstance(w, int) or isinstance(w, bool) or w < 0 or w > 6:
                    raise DomainError(422, "validation_failed", "window must be int 0..6")
            dep["windows"] = list(windows)

        settings = self._settings.get(deployment_id, [(0, dep["criticality"], dep["windows"])])
        settings.append((day, dep["criticality"], dep["windows"]))
        self._settings[deployment_id] = settings

        def do_change():
            self.store.set_state("deployments", self._deployments)
            self.store.set_state("settings", self._settings)
            self._record(day, "change", deployment_id)

        self._txn(do_change, idemp)
        return self.get_deployment(deployment_id)

    def exposure_groups(self, day, cut, deployments):
        active = self.timeline.exposure_state(day)
        for dep in deployments:
            _, running, changes = self.timeline.view(dep, day, cut)
            rows = self.timeline.exposures(dep, day, cut, running, changes, self._by_package_advisories,
                                           self._advisories, active)
            yield dep, running, rows

    def exposure_snapshot(self, day, deployments=None):
        self._load()
        for _, _, rows in self.exposure_groups(day, self.timeline.cutoff(None),
                                                self._deployments if deployments is None else deployments):
            yield from rows

    @staticmethod
    def exposure_record(e):
        return {"deployment_id": e.deployment_id, "advisory_id": e.advisory_id,
                **package_fields(e.package), "version": e.version, "opened_day": e.opened_day,
                "fix_by": e.fix_by, "accepted_until": e.accepted_until}

    def get_exposures(self, deployment_id=None, limit=100, after=None, ecosystem=None, team=None,
                      as_of=None, known=None):
        self._load()
        day = self._max_day if as_of is None else as_of
        cut = self.timeline.cutoff(known)
        after_dep, after_aid = after.split("/", 1) if after else ("", "")
        deployments = [dep for dep in ([deployment_id] if deployment_id is not None else sorted(self._deployments))
                       if dep >= after_dep and (team is None or self._deployments[dep]["team_id"] == team)]
        result = []
        for dep, running, rows in self.exposure_groups(day, cut, deployments):
            graph = None
            for e in sorted(rows, key=lambda e: e.advisory_id):
                if dep == after_dep and e.advisory_id <= after_aid:
                    continue
                if ecosystem is not None and self._advisories[e.advisory_id]["ecosystem"] != ecosystem:
                    continue
                if len(result) == limit:
                    return result, True
                if graph is None:
                    graph = self.attribution(running)
                result.append({**self.exposure_record(e), "exploited": e.exploited, "overdue": e.overdue(day),
                               "via": self.via(graph, e.package)})
        return result, False

    def get_summary(self, as_of=None, known=None):
        self._load()
        day = self._max_day if as_of is None else as_of
        open_exposures = overdue = exploited_open = risk = 0
        for dep, _, rows in self.exposure_groups(day, self.timeline.cutoff(known), self._deployments):
            crit = self._criticality_at(dep, day)
            for e in rows:
                open_exposures += 1
                late = e.overdue(day)
                overdue += late
                exploited_open += e.exploited
                if e.accepted_until is None:
                    risk += crit * e.severity * (10 if e.exploited else 1) * (5 if late else 1)
        return {"day": day, "open_exposures": open_exposures, "overdue": overdue,
                "exploited_open": exploited_open, "risk": risk}

    def add_token(self, team_id_or_role, new_token, day, kind="team", idemp=None):
        self._load()
        if kind in ("feed", "scanner"):
            if not isinstance(team_id_or_role, bool) or not team_id_or_role:
                raise DomainError(422, "validation_failed", "feed/scanner must be true")
            token_key = kind
            old_token = self._tokens[token_key] if isinstance(self._tokens[token_key], str) else self._tokens[token_key].get("token")
            if not old_token:
                raise DomainError(422, "validation_failed", "invalid")
            if self.store.is_token_ever_held(new_token):
                raise DomainError(409, "token_taken", "token already held")
            self._token_history[old_token] = {"kind": kind, "replaced_by": new_token}
            self.store.add_token_history(new_token, kind)
            new_info = {"token": new_token}
        elif kind == "team":
            if not isinstance(team_id_or_role, str):
                raise DomainError(422, "validation_failed", "team_id must be string")
            team_id = team_id_or_role
            if team_id not in {t.split(":", 1)[1] for t in self._tokens if t.startswith("team:")}:
                raise DomainError(404, "not_found", "unknown team")
            token_key = f"team:{team_id}"
            old_token = self._tokens[token_key].get("token")
            if self.store.is_token_ever_held(new_token):
                raise DomainError(409, "token_taken", "token already held")
            self._token_history[old_token] = {"kind": "team", "team_id": team_id, "replaced_by": new_token}
            self.store.add_token_history(new_token, "team", team_id)
            new_info = {"token": new_token, "team_id": team_id}
        else:
            raise DomainError(422, "validation_failed", "unknown kind")

        self._tokens[token_key] = new_info
        self._token_history[new_token] = {"kind": kind, "team_id": new_info.get("team_id")}

        def do_token():
            self.store.set_state("tokens", self._tokens)
            self.store.set_state("token_history", self._token_history)
            self._record(day, "token", token_key)

        self._txn(do_token, idemp)

        if kind in ("feed", "scanner"):
            return {kind: True, "day": day}
        else:
            return {"team_id": team_id_or_role, "day": day}

    def add_plan(self, day, slots, idemp=None):
        from app.planner import make_plan
        self._load()

        existing = self._plans.get(str(day))
        if existing is not None:
            raise DomainError(409, "already_planned", "plan already exists for this day")

        plan = make_plan(self, day, slots)
        self._plans[str(day)] = plan

        def do_plan():
            self.store.set_state("plans", self._plans)
            self._record(day, "plan")

        self._txn(do_plan, idemp)
        return plan

    def get_token_info(self, new_token, day, kind):
        if kind in ("feed", "scanner"):
            return {kind: True, "day": day}
        return {"team_id": new_token["team_id"] if isinstance(new_token, dict) else None, "day": day}

    def export_state(self):
        from app.export import export_state
        return export_state(self)

    def import_state(self, data):
        from app.export import import_state
        import_state(self, data)
