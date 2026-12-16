import json

import pytest

from app.api import RequestHandler
from app.domain import Domain, DomainError
from app.export import checksum
from app.planner import make_plan
from app.store import Store


@pytest.fixture
def fleet(tmp_path):
    domain = Domain(Store(str(tmp_path / "fleet.db")))
    domain.reset({"feed_token": "f", "scanner_token": "s", "ops_token": "o",
                  "teams": [{"team_id": "team", "token": "t"}],
                  "deployments": [{"deployment_id": "dep", "team_id": "team",
                                   "criticality": 2, "windows": [0, 1, 2]}]})
    return domain


def test_atomic_bundle_and_historical_attribution(fleet):
    def release(package, version, introduced=None, fixed=None):
        requires = [] if package == "libz" else [
            {"package": "libz", "range": {"introduced": introduced, "fixed": fixed}}]
        fleet.add_release(package, version, 0, ecosystem="wren", requirements=requires)

    def scan(day, lib, client):
        fleet.scan_deployment("dep", day, [
            {"ecosystem": "wren", "package": p, "version": v}
            for p, v in [("libz", lib), ("api", client), ("worker", client)]])

    for version in ("1.0.0", "1.1.0", "2.0.0"):
        release("libz", version)
    for package in ("api", "worker"):
        release(package, "1.0.0", fixed="1.1.0")
        release(package, "2.0.0", "1.1.0", None if package == "api" else "2.0.0")
    fleet.add_advisory("A1", "libz", [{"introduced": None, "fixed": "1.1.0"}], 80, 0, 0,
                       ecosystem="wren")
    scan(0, "1.0.0", "1.0.0")
    assert make_plan(fleet, 0, 2)["upgrades"] == []
    assert {u["package"]: u["version"] for u in make_plan(fleet, 0, 3)["upgrades"]} == {
        "api": "2.0.0", "libz": "1.1.0", "worker": "2.0.0"}
    fleet.exploit_advisory("A1", 1)
    scan(2, "1.1.0", "2.0.0")
    fleet.change_deployment("dep", 2, criticality=5)
    assert fleet.get_exposures()[0] == []
    assert fleet.get_exposures(as_of=0)[0][0]["via"] == ["api", "worker"]
    assert fleet.get_summary(0)["risk"] == 160
    assert fleet.get_summary(1)["risk"] == 1600
    assert fleet.get_deployment("dep", 1)["last_scan_day"] == 0
    assert fleet.get_deployment("dep", 1)["criticality"] == 2
    fleet.import_state(json.loads(json.dumps(fleet.export_state())))
    assert fleet.get_summary(1)["risk"] == 1600


def test_stage2_import_keeps_replay_and_sets_history_floor(fleet):
    response = '{"release":{"ecosystem":"wren","package":"libz","version":"1.0.0","day":5}}'
    fleet.add_release("libz", "1.0.0", 5, ecosystem="wren")
    fleet.store.idempotency_store("feed", "old-key", "POST", "/releases", "hash", 201, response)
    old = fleet.export_state()
    for key in ("requirements", "min_as_of", "floor", "events", "revisions", "flags", "acceptances", "_checksum"):
        del old[key]
    old["_version"] = "exposure-stage-2-1"
    old["_checksum"] = checksum(old)
    fleet.import_state(json.loads(json.dumps(old)))
    assert fleet._releases == {"wren:libz": ["1.0.0"]}
    assert not fleet.requirements("wren:libz", "1.0.0")
    assert fleet.store.all_idempotency()[0][-1] == response
    handler = object.__new__(RequestHandler)
    handler.domain = fleet
    with pytest.raises(DomainError) as error:
        handler._as_of({"as_of": ["4"]})
    assert error.value.code == "validation_failed"
    assert handler._as_of({"as_of": ["5"]}) == 5
