import hashlib
import http.server
import json
import socket
import threading
import traceback
import urllib.parse

from app.dashboard import PAGE
from app.domain import DomainError
from app.versions import ECOSYSTEMS, valid_id
from app.writes import dispatch, require, reset


def error_body(code, message):
    return {"error": {"code": code, "message": message}}


class RequestHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        return

    def finish(self):
        try:
            super().finish()
        finally:
            self.domain.store.close()

    def _read_body(self):
        try:
            return json.loads(self._raw_body)
        except (ValueError, UnicodeError, RecursionError):
            raise DomainError(422, "validation_failed", "invalid JSON body") from None

    def _auth_required(self):
        header = self.headers.get("Authorization", "")
        if not header.startswith("Bearer "):
            raise DomainError(401, "unauthenticated", "missing token")
        return header[7:]

    def _idempotency_key(self):
        key = self.headers.get("Idempotency-Key", "")
        require(1 <= len(key) <= 200, "missing or invalid Idempotency-Key")
        return key

    @staticmethod
    def _hash(body):
        return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()

    def _handle_idempotency(self, caller, key, method, path, body):
        row = self.domain.store.idempotency_lookup(caller, key)
        if row is None:
            return False
        if row[:3] != (method, path, self._hash(body)):
            raise DomainError(409, "idempotency_key_reuse", "idempotency key reused with different request")
        self._replay = row[3], row[4].encode()
        return True

    def _store_idempotency(self, caller, key, method, path, body, status, response):
        self.domain.store.idempotency_store(caller, key, method, path, self._hash(body), status, json.dumps(response))

    def _send(self, status, body, content_type="application/json"):
        encoded = body if isinstance(body, bytes) else b"" if body is None else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def _serve(self, post=False):
        try:
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path.rstrip("/") or "/"
            if not post and path == "/dashboard":
                return self._send(200, PAGE, "text/html; charset=utf-8")
            if not post and path == "/health":
                return self._send(200, {"status": "ok"})
            if post:
                length = int(self.headers.get("Content-Length", 0))
                self._raw_body = self.rfile.read(max(0, length))
                self._replay = None
            with self.server.request_lock:
                self.domain._load()
                if post:
                    try:
                        result = self.domain.store.transactional(self._post, path)
                    except Exception:
                        self.domain._loaded = False
                        raise
                    result = result if result is not None else self._replay
                    if result[1] is not None and not isinstance(result[1], bytes):
                        result = result[0], json.dumps(result[1]).encode()
                else:
                    result = self._get(path, urllib.parse.parse_qs(parsed.query, keep_blank_values=True))
        except DomainError as error:
            result = error.status, error_body(error.code, error.message)
        except ValueError:
            result = 422, error_body("validation_failed", "invalid request")
        except Exception:
            traceback.print_exc()
            result = 500, error_body("internal_error", "internal server error")
        self._send(*result)

    def do_GET(self):
        self._serve()

    def do_POST(self):
        self._serve(post=True)

    def _post(self, path):
        if path == "/_test/reset":
            return reset(self)
        if path == "/_test/import":
            self.domain.import_state(self._read_body())
            return 204, None
        return dispatch(self, path)

    def _get(self, path, params):
        domain = self.domain
        parts = path.strip("/").split("/")
        if path == "/_test/export":
            # Serialize while holding the lock: export includes live state mappings.
            return 200, json.dumps(domain.export_state()).encode()
        if path == "/summary":
            domain.require_role(self._auth_required(), "ops")
            day = self._as_of(params)
            return 200, domain.get_summary(day, self._known(params, day))
        if len(parts) == 2 and parts[0] == "advisories":
            domain.require_role(self._auth_required(), "ops")
            return 200, {"advisory": dict(domain.get_advisory(parts[1]))}
        if len(parts) == 2 and parts[0] == "deployments":
            domain.auth_team_or_ops(self._auth_required(), parts[1])
            if parts[1] not in domain._deployments:
                raise DomainError(404, "not_found", "deployment not found")
            deployment = domain.get_deployment(parts[1], self._as_of(params))
            return 200, {"deployment": deployment}
        if path == "/exposures":
            return 200, self._exposures(params)
        raise DomainError(404, "not_found", "not found")

    def _exposures(self, params):
        domain = self.domain
        caller, team = domain.auth(self._auth_required())
        if caller != "ops" and team is None:
            raise DomainError(403, "forbidden", "not allowed")
        deployment = params.get("deployment_id", [None])[0]
        if deployment is not None:
            dep = domain._deployments.get(deployment)
            if dep is None or (team is not None and dep["team_id"] != team):
                raise DomainError(404, "not_found", "deployment not found")
        eco = params.get("ecosystem", [None])[0]
        require(eco is None or eco in ECOSYSTEMS, "invalid ecosystem")
        limit = int(params.get("limit", [100])[0])
        require(1 <= limit <= 500, "limit must be 1..500")
        after = params.get("after", [None])[0]
        if after is not None:
            ids = after.split("/")
            require(len(ids) == 2 and all(map(valid_id, ids)), "invalid after format")
        day = self._as_of(params)
        exposures, more = domain.get_exposures(deployment, limit, after, eco, team, day, self._known(params, day))
        return {"exposures": exposures, "has_more": more}

    def _as_of(self, params):
        values = params.get("as_of")
        if values is None:
            return None
        return self._bounded_day(values, self.domain._min_as_of, "as_of")

    def _known(self, params, as_of):
        values = params.get("known")
        if values is None:
            return None
        require(as_of is not None, "invalid known")
        return self._bounded_day(values, max(as_of, self.domain._floor), "known")

    def _bounded_day(self, values, minimum, name):
        message = f"invalid {name}"
        require(len(values) == 1 and values[0].isascii() and values[0].isdecimal(), message)
        try:
            day = int(values[0])
        except ValueError:
            raise DomainError(422, "validation_failed", message) from None
        require(minimum <= day <= self.domain.max_day(), message)
        return day


def create_server(domain, port=8080):
    class Handler(RequestHandler):
        pass

    class ThreadingServer(http.server.ThreadingHTTPServer):
        request_queue_size = 128
        daemon_threads = False

        def server_bind(self):
            super().server_bind()
            self.socket.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    Handler.domain = domain
    server = ThreadingServer(("0.0.0.0", port), Handler)
    server.request_lock = threading.Lock()
    return server
