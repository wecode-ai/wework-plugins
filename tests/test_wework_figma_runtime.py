"""Synthetic provider integration, native credential pipe and cloud SDK routing.

These tests never contact Figma or use a real user's credentials.
"""

import base64
from contextlib import contextmanager
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import io
import json
import os
from pathlib import Path
import secrets
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib import error, request
from urllib.parse import parse_qs, urlencode, unquote, urlsplit

PLUGIN = Path(__file__).resolve().parents[1] / "plugins/wework-figma"
SCRIPTS = PLUGIN / "scripts"
sys.path.insert(0, str(SCRIPTS))
from figma_connector import FigmaError
from figma_connector import oauth
from figma_connector.storage import Store
from figma_connector.transport import Http, FigmaMcp, MCP_URL
import auth_provider

spec = importlib.util.spec_from_file_location("figma_business", SCRIPTS / "figma.py")
cli = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cli)


@contextmanager
def serving(handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=3)


class Provider:
    def __init__(self):
        self.requests = []
        self.callback_statuses = []
        self.fail_refresh = False
        self.fail_call = False
        self.registration_status = 200
        self.refresh_count = 0
        self.browser_query = {}
        self.workers = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def respond(self, value, status=200, headers=None):
                data = json.dumps(value).encode()
                self.send_response(status)
                for key, val in {
                    "Content-Type": "application/json",
                    **(headers or {}),
                }.items():
                    self.send_header(key, val)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                owner.requests.append(("GET", unquote(self.path[1:]), None, {}))
                self.respond(
                    {
                        "issuer": oauth.ISSUER,
                        "authorization_endpoint": oauth.AUTHORIZATION,
                        "token_endpoint": oauth.TOKEN,
                        "registration_endpoint": oauth.REGISTER,
                        "code_challenge_methods_supported": ["S256"],
                        "token_endpoint_auth_methods_supported": [
                            "client_secret_basic"
                        ],
                        "authorization_response_iss_parameter_supported": True,
                    }
                )

            def do_POST(self):
                url = unquote(self.path[1:])
                body = self.rfile.read(int(self.headers["Content-Length"]))
                payload = (
                    parse_qs(body.decode())
                    if "x-www-form-urlencoded" in self.headers.get("Content-Type", "")
                    else json.loads(body)
                )
                owner.requests.append(("POST", url, payload, dict(self.headers)))
                if url == oauth.REGISTER:
                    if owner.registration_status != 200:
                        return self.respond(
                            {"message": "Forbidden"}, owner.registration_status
                        )
                    self.respond(
                        {
                            "client_id": "test-client",
                            "client_secret": "test-client-secret",
                            "token_endpoint_auth_method": "client_secret_basic",
                        }
                    )
                elif url == oauth.TOKEN:
                    if payload.get("grant_type") == ["refresh_token"]:
                        owner.refresh_count += 1
                        if owner.fail_refresh:
                            return self.respond(
                                {"error": "test-secret-in-provider-error"}, 500
                            )
                        return self.respond(
                            {
                                "access_token": "refreshed-test-token",
                                "token_type": "bearer",
                                "expires_in": 3600,
                            }
                        )
                    self.respond(
                        {
                            "access_token": "test-access-token",
                            "refresh_token": "test-refresh-secret",
                            "token_type": "bearer",
                            "expires_in": 3600,
                            "user_id_string": "test-user-42",
                        }
                    )
                elif url == MCP_URL:
                    method = payload["method"]
                    if method == "notifications/initialized":
                        self.send_response(202)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    if method == "initialize":
                        result = {
                            "protocolVersion": "2025-03-26",
                            "capabilities": {"tools": {}},
                            "serverInfo": {"name": "test-provider", "version": "1"},
                        }
                    elif method == "tools/list":
                        result = {
                            "tools": [
                                {"name": "use_figma", "inputSchema": {"type": "object"}}
                            ]
                        }
                    elif owner.fail_call:
                        return self.respond(
                            {"error": "test-secret-in-provider-error"}, 500
                        )
                    elif payload["params"]["name"] == "whoami":
                        result = {
                            "content": [
                                {
                                    "type": "text",
                                    "text": json.dumps(
                                        {"email": "figma-test@example.invalid"}
                                    ),
                                }
                            ]
                        }
                    else:
                        result = {
                            "content": [
                                {"type": "text", "text": '{"createdNodeIds":["1:2"]}'},
                                {
                                    "type": "image",
                                    "mimeType": "image/png",
                                    "data": "dGVzdA==",
                                },
                            ],
                            "isError": False,
                        }
                    self.respond(
                        {"jsonrpc": "2.0", "id": payload["id"], "result": result},
                        headers={"Mcp-Session-Id": "test-mcp-session"},
                    )
                else:
                    self.respond({}, 404)

        self.handler = Handler

    def browser(self, url, mode="success", before=None):
        self.browser_query = parse_qs(urlsplit(url).query)
        query = self.browser_query

        def callback():
            redirect = query["redirect_uri"][0]
            if before:
                before()
            if mode == "timeout":
                return
            values = {
                "state": query["state"][0],
                "iss": oauth.ISSUER,
                "code": "test-code",
            }
            attempts = []
            if mode == "invalid-state":
                attempts.append({**values, "state": "wrong-state"})
            if mode == "invalid-issuer":
                attempts.append({**values, "iss": "https://example.invalid"})
            if mode == "denied":
                values = {
                    "state": values["state"],
                    "iss": oauth.ISSUER,
                    "error": "access_denied",
                }
            attempts.append(values)
            for value in attempts:
                try:
                    with request.urlopen(
                        redirect + "?" + urlencode(value), timeout=4
                    ) as response:
                        self.callback_statuses.append(response.status)
                        self.callback_body = response.read().decode()
                except error.HTTPError as exc:
                    self.callback_statuses.append(exc.code)
                    exc.close()

        worker = threading.Thread(target=callback, daemon=True)
        worker.start()
        self.workers.append(worker)
        return True


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(Path(self.temp.name) / "auth")
        self.provider = Provider()
        self.server_context = serving(self.provider.handler)
        server = self.server_context.__enter__()
        self.addCleanup(lambda: self.server_context.__exit__(None, None, None))
        origin = f"http://127.0.0.1:{server.server_port}/"

        class ProviderHttp(Http):
            def send(inner, url, **kwargs):
                from urllib.parse import quote

                return super().send(origin + quote(url, safe=""), **kwargs)

        self.http = ProviderHttp()

    def login(self, mode="success", before=None):
        try:
            return oauth.connect(
                self.store,
                self.http,
                lambda url: self.provider.browser(url, mode, before),
                timeout=0.3 if mode == "timeout" else 3,
            )
        finally:
            for worker in self.provider.workers:
                worker.join(5)

    def test_pkce_login_health_and_logout(self):
        result = self.login()
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["account_id"], "test-user-42")
        self.assertEqual(oauth.health(self.store, self.http)["status"], "ok")
        exchange = next(r for r in self.provider.requests if r[1] == oauth.TOKEN)
        verifier = exchange[2]["code_verifier"][0]
        expected = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            .rstrip(b"=")
            .decode()
        )
        self.assertEqual(self.provider.browser_query["code_challenge"], [expected])
        self.assertEqual(
            exchange[3]["Authorization"],
            "Basic " + base64.b64encode(b"test-client:test-client-secret").decode(),
        )
        self.assertNotIn("test-code", self.provider.callback_body)
        self.store.disconnect()
        self.assertEqual(oauth.health(self.store, self.http)["status"], "need_login")
        self.assertNotIn(
            "test-access-token", self.store.path.read_text(encoding="utf-8")
        )

    def test_invalid_state_does_not_consume_login(self):
        self.login("invalid-state")
        self.assertEqual(self.provider.callback_statuses, [400, 200])

    def test_invalid_issuer_does_not_consume_login(self):
        self.login("invalid-issuer")
        self.assertEqual(self.provider.callback_statuses, [400, 200])

    def test_denial_and_timeout_leave_no_grant(self):
        for mode, expected in (
            ("denied", "figma_auth_denied"),
            ("timeout", "figma_auth_timeout"),
        ):
            with self.subTest(mode=mode), self.assertRaises(FigmaError) as raised:
                self.login(mode)
            self.assertEqual(raised.exception.code, expected)
            with self.store.locked():
                self.assertNotIn("grant", self.store.read())

    def test_registration_403_is_reported_before_opening_browser(self):
        self.provider.registration_status = 403
        with self.assertRaises(FigmaError) as raised:
            self.login()
        self.assertEqual(raised.exception.code, "figma_oauth_registration_rejected")
        self.assertIn("HTTP 403", raised.exception.native()["hint"])
        self.assertNotIn("file permissions", raised.exception.native()["hint"])
        self.assertEqual(self.provider.browser_query, {})
        with self.store.locked():
            self.assertNotIn("grant", self.store.read())

    def test_late_callback_cannot_restore_logged_out_credentials(self):
        with self.assertRaises(FigmaError) as raised:
            self.login(before=self.store.disconnect)
        self.assertEqual(raised.exception.code, "figma_auth_cancelled")
        with self.store.locked():
            self.assertNotIn("grant", self.store.read())

    def expire(self):
        with self.store.locked():
            data = self.store.read()
            data["grant"]["expires_at"] = time.time() - 1
            self.store.write(data)

    def test_refresh_keeps_unrotated_refresh_token(self):
        self.login()
        self.expire()
        grant = oauth.access(self.store, self.http)
        self.assertEqual(grant["access_token"], "refreshed-test-token")
        self.assertEqual(grant["refresh_token"], "test-refresh-secret")
        self.assertNotIn("refresh_pending", grant)

    def test_concurrent_refresh_has_one_owner(self):
        self.login()
        self.expire()
        results = []
        workers = [
            threading.Thread(
                target=lambda: results.append(oauth.access(self.store, self.http))
            )
            for _ in range(4)
        ]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(5)
        self.assertEqual(len(results), 4)
        self.assertEqual(self.provider.refresh_count, 1)

    def test_uncertain_refresh_is_not_replayed(self):
        self.login()
        self.expire()
        self.provider.fail_refresh = True
        with self.assertRaises(FigmaError):
            oauth.access(self.store, self.http)
        with self.assertRaises(FigmaError) as raised:
            oauth.access(self.store, self.http)
        self.assertEqual(raised.exception.code, "connector_auth_required")
        self.assertEqual(self.provider.refresh_count, 1)

    def test_live_tool_discovery_and_rich_results(self):
        self.login()
        remote = FigmaMcp("test-access-token", self.http).initialize()
        self.assertEqual(remote.list_tools()["tools"][0]["name"], "use_figma")
        result = remote.call("use_figma", {"script": "return {createdNodeIds:['1:2']}"})
        self.assertEqual(result["content"][1]["type"], "image")
        self.assertTrue(
            any(
                r[3].get("Mcp-Session-Id") == "test-mcp-session"
                for r in self.provider.requests
            )
        )

    def test_failed_write_is_not_replayed_or_exposed_as_login(self):
        self.login()
        self.provider.fail_call = True
        remote = FigmaMcp("test-access-token", self.http).initialize()
        with self.assertRaises(FigmaError) as raised:
            remote.call("use_figma", {"script": "test mutation"})
        self.assertEqual(raised.exception.code, "figma_http_error")
        self.assertNotIn("test-secret", raised.exception.message)
        writes = [
            r
            for r in self.provider.requests
            if isinstance(r[2], dict)
            and r[2].get("params", {}).get("name") == "use_figma"
        ]
        self.assertEqual(len(writes), 1)

    def test_snapshot_has_no_refresh_or_client_secrets_and_export_is_read_only(self):
        self.login()
        before = self.store.path.read_bytes()
        with patch.object(
            auth_provider,
            "local_configuration",
            return_value={"WEWORK_FIGMA_STATE_DIR": str(self.store.root)},
        ):
            snapshot = auth_provider.export_local()
        self.assertEqual(self.store.path.read_bytes(), before)
        self.assertNotIn("refresh_token", snapshot)
        self.assertNotIn("client", snapshot)
        self.assertNotIn("test-client-secret", json.dumps(snapshot))
        self.assertEqual(snapshot["account_id"], "test-user-42")

    def test_local_mcp_is_discoverable_and_returns_auth_identity_before_login(self):
        from figma_connector.mcp import dispatch

        catalog = dispatch(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, cli.invoke
        )
        self.assertEqual(len(catalog["result"]["tools"]), 2)
        with patch.dict(
            os.environ,
            {
                "WEWORK_FIGMA_STATE_DIR": str(self.store.root),
                "WEGENT_PLUGIN_AUTH_MODE": "local",
                "DEVICE_TYPE": "local",
            },
        ):
            result = dispatch(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "list_figma_tools", "arguments": {}},
                },
                cli.invoke,
            )
        error_result = json.loads(result["result"]["content"][0]["text"])
        self.assertEqual(error_result["code"], "connector_auth_required")
        self.assertEqual(error_result["pluginKey"], "wework-figma")
        self.assertEqual(error_result["connectorSlug"], "wework-figma-account")

    def test_cloud_command_delegates_before_any_local_credential_read(self):
        def delegated(*args):
            print(json.dumps({"ok": True, "result": {"tools": []}}))
            return 0

        with (
            patch.object(cli, "delegate_cloud_command", side_effect=delegated),
            patch.object(
                oauth, "access", side_effect=AssertionError("local access is forbidden")
            ),
            patch.dict(os.environ, {"WEGENT_PLUGIN_AUTH_MODE": "cloud"}),
        ):
            self.assertEqual(cli.invoke(["list-tools"]), {"tools": []})

    def test_cloud_with_missing_broker_mode_never_uses_local_credentials(self):
        with (
            patch.object(
                oauth, "access", side_effect=AssertionError("local access is forbidden")
            ),
            patch.dict(
                os.environ, {"DEVICE_TYPE": "cloud", "WEGENT_PLUGIN_AUTH_MODE": ""}
            ),
        ):
            with self.assertRaises(FigmaError) as raised:
                cli.invoke(["list-tools"])
        self.assertEqual(raised.exception.code, "plugin_auth_backend_unavailable")

    def test_expired_cloud_snapshot_does_not_attempt_refresh_or_network(self):
        snapshot = {
            "token": "test-access-token",
            "expires_at": time.time() - 1,
            "account_id": "test-user-42",
            "account_label": "test user",
            "scope": "mcp:connect",
        }
        with (
            patch.object(
                auth_provider,
                "FigmaMcp",
                side_effect=AssertionError("network is forbidden"),
            ),
            patch("sys.stdout", new_callable=io.StringIO) as output,
        ):
            auth_provider.execute(snapshot, ["list-tools"])
        self.assertEqual(
            json.loads(output.getvalue())["error"]["code"], "figma_account_expired"
        )
        self.assertNotIn("test-access-token", output.getvalue())

    def test_native_export_uses_private_socket_not_stdout(self):
        self.login()
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            listener.settimeout(5)
            nonce, received = secrets.token_bytes(32), []

            def receive():
                with (
                    listener.accept()[0] as connection,
                    connection.makefile("rb") as stream,
                ):
                    self.assertEqual(stream.read(32), nonce)
                    length = struct.unpack("!I", stream.read(4))[0]
                    received.append(json.loads(stream.read(length)))

            worker = threading.Thread(target=receive)
            worker.start()
            environment = {
                **os.environ,
                "WEGENT_PLUGIN_AUTH_PORT": str(listener.getsockname()[1]),
                "WEGENT_PLUGIN_AUTH_LOCAL_CONFIGURATION": json.dumps(
                    {"WEWORK_FIGMA_STATE_DIR": str(self.store.root)}
                ),
                "PYTHONUTF8": "1",
            }
            environment.pop("WEGENT_PLUGIN_AUTH_FD", None)
            result = subprocess.run(
                [sys.executable, str(SCRIPTS / "account-auth.py"), "export"],
                input=nonce,
                capture_output=True,
                env=environment,
                timeout=6,
            )
            worker.join(5)
        self.assertEqual(result.returncode, 0, result.stdout.decode())
        self.assertEqual(json.loads(result.stdout)["accountId"], "test-user-42")
        self.assertNotIn(b"test-access-token", result.stdout + result.stderr)
        self.assertEqual(received[0]["credential"]["token"], "test-access-token")
        self.assertNotIn("test-refresh-secret", json.dumps(received))

    def test_cloud_sdk_uses_installed_identity_and_broker_without_local_fallback(self):
        calls = []

        class Broker(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                calls.append(
                    json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                )
                data = json.dumps(
                    {
                        "stdout": json.dumps(
                            {"ok": True, "result": {"tools": [{"name": "use_figma"}]}}
                        )
                    }
                ).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        capabilities = Path(self.temp.name) / "executor/capabilities"
        capabilities.mkdir(parents=True)
        (capabilities / "manifest-v2.json").write_text(
            json.dumps(
                {
                    "plugins": {
                        "wework-figma": {
                            "managed": True,
                            "enabled": True,
                            "installed_plugin_id": 42,
                            "store_path": str(PLUGIN),
                        }
                    }
                }
            )
        )
        with serving(Broker) as server:
            env = {
                "WEGENT_PLUGIN_AUTH_MODE": "cloud",
                "WEGENT_EXECUTOR_HOME": str(capabilities.parent),
                "WEGENT_PLUGIN_AUTH_BROKER": f"http://127.0.0.1:{server.server_port}/v1/run",
                "WEGENT_PLUGIN_AUTH_BROKER_TOKEN": "f" * 64,
            }
            with (
                patch.dict(os.environ, env),
                patch.object(
                    oauth,
                    "access",
                    side_effect=AssertionError("No local credential access"),
                ),
            ):
                self.assertEqual(
                    cli.invoke(["list-tools"])["tools"][0]["name"], "use_figma"
                )
        self.assertEqual(calls[0]["installed_plugin_id"], 42)
        self.assertEqual(calls[0]["connector_slug"], "wework-figma-account")
        self.assertNotIn("token", json.dumps(calls))

    def test_stdio_launcher_keeps_auth_management_out_of_tools(self):
        messages = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "list_figma_tools", "arguments": {}},
            },
        ]
        env = {
            **os.environ,
            "WEWORK_FIGMA_STATE_DIR": str(self.store.root),
            "WEGENT_PLUGIN_AUTH_MODE": "local",
            "DEVICE_TYPE": "local",
        }
        result = subprocess.run(
            ["node", str(SCRIPTS / "mcp-launcher.mjs")],
            input="\n".join(json.dumps(m) for m in messages) + "\n",
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            timeout=12,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        replies = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual(
            {t["name"] for t in replies[1]["result"]["tools"]},
            {"list_figma_tools", "call_figma_tool"},
        )
        self.assertEqual(
            json.loads(replies[2]["result"]["content"][0]["text"])["connectorSlug"],
            "wework-figma-account",
        )

    def test_private_adapter_rejects_management_commands(self):
        result = subprocess.run(
            [sys.executable, str(SCRIPTS / "account-auth.py"), "run", "disconnect"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(
            json.loads(result.stdout)["code"], "plugin_auth_adapter_failed"
        )

    def test_store_fencing_works_across_processes(self):
        code = "import sys;sys.path.insert(0,sys.argv[1]);from figma_connector.storage import Store;s=Store(sys.argv[2]);[s.begin() for _ in range(20)]"
        workers = [
            subprocess.Popen(
                [sys.executable, "-c", code, str(SCRIPTS), str(self.store.root)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            for _ in range(2)
        ]
        for worker in workers:
            stdout, stderr = worker.communicate(timeout=10)
            self.assertEqual(worker.returncode, 0, stderr.decode())
            self.assertEqual(stdout, b"")
        with self.store.locked():
            self.assertEqual(self.store.read()["generation"], 40)


class NativeStatusTests(unittest.TestCase):
    def invoke_native(self, action):
        with patch("sys.stdout", new_callable=io.StringIO) as output:
            code = cli.main([action])
        return code, json.loads(output.getvalue())

    def test_connect_error_hint_survives_host_projection(self):
        failure = FigmaError(
            "figma_oauth_registration_rejected", "Registration failed with HTTP 403."
        )
        with (
            patch.dict(os.environ, {"WEGENT_PLUGIN_AUTH_MODE": "local"}),
            patch.object(oauth, "connect", side_effect=failure),
        ):
            code, response = self.invoke_native("connect")
        self.assertEqual(code, 1)
        # Match the fields retained by the host's normalize_status_response.
        projected = {key: response[key] for key in ("status", "hint")}
        self.assertEqual(projected["status"], "error")
        self.assertIn("figma_oauth_registration_rejected", projected["hint"])
        self.assertIn("HTTP 403", projected["hint"])

    def test_health_missing_auth_has_hint_and_identity(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.dict(
                os.environ,
                {
                    "WEWORK_FIGMA_STATE_DIR": temporary,
                    "WEGENT_PLUGIN_AUTH_MODE": "local",
                },
            ),
        ):
            code, response = self.invoke_native("health")
        self.assertEqual(code, 0)
        self.assertEqual(response["status"], "need_login")
        self.assertIn("connector_auth_required", response["hint"])
        self.assertEqual(response["connectorSlug"], "wework-figma-account")

    def test_unexpected_error_hint_does_not_expose_exception(self):
        with (
            patch.dict(os.environ, {"WEGENT_PLUGIN_AUTH_MODE": "local"}),
            patch.object(
                oauth, "connect", side_effect=RuntimeError("synthetic-client-secret")
            ),
        ):
            code, response = self.invoke_native("connect")
        self.assertEqual(code, 1)
        self.assertIn("figma_internal_error", response["hint"])
        self.assertNotIn("synthetic-client-secret", json.dumps(response))

    def test_cloud_mode_has_explanatory_hint_without_opening_oauth(self):
        with (
            patch.dict(os.environ, {"WEGENT_PLUGIN_AUTH_MODE": "cloud"}),
            patch.object(oauth, "connect") as connect,
        ):
            code, response = self.invoke_native("connect")
        self.assertEqual(code, 1)
        self.assertIn("figma_login_requires_source_device", response["hint"])
        connect.assert_not_called()

    def test_oauth_health_error_retains_hint(self):
        failure = FigmaError("figma_network_error", "Figma could not be reached.")
        with patch.object(oauth, "access", side_effect=failure):
            response = oauth.health()
        self.assertEqual(response["status"], "error")
        self.assertIn("figma_network_error", response["hint"])


class HttpBoundaryTests(unittest.TestCase):
    def test_redirect_does_not_forward_bearer_credentials(self):
        calls = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                calls.append(self.path)
                self.send_response(302)
                self.send_header(
                    "Location", f"http://127.0.0.1:{self.server.server_port}/leak"
                )
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self):
                calls.append(self.path)
                self.send_response(200)
                self.end_headers()

        with serving(Handler) as server, self.assertRaises(FigmaError):
            Http().send(
                f"http://127.0.0.1:{server.server_port}/redirect",
                data=b"{}",
                headers={"Authorization": "Bearer test-access-token"},
            )
        self.assertEqual(calls, ["/redirect"])

    def test_sse_finishes_at_matching_response_without_waiting_for_stream_close(self):
        sent, release, finished, responses = (
            threading.Event(),
            threading.Event(),
            threading.Event(),
            [],
        )

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(
                    b': keepalive\n\ndata: {"jsonrpc":"2.0","id":7,"result":{"ok":true}}\n\n'
                )
                self.wfile.flush()
                sent.set()
                release.wait(5)

        with serving(Handler) as server:

            def send():
                try:
                    responses.append(
                        Http().send(
                            f"http://127.0.0.1:{server.server_port}/mcp",
                            data=b"{}",
                            rpc_id=7,
                            timeout=4,
                        )[0]
                    )
                finally:
                    finished.set()

            worker = threading.Thread(target=send, daemon=True)
            worker.start()
            self.assertTrue(sent.wait(2))
            try:
                self.assertTrue(
                    finished.wait(2),
                    "The client waited for SSE EOF instead of the matching response",
                )
            finally:
                release.set()
                worker.join(5)
        self.assertIn(b'"id": 7', responses[0])

    def test_permission_and_rate_limit_errors_are_not_login_errors(self):
        for status, code in (
            (403, "figma_access_denied"),
            (404, "figma_not_found"),
            (429, "figma_rate_limited"),
        ):

            class Handler(BaseHTTPRequestHandler):
                def log_message(self, *args):
                    pass

                def do_GET(self):
                    self.send_response(status)
                    self.send_header("Content-Length", "0")
                    self.end_headers()

            with (
                self.subTest(status=status),
                serving(Handler) as server,
                self.assertRaises(FigmaError) as raised,
            ):
                Http().send(f"http://127.0.0.1:{server.server_port}/mcp")
            self.assertEqual(raised.exception.code, code)


if __name__ == "__main__":
    unittest.main()
