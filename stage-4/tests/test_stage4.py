import http.client
import json
import os
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from tests.test_stage2 import RESET, client


def bound(fixed):
    return [{"introduced": None, "fixed": fixed}]


def scan(call, day, version=None, dep="a", key=None):
    packages = [] if version is None else [{"package": "p", "version": version}]
    return call(f"/deployments/{dep}/scans", {"day": day, "packages": packages}, "scan", key)


def rows(call, query=""):
    status, data = call("/exposures" + query)
    assert status == 200
    return data["exposures"]


def error(got, status, code, message=None):
    assert got[0] == status
    assert got[1]["error"]["code"] == code
    if message is not None:
        assert got[1] == {"error": {"code": code, "message": message}}


@pytest.fixture
def exposed(client):
    for version in ("1.0.0", "2.0.0", "3.0.0"):
        assert client("/releases", {"day": 0, "package": "p", "version": version}, "feed")[0] == 201
    create = {"day": 1, "package": "p", "advisory_id": "A", "ranges": bound("2.0.0"),
              "severity": 60, "likelihood": 10}
    status, body = client("/advisories", create, "feed")
    assert status == 201 and body["advisory"]["amended_day"] is body["advisory"]["withdrawn_day"] is None
    assert scan(client, 1, "1.0.0")[0] == 200
    return client


def test_moments_late_scans_revisions_and_historical_weights(exposed):
    call = exposed
    assert scan(call, 7, "1.0.0")[0] == 200
    amend = "/advisories/A/amendments"
    assert call(amend, {"day": 10, "ranges": bound("3.0.0"), "severity": 99}, "feed")[0] == 200
    assert scan(call, 11, "2.0.0")[0] == 200
    assert rows(call)[0]["opened_day"] == 1  # no-op scan and covered upgrades preserve the interval
    assert scan(call, 14, "3.0.0")[0] == 200
    assert call("/advisories/A/exploited", {"day": 17, "since": 3}, "feed")[0] == 200
    status, response = scan(call, 3, "2.0.0")
    assert status == 200 and response["deployment"]["last_scan_day"] == 14
    assert response["deployment"]["packages"][0]["version"] == "3.0.0"
    assert call("/deployments/a?as_of=6")[1]["deployment"]["last_scan_day"] == 3
    assert rows(call, "?as_of=6") == []
    old = rows(call, "?as_of=6&known=16")[0]
    assert (old["opened_day"], old["fix_by"], old["exploited"]) == (1, 91, False)
    reopened = rows(call, "?as_of=12")[0]
    assert (reopened["opened_day"], reopened["fix_by"], reopened["exploited"]) == (7, 14, True)
    assert call("/summary?as_of=12")[1] == {
        "day": 12, "open_exposures": 1, "overdue": 0, "exploited_open": 1, "risk": 4950}
    assert call("/summary?as_of=12&known=16")[1]["risk"] == 2475
    error(scan(call, 2), 409, "stale_time")
    assert call("/summary")[1]["day"] == 17


def test_same_day_order_and_withdrawal_replay(exposed):
    call = exposed
    assert call("/advisories/A/amendments", {"day": 3, "ranges": bound("1.0.0")}, "feed")[0] == 200
    assert scan(call, 3, "2.0.0")[0] == 200
    assert call("/advisories/A/amendments", {"day": 3, "ranges": bound("3.0.0")}, "feed")[0] == 200
    assert rows(call)[0]["opened_day"] == 3
    path = "/advisories/A/withdrawal"
    withdrawal = call(path, {"day": 4}, "feed", "withdraw", raw=True)
    assert withdrawal[0] == 200
    assert not rows(call) and rows(call, "?as_of=3")[0]["opened_day"] == 3
    error(call(path, {"day": 5}, "feed"), 409, "withdrawn")
    error(call("/advisories/A/exploited", {"day": 5}, "feed"), 409, "withdrawn")
    error(call("/advisories/A/amendments", {"day": 5, "severity": 20}, "feed"), 409, "withdrawn")
    assert call(path, {"day": 4}, "feed", "withdraw", raw=True) == withdrawal
    advisory = call("/advisories/A")[1]["advisory"]
    assert (advisory["amended_day"], advisory["withdrawn_day"]) == (3, 4)


@pytest.mark.parametrize("suffix,body", [
    ("amendments", {"day": 2}), ("amendments", {"day": 2, "severity": True}),
    ("amendments", {"day": 2, "ranges": []}),
    ("amendments", {"day": 2, "ranges": [{"introduced": None, "fixed": None, "extra": 0}]}),
    ("withdrawal", {"day": 2, "extra": None}),
    ("exploited", {"day": 2, "since": True}), ("exploited", {"day": 2, "since": 3}),
    ("exploited", {"day": 2, "since": None}), ("exploited", {"day": 2, "since": -1}),
])
def test_advisory_validation(exposed, suffix, body):
    error(exposed(f"/advisories/A/{suffix}", body, "team"), 403, "forbidden")
    error(exposed(f"/advisories/A/{suffix}", body, "feed"), 422, "validation_failed")
    assert exposed("/summary")[1]["day"] == 1


