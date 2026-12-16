import hashlib
import json
from copy import deepcopy

from app.store import EXPORT_VERSION
from app.versions import ECOSYSTEMS, fix_by, parse_version, valid_id, valid_name, valid_range, valid_version

STATE = ("max_day", "tokens", "token_history", "deployments", "settings", "releases",
         "requirements", "min_as_of", "floor", "advisories", "by_package_advisories", "plans", "yanks", "freezes")
IDEMPOTENCY = ("caller", "idempotency_key", "method", "path", "body_hash", "status", "response_body")
PROJECTIONS = {"scans": "scan", "revisions": "revision", "flags": "flag", "acceptances": "acceptance"}


def export_state(domain):
    domain._load()
    timeline = domain.timeline
    result = {key: getattr(domain, "_" + key) for key in STATE}
    result.update(_version=EXPORT_VERSION, events=timeline.events,
                  scans={dep: index.scans for dep, index in timeline.scans.items()},
                  revisions=timeline.revisions, flags=timeline.flags, acceptances=timeline.acceptances,
                  exposures=[domain.exposure_record(e) for e in domain.exposure_snapshot(domain.max_day())],
                  idempotency=[dict(zip(IDEMPOTENCY, row)) for row in domain.store.all_idempotency()])
    return {**result, "_checksum": checksum(result)}


def import_state(domain, data):
    from app.domain import DomainError

    if not isinstance(data, dict):
        raise DomainError(422, "validation_failed", "invalid import format")
    version = data.get("_version")
    if version not in ("exposure-stage-1-1", "exposure-stage-2-1", EXPORT_VERSION):
        raise DomainError(422, "validation_failed", "unknown or incompatible format")
    old = version == "exposure-stage-1-1"
    native = version == EXPORT_VERSION
    try:
        validate_document(data, old, native)
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        raise DomainError(422, "validation_failed", "invalid import document") from None
    if not native:
        data = migrate(data)

    def restore():
        store = domain.store
        store.clear_all()
        for key in STATE:
            store.set_state(key, data[key])
        for name, prefix in PROJECTIONS.items():
            for key, rows in data[name].items():
                store.set_state(f"{prefix}/{key}", rows)
        for event in data["events"]:
            store.append_event(*event)
        for token, info in data["token_history"].items():
            store.add_token_history(token, info["kind"], info.get("team_id"))
        for role, info in data["tokens"].items():
            token = info["token"] if isinstance(info, dict) else info
            store.add_token_history(token, role, info.get("team_id") if isinstance(info, dict) else None)
        for row in data["idempotency"]:
            store.idempotency_store(*(row[key] for key in IDEMPOTENCY))

    domain.store.transactional(restore)
    domain._loaded = False
    domain._load()


def migrate(document):
    data = deepcopy(document)
    floor = data["max_day"]
    data.update(floor=floor, flags={}, revisions={}, acceptances={}, events=[])
    data.setdefault("min_as_of", floor)
    for key in ("requirements", "yanks", "freezes"):
        data.setdefault(key, {})
    # Imported requests precede all Stage 4 writes. Publications can be placed
    # before same-day legacy scans: with no revisions this preserves all end-of-day intervals.
    earliest = -1 - max(map(len, data["scans"].values()), default=0)
    for dep, rows in data["scans"].items():
        data["scans"][dep] = [(day, i - len(rows), packages) for i, (day, _, packages) in enumerate(rows)]
    for aid, adv in data["advisories"].items():
        adv.setdefault("ecosystem", "plain")
        adv.update(amended_day=None, withdrawn_day=None)
        data["revisions"][aid] = [(adv["published_day"], earliest, adv["ranges"], adv["severity"])]
        if adv["exploited_day"] is not None:
            data["flags"][aid] = 0
    for plan in data["plans"].values():
        for upgrade in plan["upgrades"]:
            upgrade.setdefault("ecosystem", "plain")
    return data


