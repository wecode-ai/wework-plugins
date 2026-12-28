#!/usr/bin/env python3
"""Local DWS stays local; cloud commands use an access-only snapshot."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

from wegent_plugin_auth import AuthError, run_account_command

ROOT = Path(__file__).resolve().parents[1]
MEDIA_COMMAND = ["chat", "message", "download-media"]


def account_arguments(arguments: list[str]) -> tuple[str | None, list[str]]:
    account = None
    forwarded = []
    index = 0
    while index < len(arguments):
        value = arguments[index]
        if value == "--":
            forwarded.extend(arguments[index:])
            break
        if value == "--account-id" or value.startswith("--account-id="):
            if account is not None:
                raise AuthError("plugin_auth_account_selection_required")
            if value == "--account-id":
                index += 1
                if index >= len(arguments):
                    raise AuthError("plugin_auth_account_selection_required")
                account = arguments[index]
            else:
                account = value.split("=", 1)[1]
            if not account.strip() or len(account) > 256:
                raise AuthError("plugin_auth_account_selection_required")
        else:
            forwarded.append(value)
        index += 1
    return account, forwarded


def media_arguments(arguments: list[str]) -> tuple[list[str], str | None]:
    """Bind the legacy media request to the same message and conversation."""
    aliases = {
        "--msg-id": "--message-id",
        "--open-message-id": "--message-id",
        "--conversation-id": "--open-conversation-id",
        "--chat-id": "--open-conversation-id",
        "--chat": "--open-conversation-id",
        "--group": "--open-conversation-id",
    }
    required = ("--resource-id", "--message-id", "--open-conversation-id")
    fields: dict[str, str] = {}
    rest = iter(arguments)
    for argument in rest:
        flag, inline, value = argument.partition("=")
        flag = aliases.get(flag, flag)
        if flag not in (*required, "--type", "--format", "--output") or flag in fields:
            raise AuthError("plugin_auth_invalid_command")
        if not inline:
            value = next(rest, "")
        if not value.strip() or value.startswith("-"):
            raise AuthError("plugin_auth_invalid_command")
        fields[flag] = value
    if (
        fields.get("--type") != "mediaId"
        or fields.get("--format", "json") != "json"
        or not all(flag in fields for flag in required)
    ):
        raise AuthError("plugin_auth_invalid_command")
    command = ["chat", "+messages-resource-download", "--type", "mediaId"]
    for flag in required:
        command.extend((flag, fields[flag]))
    return [*command, "--format", "json"], fields.get("--output")


def media_filename(value: str) -> str:
    """Only a filename in the caller's directory can be published."""
    name = value[2:] if value.startswith(("./", ".\\")) else value
    is_reserved = getattr(os.path, "isreserved", None)
    if (
        name in {"", ".", ".."}
        or name.strip() != name
        or name.endswith(".")
        or any(c in '<>:"/\\|?*' or ord(c) < 32 for c in name)
        or (
            os.name == "nt"
            and (is_reserved(name) if is_reserved else Path(name).is_reserved())
        )
    ):
        raise AuthError("dingtalk_invalid_media_filename")
    return name


def request_media(account: str | None, command: list[str]) -> tuple[str, int]:
    raw = run_account_command(ROOT, "dingtalk-access", command, account_id=account)
    try:
        result = json.loads(raw)
    except ValueError:
        raise AuthError("plugin_auth_invalid_output") from None
    if not isinstance(result, dict):
        raise AuthError("plugin_auth_invalid_output")
    if result.get("error") == "dingtalk_cloud_token_expired":
        raise AuthError("dingtalk_cloud_token_expired")
    if not isinstance(result.get("localPath"), str):
        raise AuthError("plugin_auth_invalid_output")
    source = media_filename(result["localPath"])
    try:
        info = os.lstat(source)
    except FileNotFoundError:
        raise AuthError("plugin_auth_invalid_output") from None
    if (
        not stat.S_ISREG(info.st_mode)
        or type(result.get("sizeBytes")) is not int
        or info.st_size != result["sizeBytes"]
    ):
        raise AuthError("plugin_auth_invalid_output")
    return source, info.st_size