def test_since_before_publication_and_duplicate(exposed):
    call = exposed
    path = "/advisories/A/exploited"
    error(call(path, {"day": 9, "since": 0}, "feed"), 409, "before_publication")
    assert call(path, {"day": 3, "since": 1}, "feed")[1]["advisory"]["exploited_day"] == 1
    error(call(path, {"day": 4, "since": 2}, "feed"), 409, "already_exploited")
    assert rows(call, "?as_of=1")[0]["exploited"]
    assert not rows(call, "?as_of=1&known=2")[0]["exploited"]


def test_read_validation_precedence(exposed):
    for path, message in (
        ("/exposures?limit=0&after=bad&as_of=x&known=x", "limit must be 1..500"),
        ("/exposures?after=bad&as_of=x&known=x", "invalid after format"),
        ("/exposures?as_of=x&known=x", "invalid as_of"),
        ("/summary?known=1", "invalid known"), ("/summary?as_of=1&known=0", "invalid known"),
        ("/summary?as_of=0&known=2", "invalid known"), ("/summary?as_of=0&known=+1", "invalid known"),
        ("/summary?as_of=0&known=1&known=1", "invalid known"),
    ):
        error(exposed(path), 422, "validation_failed", message)


def test_acceptance_overlap_expiry_and_rule_four(exposed):
    call = exposed
    body = {"deployment_id": "a", "advisory_id": "A", "day": 2, "until": 10}
    assert call("/acceptances", body, "team")[1] == {
        "acceptance": {"deployment_id": "a", "advisory_id": "A", "from": 2, "until": 10}}
    assert call("/acceptances", {**body, "until": 7})[0] == 201
    assert call("/acceptances", {**body, "until": True})[0] == 422
    error(call("/acceptances", {**body, "deployment_id": "miss"}, "team"), 404, "not_found")
    error(call("/acceptances", {**body, "advisory_id": "miss"}, "team"), 409, "not_exposed")
    assert call("/plans", {"day": 3, "slots": 3})[1]["plan"]["upgrades"] == []
    assert call("/advisories/A/amendments", {"day": 8, "severity": 99}, "feed")[0] == 200
    assert call("/plans", {"day": 10, "slots": 1})[1]["plan"]["upgrades"] == []
    assert call("/summary")[1]["risk"] == 0
    assert rows(call)[0]["accepted_until"] == 10 and not rows(call)[0]["overdue"]
    assert scan(call, 11, "1.0.0")[0] == 200
    assert call("/summary")[1]["risk"] == 2475
    assert rows(call)[0]["accepted_until"] is None and rows(call)[0]["overdue"]


def test_concurrent_acceptance_and_late_scan_roundtrip(exposed):
    call = exposed
    assert scan(call, 15, "1.0.0")[0] == 200
    body = {"deployment_id": "a", "advisory_id": "A", "day": 15, "until": 30}

    def request(i):
        if i % 2:
            return call("/acceptances", body, "team", "same-acceptance", raw=True)
        return scan(call, 2, "2.0.0", key="same-scan")

    with ThreadPoolExecutor(max_workers=50) as pool:
        results = list(pool.map(request, range(50)))
    assert results[::2] == [results[0]] * 25 and results[0][0] == 200
    assert results[1::2] == [results[1]] * 25 and results[1][0] == 201
    assert rows(call)[0]["opened_day"] == 15
    assert rows(call, "?as_of=2") == [] and rows(call, "?as_of=2&known=14")[0]["opened_day"] == 1
    _, state = call("/_test/export")
    assert len(state["acceptances"]["a/A"]) == 1 and len(state["scans"]["a"]) == 3
    assert call("/_test/import", state)[0] == 204
    assert call("/_test/export")[1] == state
    assert rows(call, "?as_of=2&known=14")[0]["opened_day"] == 1


