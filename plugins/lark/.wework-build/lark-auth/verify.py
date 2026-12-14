"""Check native inventory, child status, and public broker routing from the artifact."""

import hashlib
import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
from pathlib import Path


def recovery_fixture(profile, source):
    profile.mkdir()
    source.mkdir()
    app = {
        "appId": "cli_test",
        "brand": "feishu",
        "appSecret": "synthetic-secret",
        "users": [{"userOpenId": "ou_local"}],
    }
    config = {"currentApp": "cli_test", "apps": [app]}
    original = json.dumps(config)
    (profile / "config.json").write_text(original)
    app["users"] = [{"userOpenId": "ou_new"}]
    app["appSecret"] = {"source": "keychain", "id": "appsecret:cli_test"}
    (source / "config.json").write_text(json.dumps(config))
    grant = source / (
        "grant-" + hashlib.sha256(b"cli_test:ou_new").hexdigest() + ".json"
    )
    grant.write_text(
        json.dumps(
            {
                "appId": "cli_test",
                "userOpenId": "ou_new",
                "accessToken": "synthetic-access",
                "refreshToken": "synthetic-refresh",
                "expiresAt": 253402300798000,
                "refreshExpiresAt": 253402300799000,
            }
        )
    )
    return original, grant


def verify_recovery(plugin, home, env):
    """Exercise the packaged Python-to-native proof with isolated synthetic grants."""
    profile, source = home / "profile", home / ("a" * 64)
    original, grant = recovery_fixture(profile, source)
    context = {
        "purpose": "managed_recovery",
        "action_scope": "managed",
        "use_keyring": False,
        "attempt_id": source.name,
        "source_configuration": {"LARK_MANAGED_SOURCE_DIR": str(source)},
    }

    def probe(user):
        account = "feishu:cli_test:" + user
        result = subprocess.run(
            [sys.executable, str(plugin / "scripts/local_auth.py"), "health"],
            env=dict(
                env,
                LARKSUITE_CLI_CONFIG_DIR=str(profile),
                WEGENT_PLUGIN_AUTH_CONTEXT=json.dumps(
                    dict(context, account_id=account)
                ),
            ),
            capture_output=True,
            timeout=30,
        )
        if b"synthetic-" in result.stdout + result.stderr:
            raise ValueError("Recovery exposed a credential")
        if (profile / "config.json").read_text() != original:
            raise ValueError("Recovery modified the local profile")
        proof = json.loads(result.stdout)
        if result.returncode:
            return proof["code"]
        if (
            proof["account_id"] != account
            or proof["attempt_id"] != source.name
            or not proof["oauth_ready"]
            or proof["actionScope"] != "managed"
        ):
            raise ValueError("Invalid packaged account proof")
        return proof["status"]

    if probe("ou_local") != "plugin_auth_account_mismatch":
        raise ValueError("Recovery did not enforce the requested account")
    if probe("ou_new") != "ok":
        raise ValueError("Recovery rejected the matching account")
    grant.unlink()
    if probe("ou_new") != "plugin_auth_account_unverified":
        raise ValueError("Missing grant produced a recovery proof")
    print("Packaged Lark proof passed: account mismatch, matching grant, missing grant")


def verify_package(plugin):
    inventory = list((plugin / "scripts/native").glob("*/lark-account-auth.json"))
    expected = {
        "darwin-amd64",
        "darwin-arm64",
        "linux-amd64",
        "linux-arm64",
        "windows-amd64",
    }
    if {p.parent.name for p in inventory} != expected:
        raise ValueError("Incomplete native platform inventory")
    for metadata in inventory:
        value = json.loads(metadata.read_text())
        blob = metadata.with_suffix(".xz")
        if hashlib.sha256(blob.read_bytes()).hexdigest() != value["compressedSha256"]:
            raise ValueError("Native artifact checksum mismatch")
    with tempfile.TemporaryDirectory() as temporary:
        home = Path(temporary)
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("WEGENT_", "LARK", "OPENCLAW", "HERMES"))
        }
        env.update(
            HOME=str(home),
            USERPROFILE=str(home),
            WEGENT_EXECUTOR_HOME=str(home / "executor"),
            PYTHONDONTWRITEBYTECODE="1",
        )
        verify_recovery(plugin, home, env)
        # Exercise the packaged launcher and private channel with an invalid
        # business credential; never touch a real account or system keychain.
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            listener.settimeout(30)
            env["WEGENT_PLUGIN_AUTH_PORT"] = str(listener.getsockname()[1])
            process = subprocess.Popen(
                [
                    sys.executable,
                    str(plugin / "scripts/account-auth.py"),
                    "run",
                    "account-status",
                ],
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            try:
                process.stdin.write(b"x" * 32)
                process.stdin.close()
                process.stdin = None
                connection, _ = listener.accept()
                with connection:
                    connection.settimeout(15)
                    with connection.makefile("rwb", buffering=0) as stream:
                        nonce = b""
                        while len(nonce) < 32:
                            chunk = stream.read(32 - len(nonce))
                            if not chunk:
                                raise ValueError("Truncated native nonce")
                            nonce += chunk
                        if nonce != b"x" * 32:
                            raise ValueError("Native nonce mismatch")
                        payload = json.dumps(
                            {
                                "protocolVersion": 1,
                                "connectorSlug": "lark",
                                "credentialType": "oauth2",
                                "credential": {
                                    "access_token": "synthetic-private-token",
                                    "brand": "invalid",
                                },
                            }
                        ).encode()
                        stream.write(struct.pack(">I", len(payload)) + payload)
                out, err = process.communicate(timeout=20)
                if process.returncode == 0 or b"synthetic-private-token" in out + err:
                    raise ValueError(
                        "Packaged adapter accepted or exposed an invalid credential"
                    )
            finally:
                if process.poll() is None:
                    process.kill()
                process.communicate(timeout=5)
        subprocess.run(
            [
                sys.executable,
                "-m",
                "unittest",
                "discover",
                "-s",
                str(plugin / "scripts/tests"),
                "-v",
            ],
            env=env,
            check=True,
        )
