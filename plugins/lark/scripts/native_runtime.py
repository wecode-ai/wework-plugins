"""Verified native package loading and serialized access to the upstream store."""

import contextlib
import hashlib
import json
import lzma
import os
import platform
import subprocess
import tempfile
import time
from pathlib import Path

from wegent_plugin_auth import (
    AuthError,
    authorization_context,
    local_configuration,
    managed_binding,
)

ROOT = Path(__file__).resolve().parent


def state_root():
    path = Path.home() / ".wegent-executor/plugin-auth/lark"
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def locked(context=None):
    # Local profiles share a system keychain. Isolated grants never address it.
    root = Path(context["source_configuration"][SOURCE]) if context else state_root()
    return _file_lock(root / "source.lock")


@contextlib.contextmanager
def locked_scopes(bot):
    # Never hold this lock during a browser flow or a business command.
    request = receipt(bot).with_suffix(".scopes.json")
    with _file_lock(request.with_suffix(".lock")):
        yield request


@contextlib.contextmanager
def _file_lock(path):
    with path.open("a+b") as stream:
        if stream.tell() == 0:
            stream.write(b"0")
            stream.flush()
        stream.seek(0)
        deadline = time.monotonic() + 30
        while True:
            try:
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise AuthError("plugin_auth_source_busy") from None
                time.sleep(0.05)
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == "nt":
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream, fcntl.LOCK_UN)


SOURCE = "LARK_MANAGED_SOURCE_DIR"


def recovery_context():
    context = authorization_context()
    if context.get("purpose") != "managed_recovery":
        return None
    settings = context.get("source_configuration", {})
    if (
        context.get("use_keyring") is not False
        or context.get("action_scope") != "managed"
        or set(settings) != {SOURCE}
    ):
        raise AuthError("plugin_auth_invalid_local_configuration")
    directory = Path(settings[SOURCE])
    if (
        directory.name != context.get("attempt_id")
        or directory.is_symlink()
        or not directory.is_dir()
    ):
        raise AuthError("plugin_auth_invalid_local_configuration")
    return context


def managed_user(local_account, *, logout_target=None):
    binding = managed_binding(ROOT.parent, "lark")
    account = binding["account_id"] if binding is not None else logout_target
    if account is not None:
        parts = account.split(":")
        if len(parts) != 3 or parts[0] not in {"feishu", "lark"} or not all(parts):
            raise AuthError("plugin_auth_account_mismatch")
        return account
    if local_account and receipt(local_account).exists():
        return local_account
    return None


def environment(source=True, *, recovery=False):
    allowed = {
        "HOME",
        "USERPROFILE",
        "PATH",
        "SYSTEMROOT",
        "WINDIR",
        "APPDATA",
        "LOCALAPPDATA",
        "TEMP",
        "TMP",
        "LANG",
        "XDG_DATA_HOME",
        "WEGENT_EXECUTOR_HOME",
        "WEGENT_PLUGIN_AUTH_PORT",
        "LARKSUITE_CLI_CONFIG_DIR",
    }
    result = {key: value for key, value in os.environ.items() if key in allowed}
    settings = local_configuration()
    selected = settings.pop(SOURCE, None)
    if set(settings) - {"LARKSUITE_CLI_CONFIG_DIR", "XDG_DATA_HOME"}:
        raise AuthError("plugin_auth_invalid_local_configuration")
    result.update(settings)
    result.update(
        LARKSUITE_CLI_NO_UPDATE_NOTIFIER="1", LARKSUITE_CLI_NO_SKILLS_NOTIFIER="1"
    )
    context = recovery_context() if recovery else None
    if context is not None:
        directory = context["source_configuration"][SOURCE]
        if selected is not None and selected != directory:
            raise AuthError("plugin_auth_invalid_local_configuration")
        result[SOURCE] = directory
        result["WEGENT_LARK_STATE_DIR"] = directory
    elif selected is not None:
        raise AuthError("plugin_auth_invalid_local_configuration")
    elif source:
        result["WEGENT_LARK_STATE_DIR"] = str(state_root())
    else:
        result.pop("LARKSUITE_CLI_CONFIG_DIR", None)
        result.pop("XDG_DATA_HOME", None)
    return result


