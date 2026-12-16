import json
import os
import sqlite3
import threading


EXPORT_VERSION = "exposure-stage-4-1"


def _db_path():
    data_dir = os.environ.get("EXPOSURE_DATA_DIR", "/data")
    return os.path.join(data_dir, "exposure.db")


class Store:
    def __init__(self, path=None):
        self._path = path or _db_path()
        self._lock = threading.Lock()
        self._local = threading.local()
        os.makedirs(os.path.dirname(self._path), exist_ok=True)
        conn = self._new_conn()
        self._init_schema(conn)
        conn.close()

    def _new_conn(self):
        conn = sqlite3.connect(self._path, isolation_level=None)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=FULL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _init_schema(self, conn):
        conn.execute("CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        conn.execute(
            """CREATE TABLE IF NOT EXISTS idempotency (
            caller TEXT NOT NULL, idempotency_key TEXT NOT NULL,
            method TEXT NOT NULL, path TEXT NOT NULL, body_hash TEXT NOT NULL,
            status INTEGER NOT NULL, response_body TEXT NOT NULL,
            PRIMARY KEY (caller, idempotency_key))"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS token_history (
            token TEXT PRIMARY KEY, kind TEXT NOT NULL, team_id TEXT)"""
        )
        conn.execute("""CREATE TABLE IF NOT EXISTS events (
            seq INTEGER PRIMARY KEY, day TEXT NOT NULL, kind TEXT NOT NULL, subject TEXT)""")

    def append_event(self, seq, day, kind, subject):
        self.conn.execute("INSERT INTO events VALUES (?,?,?,?)", (seq, str(day), kind, subject))

    def events(self):
        return [(seq, int(day), kind, subject) for seq, day, kind, subject in
                self.conn.execute("SELECT seq, day, kind, subject FROM events ORDER BY seq")]

    @property
    def conn(self):
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = self._new_conn()
            self._local.conn = conn
        return conn

    def close(self):
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None

    def get_state(self, key):
        cur = self.conn.execute("SELECT value FROM state WHERE key=?", (key,))
        row = cur.fetchone()
        if row:
            return json.loads(row[0])
        return None

    def set_state(self, key, value):
        self.conn.execute(
            "INSERT OR REPLACE INTO state (key, value) VALUES (?, ?)",
            (key, json.dumps(value)),
        )

    def delete_state(self, key):
        self.conn.execute("DELETE FROM state WHERE key=?", (key,))

    def get_all_state(self):
        cur = self.conn.execute("SELECT key, value FROM state")
        return {row[0]: json.loads(row[1]) for row in cur.fetchall()}

    def state_with_prefix(self, prefix):
        rows = self.conn.execute("SELECT key, value FROM state WHERE key GLOB ?", (prefix + "*",))
        return {key[len(prefix):]: json.loads(value) for key, value in rows}

    def transactional(self, fn, *args, **kwargs):
        if self.conn.in_transaction:
            return fn(*args, **kwargs)
        with self._lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                result = fn(*args, **kwargs)
                self.conn.execute("COMMIT")
                return result
            except Exception:
                self.conn.execute("ROLLBACK")
                raise

    def idempotency_lookup(self, caller, key_val):
        cur = self.conn.execute(
            "SELECT method, path, body_hash, status, response_body FROM idempotency "
            "WHERE caller=? AND idempotency_key=?",
            (caller, key_val),
        )
        return cur.fetchone()

    def idempotency_store(self, caller, key_val, method, path, body_hash, status, response_body):
        self.conn.execute(
            "INSERT OR REPLACE INTO idempotency "
            "(caller, idempotency_key, method, path, body_hash, status, response_body) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (caller, key_val, method, path, body_hash, status, response_body),
        )

    def all_idempotency(self):
        cur = self.conn.execute(
            "SELECT caller, idempotency_key, method, path, body_hash, status, response_body "
            "FROM idempotency"
        )
        return cur.fetchall()

    def clear_all(self):
        self.conn.execute("DELETE FROM events")
        self.conn.execute("DELETE FROM state")
        self.conn.execute("DELETE FROM idempotency")
        self.conn.execute("DELETE FROM token_history")

    def add_token_history(self, token, kind, team_id=None):
        self.conn.execute(
            "INSERT OR IGNORE INTO token_history (token, kind, team_id) VALUES (?, ?, ?)",
            (token, kind, team_id),
        )

    def remove_token_history(self, token):
        self.conn.execute("DELETE FROM token_history WHERE token=?", (token,))

    def is_token_ever_held(self, token):
        cur = self.conn.execute(
            "SELECT 1 FROM token_history WHERE token=?", (token,)
        )
        return cur.fetchone() is not None

    def all_token_history(self):
        cur = self.conn.execute("SELECT token, kind, team_id FROM token_history")
        return cur.fetchall()