def download_media(account: str | None, arguments: list[str]) -> dict[str, object]:
    command, output = media_arguments(arguments)
    if output in {None, ".", "./", ".\\"}:
        # Let DWS check the default name before requesting the media body.
        target, size = request_media(account, command)
        output = target
    else:
        target = media_filename(output)
        if os.path.lexists(target):
            raise AuthError("dingtalk_media_file_exists")
        # Only this single-use CLI process sees the caller's chosen filename.
        # The native adapter receives a private working directory and no path flags.
        workspace = Path.cwd()
        with tempfile.TemporaryDirectory(
            dir=workspace, prefix=".dws-media-"
        ) as staging:
            try:
                os.chdir(staging)
                source, size = request_media(account, command)
            finally:
                os.chdir(workspace)
            try:
                # A hard link publishes atomically without replacing concurrent writes.
                os.link(Path(staging) / source, target, follow_symlinks=False)
            except FileExistsError:
                raise AuthError("dingtalk_media_file_exists") from None
    return {
        "success": True,
        "output": output,
        "localPath": target,
        "sizeBytes": size,
    }


def local_environment() -> dict[str, str]:
    environment = dict(os.environ)
    # A user may put this public wrapper on PATH. Installer probes must reject
    # it rather than recursively discovering another copy of the same wrapper.
    environment["WEGENT_DWS_RESOLVING"] = "1"
    return environment


def run_local(arguments: list[str], executable: str | None = None) -> int:
    environment = local_environment()
    if arguments == ["plugin-health"]:
        command = (
            [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(ROOT / "scripts/local-dws-ready.ps1"),
            ]
            if os.name == "nt"
            else ["/bin/sh", str(ROOT / "scripts/local-dws-ready.sh")]
        )
        return subprocess.call(command, env=environment)
    if executable is not None:
        return subprocess.call([executable, *arguments], env=environment)
    if os.name == "nt":
        command = [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(ROOT / "scripts/install-dws.ps1"),
            "-PrintPath",
        ]
    else:
        command = ["/bin/sh", str(ROOT / "scripts/install-dws.sh")]
    result = subprocess.run(
        command, env=environment, stdout=subprocess.PIPE, text=True, check=False
    )
    if result.returncode:
        return result.returncode
    lines = result.stdout.strip().splitlines()
    if not lines or not Path(lines[-1]).is_file():
        raise AuthError("plugin_auth_runtime_unsupported")
    return subprocess.call([lines[-1], *arguments], env=environment)


def main(arguments: list[str]) -> int:
    try:
        if os.environ.get("WEGENT_DWS_RESOLVING") == "1":
            return 126
        executable = None
        if arguments[:1] == ["--local-binary"]:
            if len(arguments) < 3:
                raise AuthError("plugin_auth_invalid_command")
            executable, arguments = arguments[1], arguments[2:]
        account, arguments = account_arguments(arguments)
        mode = os.environ.get("WEGENT_PLUGIN_AUTH_MODE", "")
        if mode not in {"", "local", "cloud"}:
            raise AuthError("plugin_auth_runtime_unsupported")
        if mode == "cloud" or account is not None:
            if executable is not None:
                raise AuthError("plugin_auth_invalid_command")
            if arguments == ["plugin-health"]:
                arguments = ["account-status"]
            if arguments[:3] == MEDIA_COMMAND and not any(
                flag in arguments for flag in ("--help", "-h", "--dry-run")
            ):
                print(json.dumps(download_media(account, arguments[3:])))
                return 0
            output = run_account_command(
                ROOT, "dingtalk-access", arguments, account_id=account
            )
            sys.stdout.write(output)
            # Older installed adapters may still return expiry as business JSON.
            try:
                result = json.loads(output)
            except ValueError:
                result = None
            if (
                isinstance(result, dict)
                and result.get("error") == "dingtalk_cloud_token_expired"
            ):
                return 1
            return 0
        return run_local(arguments, executable)
    except AuthError as error:
        print(json.dumps({"error": str(error)}))
        return 1
    except (OSError, ValueError):
        print(json.dumps({"error": "plugin_auth_execution_failed"}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