def companion():
    system = {"Darwin": "darwin", "Linux": "linux", "Windows": "windows"}.get(
        platform.system()
    )
    arch = {
        "arm64": "arm64",
        "aarch64": "arm64",
        "x86_64": "amd64",
        "AMD64": "amd64",
    }.get(platform.machine())
    folder = ROOT / "native" / f"{system}-{arch}"
    blob, metadata = folder / "lark-account-auth.xz", folder / "lark-account-auth.json"
    if blob.is_symlink() or metadata.is_symlink() or metadata.stat().st_size > 65536:
        raise AuthError("plugin_auth_package_sync_required")
    value = json.loads(metadata.read_text(encoding="utf-8"))
    if (
        value.get("nativeProtocolVersion") != 1
        or value.get("target") != f"{system}/{arch}"
        or not 0 < value.get("binaryBytes", 0) < 80 * 1024 * 1024
    ):
        raise AuthError("plugin_auth_package_sync_required")
    packed = blob.read_bytes()
    if hashlib.sha256(packed).hexdigest() != value["compressedSha256"]:
        raise AuthError("plugin_auth_package_sync_required")
    cache = (
        Path(
            os.environ.get(
                "WEGENT_EXECUTOR_HOME", str(Path.home() / ".wegent-executor")
            )
        )
        / "plugin-native/lark"
    )
    cache.mkdir(parents=True, exist_ok=True, mode=0o700)
    digest = value["binarySha256"]
    if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise AuthError("plugin_auth_package_sync_required")
    executable = cache / (digest + (".exe" if system == "windows" else ""))
    if executable.is_symlink():
        raise AuthError("plugin_auth_package_sync_required")
    if (
        executable.exists()
        and hashlib.sha256(executable.read_bytes()).hexdigest() == digest
    ):
        return executable
    decoder = lzma.LZMADecompressor(memlimit=128 * 1024 * 1024)
    content = decoder.decompress(packed, max_length=value["binaryBytes"] + 1)
    if (
        not decoder.eof
        or len(content) != value["binaryBytes"]
        or hashlib.sha256(content).hexdigest() != digest
    ):
        raise AuthError("plugin_auth_package_sync_required")
    fd, temporary = tempfile.mkstemp(dir=cache)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o700)
        os.replace(temporary, executable)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return executable


def invoke(arguments, *, capture=False, timeout=240):
    source = not (
        len(arguments) > 1
        and arguments[0] in ("user", "bot")
        and arguments[1] in ("run", "refresh", "revoke")
    )
    return subprocess.run(
        [str(companion()), *arguments],
        env=environment(
            source=source,
            recovery=arguments == ["recovery-account"]
            or (source and arguments[0] == "user"),
        ),
        capture_output=capture,
        timeout=timeout,
        check=False,
    )


def receipt(account):
    name = "account-" + hashlib.sha256(account.encode()).hexdigest() + ".json"
    return state_root() / name


def context():
    result = invoke(["context"], capture=True)
    if result.returncode or len(result.stdout) > 16384:
        return {}
    return json.loads(result.stdout)


def require_idle_source():
    command = (
        ["tasklist", "/FI", "IMAGENAME eq lark-cli.exe", "/FO", "CSV", "/NH"]
        if os.name == "nt"
        else ["pgrep", "-x", "lark-cli"]
    )
    result = subprocess.run(command, capture_output=True, timeout=10)
    if os.name == "nt":
        import csv

        busy = any(
            row and row[0].lower() == "lark-cli.exe"
            for row in csv.reader(result.stdout.decode(errors="replace").splitlines())
        )
        failed = result.returncode != 0
    else:
        busy, failed = result.returncode == 0, result.returncode not in (0, 1)
    if busy or failed:
        raise AuthError("plugin_auth_source_busy")


def adapter_main(identity, arguments):
    if arguments and arguments[0] in ("export", "detach"):
        context = recovery_context() if identity == "user" else None
        with locked(context):
            if context is None:
                require_idle_source()
            return invoke([identity, *arguments]).returncode
    return invoke([identity, *arguments]).returncode
