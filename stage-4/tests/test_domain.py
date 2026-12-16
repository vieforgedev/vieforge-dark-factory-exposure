import pytest
import json
import sys
import os
import tempfile
import threading
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.store import Store
from app.domain import Domain


class TestStore:
    def test_state_set_get(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "test.db")
            store = Store(path)
            assert store.get_state("foo") is None
            store.set_state("foo", {"bar": 42})
            assert store.get_state("foo") == {"bar": 42}
            store.close()

    def test_idempotency_store_lookup(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "test.db")
            store = Store(path)
            store.idempotency_store("feed", "key1", "POST", "/releases",
                                     "hash1", 201, '{"release":{}}')
            result = store.idempotency_lookup("feed", "key1")
            assert result is not None
            assert result[2] == "hash1"
            assert result[3] == 201
            store.close()

    def test_token_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "test.db")
            store = Store(path)
            assert not store.is_token_ever_held("tok1")
            store.add_token_history("tok1", "feed")
            assert store.is_token_ever_held("tok1")
            store.remove_token_history("tok1")
            assert not store.is_token_ever_held("tok1")
            store.close()

    def test_transactional_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "test.db")
            store = Store(path)
            store.set_state("a", 1)

            def fail():
                store.set_state("b", 2)
                raise RuntimeError("boom")

            try:
                store.transactional(fail)
            except RuntimeError:
                pass
            assert store.get_state("a") == 1
            assert store.get_state("b") is None
            store.close()

    def test_clear_all(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "test.db")
            store = Store(path)
            store.set_state("a", 1)
            store.add_token_history("tok1", "feed")
            store.idempotency_store("feed", "k1", "POST", "/", "h", 200, "")
            store.clear_all()
            assert store.get_state("a") is None
            assert not store.is_token_ever_held("tok1")
            assert store.idempotency_lookup("feed", "k1") is None
            store.close()


