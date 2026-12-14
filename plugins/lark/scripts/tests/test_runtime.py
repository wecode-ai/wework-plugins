import contextlib
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import lark_cli
import local_auth
import native_runtime as native
from wegent_plugin_auth import AuthError


class RuntimeTests(unittest.TestCase):
    def test_scope_requests_are_bounded_and_validated(self):
        lark_cli.validate_scopes(["--scope", "im:message:readonly offline_access"])
        for value in (
            None,
            "--scope",
            [],
            ["--scope"],
            ["--scope", 1],
            ["--app-secret", "bad"],
            ["--scope", "x\n"],
            ["--scope", "x"] * 5,
        ):
            with self.assertRaises(AuthError):
                lark_cli.validate_scopes(value)

    def test_identity_routing_is_explicit(self):
        self.assertEqual(lark_cli.identity(["im", "--as", "bot"]), "bot")
        self.assertEqual(lark_cli.identity(["im", "--as=user"]), "user")
        with self.assertRaises(AuthError):
            lark_cli.identity(["im", "--as"])

    def test_managed_commands_cannot_start_a_second_login(self):
        for args in (
            ["auth", "login"],
            ["config", "init"],
            ["profile", "switch"],
            ["event", "consume", "im.message.receive_v1"],
        ):
            with self.assertRaises(AuthError):
                lark_cli.business_args(args)
        self.assertEqual(lark_cli.business_args(["auth", "status"]), ["account-status"])

    def test_browser_only_opens_official_verification_origins(self):
        self.assertEqual(
            list(
                local_auth.verification_urls(
                    "https://accounts.feishu.cn/oauth/verify?code=synthetic"
                )
            ),
            ["https://accounts.feishu.cn/oauth/verify?code=synthetic"],
        )
        for value in (
            "https://evil.invalid",
            "https://accounts.feishu.cn.evil.invalid",
            "https://user@accounts.feishu.cn",
            "https://accounts.feishu.cn:444/",
        ):
            self.assertEqual(list(local_auth.verification_urls(value)), [])

    def test_failed_relogin_preserves_receipt(self):
        with tempfile.TemporaryDirectory() as directory:
            receipt = Path(directory) / "receipt.json"
            receipt.touch()
            with patch.object(
                native, "context", return_value={"user": "account"}
            ), patch.object(native, "receipt", return_value=receipt), patch.object(
                native, "invoke", return_value=subprocess.CompletedProcess([], 1)
            ), patch.object(
                local_auth, "browser_flow", side_effect=AuthError("failed")
            ):
                with self.assertRaises(AuthError):
                    local_auth.login_locked()
                self.assertTrue(receipt.exists())

    def test_managed_health_does_not_read_tokens(self):
        with tempfile.TemporaryDirectory() as directory:
            receipt = Path(directory) / "receipt.json"
            receipt.touch()
            with patch.object(native, "locked", contextlib.nullcontext), patch.object(
                native, "context", return_value={"user": "account"}
            ), patch.object(native, "receipt", return_value=receipt), patch.object(
                native, "invoke", side_effect=AssertionError("local token probe")
            ), patch.object(
                local_auth, "run_account_command", return_value='{"status":"ok","accountId":"account"}'
            ) as run:
                self.assertEqual(local_auth.action("health")["managedState"], "ready")
                run.side_effect = AuthError("plugin_auth_reconnect_required")
                self.assertEqual(local_auth.action("health")["status"], "need_login")
                for code in ("plugin_auth_device_not_granted", "plugin_auth_broker_unavailable"):
                    run.side_effect = AuthError(code)
                    with self.assertRaisesRegex(AuthError, code):
                        local_auth.action("health")

    def test_fresh_login_proof_is_bound_to_attempt_and_verified_account(self):
        attempt = "a" * 64
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / attempt
            source.mkdir()
            context = {
                "purpose": "managed_recovery", "action_scope": "managed",
                "use_keyring": False, "attempt_id": attempt,
                "source_configuration": {native.SOURCE: str(source)},
                "account_id": "feishu:app:new",
            }
            receipt = Path(directory) / "receipt.json"
            receipt.touch()
            with (
                patch.dict(os.environ, WEGENT_PLUGIN_AUTH_CONTEXT=json.dumps(context)),
                patch.object(native, "locked", contextlib.nullcontext),
                patch.object(native, "context", return_value={"user":"feishu:app:old", "bot":"feishu:app"}),
                patch.object(native, "receipt", return_value=receipt),
                patch.object(local_auth, "browser_flow") as browser,
                patch.object(native, "invoke", return_value=subprocess.CompletedProcess(
                    [], 0, b'{"account_id":"feishu:app:new"}'
                )) as probe,
            ):
                self.assertEqual(native.environment(recovery=True)[native.SOURCE], str(source))
                self.assertNotIn(native.SOURCE, native.environment(source=False))
                self.assertEqual(local_auth.action("login"), {"status": "ok"})
                browser.assert_called_once_with(["auth", "login", "--recommend", "--json"])
                probe.assert_not_called()
                result = local_auth.action("health")
                self.assertEqual(result["attempt_id"], attempt)
                self.assertEqual(result["account_id"], "feishu:app:new")
                self.assertTrue(result["oauth_ready"])
                self.assertEqual(result["actionScope"], "managed")
                self.assertTrue(receipt.exists())
                probe.return_value.stdout = b'{"account_id":"feishu:app:old"}'
                with self.assertRaisesRegex(AuthError, "account_mismatch"):
                    local_auth.action("health")
                for invalid in (
                    {"attempt_id": "b" * 64}, {"use_keyring": True},
                    {"action_scope": "local"}, {"source_configuration": {}},
                ):
                    os.environ["WEGENT_PLUGIN_AUTH_CONTEXT"] = json.dumps({**context, **invalid})
                    with self.assertRaisesRegex(AuthError, "invalid_local_configuration"):
                        local_auth.action("login")
                self.assertEqual(browser.call_count, 1)

    def test_pending_scopes_only_consumed_by_verified_attempt(self):
        bot = "feishu:app"
        account = bot + ":expected"
        scopes = ["--scope", "im:message:readonly"]
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(native, "state_root", return_value=Path(directory)),
            patch.object(native, "context", return_value={"bot": bot}),
            patch.object(local_auth, "browser_flow") as browser,
            patch.object(native, "invoke") as probe,
            patch.dict(os.environ),
        ):
            request = native.receipt(bot).with_suffix(".scopes.json")
            lark_cli.scope_request(scopes, bot)
            for index, outcome in enumerate(
                ("wrong", "missing", "replaced", "success")
            ):
                attempt = f"{index:064x}"
                source = Path(directory) / attempt
                source.mkdir()
                os.environ["WEGENT_PLUGIN_AUTH_CONTEXT"] = json.dumps(
                    {
                        "purpose": "managed_recovery",
                        "action_scope": "managed",
                        "use_keyring": False,
                        "attempt_id": attempt,
                        "source_configuration": {native.SOURCE: str(source)},
                        "account_id": account,
                    }
                )
                self.assertEqual(local_auth.action("login")["status"], "ok")
                browser.assert_called_with(["auth", "login", *scopes, "--json"])
                self.assertTrue(
                    request.exists(), "browser success is not account proof"
                )
                if outcome == "replaced":
                    # Another request can have the same arguments but a newer owner.
                    lark_cli.scope_request(scopes, bot)
                identity = bot + ":other" if outcome == "wrong" else account
                probe.return_value = subprocess.CompletedProcess(
                    [],
                    int(outcome == "missing"),
                    json.dumps({"account_id": identity}).encode(),
                )
                if outcome in ("wrong", "missing"):
                    code = (
                        "account_mismatch"
                        if outcome == "wrong"
                        else "account_unverified"
                    )
                    with self.assertRaisesRegex(AuthError, code):
                        local_auth.action("health")
                else:
                    # A concurrent local command holds the profile lock.
                    with native.locked():
                        self.assertTrue(local_auth.action("health")["oauth_ready"])
                if outcome != "success":
                    self.assertEqual(json.loads(request.read_text()), scopes)
                else:
                    self.assertFalse(request.exists())

    def test_host_binding_routes_user_only_and_managed_logout_spares_local_login(self):
        binding = {"account_id": "lark:app:managed", "connection_id": "connection"}
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(native, "locked", contextlib.nullcontext),
            patch.object(native, "context", return_value={"user": "lark:app:local"}),
            patch.object(native, "state_root", return_value=Path(directory)),
            patch.object(
                native, "managed_binding", return_value=binding
            ) as binding_lookup,
            patch.object(
                native, "invoke", return_value=subprocess.CompletedProcess([], 0)
            ) as local,
            patch.object(lark_cli, "run_account_command", return_value="") as run,
            patch.dict(os.environ, WEGENT_PLUGIN_AUTH_MODE="local"),
        ):
            local_receipt = native.receipt("lark:app:local")
            managed_receipt = native.receipt(binding["account_id"])
            local_receipt.touch()
            managed_receipt.touch()
            self.assertEqual(lark_cli.main(["docs", "--as", "user"]), 0)
            self.assertEqual(run.call_args.kwargs["account_id"], binding["account_id"])
            os.environ["WEGENT_PLUGIN_AUTH_CONTEXT"] = '{"action_scope":"managed"}'
            self.assertEqual(local_auth.action("logout")["status"], "ok")
            self.assertTrue(local_receipt.exists())
            self.assertFalse(managed_receipt.exists())
            # The host may remove the binding before invoking the logout callback.
            binding_lookup.return_value = None
            self.assertEqual(local_auth.action("logout")["status"], "ok")
            self.assertTrue(local_receipt.exists())
            local.assert_not_called()
            self.assertEqual(lark_cli.main(["docs", "--as", "bot"]), 0)
            local.assert_called_once_with(["local", "docs", "--as", "bot"])
            os.environ["WEGENT_PLUGIN_AUTH_CONTEXT"] = '{"action_scope":"local"}'
            self.assertEqual(local_auth.action("logout")["status"], "ok")
            local.assert_called_with(["local-clear"], capture=True)
            run.assert_called_once()

    def test_managed_logout_after_unbind_clears_only_the_requested_account(self):
        account = "feishu:app:target"
        other = "feishu:app:other"
        context = {"purpose": "local", "action_scope": "managed", "account_id": account}
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(native, "state_root", return_value=Path(directory)),
            patch.object(native, "context", return_value={"user": other}) as profile,
            patch.object(native, "managed_binding", return_value=None) as binding,
            patch.object(
                native, "invoke", return_value=subprocess.CompletedProcess([], 0)
            ) as local,
            patch.object(lark_cli, "run_account_command") as broker,
            patch.dict(
                os.environ,
                WEGENT_PLUGIN_AUTH_CONTEXT=json.dumps(context),
                WEGENT_PLUGIN_AUTH_MODE="local",
            ),
        ):
            native.receipt(account).touch()
            native.receipt(other).touch()
            # A changed binding must fence a late callback.
            binding.return_value = {"account_id": other, "connection_id": "new"}
            with self.assertRaisesRegex(AuthError, "account_mismatch"):
                local_auth.action("logout")
            binding.return_value = None
            with patch.dict(
                os.environ,
                WEGENT_PLUGIN_AUTH_CONTEXT=json.dumps(
                    dict(context, account_id="other:app:target")
                ),
            ):
                with self.assertRaisesRegex(AuthError, "account_mismatch"):
                    local_auth.action("logout")
            self.assertEqual(native.managed_user(account), account)
            for _ in range(2):
                self.assertEqual(local_auth.action("logout")["status"], "ok")
                self.assertIsNone(native.managed_user(account))
                self.assertEqual(native.managed_user(other), other)
            local.assert_not_called()
            profile.return_value = {"user": account}
            self.assertEqual(lark_cli.main(["docs", "--as", "user"]), 0)
            local.assert_called_once_with(["local", "docs", "--as", "user"])
            broker.assert_not_called()

    def test_cloud_process_only_sends_public_broker_request(self):
        for manifest_name in ("manifest.json", "manifest-v2.json"):
            with self.subTest(manifest=manifest_name):
                self._assert_cloud_process_only_sends_public_broker_request(manifest_name)

    def _assert_cloud_process_only_sends_public_broker_request(self, manifest_name):
        requests = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                requests.append(
                    json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                )
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"stdout":"{\\"status\\":\\"ok\\"}"}')

        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            capabilities = home / "executor/capabilities"
            capabilities.mkdir(parents=True)
            (capabilities / manifest_name).write_text(
                json.dumps(
                    {
                        "plugins": {
                            "lark": {
                                "managed": True,
                                "enabled": True,
                                "installed_plugin_id": 123,
                                "store_path": str(SCRIPTS.parent),
                            }
                        }
                    }
                )
            )
            server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            env = {
                **os.environ,
                "HOME": str(home),
                "USERPROFILE": str(home),
                "WEGENT_EXECUTOR_HOME": str(home / "executor"),
                "WEGENT_PLUGIN_AUTH_MODE": "cloud",
                "WEGENT_PLUGIN_AUTH_BROKER": f"http://127.0.0.1:{server.server_port}/v1/run",
                "WEGENT_PLUGIN_AUTH_BROKER_TOKEN": "a" * 64,
            }
            try:
                for args, slug in [
                    (["im", "messages", "list"], "lark"),
                    (["im", "messages", "list", "--as", "bot"], "lark-app"),
                    (["--ready"], "lark"),
                ]:
                    result = subprocess.run(
                        [sys.executable, str(SCRIPTS / "lark_cli.py"), *args],
                        env=env,
                        capture_output=True,
                        timeout=15,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr.decode())
                    self.assertEqual(requests[-1]["connector_slug"], slug)
                    self.assertEqual(requests[-1]["installed_plugin_id"], 123)
                    self.assertNotIn("credential", requests[-1])
                self.assertFalse((home / ".wegent-executor").exists())
            finally:
                server.shutdown()
                server.server_close()

    def test_source_lock_blocks_another_real_process(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            env = {**os.environ, "HOME": str(home), "USERPROFILE": str(home)}
            code = f"import sys;sys.path.insert(0,{str(SCRIPTS)!r});import native_runtime as n;\nwith n.locked(): print('locked',flush=True);sys.stdin.read()"
            child = subprocess.Popen(
                [sys.executable, "-c", code],
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
            )
            try:
                self.assertEqual(child.stdout.readline().rstrip(b"\r\n"), b"locked")
                # A local login must not serialize independent recovery transfers.
                source = home / ("d" * 64)
                source.mkdir()
                isolated = subprocess.run(
                    [
                        sys.executable, "-c",
                        f"import sys;sys.path.insert(0,{str(SCRIPTS)!r});import native_runtime as n;\n"
                        f"with n.locked({{'source_configuration':{{n.SOURCE:{str(source)!r}}}}}): print('independent')",
                    ],
                    env=env, capture_output=True, timeout=5, check=True,
                )
                self.assertEqual(isolated.stdout.strip(), b"independent")
                probe = subprocess.Popen(
                    [
                        sys.executable,
                        "-c",
                        f"import sys;sys.path.insert(0,{str(SCRIPTS)!r});import native_runtime as n;\nwith n.locked(): print('entered',flush=True)",
                    ],
                    env=env,
                    stdout=subprocess.PIPE,
                )
                time.sleep(0.15)
                self.assertIsNone(probe.poll())
                child.communicate(timeout=5)
                out, _ = probe.communicate(timeout=5)
                self.assertEqual(out.rstrip(b"\r\n"), b"entered")
            finally:
                if child.poll() is None:
                    child.kill()
                    child.communicate()
