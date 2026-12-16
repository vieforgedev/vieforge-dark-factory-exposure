import pytest
import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.store import Store
from app.domain import Domain
from app import planner


def _fresh_domain():
    import tempfile
    path = os.path.join(tempfile.gettempdir(), "exposure_planner_test.db")
    for ext in ("", "-wal", "-shm"):
        try:
            os.unlink(path + ext)
        except OSError:
            pass
    store = Store(path)
    return Domain(store)


def _reset(domain):
    domain.reset({
        "teams": [{"team_id": "t1", "token": "team1"}, {"team_id": "t2", "token": "team2"}],
        "deployments": [
            {"deployment_id": "d1", "team_id": "t1", "criticality": 5, "windows": [0]},
            {"deployment_id": "d2", "team_id": "t2", "criticality": 5, "windows": [0]},
        ],
        "feed_token": "feed", "scanner_token": "scan", "ops_token": "ops",
    })


class TestPlannerRegression:
    def test_days_until_next_window(self):
        # A single weekly window on day 0: the next window is 7 days later.
        assert planner._days_until_next_window([0], 0) == 7
        # Windows [0, 3] on a day-0 window: next is 3 days later.
        assert planner._days_until_next_window([0, 3], 0) == 3
        # Windows [3] on day 3 (window day): next is 7 days later.
        assert planner._days_until_next_window([3], 3) == 7
        # Windows [1, 4] on day 4 (window day at the end): wraps to 7 - 4 + 1 = 4.
        assert planner._days_until_next_window([1, 4], 4) == 4

    def test_optimized_plan_closes_exposure(self):
        domain = _fresh_domain()
        _reset(domain)
        domain.add_release("libz", "1.0.0", 0)
        domain.add_release("libz", "1.2.0", 0)
        domain.add_release("libz", "1.3.0", 0)
        domain.add_advisory("A1", "libz", [{"introduced": "1.0.0", "fixed": "1.2.0"}], 75, 100, 0)
        domain.scan_deployment("d1", 0, [{"package": "libz", "version": "1.0.0"}])

        plan = domain.add_plan(0, 5)
        assert plan["upgrades"]
        # The optimized planner closes the open exposure on d1.
        assert any(u["deployment_id"] == "d1" and u["package"] == "libz"
                   for u in plan["upgrades"])

    def test_optimized_plan_uses_candidates_not_empty_windows(self):
        # Regression for the swapped `_windows_at` argument order: on a deployment with a
        # single weekly window, a plan asked on that window day must still find candidates.
        domain = _fresh_domain()
        _reset(domain)
        domain.add_release("libz", "1.0.0", 0)
        domain.add_release("libz", "2.0.0", 0)
        domain.add_advisory("A1", "libz", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 90, 50, 0)
        domain.scan_deployment("d1", 0, [{"package": "libz", "version": "1.0.0"}])

        # day 0 mod 7 == 0, which is d1's window.
        plan = domain.add_plan(0, 1)
        # Must have found and closed the exposure (not fallen through empty).
        assert any(u["deployment_id"] == "d1" and u["version"] == "2.0.0"
                   for u in plan["upgrades"])