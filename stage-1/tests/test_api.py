import json
import sys
import os
import threading
import time
import http.client
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest
from app.store import Store
from app.domain import Domain
from app.api import create_server


class TestAPI:
    @pytest.fixture(autouse=True)
    def setup(self):
        import tempfile
        self.tmp = tempfile.gettempdir()
        self.db_path = os.path.join(self.tmp, "exposure_api_test.db")
        for ext in ("", "-wal", "-shm"):
            try:
                os.unlink(self.db_path + ext)
            except OSError:
                pass
        self.store = Store(self.db_path)
        self.domain = Domain(self.store)
        self.port = 18080
        self.server = create_server(self.domain, self.port)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        time.sleep(0.2)
        yield
        self.server.shutdown()
        self.server.server_close()
        self.store.close()

    def _get(self, path, token=None):
        conn = http.client.HTTPConnection("localhost", self.port, timeout=5)
        headers = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        conn.request("GET", path, headers=headers)
        resp = conn.getresponse()
        body = resp.read().decode()
        conn.close()
        return resp.status, json.loads(body) if body else None

    def _post(self, path, body, token=None, idempotency_key=None):
        conn = http.client.HTTPConnection("localhost", self.port, timeout=5)
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        encoded = json.dumps(body).encode() if body is not None else b""
        conn.request("POST", path, body=encoded, headers=headers)
        resp = conn.getresponse()
        resp_body = resp.read().decode()
        conn.close()
        try:
            return resp.status, json.loads(resp_body) if resp_body else None
        except json.JSONDecodeError:
            return resp.status, resp_body

    def _reset(self):
        return self._post("/_test/reset", {
            "teams": [
                {"team_id": "t1", "token": "team1-tok"},
                {"team_id": "t2", "token": "team2-tok"},
            ],
            "deployments": [
                {"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0, 3]},
                {"deployment_id": "d2", "team_id": "t2", "criticality": 5, "windows": [1, 4]},
            ],
            "feed_token": "feed-tok",
            "scanner_token": "scanner-tok",
            "ops_token": "ops-tok",
        })

    def test_health(self):
        status, body = self._get("/health")
        assert status == 200

    def test_health_no_token_needed(self):
        self._reset()
        status, body = self._get("/health")
        assert status == 200

    def test_unauthorized(self):
        self._reset()
        status, body = self._get("/summary")
        assert status == 401
        assert body["error"]["code"] == "unauthenticated"

    def test_unknown_token(self):
        self._reset()
        status, body = self._get("/summary", token="unknown")
        assert status == 401

    def test_forbidden(self):
        self._reset()
        status, body = self._get("/summary", token="feed-tok")
        assert status == 403

    def test_reset_and_deployment_read(self):
        self._reset()
        status, body = self._get("/deployments/d1", token="ops-tok")
        assert status == 200
        assert body["deployment"]["deployment_id"] == "d1"
        assert body["deployment"]["criticality"] == 3

    def test_reset_invalid_422(self):
        status, body = self._post("/_test/reset", {"teams": []})
        assert status == 422

    def test_team_own_deployment(self):
        self._reset()
        status, body = self._get("/deployments/d1", token="team1-tok")
        assert status == 200

    def test_team_other_deployment_404(self):
        self._reset()
        status, body = self._get("/deployments/d2", token="team1-tok")
        assert status == 404

    def test_add_release(self):
        self._reset()
        status, body = self._post("/releases", {"package": "libz", "version": "1.0.0", "day": 1},
                                  token="feed-tok", idempotency_key="k1")
        assert status == 201
        assert body["release"]["package"] == "libz"

    def test_release_requires_feed(self):
        self._reset()
        status, body = self._post("/releases", {"package": "libz", "version": "1.0.0", "day": 1},
                                  token="ops-tok", idempotency_key="k1")
        assert status == 403

    def test_release_no_idempotency_key(self):
        self._reset()
        status, body = self._post("/releases", {"package": "libz", "version": "1.0.0", "day": 1},
                                  token="feed-tok")
        assert status == 422

    def test_release_unknown_field(self):
        self._reset()
        status, body = self._post("/releases",
                                  {"package": "libz", "version": "1.0.0", "day": 1, "extra": 5},
                                  token="feed-tok", idempotency_key="k1")
        assert status == 422

    def test_add_advisory(self):
        self._reset()
        status, body = self._post("/advisories", {
            "advisory_id": "ADV-1", "package": "libz",
            "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
            "severity": 75, "likelihood": 100, "day": 2,
        }, token="feed-tok", idempotency_key="k1")
        assert status == 201
        assert body["advisory"]["published_day"] == 2

    def test_exploit_advisory(self):
        self._reset()
        self._post("/advisories", {
            "advisory_id": "ADV-1", "package": "libz",
            "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
            "severity": 75, "likelihood": 100, "day": 2,
        }, token="feed-tok", idempotency_key="k1")
        status, body = self._post("/advisories/ADV-1/exploited", {"day": 5},
                                  token="feed-tok", idempotency_key="k2")
        assert status == 200
        assert body["advisory"]["exploited_day"] == 5

    def test_get_advisory_requires_ops(self):
        self._reset()
        self._post("/advisories", {
            "advisory_id": "ADV-1", "package": "libz",
            "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
            "severity": 75, "likelihood": 100, "day": 2,
        }, token="feed-tok", idempotency_key="k1")
        status, body = self._get("/advisories/ADV-1", token="ops-tok")
        assert status == 200

    def test_exposures(self):
        self._reset()
        self._post("/releases", {"package": "libz", "version": "1.0.0", "day": 0},
                   token="feed-tok", idempotency_key="r1")
        self._post("/advisories", {
            "advisory_id": "ADV-1", "package": "libz",
            "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
            "severity": 75, "likelihood": 100, "day": 1,
        }, token="feed-tok", idempotency_key="a1")
        self._post("/deployments/d1/scans",
                   {"day": 2, "packages": [{"package": "libz", "version": "1.0.0"}]},
                   token="scanner-tok", idempotency_key="s1")
        status, body = self._get("/exposures", token="ops-tok")
        assert status == 200
        assert len(body["exposures"]) >= 1

    def test_summary(self):
        self._reset()
        status, body = self._get("/summary", token="ops-tok")
        assert status == 200
        assert "open_exposures" in body

    def test_plans(self):
        self._reset()
        self._post("/releases", {"package": "libz", "version": "1.0.0", "day": 0},
                   token="feed-tok", idempotency_key="r1")
        self._post("/releases", {"package": "libz", "version": "2.0.0", "day": 1},
                   token="feed-tok", idempotency_key="r2")
        self._post("/advisories", {
            "advisory_id": "ADV-1", "package": "libz",
            "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
            "severity": 75, "likelihood": 100, "day": 2,
        }, token="feed-tok", idempotency_key="a1")
        self._post("/deployments/d1/scans",
                   {"day": 3, "packages": [{"package": "libz", "version": "1.0.0"}]},
                   token="scanner-tok", idempotency_key="s1")
        status, body = self._post("/plans", {"day": 7, "slots": 5},
                                  token="ops-tok", idempotency_key="p1")
        assert status == 201
        assert "plan" in body
        assert "upgrades" in body["plan"]

    def test_idempotency_replay(self):
        self._reset()
        status1, body1 = self._post("/releases", {"package": "libz", "version": "1.0.0", "day": 1},
                                    token="feed-tok", idempotency_key="k1")
        assert status1 == 201
        status2, body2 = self._post("/releases", {"package": "libz", "version": "1.0.0", "day": 1},
                                    token="feed-tok", idempotency_key="k1")
        assert status2 == 201
        assert body2 == body1

    def test_idempotency_reuse_different_body(self):
        self._reset()
        status1, body1 = self._post("/releases", {"package": "libz", "version": "1.0.0", "day": 1},
                                    token="feed-tok", idempotency_key="k1")
        assert status1 == 201
        status2, body2 = self._post("/releases", {"package": "libz", "version": "2.0.0", "day": 1},
                                    token="feed-tok", idempotency_key="k1")
        assert status2 == 409

    def test_stale_time(self):
        self._reset()
        status1, body1 = self._post("/releases", {"package": "libz", "version": "1.0.0", "day": 10},
                                    token="feed-tok", idempotency_key="k1")
        assert status1 == 201
        status2, body2 = self._post("/releases", {"package": "libz", "version": "2.0.0", "day": 5},
                                    token="feed-tok", idempotency_key="k2")
        assert status2 == 409
        assert "stale" in body2["error"]["code"].lower() or "stale" in body2["error"]["message"].lower()

    def test_token_rotation(self):
        self._reset()
        status, body = self._post("/tokens",
                                  {"team_id": "t1", "token": "new-t1-tok", "day": 5},
                                  token="ops-tok", idempotency_key="tk1")
        assert status == 200
        assert body["token"]["team_id"] == "t1"

        status, body = self._get("/deployments/d1", token="team1-tok")
        assert status == 401

        status, body = self._get("/deployments/d1", token="new-t1-tok")
        assert status == 200

    def test_feed_token_rotation(self):
        self._reset()
        status, body = self._post("/tokens", {"feed": True, "token": "new-feed", "day": 1},
                                  token="ops-tok", idempotency_key="ft1")
        assert status == 200
        assert "feed" in body["token"]

        status, body = self._post("/releases",
                                  {"package": "libz", "version": "1.0.0", "day": 2},
                                  token="feed-tok", idempotency_key="r1")
        assert status == 401

        status, body = self._post("/releases",
                                  {"package": "libz", "version": "1.0.0", "day": 2},
                                  token="new-feed", idempotency_key="r1")
        assert status == 201

    def test_token_taken_409(self):
        self._reset()
        self._post("/tokens", {"team_id": "t1", "token": "new-t1", "day": 1},
                   token="ops-tok", idempotency_key="tk1")
        status, body = self._post("/tokens",
                                  {"team_id": "t2", "token": "new-t1", "day": 2},
                                  token="ops-tok", idempotency_key="tk2")
        assert status == 409

    def test_export_import(self):
        self._reset()
        self._post("/releases", {"package": "libz", "version": "1.0.0", "day": 5},
                   token="feed-tok", idempotency_key="r1")
        status, exp_body = self._get("/_test/export")
        assert status == 200
        assert "_version" in exp_body

        status, _ = self._post("/_test/import", exp_body)
        assert status == 204

    def test_import_invalid_422(self):
        self._reset()
        status, body = self._post("/_test/import", {"_version": "bad-version"})
        assert status == 422

    def test_exposures_pagination(self):
        self._reset()
        self._post("/releases", {"package": "libz", "version": "1.0.0", "day": 0},
                   token="feed-tok", idempotency_key="r1")
        self._post("/advisories", {
            "advisory_id": "ADV-1", "package": "libz",
            "ranges": [{"introduced": "1.0.0", "fixed": "2.0.0"}],
            "severity": 75, "likelihood": 100, "day": 1,
        }, token="feed-tok", idempotency_key="a1")
        self._post("/deployments/d1/scans",
                   {"day": 2, "packages": [{"package": "libz", "version": "1.0.0"}]},
                   token="scanner-tok", idempotency_key="s1")
        status, body = self._get("/exposures?limit=500", token="ops-tok")
        assert status == 200

    def test_limit_out_of_range(self):
        self._reset()
        status, body = self._get("/exposures?limit=0", token="ops-tok")
        assert status == 422
        status, body = self._get("/exposures?limit=501", token="ops-tok")
        assert status == 422

    def test_bool_as_int_rejected(self):
        self._reset()
        status, body = self._post("/releases",
                                  {"package": "libz", "version": "1.0.0", "day": True},
                                  token="feed-tok", idempotency_key="k1")
        assert status == 422

    def test_404_on_unknown_deployment_id(self):
        self._reset()
        status, body = self._get("/deployments/d99", token="ops-tok")
        assert status == 404

    def test_unknown_fields_at_top_level(self):
        self._reset()
        status, body = self._post("/releases",
                                  {"package": "libz", "version": "1.0.0", "day": 1, "bogus": 42},
                                  token="feed-tok", idempotency_key="k1")
        assert status == 422

    def test_idempotency_replay_refusal(self):
        self._reset()
        status1, body1 = self._post("/releases",
                                    {"package": "libz", "version": "invalid", "day": 1},
                                    token="feed-tok", idempotency_key="k1")
        assert status1 == 422
        status2, body2 = self._post("/releases",
                                    {"package": "libz", "version": "invalid", "day": 1},
                                    token="feed-tok", idempotency_key="k1")
        assert status2 == 422
        assert body2 == body1
