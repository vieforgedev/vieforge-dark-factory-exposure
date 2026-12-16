import hashlib
import http.client
import json
import os
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from app.api import create_server
from app.domain import Domain
from app.store import Store
from app.versions import parse_version, valid_version


RESET = {"teams": [{"team_id": "t", "token": "team"}],
         "deployments": [{"deployment_id": d, "team_id": "t", "criticality": 5, "windows": [0, 1, 2, 3]}
                         for d in ("a", "b", "c")],
         "feed_token": "feed", "scanner_token": "scan", "ops_token": "ops"}


@pytest.fixture
def client(tmp_path):
    store = Store(str(tmp_path / "db"))
    server = create_server(Domain(store), 0)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .01})
    thread.start()

    def call(path, body=None, token="ops", key=None, raw=False):
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
        try:
            headers = {"Authorization": f"Bearer {token}"}
            if body is not None:
                headers["Idempotency-Key"] = key or hashlib.sha256((path + json.dumps(body)).encode()).hexdigest()
            conn.request("GET" if body is None else "POST", path,
                         None if body is None else json.dumps(body), headers)
            response = conn.getresponse()
            data = response.read()
            return response.status, data if raw else json.loads(data) if data else None
        finally:
            conn.close()

    assert call("/_test/reset", RESET)[0] == 204
    yield call
    server.shutdown()
    thread.join()
    server.server_close()
    store.close()


@pytest.mark.parametrize("eco,values", [
    ("plain", ["0.0.0", "1.9.0", "1.10.0"]),
    ("wren", ["1.0.0-a", "1.0.0-1", "1.0.0-1.a", "1.0.0+tag"]),
    ("heron", ["2.dev0", "2a1", "2b1", "2rc1", "2", "2.post0", "1!0"]),
    ("crane", ["1~rc", "1", "1a", "1.", "1+", "1:0"]),
])
def test_version_order(eco, values):
    keys = [parse_version(value, eco) for value in values]
    assert all(a < b for a, b in zip(keys, keys[1:]))
    assert not valid_version("0" * 65, eco)


def test_batches_yanks_freezes_and_filter(client):
    for eco, versions in (("heron", ["1", "2", "3"]), ("plain", ["1.0.0"])):
        for version in versions:
            assert client("/releases", dict(ecosystem=eco, package="p", version=version, day=0), "feed")[0] == 201
    assert client("/releases", dict(ecosystem="heron", package="p", version="0!2.0", day=0), "feed")[0] == 409
    for dep in ("a", "b", "c"):
        assert client(f"/deployments/{dep}/scans", {"day": 0, "packages": [
            {"ecosystem": "heron", "package": "p", "version": "1.0"},
            {"package": "p", "version": "1.0.0"}]}, "scan")[0] == 200
    assert client("/advisories", {"day": 0, "ecosystem": "heron", "package": "p", "advisory_id": "A",
                                   "ranges": [{"introduced": None, "fixed": "2.0"}], "severity": 95, "likelihood": 0}, "feed")[0] == 201
    assert client("/yanks", {"day": 1, "ecosystem": "heron", "package": "p", "version": "3.0"}, "feed")[1]["yank"]["version"] == "3"
    assert client("/freezes", {"day": 1, "deployment_id": "c", "from": 1, "until": 2}, "team")[0] == 201
    status, result = client("/plans", {"day": 1, "slots": 1})
    assert status == 201
    assert {(u["deployment_id"], u["version"]) for u in result["plan"]["upgrades"]} == {("a", "2"), ("b", "2")}
    assert client("/exposures?ecosystem=plain")[1]["exposures"] == []
    assert len(client("/exposures?ecosystem=heron&after=a/B")[1]["exposures"]) == 2
    assert client("/exposures?ecosystem=")[0] == 422