def test_stage3_migration_floors_and_verbatim_replay(client, tmp_path):
    stage3 = Path(__file__).resolve().parents[2] / "stage-3"
    script = '''
import json, sys
from app.api import RequestHandler
from app.domain import Domain
from app.store import Store

d = Domain(Store(sys.argv[1]))
d.reset(json.loads(sys.argv[2]))
d.add_release("p", "1.0.0", 0)
d.scan_deployment("a", 0, [{"package": "p", "version": "1.0.0"}])
h = object.__new__(RequestHandler)
h.domain = d
h.path = "/advisories"
h.headers = {"Authorization": "Bearer feed", "Idempotency-Key": "from-stage-3"}
body = {"day": 1, "advisory_id": "A", "package": "p", "severity": 95, "likelihood": 0,
        "ranges": [{"introduced": None, "fixed": None}]}
h._raw_body = json.dumps(body).encode()
status, result = d.store.transactional(h._post, h.path)
d.change_deployment("a", 20, criticality=3)
print(json.dumps([d.export_state(), body, status, json.dumps(result)]))
'''
    state, request, status, original = json.loads(subprocess.check_output(
        [sys.executable, "-c", script, str(tmp_path / "old.db"), json.dumps(RESET)], cwd=stage3))
    assert client("/_test/import", state)[0] == 204
    assert client("/advisories", request, "feed", "from-stage-3", raw=True) == (status, original.encode())
    assert "amended_day" not in json.loads(original)["advisory"]
    assert client("/advisories/A")[1]["advisory"]["amended_day"] is None
    assert rows(client, "?as_of=1&known=20")[0]["opened_day"] == 1
    error(client("/summary?as_of=1&known=19"), 422, "validation_failed")
    error(scan(client, 19, "1.0.0"), 409, "stale_time")
    assert scan(client, 20, "1.0.0")[0] == 200
    exported = client("/_test/export")[1]
    assert client("/_test/import", exported)[0] == 204
    assert client("/advisories", request, "feed", "from-stage-3", raw=True) == (status, original.encode())


def test_stage4_timeline_and_retries_survive_process_kill(tmp_path):
    stage = Path(__file__).resolve().parents[1]
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]

    def call(path, body=None, token="ops", key=""):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        try:
            conn.request("GET" if body is None else "POST", path, None if body is None else json.dumps(body),
                         {"Authorization": f"Bearer {token}", "Idempotency-Key": key or path})
            reply = conn.getresponse()
            return reply.status, reply.read()
        finally:
            conn.close()

    def start():
        child = subprocess.Popen([sys.executable, "-m", "app.main"], cwd=stage,
                                 env={**os.environ, "PORT": str(port), "EXPOSURE_DATA_DIR": str(tmp_path)})
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and child.poll() is None:
            try:
                if call("/health")[0] == 200:
                    return child
            except OSError:
                time.sleep(.02)
        child.kill()
        child.wait(timeout=5)
        pytest.fail("service failed to start")

    release = {"day": 0, "package": "p", "version": "1.0.0"}
    advisory = {"day": 0, "package": "p", "advisory_id": "A", "ranges": bound(None),
                "severity": 99, "likelihood": 0}
    scan_path = "/deployments/a/scans"
    acceptance = {"day": 14, "deployment_id": "a", "advisory_id": "A", "until": 20}
    late = {"day": 1, "packages": []}
    child = start()
    try:
        assert call("/_test/reset", RESET)[0] == 204
        assert call("/releases", release, "feed")[0] == 201
        assert call("/advisories", advisory, "feed")[0] == 201
        packages = [{"package": "p", "version": "1.0.0"}]
        assert call(scan_path, {"day": 0, "packages": packages}, "scan", "first")[0] == 200
        assert call(scan_path, {"day": 14, "packages": packages}, "scan", "later")[0] == 200
        accepted = call("/acceptances", acceptance, "team")
        assert accepted[0] == 201
        scanned = call(scan_path, late, "scan", "late")
        assert scanned[0] == 200
        amendment = call("/advisories/A/amendments", {"day": 15, "severity": 60}, "feed")
        assert amendment[0] == 200
        assert call("/advisories/A/exploited", {"day": 16, "since": 0}, "feed")[0] == 200
        refusal = call("/acceptances", {**acceptance, "day": 16, "advisory_id": "B"}, "ops")
        assert refusal[0] == 409
    finally:
        child.kill()
        child.wait(timeout=5)

    child = start()
    try:
        assert call("/acceptances", acceptance, "team") == accepted
        assert call(scan_path, late, "scan", "late") == scanned
        assert call("/advisories/A/amendments", {"day": 15, "severity": 60}, "feed") == amendment
        assert call("/acceptances", {**acceptance, "day": 16, "advisory_id": "B"}, "ops") == refusal
        current = json.loads(call("/exposures")[1])["exposures"][0]
        assert (current["opened_day"], current["fix_by"], current["accepted_until"], current["exploited"]) == (14, 104, 20, True)
        assert json.loads(call("/exposures?as_of=1")[1])["exposures"] == []
        before = json.loads(call("/exposures?as_of=1&known=13")[1])["exposures"][0]
        assert before["opened_day"] == 0 and not before["exploited"]
    finally:
        child.kill()
        child.wait(timeout=5)


def test_acceptance_does_not_reveal_another_teams_deployment(client):
    other = {"team_id": "other", "token": "other-team"}
    assert client("/_test/reset", {**RESET, "teams": [*RESET["teams"], other]})[0] == 204
    body = {"deployment_id": "a", "advisory_id": "A", "day": 0, "until": 3}
    hidden = client("/acceptances", body, "other-team")
    error(hidden, 404, "not_found", "deployment not found")
    assert hidden == client("/acceptances", {**body, "deployment_id": "absent"}, "other-team")
    error(client("/acceptances", body, "feed"), 403, "forbidden")
