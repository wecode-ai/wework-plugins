import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1] / "plugins/dingtalk"
sys.path.insert(0, str(ROOT / "scripts"))
import dws


class PublicEntryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.home = Path(self.temporary.name)
        capabilities = self.home / "capabilities"
        capabilities.mkdir()
        (capabilities / "manifest-v2.json").write_text(
            json.dumps(
                {
                    "plugins": {
                        "dingtalk": {
                            "managed": True,
                            "enabled": True,
                            "store_path": str(ROOT),
                            "installed_plugin_id": 41,
                        }
                    }
                }
            )
        )
        self.calls = []
        self.on_request = None
        self.reply = {"stdout": '{"result":"business-result"}'}
        self.status = 200
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                fixture.calls.append(
                    (
                        self.path,
                        json.loads(
                            self.rfile.read(int(self.headers["Content-Length"]))
                        ),
                    )
                )
                if fixture.on_request:
                    body = fixture.calls[-1][1]
                    directory = Path(body["working_directory"]).resolve()
                    if not directory.is_relative_to(fixture.home.resolve()):
                        self.send_error(400)
                        return
                    fixture.on_request(body)
                self.send_response(fixture.status)
                self.end_headers()
                self.wfile.write(json.dumps(fixture.reply).encode())

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.environment = {
            **os.environ,
            "HOME": str(self.home),
            "USERPROFILE": str(self.home),
            "DWS_CONFIG_DIR": str(self.home / ".dws"),
            "WEGENT_EXECUTOR_HOME": str(self.home),
            "WEGENT_PLUGIN_AUTH_MODE": "cloud",
            "WEGENT_PLUGIN_AUTH_BROKER": f"http://127.0.0.1:{self.server.server_port}/v1/run",
            "WEGENT_PLUGIN_AUTH_BROKER_TOKEN": "a" * 64,
        }
        self.environment.pop("WEGENT_DWS_RESOLVING", None)

    def invoke(self, args, environment=None):
        return subprocess.run(
            [sys.executable, str(ROOT / "scripts/dws.py"), *args],
            env=environment or self.environment,
            text=True,
            capture_output=True,
            timeout=10,
        )

    def test_cloud_command_preserves_arguments_and_only_returns_business_output(self):
        arguments = [
            "todo",
            "task",
            "get",
            "--task-id",
            "value & echo unwanted",
            "--account-id",
            "corp:alice",
        ]
        result = self.invoke(arguments)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"result": "business-result"})
        path, body = self.calls[0]
        self.assertEqual(path, "/v1/run")
        self.assertEqual(body["args"], arguments[:-2])
        self.assertEqual(body["account_id"], "corp:alice")
        self.assertEqual(body["installed_plugin_id"], 41)
        self.assertEqual(
            set(body),
            {
                "installed_plugin_id",
                "connector_slug",
                "account_id",
                "args",
                "working_directory",
            },
        )

    def test_legacy_only_cloud_command_dispatches_the_managed_installation(self):
        capabilities = self.home / "capabilities"
        (capabilities / "manifest-v2.json").rename(capabilities / "manifest.json")
        result = self.invoke(["todo", "task", "get"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"result": "business-result"})
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0][1]["installed_plugin_id"], 41)
        self.assertEqual(self.calls[0][1]["args"], ["todo", "task", "get"])
        self.assertFalse((self.home / ".dws").exists())

    MEDIA_ARGS = [
        "--type",
        "mediaId",
        "--resource-id",
        "@resource",
        "--message-id",
        "message==",
        "--open-conversation-id",
        "conversation==",
    ]

    def run_media_wrapper(
        self, workspace: Path, *extra: str
    ) -> subprocess.CompletedProcess:
        if os.name == "nt":
            command = [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(ROOT / "scripts/run-dws.ps1"),
            ]
        else:
            command = ["/bin/sh", str(ROOT / "scripts/run-dws.sh")]
        return subprocess.run(
            [
                *command,
                "chat",
                "message",
                "download-media",
                "--account-id",
                "corp:alice",
                *self.MEDIA_ARGS,
                *extra,
                "--format",
                "json",
            ],
            cwd=workspace,
            env=self.environment,
            text=True,
            capture_output=True,
            timeout=15,
        )

    def test_download_media_wrapper_uses_one_bound_download_and_preserves_output(self):
        workspace = self.home / "work space"
        workspace.mkdir()
        image = b"fixture-image"

        def download(body):
            if body["args"][:2] != ["chat", "+messages-resource-download"]:
                self.status = 400
                self.reply = {"error": "plugin_auth_execution_failed"}
                return
            (Path(body["working_directory"]) / "original.png").write_bytes(image)
            self.reply = {
                "stdout": json.dumps(
                    {
                        "localPath": "original.png",
                        "sizeBytes": len(image),
                    }
                )
            }

        self.on_request = download
        for flags, name in [
            (["--output", "./photo.png"], "photo.png"),
            (["--output=./my image.png"], "my image.png"),
            ([], "original.png"),
        ]:
            with self.subTest(flags=flags):
                self.calls.clear()
                result = self.run_media_wrapper(workspace, *flags)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(len(self.calls), 1)
                body = self.calls[0][1]
                self.assertEqual(body["connector_slug"], "dingtalk-access")
                self.assertEqual(body["account_id"], "corp:alice")
                directory = Path(body["working_directory"])
                self.assertEqual(
                    directory.parent if flags else directory, workspace.resolve()
                )
                self.assertEqual(
                    body["args"],
                    [
                        "chat",
                        "+messages-resource-download",
                        *self.MEDIA_ARGS,
                        "--format",
                        "json",
                    ],
                )
                self.assertEqual(
                    json.loads(result.stdout),
                    {
                        "success": True,
                        "localPath": name,
                        "sizeBytes": len(image),
                        "output": "./" + name if flags else name,
                    },
                )
                self.assertEqual((workspace / name).read_bytes(), image)
                (workspace / name).unlink()
                self.assertEqual(list(workspace.iterdir()), [])

    def test_download_media_rejects_unsafe_output_and_overwrite_before_broker(self):
        workspace = self.home / "work"
        workspace.mkdir()
        existing = workspace / "photo.png"
        existing.write_bytes(b"original")
        result = self.run_media_wrapper(workspace, "--output", "./photo.png")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(
            json.loads(result.stdout)["error"], "dingtalk_media_file_exists"
        )
        self.assertEqual(self.calls, [])
        self.assertEqual(list(workspace.iterdir()), [existing])
        self.assertEqual(existing.read_bytes(), b"original")
        with patch.object(dws, "run_account_command") as broker:
            for path in ["../outside", str(self.home / "outside"), "C:\\outside.png"]:
                with self.subTest(path=path), self.assertRaisesRegex(
                    dws.AuthError, "dingtalk_invalid_media_filename"
                ):
                    dws.download_media(None, [*self.MEDIA_ARGS, "--output", path])
            broker.assert_not_called()
        for flags in [
            ["--overwrite=true"],
            ["--output=a", "--output=b"],
            ["--token=override"],
            ["--msg-id=other"],
            ["--output=--overwrite"],
        ]:
            with self.subTest(flags=flags), self.assertRaises(dws.AuthError):
                dws.media_arguments([*self.MEDIA_ARGS, *flags])

    def test_download_media_cleanup_on_failure_and_concurrent_publication(self):
        workspace = self.home / "work"
        workspace.mkdir()
        target = workspace / "photo.png"

        def download(body):
            (Path(body["working_directory"]) / "image.png").write_bytes(b"partial")
            if self.status == 200:
                target.write_bytes(b"other writer")

        self.on_request = download
        self.status = 400
        self.reply = {"error": "plugin_auth_reconnect_required"}
        failed = self.run_media_wrapper(workspace, "--output", "./photo.png")
        self.assertEqual(failed.returncode, 1)
        self.assertEqual(json.loads(failed.stdout), self.reply)
        self.assertEqual(list(workspace.iterdir()), [])

        self.status = 200
        self.reply = {"stdout": '{"localPath":"image.png","sizeBytes":7}'}
        conflict = self.run_media_wrapper(workspace, "--output", "./photo.png")
        self.assertEqual(conflict.returncode, 1)
        self.assertEqual(
            json.loads(conflict.stdout)["error"], "dingtalk_media_file_exists"
        )
        self.assertEqual(target.read_bytes(), b"other writer")
        self.assertEqual(list(workspace.iterdir()), [target])
        self.assertEqual(len(self.calls), 2)

    def test_download_media_rejects_untrusted_paths_and_incomplete_files(self):
        workspace = self.home / "work"
        workspace.mkdir()
        (workspace / "unrelated").write_bytes(b"secret")
        for path in ("../unrelated", "partial"):
            with self.subTest(path=path):
                self.on_request = lambda body: (
                    Path(body["working_directory"]) / "partial"
                ).write_bytes(b"x")
                self.reply = {
                    "stdout": json.dumps(
                        {"localPath": path, "sizeBytes": 6, "downloadUrl": "sensitive"}
                    )
                }
                result = self.run_media_wrapper(workspace, "--output=./photo.png")
                self.assertEqual(result.returncode, 1)
                self.assertNotIn("sensitive", result.stdout + result.stderr)
                self.assertEqual(list(workspace.iterdir()), [workspace / "unrelated"])

    def test_local_download_media_keeps_native_output_flag(self):
        args = ["chat", "message", "download-media", "--output", "./folder/photo.png"]
        with patch.dict(os.environ, {"WEGENT_PLUGIN_AUTH_MODE": "local"}), patch.object(
            dws, "run_local", return_value=0
        ) as local:
            self.assertEqual(dws.main(args), 0)
        local.assert_called_once_with(args, None)
        self.assertEqual(self.calls, [])

    def test_cloud_failures_never_start_local_install_or_login(self):
        self.status = 400
        self.reply = {"error": "plugin_auth_device_not_granted"}
        result = self.invoke(["todo", "task", "get"])
        self.assertEqual(result.returncode, 1)
        self.assertIn("plugin_auth_device_not_granted", result.stdout)
        self.assertFalse((self.home / ".dws").exists())
        environment = {
            **self.environment,
            "WEGENT_PLUGIN_AUTH_BROKER": "https://untrusted.invalid/v1/run",
        }
        result = self.invoke(["auth", "login"], environment)
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("untrusted.invalid", result.stdout + result.stderr)
        self.assertEqual(len(self.calls), 1)

    def test_managed_readiness_checks_the_platform_without_starting_local_auth(self):
        result = self.invoke(["plugin-health"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls[0][1]["args"], ["account-status"])
        self.assertFalse((self.home / ".dws").exists())

    def test_legacy_receipts_never_force_local_commands_through_broker(self):
        receipts = self.home / ".dws/wegent-transfers"
        receipts.mkdir(parents=True)
        for contents in ('{"version":1,"state":"detached"}',
                         '{"version":1,"state":"prepared"}', 'invalid-json'):
            (receipts / ("b" * 64 + ".json")).write_text(contents)
            environment = {**self.environment, "WEGENT_PLUGIN_AUTH_MODE": "local"}
            environment.pop("WEGENT_PLUGIN_AUTH_BROKER")
            environment.pop("WEGENT_PLUGIN_AUTH_BROKER_TOKEN")
            with patch.dict(os.environ, environment, clear=True), patch.object(
                dws, "run_local", return_value=0
            ) as local:
                self.assertEqual(dws.main(["todo", "task", "get"]), 0)
            local.assert_called_once()
        self.assertEqual(self.calls, [])

    def test_cloud_without_broker_never_falls_back_to_local(self):
        environment = dict(self.environment)
        environment.pop("WEGENT_PLUGIN_AUTH_BROKER")
        environment.pop("WEGENT_PLUGIN_AUTH_BROKER_TOKEN")
        with patch.dict(os.environ, environment, clear=True), patch.object(
            dws, "run_local"
        ) as local:
            self.assertEqual(dws.main(["plugin-health"]), 1)
        local.assert_not_called()

    def test_recovery_request_does_not_replay_a_write_or_fall_back_to_local_auth(self):
        self.status = 400
        self.reply = {"error": "plugin_auth_reconnect_required"}
        result = self.invoke(["todo", "task", "create"])
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout), self.reply)
        self.assertEqual(len(self.calls), 1)
        self.assertFalse((self.home / ".dws").exists())

    def test_expired_cloud_snapshot_fails_without_replaying_business_command(self):
        self.reply = {"stdout": json.dumps({
            "success": False, "error": "dingtalk_cloud_token_expired"
        })}
        result = self.invoke(["todo", "task", "create"])
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout)["error"], "dingtalk_cloud_token_expired")
        self.assertEqual(len(self.calls), 1)
        self.assertFalse((self.home / ".dws").exists())

    def test_unmigrated_local_account_keeps_the_existing_cli(self):
        with patch.dict(
            os.environ,
            {**self.environment, "WEGENT_PLUGIN_AUTH_MODE": "local"},
            clear=True,
        ), patch.object(dws, "run_local", return_value=7) as local:
            self.assertEqual(dws.main(["todo", "task", "get"]), 7)
        local.assert_called_once_with(["todo", "task", "get"], None)
        self.assertEqual(self.calls, [])

    def test_local_entry_runs_without_any_broker_environment(self):
        environment = dict(self.environment)
        for key in list(environment):
            if key.startswith("WEGENT_PLUGIN_AUTH_"):
                environment.pop(key)
        result = self.invoke([
            "--local-binary", sys.executable, "-c",
            'print("synthetic-local-dws-success")',
        ], environment)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "synthetic-local-dws-success")
        self.assertEqual(self.calls, [])

    def test_unknown_execution_mode_does_not_start_local_login(self):
        with patch.dict(
            os.environ, {**self.environment, "WEGENT_PLUGIN_AUTH_MODE": "unknown"},
            clear=True,
        ), patch.object(dws, "run_local") as local:
            self.assertEqual(dws.main(["plugin-health"]), 1)
        local.assert_not_called()

    def test_aborted_transfer_does_not_mark_the_new_source_as_managed(self):
        receipts = self.home / ".dws/wegent-transfers"
        receipts.mkdir(parents=True)
        (receipts / ("b" * 64 + ".json")).write_text(
            json.dumps({"version": 1, "state": "aborted", "fingerprint": "c" * 64})
        )
        with patch.dict(
            os.environ,
            {**self.environment, "WEGENT_PLUGIN_AUTH_MODE": "local"},
            clear=True,
        ), patch.object(dws, "run_local", return_value=0) as local:
            self.assertEqual(dws.main(["todo", "task", "get"]), 0)
        local.assert_called_once()
        self.assertEqual(self.calls, [])

    def test_local_binary_override_cannot_bypass_a_cloud_grant(self):
        result = self.invoke(["--local-binary", "/untrusted/dws", "todo", "get"])
        self.assertEqual(result.returncode, 1)
        self.assertIn("plugin_auth_invalid_command", result.stdout)
        self.assertEqual(self.calls, [])

    def test_account_selection_rejects_duplicates_and_empty_values(self):
        for arguments in (
            ["--account-id"],
            ["--account-id="],
            ["--account-id=a", "--account-id=b"],
        ):
            self.assertEqual(self.invoke(arguments).returncode, 1)
        self.assertEqual(self.calls, [])

    def test_helper_subprocess_uses_the_same_public_entry(self):
        helper = ROOT / "skills/dws/scripts/todo_batch_create.py"
        code = "import sys;sys.path.insert(0,sys.argv[1]);from todo_batch_create import run_dws;assert run_dws(['todo','task','get']) == {'result':'business-result'}"
        result = subprocess.run(
            [sys.executable, "-c", code, str(helper.parent)],
            env=self.environment,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls[0][1]["connector_slug"], "dingtalk-access")

    def test_native_adapter_requires_matching_artifact_metadata(self):
        spec = importlib.util.spec_from_file_location(
            "dws_native_adapter", ROOT / "scripts/account-auth.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        scripts = self.home / "plugin/scripts"
        directory = scripts / "native/linux-amd64"
        directory.mkdir(parents=True)
        binary = directory / "dws-account-auth"
        binary.write_bytes(b"synthetic-binary")
        metadata = binary.with_name(binary.name + ".json")
        value = {
            "nativeProtocolVersion": 1,
            "target": "linux/amd64",
            "binarySha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
        }
        metadata.write_text(json.dumps(value))
        with patch.object(
            module, "__file__", str(scripts / "account-auth.py")
        ), patch.object(module.platform, "system", return_value="Linux"), patch.object(
            module.platform, "machine", return_value="x86_64"
        ):
            self.assertEqual(module.companion(), binary.resolve())
            binary.write_bytes(b"changed-binary")
            with self.assertRaises(ValueError):
                module.companion()


if __name__ == "__main__":
    unittest.main()