def checksum(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def check(condition):
    if not condition:
        raise ValueError("invalid state")


def number(value, lo=0, hi=None):
    return type(value) is int and value >= lo and (hi is None or value <= hi)


def settings(criticality, windows):
    return (number(criticality, 1, 5) and isinstance(windows, list) and bool(windows)
            and all(number(w, 0, 6) for w in windows) and len(set(windows)) == len(windows))


def validate_document(data, old, native=False):
    common = {"_version", "max_day", "tokens", "token_history", "deployments", "settings",
              "releases", "advisories", "by_package_advisories", "scans", "exposures", "plans", "idempotency"}
    expected = common if old else common | {"_checksum", "yanks", "freezes"}
    if native:
        expected |= {"requirements", "min_as_of", "floor", "events", *PROJECTIONS}
        check(number(data["min_as_of"], 0, data["floor"]) and number(data["floor"], 0, data["max_day"]))
    elif not old and "history" in data:
        expected |= {"requirements", "history", "min_as_of"}
        check(number(data["min_as_of"], 0, data["max_day"]))
        check(isinstance(data["history"], dict) and isinstance(data["requirements"], dict))
    check(set(data) == expected)
    if not old:
        check(data["_checksum"] == checksum({k: v for k, v in data.items() if k != "_checksum"}))
    for name in ("tokens", "token_history", "deployments", "settings", "releases", "advisories",
                 "by_package_advisories", "scans", "plans"):
        check(isinstance(data[name], dict))
    for name in ("exposures", "idempotency"):
        check(isinstance(data[name], list))
    last = data["max_day"]
    check(number(last))
    tokens = data["tokens"]
    if tokens:
        check({"feed", "scanner", "ops"} <= tokens.keys())
    current = set()
    for role, info in tokens.items():
        if role.startswith("team:"):
            check(valid_id(role[5:]) and isinstance(info, dict) and info["team_id"] == role[5:])
        else:
            check(role in ("feed", "scanner", "ops"))
        token = info["token"] if isinstance(info, dict) else info
        check(isinstance(token, str) and bool(token) and token not in current)
        current.add(token)
    for token, row in data["token_history"].items():
        check(bool(token) and isinstance(row["kind"], str))
        check(row.get("replaced_by") is None or isinstance(row["replaced_by"], str))

    deployments = data["deployments"]
    check(data["settings"].keys() == deployments.keys())
    for dep, row in deployments.items():
        check(valid_id(dep) and row["deployment_id"] == dep and f"team:{row['team_id']}" in tokens)
        check(settings(row["criticality"], row["windows"]))
        history = data["settings"][dep]
        check(isinstance(history, list) and bool(history) and history[0][0] == 0)
        prior = 0
        for day, crit, windows in history:
            check(number(day, prior, last) and settings(crit, windows))
            prior = day

    release_keys = {}
    for key, versions in data["releases"].items():
        eco, sep, name = key.partition(":")
        if not sep:
            eco, name = "plain", key
        check((not sep or not old and eco != "plain") and eco in ECOSYSTEMS)
        check(valid_name(name) and isinstance(versions, list) and bool(versions))
        parsed = {parse_version(v, eco) for v in versions}
        check(len(parsed) == len(versions))
        release_keys[key] = eco, parsed
    for key, versions in data.get("requirements", {}).items():
        eco, _ = release_keys[key]
        name = key.split(":", 1)[-1]
        for version, rows in versions.items():
            check(version in data["releases"][key] and isinstance(rows, list) and len(rows) <= 10)
            seen = {name}
            for row in rows:
                check(set(row) == {"package", "range"})
                check(valid_name(row["package"]) and row["package"] not in seen and valid_range(row["range"], eco))
                seen.add(row["package"])
    by_package = {}
    for aid, advisory in data["advisories"].items():
        check(valid_id(aid) and advisory["advisory_id"] == aid and valid_name(advisory["package"]))
        eco = "plain" if old else advisory["ecosystem"]
        check(eco in ECOSYSTEMS)
        ranges = advisory["ranges"]
        check(isinstance(ranges, list) and 1 <= len(ranges) <= 10 and all(valid_range(r, eco) for r in ranges))
        check(number(advisory["severity"], 0, 100) and number(advisory["likelihood"], 0, 1000))
        check(number(advisory["published_day"], 0, last))
        check(advisory["exploited_day"] is None or number(advisory["exploited_day"], advisory["published_day"], last))
        name = advisory["package"] if eco == "plain" else f"{eco}:{advisory['package']}"
        by_package.setdefault(name, set()).add(aid)
    check({key: set(ids) for key, ids in data["by_package_advisories"].items()} == by_package)
    for dep, scans in data["scans"].items():
        check(dep in deployments and isinstance(scans, list))
        prior = (-1, 0)
        for i, (day, seq, packages) in enumerate(scans):
            check(number(day, 0, last) and type(seq) is int and (day, seq) > prior and isinstance(packages, dict))
            check(native or seq == i)
            for key, version in packages.items():
                eco, versions = release_keys[key]
                check(parse_version(version, eco) in versions)
            prior = day, seq
    exposures = set()
    for row in data["exposures"]:
        dep, aid = row["deployment_id"], row["advisory_id"]
        advisory = data["advisories"][aid]
        eco = "plain" if old else row["ecosystem"]
        check(dep in deployments and (dep, aid) not in exposures)
        check(row["package"] == advisory["package"] and eco == advisory.get("ecosystem", "plain"))
        check(valid_version(row["version"], eco))
        check(number(row["opened_day"], 0, last) and number(row["fix_by"], row["opened_day"]))
        exposures.add((dep, aid))
    for key, row in data.get("history", {}).items():
        day, dep, aid = key.split("/")
        check(day == str(int(day)) and number(int(day), data["min_as_of"], last))
        advisory = data["advisories"][aid]
        check(dep in deployments)
        if row is not None:
            eco = advisory["ecosystem"]
            check(row["deployment_id"] == dep and row["advisory_id"] == aid)
            check(row["ecosystem"] == eco and row["package"] == advisory["package"])
            check(valid_version(row["version"], eco) and number(row["opened_day"], 0, int(day)))
            check(number(row["fix_by"], row["opened_day"]))
    for row in data["idempotency"]:
        check(all(isinstance(row[key], str) for key in ("caller", "idempotency_key", "method", "path", "body_hash", "response_body")))
        check(type(row["status"]) is int and 100 <= row["status"] <= 599)
    for key, plan in data["plans"].items():
        check(number(plan["day"], 0, last) and key == str(plan["day"]))
        check(number(plan["slots"], 0, 1000) and isinstance(plan["upgrades"], list))
        for upgrade in plan["upgrades"]:
            eco = "plain" if old else upgrade["ecosystem"]
            name = upgrade["package"] if eco == "plain" else f"{eco}:{upgrade['package']}"
            check(upgrade["deployment_id"] in deployments and name in release_keys)
            check(parse_version(upgrade["version"], eco) in release_keys[name][1])
    if not old:
        for key, yanks in data["yanks"].items():
            check(all(v in data["releases"][key] and number(d, 0, last) for v, d in yanks.items()))
        for dep, freezes in data["freezes"].items():
            check(dep in deployments and isinstance(freezes, list))
            for freeze in freezes:
                check(freeze["deployment_id"] == dep and number(freeze["day"], 0, last))
                check(number(freeze["from"], freeze["day"]) and number(freeze["until"], freeze["from"]))
    if native:
        validate_projections(data)


def validate_projections(data):
    last, floor = data["max_day"], data["floor"]
    pending = {}
    timeline_kinds = {"scan", "advisory", "amendment", "withdrawal", "exploited", "acceptance"}
    check(isinstance(data["events"], list))
    highest = floor
    for i, (seq, day, kind, subject) in enumerate(data["events"], 1):
        check(type(seq) is int and seq == i and number(day, floor, last))
        check(kind in timeline_kinds | {"release", "token", "yank", "change", "freeze", "plan"})
        check(day >= (max(floor, highest - 14) if kind == "scan" else highest))
        if kind in timeline_kinds:
            pending[seq] = day, kind, subject
        highest = max(highest, day)
    check(highest == last)

    def match(seq, day, kind, subject):
        check(type(seq) is int)
        if seq <= 0:
            check(day <= floor and kind in ("scan", "advisory"))
        else:
            check(pending.pop(seq, None) == (day, kind, subject))

    for dep, rows in data["scans"].items():
        for day, seq, _ in rows:
            match(seq, day, "scan", dep)

    check(data["revisions"].keys() == data["advisories"].keys())
    check(data["flags"].keys() == {aid for aid, adv in data["advisories"].items()
                                   if adv["exploited_day"] is not None})
    for aid, rows in data["revisions"].items():
        adv = data["advisories"][aid]
        check(isinstance(rows, list) and bool(rows) and rows[0][0] == adv["published_day"])
        amended_day = withdrawn_day = None
        prior = (-1, 0)
        eco = adv["ecosystem"]
        for i, (day, seq, ranges, severity) in enumerate(rows):
            check(number(day, 0, last) and (day, seq) > prior and number(severity, 0, 100))
            if ranges is None:
                check(i > 0 and i == len(rows) - 1 and severity == rows[i - 1][3])
                withdrawn_day = day
                kind = "withdrawal"
            else:
                check(isinstance(ranges, list) and 1 <= len(ranges) <= 10 and all(valid_range(r, eco) for r in ranges))
                kind = "amendment" if i else "advisory"
                if i:
                    amended_day = day
            match(seq, day, kind, aid)
            prior = day, seq
        current = rows[-2] if withdrawn_day is not None else rows[-1]
        check(adv["ranges"] == current[2] and adv["severity"] == current[3])
        check(adv["amended_day"] is amended_day or type(adv["amended_day"]) is int and adv["amended_day"] == amended_day)
        check(adv["withdrawn_day"] is withdrawn_day or type(adv["withdrawn_day"]) is int and adv["withdrawn_day"] == withdrawn_day)
        if aid in data["flags"]:
            seq = data["flags"][aid]
            check(type(seq) is int and seq >= 0)
            if seq == 0:
                check(adv["exploited_day"] <= floor and rows[0][1] <= 0)
            else:
                day, kind, target = pending.pop(seq)
                check(kind == "exploited" and target == aid and (day, seq) > tuple(rows[0][:2]))
                check(adv["exploited_day"] <= day and (withdrawn_day is None or (day, seq) < tuple(rows[-1][:2])))

    for key, rows in data["acceptances"].items():
        dep, aid = key.split("/")
        check(dep in data["deployments"] and aid in data["advisories"] and isinstance(rows, list) and bool(rows))
        prior = 0
        for day, seq, until in rows:
            check(number(day, 0, last) and number(until, day) and number(seq, prior + 1))
            match(seq, day, "acceptance", key)
            prior = seq
    for row in data["exposures"]:
        check(row["accepted_until"] is None or number(row["accepted_until"], last))
        check(row["fix_by"] == fix_by(row["opened_day"], data["advisories"][row["advisory_id"]]["severity"]))
    check(not pending)
