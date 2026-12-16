import json
import hashlib
from app.versions import (
    parse_version, valid_version, valid_range, inside, outside_all_ranges,
    version_older, fix_by, BANDS, ID_RE, PACKAGE_NAME_RE,
)
from app.store import EXPORT_VERSION
from app.export import checksum, validate_document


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


class Exposure:
    __slots__ = (
        "deployment_id", "advisory_id", "package", "version",
        "opened_day", "fix_by", "exploited", "overdue",
    )

    def __init__(self, deployment_id, advisory_id, package, version, opened_day, fix_by_day):
        self.deployment_id = deployment_id
        self.advisory_id = advisory_id
        self.package = package
        self.version = version
        self.opened_day = opened_day
        self.fix_by = fix_by_day
        self.exploited = False
        self.overdue = False

    def to_dict(self, max_day):
        return {
            "deployment_id": self.deployment_id,
            "advisory_id": self.advisory_id,
            **package_fields(self.package),
            "version": self.version,
            "opened_day": self.opened_day,
            "fix_by": self.fix_by,
            "exploited": self.exploited,
            "overdue": max_day > self.fix_by,
        }

    def to_export(self):
        return {
            "deployment_id": self.deployment_id,
            "advisory_id": self.advisory_id,
            **package_fields(self.package),
            "version": self.version,
            "opened_day": self.opened_day,
            "fix_by": self.fix_by,
        }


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
        self._scans = None
        self._exposures = None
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
        self._history = self.store.state_with_prefix("history/")
        self._advisories = self.store.get_state("advisories") or {}
        self._deployments = self.store.get_state("deployments") or {}
        self._settings = self.store.get_state("settings") or {}
        self._scans = self.store.state_with_prefix("scan/")
        self._exposures = self.store.state_with_prefix("exposure/")
        self._plans = self.store.get_state("plans") or {}
        self._by_package_advisories = self.store.get_state("by_package_advisories") or {}
        self._yanks = self.store.get_state("yanks") or {}
        self._freezes = self.store.get_state("freezes") or {}
        for key, row in self._exposures.items():
            exp = Exposure(row["deployment_id"], row["advisory_id"],
                           identity(row.get("ecosystem", "plain"), row["package"]),
                           row["version"], row["opened_day"], row["fix_by"])
            exp.exploited = self._advisories[exp.advisory_id]["exploited_day"] is not None
            self._exposures[key] = exp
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

    def _set_max_day(self, day):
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
            self.store.set_state("scans", {})
            self.store.set_state("exposures", {})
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
        self._history = {}
        self._advisories = {}
        self._deployments = new_deployments
        self._settings = new_settings
        self._scans = {}
        self._exposures = {}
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
        scans = self._scans.get(deployment_id, [])
        if as_of is not None:
            scans = [scan for scan in scans if scan[0] <= as_of]
        if not scans:
            return {}
        latest = scans[-1]
        return dict(latest[2])

    def get_deployment(self, deployment_id, as_of=None):
        self._load()
        dep = self._deployments.get(deployment_id)
        if dep is None:
            return None
        day = self._max_day if as_of is None else as_of
        packages = self._current_packages(deployment_id, as_of)
        scans = self._scans.get(deployment_id, [])
        last_scan_day = max((s[0] for s in scans if s[0] <= day), default=None)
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
            self._set_max_day(day)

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
        self._set_max_day(day)
        return {"ecosystem": ecosystem, "package": package, "version": released, "day": day}

    def freeze(self, deployment_id, start, until, day):
        record = {"deployment_id": deployment_id, "from": start, "until": until, "day": day}
        self._freezes.setdefault(deployment_id, []).append(record)
        self.store.set_state("freezes", self._freezes)
        self._set_max_day(day)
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
        }
        self._advisories[advisory_id] = advisory
        package = identity(ecosystem, package)
        self._by_package_advisories.setdefault(package, []).append(advisory_id)

        opened = []
        for deployment_id in self._deployments:
            running = self._current_packages(deployment_id)
            if package in running and inside(running[package], ranges, ecosystem):
                exposure_key = f"{deployment_id}/{advisory_id}"
                if exposure_key not in self._exposures:
                    self._exposures[exposure_key] = Exposure(
                        deployment_id=deployment_id,
                        advisory_id=advisory_id,
                        package=package,
                        version=running[package],
                        opened_day=day,
                        fix_by_day=fix_by(day, severity),
                    )
                    opened.append(exposure_key)

        def do_advisory():
            self.store.set_state("advisories", self._advisories)
            self.store.set_state("by_package_advisories", self._by_package_advisories)
            for key in opened:
                self.store.set_state("exposure/" + key, self._exposures[key].to_export())
                self.record_exposure(day, key, self._exposures[key])
            self._set_max_day(day)

        self._txn(do_advisory, idemp)
        return advisory

    def get_advisory(self, advisory_id):
        self._load()
        adv = self._advisories.get(advisory_id)
        if adv is None:
            raise DomainError(404, "not_found", "advisory not found")
        return adv

    def exploit_advisory(self, advisory_id, day, idemp=None):
        self._load()
        adv = self._advisories.get(advisory_id)
        if adv is None:
            raise DomainError(404, "not_found", "advisory not found")
        if adv.get("exploited_day") is not None:
            raise DomainError(409, "already_exploited", "already exploited")
        adv["exploited_day"] = day
        for exp in self._exposures.values():
            if isinstance(exp, Exposure) and exp.advisory_id == advisory_id:
                exp.exploited = True

        def do_exploit():
            self.store.set_state("advisories", self._advisories)
            self._set_max_day(day)

        self._txn(do_exploit, idemp)
        return adv

    def scan_deployment(self, deployment_id, day, packages, idemp=None):
        self._load()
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

        previous = self._current_packages(deployment_id)
        running = {identity(p.get("ecosystem", "plain"), p["package"]): p["version"] for p in packages}
        scans = self._scans.get(deployment_id, [])
        scans.append((day, len(scans), dict(running)))
        self._scans[deployment_id] = scans

        holding = {}
        for pkg, ver in running.items():
            for aid in self._by_package_advisories.get(pkg, []):
                adv = self._advisories[aid]
                if inside(ver, adv["ranges"], adv["ecosystem"]):
                    holding[aid] = (pkg, ver)

        old_exposures = {}
        for pkg in previous:
            for aid in self._by_package_advisories.get(pkg, ()):
                key = f"{deployment_id}/{aid}"
                if key in self._exposures:
                    old_exposures[key] = self._exposures[key]
        for exp_key, exp in list(old_exposures.items()):
            aid = exp.advisory_id
            if aid not in holding:
                del self._exposures[exp_key]
            elif isinstance(exp, Exposure):
                exp.version = holding[aid][1]

        for aid, (pkg, ver) in holding.items():
            exp_key = f"{deployment_id}/{aid}"
            if exp_key not in self._exposures:
                self._exposures[exp_key] = Exposure(
                    deployment_id=deployment_id,
                    advisory_id=aid,
                    package=pkg,
                    version=ver,
                    opened_day=day,
                    fix_by_day=fix_by(day, self._advisories[aid]["severity"]),
                )
                if self._advisories[aid].get("exploited_day") is not None:
                    self._exposures[exp_key].exploited = True

        def do_scan():
            self.store.set_state("scan/" + deployment_id, scans)
            for key in old_exposures:
                if key not in self._exposures:
                    self.store.delete_state("exposure/" + key)
                    self.record_exposure(day, key, None)
            for aid in holding:
                key = f"{deployment_id}/{aid}"
                exp = self._exposures[key]
                if key not in old_exposures or previous.get(exp.package) != exp.version:
                    self.store.set_state("exposure/" + key, exp.to_export())
                    self.record_exposure(day, key, exp)
            self._set_max_day(day)

        self._txn(do_scan, idemp)
        return self.get_deployment(deployment_id)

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
            self._set_max_day(day)

        self._txn(do_change, idemp)
        return self.get_deployment(deployment_id)

    def record_exposure(self, day, key, exposure):
        key = f"{day}/{key}"
        row = exposure.to_export() if exposure else None
        self.store.set_state("history/" + key, row)
        self._history[key] = row

    def exposure_snapshot(self, day):
        if day is None or day == self._max_day:
            return self._exposures
        latest = {}
        for event, row in self._history.items():
            event_day, key = event.split("/", 1)
            event_day = int(event_day)
            if event_day <= day and (key not in latest or latest[key][0] < event_day):
                latest[key] = event_day, row
        snapshot = {}
        for key, (_, row) in latest.items():
            if row is not None:
                exp = Exposure(row["deployment_id"], row["advisory_id"],
                               identity(row["ecosystem"], row["package"]), row["version"],
                               row["opened_day"], row["fix_by"])
                exploited = self._advisories[exp.advisory_id]["exploited_day"]
                exp.exploited = exploited is not None and exploited <= day
                snapshot[key] = exp
        return snapshot

    def get_exposures(self, deployment_id=None, limit=100, after=None, ecosystem=None, team=None, as_of=None):
        self._load()
        all_exp = []
        for key, exp in self.exposure_snapshot(as_of).items():
            if isinstance(exp, dict):
                exp = Exposure(
                    deployment_id=exp["deployment_id"],
                    advisory_id=exp["advisory_id"],
                    package=exp["package"],
                    version=exp["version"],
                    opened_day=exp["opened_day"],
                    fix_by_day=exp["fix_by"],
                )
                adv = self._advisories.get(exp.advisory_id)
                if adv and adv.get("exploited_day") is not None:
                    exp.exploited = True
                self._exposures[key] = exp
            if isinstance(exp, Exposure):
                if deployment_id is not None and exp.deployment_id != deployment_id:
                    continue
                if ecosystem is not None and package_fields(exp.package)["ecosystem"] != ecosystem:
                    continue
                if team is not None and self._deployments[exp.deployment_id]["team_id"] != team:
                    continue
                all_exp.append(exp)

        all_exp.sort(key=lambda e: (e.deployment_id, e.advisory_id))

        start_idx = 0
        if after:
            parts = after.split("/", 1)
            if len(parts) != 2:
                raise DomainError(422, "validation_failed", "invalid after format")
            dep_id, adv_id = parts
            if not ID_RE.fullmatch(dep_id) or not ID_RE.fullmatch(adv_id):
                raise DomainError(422, "validation_failed", "invalid ids in after")
            start_idx = next((i for i, e in enumerate(all_exp)
                              if (e.deployment_id, e.advisory_id) > (dep_id, adv_id)), len(all_exp))

        page = all_exp[start_idx:start_idx + limit]
        graphs = {}
        result = []
        for e in page:
            if e.deployment_id not in graphs:
                graphs[e.deployment_id] = self.attribution(self._current_packages(e.deployment_id, as_of))
            result.append({**e.to_dict(self._max_day if as_of is None else as_of),
                           "via": self.via(graphs[e.deployment_id], e.package)})
        has_more = (start_idx + limit) < len(all_exp)
        return result, has_more

    def get_summary(self, as_of=None):
        self._load()
        exposures = []
        for key, exp in self.exposure_snapshot(as_of).items():
            if isinstance(exp, dict):
                exp = Exposure(
                    deployment_id=exp["deployment_id"],
                    advisory_id=exp["advisory_id"],
                    package=exp["package"],
                    version=exp["version"],
                    opened_day=exp["opened_day"],
                    fix_by_day=exp["fix_by"],
                )
                adv = self._advisories.get(exp.advisory_id)
                if adv and adv.get("exploited_day") is not None:
                    exp.exploited = True
                self._exposures[key] = exp
            if isinstance(exp, Exposure):
                exposures.append(exp)

        day = self._max_day if as_of is None else as_of
        open_exposures = 0
        overdue = 0
        exploited_open = 0
        risk = 0
        for e in exposures:
            open_exposures += 1
            if day > e.fix_by:
                overdue += 1
            if e.exploited:
                exploited_open += 1
            crit = self._criticality_at(e.deployment_id, day)
            adv = self._advisories.get(e.advisory_id, {})
            exploited_day = adv.get("exploited_day")
            w = self._weight(crit, adv.get("severity", 0), exploited_day, day, e.fix_by)
            risk += w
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
            self._set_max_day(day)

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
            self._set_max_day(day)

        self._txn(do_plan, idemp)
        return plan

    def get_token_info(self, new_token, day, kind):
        if kind in ("feed", "scanner"):
            return {kind: True, "day": day}
        return {"team_id": new_token["team_id"] if isinstance(new_token, dict) else None, "day": day}

    def export_state(self):
        self._load()
        releases_list = {}
        for pkg, versions in self._releases.items():
            releases_list[pkg] = list(versions)
        exposures_list = []
        for key, exp in self._exposures.items():
            if isinstance(exp, Exposure):
                exposures_list.append(exp.to_export())
            else:
                exposures_list.append(exp)
        idempotency = []
        for row in self.store.all_idempotency():
            idempotency.append({
                "caller": row[0], "idempotency_key": row[1],
                "method": row[2], "path": row[3], "body_hash": row[4],
                "status": row[5], "response_body": row[6],
            })
        token_history = dict(self._token_history)
        result = {
            "_version": EXPORT_VERSION,
            "max_day": self._max_day,
            "tokens": self._tokens,
            "token_history": token_history,
            "deployments": self._deployments,
            "settings": self._settings,
            "releases": releases_list,
            "requirements": self._requirements,
            "history": self._history,
            "min_as_of": self._min_as_of,
            "advisories": self._advisories,
            "by_package_advisories": self._by_package_advisories,
            "scans": self._scans,
            "exposures": exposures_list,
            "plans": self._plans,
            "yanks": self._yanks,
            "freezes": self._freezes,
            "idempotency": idempotency,
        }
        return {**result, "_checksum": checksum(result)}

    def import_state(self, data):
        if not isinstance(data, dict):
            raise DomainError(422, "validation_failed", "invalid import format")
        old = data.get("_version") == "exposure-stage-1-1"
        native = not old and "history" in data
        if not old and data.get("_version") != EXPORT_VERSION:
            raise DomainError(422, "validation_failed", "unknown or incompatible format")
        try:
            validate_document(data, old)
        except (KeyError, TypeError, ValueError, AttributeError):
            raise DomainError(422, "validation_failed", "invalid import document") from None
        required = ["max_day", "tokens", "token_history", "deployments", "settings",
                     "releases", "advisories", "by_package_advisories", "scans",
                     "exposures", "plans", "idempotency"]
        for key in required:
            if key not in data:
                raise DomainError(422, "validation_failed", f"missing key: {key}")

        max_day = data["max_day"]
        tokens = data["tokens"]
        token_history = data["token_history"]
        deployments = data["deployments"]
        settings = data["settings"]
        releases = data["releases"]
        advisories = data["advisories"]
        by_package_advisories = data["by_package_advisories"]
        scans = data["scans"]
        exposures = data["exposures"]
        plans = data["plans"]
        idempotency = data["idempotency"]
        if old:
            for advisory in advisories.values():
                advisory["ecosystem"] = "plain"
            for row in exposures:
                row["ecosystem"] = "plain"
            for plan in plans.values():
                for upgrade in plan["upgrades"]:
                    upgrade["ecosystem"] = "plain"

        if not isinstance(max_day, int) or isinstance(max_day, bool) or max_day < 0:
            raise DomainError(422, "validation_failed", "invalid max_day")

        def do_import():
            self.store.clear_all()
            self.store.set_state("min_as_of", data["min_as_of"] if native else max_day)
            self.store.set_state("requirements", data["requirements"] if native else {})
            history = data["history"] if native else {
                f"{max_day}/{row['deployment_id']}/{row['advisory_id']}": row for row in exposures
            }
            for key, row in history.items():
                self.store.set_state("history/" + key, row)
            self.store.set_state("max_day", max_day)
            self.store.set_state("tokens", tokens)
            self.store.set_state("token_history", token_history)
            self.store.set_state("deployments", deployments)
            self.store.set_state("settings", settings)
            self.store.set_state("releases", releases)
            self.store.set_state("advisories", advisories)
            self.store.set_state("by_package_advisories", by_package_advisories)
            for deployment, history in scans.items():
                self.store.set_state("scan/" + deployment, history)
            for row in exposures:
                self.store.set_state(f"exposure/{row['deployment_id']}/{row['advisory_id']}", row)
            self.store.set_state("plans", plans)
            self.store.set_state("yanks", data.get("yanks", {}))
            self.store.set_state("freezes", data.get("freezes", {}))
            for tok, info in token_history.items():
                kind = info.get("kind", "")
                team_id = info.get("team_id")
                self.store.add_token_history(str(tok), str(kind), team_id)
            for role, info in tokens.items():
                token = info["token"] if isinstance(info, dict) else info
                self.store.add_token_history(token, role, info.get("team_id") if isinstance(info, dict) else None)
            for row in idempotency:
                self.store.idempotency_store(
                    row["caller"], row["idempotency_key"],
                    row["method"], row["path"], row["body_hash"],
                    row["status"], row["response_body"],
                )

        self.store.transactional(do_import)
        self._loaded = False
        self._load()
