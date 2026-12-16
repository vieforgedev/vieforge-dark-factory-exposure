from app.domain import DomainError, identity
from app.versions import ECOSYSTEMS, valid_id, valid_name, valid_range, valid_version


def require(condition, message):
    if not condition:
        raise DomainError(422, "validation_failed", message)


def integer(value, lo, hi=None):
    return type(value) is int and value >= lo and (hi is None or value <= hi)


def fields(body, required, optional=()):
    require(isinstance(body, dict), "object body required")
    for name in body:
        require(name in required or name in optional, f"unknown field '{name}'")
    require(all(name in body for name in required), "missing required field")


def package(body, version=False):
    eco = body.get("ecosystem", "plain")
    require(eco in ECOSYSTEMS, "invalid ecosystem")
    require(valid_name(body["package"]), "invalid package name")
    if version:
        require(valid_version(body["version"], eco), "invalid version")
    return eco


def windows(value):
    return (isinstance(value, list) and bool(value) and all(integer(w, 0, 6) for w in value)
            and len(set(value)) == len(value))


def reset(handler):
    body = handler._read_body()
    fields(body, {"teams", "deployments", "feed_token", "scanner_token", "ops_token"})
    require(isinstance(body["teams"], list), "invalid teams")
    require(isinstance(body["deployments"], list), "invalid deployments")
    for team in body["teams"]:
        fields(team, {"team_id", "token"})
    for deployment in body["deployments"]:
        fields(deployment, {"deployment_id", "team_id", "criticality", "windows"})
        require(valid_id(deployment["team_id"]), "invalid team_id")
        require(windows(deployment["windows"]), "invalid windows")
    handler.domain.reset(body)
    return 204, None


ROLES = {"releases": "feed", "advisories": "feed", "exploited": "feed", "yanks": "feed",
         "scans": "scanner", "changes": "ops", "plans": "ops", "tokens": "ops",
         "amendments": "feed", "withdrawal": "feed"}
ADVISORY_CHANGES = {"amendments", "withdrawal", "exploited"}


def dispatch(handler, path):
    domain = handler.domain
    parts = path.strip("/").split("/")
    if len(parts) == 1 and parts[0] in {"releases", "advisories", "yanks", "freezes", "plans", "tokens", "acceptances"}:
        action, target = parts[0], None
    elif len(parts) == 3 and (parts[0], parts[2]) in {
            ("advisories", "exploited"), ("advisories", "amendments"), ("advisories", "withdrawal"),
            ("deployments", "scans"), ("deployments", "changes")}:
        _, target, action = parts
    else:
        raise DomainError(404, "not_found", "not found")
    caller, team = domain.auth(handler._auth_required())
    if action in ("freezes", "acceptances"):
        allowed = caller == "ops" or team is not None
    else:
        allowed = caller == ROLES[action]
    if not allowed:
        raise DomainError(403, "forbidden", "not allowed")
    if action == "exploited":
        domain.get_advisory(target)
    elif target is not None and action not in ADVISORY_CHANGES and target not in domain._deployments:
        raise DomainError(404, "not_found", "deployment not found")

    body = handler._read_body()
    status, label, run = operation(domain, action, target, team, body)
    key = handler._idempotency_key()
    if handler._handle_idempotency(caller, key, "POST", handler.path, body):
        return None
    try:
        if action in ("amendments", "withdrawal"):
            domain.active_advisory(target)
        domain.check_stale(body["day"], scan=action == "scans")
        response = {label: run()}
    except DomainError as error:
        status = error.status
        response = {"error": {"code": error.code, "message": error.message}}
    handler._store_idempotency(caller, key, "POST", handler.path, body, status, response)
    return status, response


