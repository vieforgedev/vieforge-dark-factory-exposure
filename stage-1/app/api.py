import hashlib
import json
import http.server
import socket
import urllib.parse
from app.versions import valid_version, valid_name, ID_RE, PACKAGE_NAME_RE
from app.domain import Domain, DomainError, Exposure


def error_body(code, message):
    return {"error": {"code": str(code), "message": str(message)}}


def _is_bool(value):
    return isinstance(value, bool)


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _is_str(value):
    return isinstance(value, str)


def _check_unknown_fields(allowed, body, path=""):
    if not isinstance(body, dict):
        return
    for key in body:
        if key not in allowed:
            raise DomainError(422, "validation_failed",
                              f"unknown field '{key}'{path}")


class RequestHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    domain = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

    def _read_body(self):
        length = int(self.headers.get("Content-Length", 0))
        if length > 0:
            raw = self.rfile.read(length)
            try:
                return json.loads(raw)
            except (json.JSONDecodeError, UnicodeDecodeError):
                raise DomainError(422, "validation_failed", "invalid JSON body")
        return None

    def _auth_required(self):
        auth = self.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            raise DomainError(401, "unauthenticated", "missing token")
        return auth[7:]

    def _response(self, status, body=None):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        if isinstance(body, (dict, list)):
            encoded = json.dumps(body).encode("utf-8")
        elif body is not None:
            encoded = json.dumps(body).encode("utf-8")
        else:
            encoded = b""
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def _idempotency_key(self):
        key = self.headers.get("Idempotency-Key")
        if key is None or len(key) < 1 or len(key) > 200:
            raise DomainError(422, "validation_failed",
                              "missing or invalid Idempotency-Key")
        return key

    def _caller_identity(self, token):
        caller, team = self.domain.caller_for(token)
        if caller is None:
            return None
        return caller

    def _handle_idempotency(self, caller, key, method, path, body):
        body_hash = "none"
        if body is not None:
            body_hash = hashlib.sha256(
                json.dumps(body, sort_keys=True).encode()
            ).hexdigest()
        existing = self.domain.store.idempotency_lookup(caller, key)
        if existing is not None:
            stored_method = existing[0]
            stored_path = existing[1]
            stored_hash = existing[2]
            stored_status = existing[3]
            stored_body = existing[4]
            if stored_method != method or stored_path != path or stored_hash != body_hash:
                raise DomainError(409, "idempotency_key_reuse",
                                  "idempotency key reused with different request")
            self._response(stored_status, json.loads(stored_body) if stored_body else None)
            return True
        return False

    def _idemp_tuple(self, caller, key, method, path, body, status, resp_body):
        body_hash = "none"
        if body is not None:
            body_hash = hashlib.sha256(
                json.dumps(body, sort_keys=True).encode()
            ).hexdigest()
        encoded = json.dumps(resp_body) if resp_body is not None else ""
        return (caller, key, method, path, body_hash, status, encoded)

    def _store_idempotency(self, caller, key, method, path, body, status, resp_body):
        self.domain.store.idempotency_store(
            *self._idemp_tuple(caller, key, method, path, body, status, resp_body)
        )

    def _valid_day(self, body):
        day = body.get("day")
        if not _is_int(day) or day < 0:
            raise DomainError(422, "validation_failed", "day must be a non-negative integer")
        return day

    def _check_stale(self, day):
        max_day = self.domain.max_day()
        if day < max_day:
            raise DomainError(409, "stale_time",
                              f"day {day} is before max accepted day {max_day}")

    def log_message(self, format, *args):
        pass

    def do_GET(self):
        try:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path.rstrip("/") or "/"
            params = urllib.parse.parse_qs(parsed.query)
            if path == "/health":
                self._response(200, {"status": "ok"})
            elif path.startswith("/_test/export"):
                self._handle_export()
            elif path.startswith("/_test/"):
                self._response(404, error_body("not_found", "not found"))
            elif path == "/deployments":
                self._response(404, error_body("not_found", "not found"))
            elif path.startswith("/deployments/"):
                parts = path.split("/")
                if len(parts) == 3:
                    self._handle_get_deployment(parts[2])
                else:
                    self._response(404, error_body("not_found", "not found"))
            elif path.startswith("/advisories/"):
                parts = path.split("/")
                if len(parts) == 3:
                    self._handle_get_advisory(parts[2])
                else:
                    self._response(404, error_body("not_found", "not found"))
            elif path == "/exposures":
                self._handle_get_exposures(params)
            elif path == "/summary":
                self._handle_get_summary()
            else:
                self._response(404, error_body("not_found", "not found"))
        except DomainError as e:
            self._response(e.status, error_body(e.code, e.message))
        except Exception:
            import traceback
            traceback.print_exc()
            self._response(500, error_body("internal_error", "internal server error"))

    def do_POST(self):
        try:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path.rstrip("/") or "/"

            if path in ("/health", "/exposures", "/summary", "/deployments"):
                self._response(404, error_body("not_found", "not found"))
                return

            if path == "/_test/reset":
                self._handle_reset()
                return

            if path == "/_test/import":
                self._handle_import()
                return

            body = self._read_body()

            if path == "/tokens":
                self._handle_tokens(body)
            elif path == "/releases":
                self._handle_releases(body)
            elif path == "/advisories":
                self._handle_advisories(body)
            elif path.startswith("/advisories/") and path.endswith("/exploited"):
                parts = path.split("/")
                if len(parts) == 4:
                    self._handle_exploit(parts[2], body)
                else:
                    self._response(404, error_body("not_found", "not found"))
            elif path.startswith("/deployments/") and path.endswith("/scans"):
                parts = path.split("/")
                if len(parts) == 4:
                    self._handle_scan(parts[2], body)
                else:
                    self._response(404, error_body("not_found", "not found"))
            elif path.startswith("/deployments/") and path.endswith("/changes"):
                parts = path.split("/")
                if len(parts) == 4:
                    self._handle_changes(parts[2], body)
                else:
                    self._response(404, error_body("not_found", "not found"))
            elif path == "/plans":
                self._handle_plan(body)
            else:
                self._response(404, error_body("not_found", "not found"))
        except DomainError as e:
            self._response(e.status, error_body(e.code, e.message))
        except Exception:
            import traceback
            traceback.print_exc()
            self._response(500, error_body("internal_error", "internal server error"))

    def _handle_get_deployment(self, deployment_id):
        token = self._auth_required()
        try:
            self.domain.auth_team_or_ops(token, deployment_id)
        except DomainError:
            self.domain.auth(token)
            raise DomainError(404, "not_found", "deployment not found")

        dep = self.domain.get_deployment(deployment_id)
        if dep is None:
            raise DomainError(404, "not_found", "deployment not found")
        self._response(200, {"deployment": dep})

    def _handle_get_advisory(self, advisory_id):
        token = self._auth_required()
        self.domain.require_role(token, "ops")
        adv = self.domain.get_advisory(advisory_id)
        result = {
            "advisory_id": adv["advisory_id"],
            "package": adv["package"],
            "ranges": adv["ranges"],
            "severity": adv["severity"],
            "likelihood": adv["likelihood"],
            "published_day": adv["published_day"],
            "exploited_day": adv.get("exploited_day"),
        }
        self._response(200, {"advisory": result})

    def _handle_get_exposures(self, params):
        token = self._auth_required()
        caller, team = self.domain.auth(token)

        deployment_id = None
        if "deployment_id" in params:
            deployment_id = params["deployment_id"][0]
            dep = self.domain._deployments.get(deployment_id)
            if dep is None:
                raise DomainError(404, "not_found", "deployment not found")
            if caller.startswith("team:") and dep["team_id"] != team:
                raise DomainError(404, "not_found", "deployment not found")

        limit = 100
        if "limit" in params:
            try:
                limit = int(params["limit"][0])
            except (ValueError, TypeError):
                raise DomainError(422, "validation_failed", "limit must be integer")
            if limit < 1 or limit > 500:
                raise DomainError(422, "validation_failed", "limit must be 1..500")

        after = None
        if "after" in params:
            after = params["after"][0]
            parts = after.split("/")
            if len(parts) != 2:
                raise DomainError(422, "validation_failed", "invalid after format")
            dep_id, adv_id = parts
            if not ID_RE.fullmatch(dep_id) or not ID_RE.fullmatch(adv_id):
                raise DomainError(422, "validation_failed", "invalid ids in after")

        if caller.startswith("team:"):
            filtered = self.domain._exposures
            team_exposures = {}
            for k, v in filtered.items():
                if isinstance(v, Exposure) and v.deployment_id:
                    dep = self.domain._deployments.get(v.deployment_id)
                    if dep and dep["team_id"] == team:
                        team_exposures[k] = v
                elif isinstance(v, dict):
                    dep = self.domain._deployments.get(v.get("deployment_id", ""))
                    if dep and dep["team_id"] == team:
                        team_exposures[k] = v
            orig = self.domain._exposures
            self.domain._exposures = team_exposures
            try:
                result, has_more = self.domain.get_exposures(deployment_id, limit, after)
            finally:
                self.domain._exposures = orig
        else:
            result, has_more = self.domain.get_exposures(deployment_id, limit, after)

        self._response(200, {"exposures": result, "has_more": has_more})

    def _handle_get_summary(self):
        token = self._auth_required()
        self.domain.require_role(token, "ops")
        summary = self.domain.get_summary()
        self._response(200, summary)

    def _handle_export(self):
        data = self.domain.export_state()
        self._response(200, data)

    def _handle_import(self):
        try:
            body = self._read_body()
            if body is None:
                raise DomainError(422, "validation_failed", "body required")
            self.domain.import_state(body)
            self._response(204)
        except DomainError as e:
            if e.status == 422:
                self._response(422, error_body(e.code, e.message))
            else:
                self._response(e.status, error_body(e.code, e.message))

    def _handle_reset(self):
        try:
            body = self._read_body()
            if body is None:
                raise DomainError(422, "validation_failed", "body required")
            _check_unknown_fields(
                {"teams", "deployments", "feed_token", "scanner_token", "ops_token"},
                body
            )
            self.domain.reset(body)
            self._response(204)
        except DomainError as e:
            self._response(e.status, error_body(e.code, e.message))

    def _handle_tokens(self, body):
        token = self._auth_required()
        self.domain.require_role(token, "ops")
        if body is None:
            raise DomainError(422, "validation_failed", "body required")
        day = self._valid_day(body)
        self._check_stale(day)

        has_team_id = "team_id" in body
        has_feed = "feed" in body
        has_scanner = "scanner" in body
        has_role = "role" in body

        allowed = {"day", "token"}
        selectors = []
        if has_team_id:
            selectors.append("team_id")
            allowed.add("team_id")
        if has_feed:
            selectors.append("feed")
            allowed.add("feed")
        if has_scanner:
            selectors.append("scanner")
            allowed.add("scanner")
        if has_role:
            selectors.append("role")
            allowed.add("role")

        _check_unknown_fields(allowed, body)

        if len(selectors) != 1:
            raise DomainError(422, "validation_failed",
                              "exactly one of team_id, feed, scanner, or role required")

        new_token = body.get("token")
        if not isinstance(new_token, str) or not new_token:
            raise DomainError(422, "validation_failed", "token is required")

        caller_id = self._caller_identity(token)
        key = self._idempotency_key()
        if self._handle_idempotency(caller_id, key, "POST", self.path, body):
            return

        selector = selectors[0]

        if selector == "team_id":
            if not isinstance(body["team_id"], str) or not ID_RE.fullmatch(body["team_id"]):
                raise DomainError(422, "validation_failed", "invalid team_id")
            result_info = self.domain.add_token(body["team_id"], new_token, day, kind="team")
            resp_body = {"token": result_info}
            self._store_idempotency(caller_id, key, "POST", self.path, body, 200, resp_body)
            self._response(200, resp_body)
        elif selector in ("feed", "scanner"):
            val = body[selector]
            if not isinstance(val, bool) or val is not True:
                raise DomainError(422, "validation_failed",
                                  f"{selector} must be true")
            result_info = self.domain.add_token(val, new_token, day, kind=selector)
            resp_body = {"token": result_info}
            self._store_idempotency(caller_id, key, "POST", self.path, body, 200, resp_body)
            self._response(200, resp_body)
        elif selector == "role":
            role_val = body["role"]
            if not isinstance(role_val, str):
                raise DomainError(422, "validation_failed", "role must be string")
            if role_val in ("feed", "scanner"):
                result_info = self.domain.add_token(True, new_token, day, kind=role_val)
                resp_body = {"token": result_info}
                self._store_idempotency(caller_id, key, "POST", self.path, body, 200, resp_body)
                self._response(200, resp_body)
            elif role_val in ("team",):
                team_id = body.get("team_id")
                if not team_id:
                    raise DomainError(422, "validation_failed", "team_id required for team role")
                if not isinstance(team_id, str) or not ID_RE.fullmatch(team_id):
                    raise DomainError(422, "validation_failed", "invalid team_id")
                result_info = self.domain.add_token(team_id, new_token, day, kind="team")
                resp_body = {"token": result_info}
                self._store_idempotency(caller_id, key, "POST", self.path, body, 200, resp_body)
                self._response(200, resp_body)
            else:
                raise DomainError(422, "validation_failed", f"unknown role: {role_val}")

    def _handle_releases(self, body):
        token = self._auth_required()
        self.domain.require_role(token, "feed")
        if body is None:
            raise DomainError(422, "validation_failed", "body required")
        _check_unknown_fields({"package", "version", "day"}, body)
        day = self._valid_day(body)
        self._check_stale(day)

        caller_id = self._caller_identity(token)
        key = self._idempotency_key()
        if self._handle_idempotency(caller_id, key, "POST", self.path, body):
            return

        pkg = body.get("package")
        ver = body.get("version")
        result = self.domain.add_release(pkg, ver, day)
        resp_body = {"release": result}
        self._store_idempotency(caller_id, key, "POST", self.path, body, 201, resp_body)
        self._response(201, resp_body)

    def _handle_advisories(self, body):
        token = self._auth_required()
        self.domain.require_role(token, "feed")
        if body is None:
            raise DomainError(422, "validation_failed", "body required")
        _check_unknown_fields(
            {"advisory_id", "package", "ranges", "severity", "likelihood", "day"},
            body
        )
        day = self._valid_day(body)
        self._check_stale(day)

        caller_id = self._caller_identity(token)
        key = self._idempotency_key()
        if self._handle_idempotency(caller_id, key, "POST", self.path, body):
            return

        advisory = self.domain.add_advisory(
            body["advisory_id"], body.get("package"),
            body.get("ranges", []), body.get("severity"),
            body.get("likelihood"), day
        )
        resp_body = {"advisory": {
            "advisory_id": advisory["advisory_id"],
            "package": advisory["package"],
            "ranges": advisory["ranges"],
            "severity": advisory["severity"],
            "likelihood": advisory["likelihood"],
            "published_day": advisory["published_day"],
            "exploited_day": advisory.get("exploited_day"),
        }}
        self._store_idempotency(caller_id, key, "POST", self.path, body, 201, resp_body)
        self._response(201, resp_body)

    def _handle_exploit(self, advisory_id, body):
        token = self._auth_required()
        self.domain.require_role(token, "feed")
        if body is None:
            raise DomainError(422, "validation_failed", "body required")
        _check_unknown_fields({"day"}, body)
        day = self._valid_day(body)
        self._check_stale(day)

        caller_id = self._caller_identity(token)
        key = self._idempotency_key()
        if self._handle_idempotency(caller_id, key, "POST", self.path, body):
            return

        adv = self.domain.exploit_advisory(advisory_id, day)
        resp_body = {"advisory": {
            "advisory_id": adv["advisory_id"],
            "package": adv["package"],
            "ranges": adv["ranges"],
            "severity": adv["severity"],
            "likelihood": adv["likelihood"],
            "published_day": adv["published_day"],
            "exploited_day": adv.get("exploited_day"),
        }}
        self._store_idempotency(caller_id, key, "POST", self.path, body, 200, resp_body)
        self._response(200, resp_body)

    def _handle_scan(self, deployment_id, body):
        token = self._auth_required()
        self.domain.require_role(token, "scanner")
        if body is None:
            raise DomainError(422, "validation_failed", "body required")
        _check_unknown_fields({"day", "packages"}, body)
        day = self._valid_day(body)
        self._check_stale(day)

        caller_id = self._caller_identity(token)
        key = self._idempotency_key()
        if self._handle_idempotency(caller_id, key, "POST", self.path, body):
            return

        packages = body.get("packages", [])
        dep = self.domain.scan_deployment(deployment_id, day, packages)
        resp_body = {"deployment": dep}
        self._store_idempotency(caller_id, key, "POST", self.path, body, 200, resp_body)
        self._response(200, resp_body)

    def _handle_changes(self, deployment_id, body):
        token = self._auth_required()
        self.domain.require_role(token, "ops")
        if body is None:
            raise DomainError(422, "validation_failed", "body required")
        _check_unknown_fields({"day", "criticality", "windows"}, body)
        day = self._valid_day(body)
        self._check_stale(day)

        criticality = body.get("criticality")
        windows = body.get("windows")
        if criticality is None and windows is None:
            raise DomainError(422, "validation_failed",
                              "at least one of criticality or windows required")

        caller_id = self._caller_identity(token)
        key = self._idempotency_key()
        if self._handle_idempotency(caller_id, key, "POST", self.path, body):
            return

        dep = self.domain.change_deployment(deployment_id, day, criticality, windows)
        resp_body = {"deployment": dep}
        self._store_idempotency(caller_id, key, "POST", self.path, body, 200, resp_body)
        self._response(200, resp_body)

    def _handle_plan(self, body):
        token = self._auth_required()
        self.domain.require_role(token, "ops")
        if body is None:
            raise DomainError(422, "validation_failed", "body required")
        _check_unknown_fields({"day", "slots"}, body)
        day = self._valid_day(body)
        self._check_stale(day)

        slots = body.get("slots")
        if not _is_int(slots) or slots < 0 or slots > 1000:
            raise DomainError(422, "validation_failed", "slots must be int 0..1000")

        caller_id = self._caller_identity(token)
        key = self._idempotency_key()
        if self._handle_idempotency(caller_id, key, "POST", self.path, body):
            return

        plan = self.domain.add_plan(day, slots)
        resp_body = {"plan": plan}
        self._store_idempotency(caller_id, key, "POST", self.path, body, 201, resp_body)
        self._response(201, resp_body)


def create_server(domain, port=8080):
    class Handler(RequestHandler):
        pass

    class ThreadingServer(http.server.ThreadingHTTPServer):
        request_queue_size = 128
        daemon_threads = True

        def server_bind(self):
            super().server_bind()
            self.socket.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    Handler.domain = domain
    server = ThreadingServer(("0.0.0.0", port), Handler)
    server.timeout = 1
    return server