class TestDomain:
    @property
    def tmp_store(self):
        import tempfile
        path = os.path.join(tempfile.gettempdir(), "exposure_test.db")
        try:
            os.unlink(path)
            os.unlink(path + "-wal")
            os.unlink(path + "-shm")
        except OSError:
            pass
        store = Store(path)
        return store

    def _reset_domain(self, domain):
        body = {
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
        }
        domain.reset(body)

    def test_auth(self):
        store = self.tmp_store
        domain = Domain(store)
        self._reset_domain(domain)
        caller, team = domain.auth("feed-tok")
        assert caller == "feed"

        caller, team = domain.auth("team1-tok")
        assert caller == "team:t1"
        assert team == "t1"

        with pytest.raises(Exception) as e:
            domain.auth("unknown-tok")
        assert e.value.status == 401

        store.close()

    def test_auth_team_or_ops(self):
        store = self.tmp_store
        domain = Domain(store)
        self._reset_domain(domain)

        domain.auth_team_or_ops("ops-tok", "d1")
        domain.auth_team_or_ops("team1-tok", "d1")

        with pytest.raises(Exception) as e:
            domain.auth_team_or_ops("team2-tok", "d1")
        assert e.value.status == 404

        store.close()

    def test_add_release_and_duplicate(self):
        store = self.tmp_store
        domain = Domain(store)
        self._reset_domain(domain)
        result = domain.add_release("libz", "1.0.0", 1)
        assert result["package"] == "libz"
        assert result["version"] == "1.0.0"

        with pytest.raises(Exception) as e:
            domain.add_release("libz", "1.0.0", 2)
        assert e.value.status == 409

        store.close()

    def test_add_advisory(self):
        store = self.tmp_store
        domain = Domain(store)
        self._reset_domain(domain)
        adv = domain.add_advisory("ADV-1", "libz", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 75, 100, 5)
        assert adv["advisory_id"] == "ADV-1"
        assert adv["published_day"] == 5

        with pytest.raises(Exception) as e:
            domain.add_advisory("ADV-1", "libz", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 75, 100, 6)
        assert e.value.status == 409

        store.close()

    def test_exploit_advisory(self):
        store = self.tmp_store
        domain = Domain(store)
        self._reset_domain(domain)
        domain.add_advisory("ADV-1", "libz", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 75, 100, 5)
        adv = domain.exploit_advisory("ADV-1", 10)
        assert adv["exploited_day"] == 10

        with pytest.raises(Exception) as e:
            domain.exploit_advisory("ADV-1", 11)
        assert e.value.status == 409

        store.close()

    def test_scan_deployment(self):
        store = self.tmp_store
        domain = Domain(store)
        self._reset_domain(domain)
        domain.add_release("libz", "1.0.0", 0)
        dep = domain.scan_deployment("d1", 1, [{"package": "libz", "version": "1.0.0"}])
        assert dep["packages"] == [{"ecosystem": "plain", "package": "libz", "version": "1.0.0"}]
        assert dep["last_scan_day"] == 1

        store.close()

    def test_scan_unknown_release(self):
        store = self.tmp_store
        domain = Domain(store)
        self._reset_domain(domain)
        with pytest.raises(Exception) as e:
            domain.scan_deployment("d1", 1, [{"package": "libz", "version": "1.0.0"}])
        assert e.value.status == 409

        store.close()

    def test_scan_duplicate_package(self):
        store = self.tmp_store
        domain = Domain(store)
        self._reset_domain(domain)
        domain.add_release("libz", "1.0.0", 0)
        domain.add_release("libz", "2.0.0", 0)
        with pytest.raises(Exception) as e:
            domain.scan_deployment("d1", 1, [
                {"package": "libz", "version": "1.0.0"},
                {"package": "libz", "version": "2.0.0"},
            ])
        assert e.value.status == 422

        store.close()

    def test_change_deployment(self):
        store = self.tmp_store
        domain = Domain(store)
        self._reset_domain(domain)
        dep = domain.change_deployment("d1", 5, criticality=4, windows=[1, 3, 5])
        assert dep["criticality"] == 4
        assert dep["windows"] == [1, 3, 5]

        store.close()

    def test_add_token(self):
        store = self.tmp_store
        domain = Domain(store)
        self._reset_domain(domain)
        result = domain.add_token("t1", "new-team1-tok", 5, kind="team")
        assert result["team_id"] == "t1"
        assert result["day"] == 5

        with pytest.raises(Exception) as e:
            domain.add_token("t1", "team1-tok", 6, kind="team")
        assert e.value.status == 409

        store.close()

    def test_unknown_team_token(self):
        store = self.tmp_store
        domain = Domain(store)
        self._reset_domain(domain)
        with pytest.raises(Exception) as e:
            domain.add_token("t99", "new-tok", 5, kind="team")
        assert e.value.status == 404

        store.close()

    def test_get_exposures_empty(self):
        store = self.tmp_store
        domain = Domain(store)
        self._reset_domain(domain)
        result, has_more = domain.get_exposures()
        assert result == []
        assert not has_more

        store.close()

    def test_summary(self):
        store = self.tmp_store
        domain = Domain(store)
        self._reset_domain(domain)
        summary = domain.get_summary()
        assert summary["open_exposures"] == 0
        assert summary["risk"] == 0
        assert summary["day"] == 0

        store.close()

    def test_stale_time(self):
        store = self.tmp_store
        domain = Domain(store)
        self._reset_domain(domain)
        domain.add_release("libz", "1.0.0", 10)
        with pytest.raises(Exception) as e:
            domain.add_release("libz", "2.0.0", 5)
        assert e.value.status == 409
        assert "stale_time" in str(e.value.code)

        store.close()

    def test_export_import(self):
        store = self.tmp_store
        domain = Domain(store)
        self._reset_domain(domain)
        domain.add_release("libz", "1.0.0", 5)
        domain.add_advisory("ADV-1", "libz", [{"introduced": "1.0.0", "fixed": "2.0.0"}], 75, 100, 5)

        exported = domain.export_state()
        assert exported["_version"] == "exposure-stage-4-1"

        domain.import_state(exported)
        summary = domain.get_summary()
        assert summary["day"] == 5

        store.close()