def operation(domain, action, target, team, body):
    schemas = {
        "releases": ({"package", "version"}, {"ecosystem", "requires"}),
        "yanks": ({"package", "version"}, {"ecosystem"}),
        "advisories": ({"advisory_id", "package", "ranges", "severity", "likelihood"}, {"ecosystem"}),
        "exploited": (set(), {"since"}), "scans": ({"packages"}, set()),
        "amendments": (set(), {"ranges", "severity"}), "withdrawal": (set(), set()),
        "acceptances": ({"deployment_id", "advisory_id", "until"}, set()),
        "changes": (set(), {"criticality", "windows"}), "plans": ({"slots"}, set()),
        "freezes": ({"deployment_id", "from", "until"}, set()),
        "tokens": ({"token"}, {"role", "feed", "scanner", "team_id"}),
    }
    required, optional = schemas[action]
    fields(body, required | {"day"}, optional)
    day = body["day"]
    require(integer(day, 0), "day must be a non-negative integer")

    if action in ("releases", "yanks"):
        eco = package(body, version=True)
        name, version = body["package"], body["version"]
        if action == "releases":
            requirements = body.get("requires", [])
            require(isinstance(requirements, list) and len(requirements) <= 10, "invalid requires")
            seen = {name}
            for item in requirements:
                require(isinstance(item, dict) and set(item) == {"package", "range"}, "invalid requirement")
                dependency = item["package"]
                require(valid_name(dependency) and dependency not in seen, "invalid required package")
                require(valid_range(item["range"], eco), "invalid requirement range")
                seen.add(dependency)
            return 201, "release", lambda: domain.add_release(
                name, version, day, ecosystem=eco, requirements=requirements)
        return 200, "yank", lambda: domain.yank(eco, name, version, day)
    if action == "advisories":
        eco = package(body)
        aid, name, ranges, severity, likelihood = (body[k] for k in
            ("advisory_id", "package", "ranges", "severity", "likelihood"))
        require(valid_id(aid), "invalid advisory_id")
        require(isinstance(ranges, list) and 1 <= len(ranges) <= 10, "ranges must be 1..10")
        require(all(valid_range(row, eco) for row in ranges), "invalid range")
        require(integer(severity, 0, 100), "severity must be int 0..100")
        require(integer(likelihood, 0, 1000), "likelihood must be int 0..1000")
        return 201, "advisory", lambda: domain.add_advisory(aid, name, ranges, severity, likelihood, day, ecosystem=eco)
    if action == "exploited":
        since = body.get("since", day)
        require(integer(since, 0, day), "invalid since")
        return 200, "advisory", lambda: domain.exploit_advisory(target, day, since=since)
    if action == "amendments":
        updates = {key: value for key, value in body.items() if key != "day"}
        require(bool(updates), "at least one of ranges or severity required")
        if "ranges" in updates:
            ranges = updates["ranges"]
            adv = domain._advisories.get(target)
            ecosystems = (adv["ecosystem"],) if adv else ECOSYSTEMS
            require(isinstance(ranges, list) and 1 <= len(ranges) <= 10, "ranges must be 1..10")
            require(any(all(valid_range(row, eco) for row in ranges) for eco in ecosystems), "invalid range")
        require("severity" not in updates or integer(updates["severity"], 0, 100), "severity must be int 0..100")
        return 200, "advisory", lambda: domain.revise_advisory(target, day, updates)
    if action == "withdrawal":
        return 200, "advisory", lambda: domain.revise_advisory(target, day)
    if action == "acceptances":
        dep, aid, until = (body[key] for key in ("deployment_id", "advisory_id", "until"))
        require(valid_id(dep), "invalid deployment_id")
        require(valid_id(aid), "invalid advisory_id")
        require(integer(until, day), "invalid until")
        return 201, "acceptance", lambda: domain.accept(dep, aid, day, until, team)
    if action == "scans":
        packages = body["packages"]
        require(isinstance(packages, list), "packages must be a list")
        seen = set()
        for row in packages:
            fields(row, {"package", "version"}, {"ecosystem"})
            key = identity(package(row, version=True), row["package"])
            require(key not in seen, "duplicate package")
            seen.add(key)
        return 200, "deployment", lambda: domain.scan_deployment(target, day, packages)
    if action == "changes":
        require("criticality" in body or "windows" in body, "at least one of criticality or windows required")
        require("criticality" not in body or integer(body["criticality"], 1, 5), "invalid criticality")
        require("windows" not in body or windows(body["windows"]), "invalid windows")
        return 200, "deployment", lambda: domain.change_deployment(target, day, body.get("criticality"), body.get("windows"))
    if action == "plans":
        require(integer(body["slots"], 0, 1000), "slots must be int 0..1000")
        return 201, "plan", lambda: domain.add_plan(day, body["slots"])
    if action == "freezes":
        deployment, start, until = (body[k] for k in ("deployment_id", "from", "until"))
        require(valid_id(deployment), "invalid deployment_id")
        require(integer(start, day) and integer(until, start), "invalid freeze interval")

        def freeze():
            dep = domain._deployments.get(deployment)
            if dep is None or (team is not None and dep["team_id"] != team):
                raise DomainError(404, "not_found", "deployment not found")
            return domain.freeze(deployment, start, until, day)

        return 201, "freeze", freeze

    token = body["token"]
    require(isinstance(token, str) and bool(token), "token is required")
    selectors = set(body) - {"token", "day"}
    require(len(selectors) == 1, "exactly one of team_id, feed, scanner, or role required")
    selector = selectors.pop()
    value = body[selector]
    if selector == "team_id":
        require(valid_id(value), "invalid team_id")
        kind = "team"
    elif selector == "role":
        require(value in ("feed", "scanner"), "invalid role")
        kind, value = value, True
    else:
        require(value is True, f"{selector} must be true")
        kind = selector
    return 200, "token", lambda: domain.add_token(value, token, day, kind=kind)
