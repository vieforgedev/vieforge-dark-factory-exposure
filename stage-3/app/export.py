import hashlib
import json
from app.store import EXPORT_VERSION
from app.versions import ECOSYSTEMS, parse_version, valid_id, valid_name, valid_range, valid_version


def export_state(domain):
    return domain.export_state()


def import_state(domain, data):
    domain.import_state(data)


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


def validate_document(data, old):
    common = {"_version", "max_day", "tokens", "token_history", "deployments", "settings",
              "releases", "advisories", "by_package_advisories", "scans", "exposures", "plans", "idempotency"}
    expected = common if old else common | {"_checksum", "yanks", "freezes"}
    if not old and "history" in data:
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
        prior = 0
        for i, (day, seq, packages) in enumerate(scans):
            check(number(day, prior, last) and seq == i and isinstance(packages, dict))
            for key, version in packages.items():
                eco, versions = release_keys[key]
                check(parse_version(version, eco) in versions)
            prior = day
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