def test_import_stage1_export_and_replay(client, tmp_path):
    stage1 = Path(__file__).resolve().parents[2] / "stage-1"
    script = '''
import hashlib, json, sys
from app.domain import Domain
from app.store import Store
d = Domain(Store(sys.argv[1]))
d.reset(json.loads(sys.argv[2]))
body = dict(package="p", version="1.0.0", day=0)
response = json.dumps({"release": d.add_release(**body)})
d.store.idempotency_store("feed", "legacy", "POST", "/releases", hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest(), 201, response)
d.add_release("p", "2.0.0", 0)
d.scan_deployment("a", 0, [dict(package="p", version="1.0.0")])
d.add_advisory("A", "p", [dict(introduced=None, fixed="2.0.0")], 95, 5, 1)
print(json.dumps([d.export_state(), response]))
'''
    data, original = json.loads(subprocess.check_output(
        [sys.executable, "-c", script, str(tmp_path / "legacy.db"), json.dumps(RESET)], cwd=stage1))
    assert client("/_test/import", data)[0] == 204
    status, response = client("/releases", {"package": "p", "version": "1.0.0", "day": 0}, "feed", "legacy", raw=True)
    assert (status, response) == (201, original.encode())
    assert client("/exposures")[1]["exposures"][0]["ecosystem"] == "plain"
    assert client("/freezes", {"deployment_id": "a", "from": 2, "until": 2, "day": 2})[0] == 201
    assert client("/plans", {"day": 2, "slots": 1})[1]["plan"]["upgrades"] == []
    assert client("/yanks", {"package": "p", "version": "2.0.0", "day": 3}, "feed")[0] == 200
    assert client("/plans", {"day": 3, "slots": 1})[1]["plan"]["upgrades"] == []


def test_fifty_concurrent_duplicate_requests(client):
    def release(_):
        return client("/releases", {"package": "p", "version": "1.0.0", "day": 0}, "feed", "shared")

    with ThreadPoolExecutor(max_workers=50) as pool:
        results = list(pool.map(release, range(50)))
    assert results == [results[0]] * 50
    assert results[0][0] == 201
    assert client("/_test/export")[1]["releases"] == {"p": ["1.0.0"]}


def test_dashboard_is_inline(client):
    status, content = client("/dashboard", token="", raw=True)
    assert status == 200
    assert b"http://" not in content and b"https://" not in content
    assert b'id="fleet" hidden' in content
    assert b'data-testid="summary-risk"' in content


def test_acknowledged_writes_and_refusals_survive_abrupt_restart(tmp_path):
    stage = Path(__file__).resolve().parents[1]
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]

    def request(path, body=None, token="feed", key=""):
        with_socket = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
        try:
            with_socket.request("GET" if body is None else "POST", path,
                                None if body is None else json.dumps(body),
                                {"Authorization": f"Bearer {token}", "Idempotency-Key": key})
            response = with_socket.getresponse()
            return response.status, response.read()
        finally:
            with_socket.close()

    def start():
        child = subprocess.Popen([sys.executable, "-m", "app.main"], cwd=stage,
                                 env={**os.environ, "PORT": str(port), "EXPOSURE_DATA_DIR": str(tmp_path)})
        until = time.monotonic() + 5
        while time.monotonic() < until and child.poll() is None:
            try:
                if request("/health")[0] == 200:
                    return child
            except OSError:
                time.sleep(.02)
        child.kill()
        child.wait()
        pytest.fail("service failed to start")

    release = {"ecosystem": "wren", "package": "p", "version": "1.2.0+one", "day": 0}
    duplicate = {**release, "version": "1.2.0+two"}
    yank = {**duplicate, "day": 1}
    child = start()
    try:
        assert request("/_test/reset", RESET)[0] == 204
        assert request("/releases", release, key="release")[0] == 201
        refusal = request("/releases", duplicate, key="duplicate")
        assert refusal[0] == 409 and json.loads(refusal[1])["error"]["code"] == "already_released"
        success = request("/yanks", yank, key="yank")
        assert success[0] == 200
    finally:
        child.kill()
        child.wait()

    child = start()
    try:
        assert request("/releases", duplicate, key="duplicate") == refusal
        assert request("/yanks", yank, key="yank") == success
        status, state = request("/_test/export")
        assert status == 200 and json.loads(state)["yanks"] == {"wren:p": {"1.2.0+one": 1}}
    finally:
        child.kill()
        child.wait()
