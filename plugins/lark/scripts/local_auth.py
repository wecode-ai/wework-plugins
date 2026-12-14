"""Original device flows, with verification links opened on the source device."""

import json
import queue
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
from pathlib import Path

import native_runtime as native
from wegent_plugin_auth import (
    AuthError,
    authorization_context,
    error_result,
    run_account_command,
)

ROOT = Path(__file__).resolve().parents[1]


def verification_urls(line):
    for value in re.findall(r'https://[^\s<>"\x1b]+', line):
        parsed = urllib.parse.urlsplit(value)
        if (
            parsed.hostname in {"accounts.feishu.cn", "accounts.larksuite.com"}
            and parsed.port in (None, 443)
            and not parsed.username
            and not parsed.password
        ):
            yield value


def browser_flow(arguments):
    process = subprocess.Popen(
        [str(native.companion()), "local", *arguments],
        env=native.environment(recovery=arguments[:2] == ["auth", "login"]),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    events = queue.Queue()

    def consume():
        for line in process.stdout:
            events.put(line)
        events.put(None)

    reader = threading.Thread(target=consume, daemon=True)
    reader.start()
    opened = set()
    deadline = time.monotonic() + 240
    try:
        while time.monotonic() < deadline:
            try:
                line = events.get(timeout=0.2)
            except queue.Empty:
                continue
            if line is None:
                if process.wait(timeout=5) != 0:
                    raise AuthError("plugin_auth_login_failed")
                return
            for url in verification_urls(line):
                if url not in opened:
                    opened.add(url)
                    if not webbrowser.open(url):
                        raise AuthError("plugin_auth_browser_unavailable")
        raise AuthError("plugin_auth_login_timeout")
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=5)
        process.stdout.close()


def login_options(value):
    if not value:
        browser_flow(["config", "init", "--new", "--brand", "feishu", "--lang", "zh"])
        value = native.context()
        if not value:
            raise AuthError("plugin_auth_login_failed")
    bot = value.get("bot", "")
    with native.locked_scopes(bot) as request:
        if not request.exists():
            return bot, ["--recommend"], None
        if request.stat().st_size > 40000:
            raise AuthError("plugin_auth_invalid_command")
        arguments = json.loads(request.read_text())
        from lark_cli import validate_scopes

        validate_scopes(arguments)
        return bot, arguments, scope_revision(request)


def login_locked(value=None):
    bot, arguments, revision = login_options(
        native.context() if value is None else value
    )
    if revision is not None or native.invoke(["local-health"], capture=True).returncode:
        browser_flow(["auth", "login", *arguments, "--json"])
    if native.invoke(["local-health"], capture=True).returncode:
        raise AuthError("plugin_auth_login_failed")
    # Clear routing only after the new grant exists; the host owns reconnect intent.
    value = native.context()
    if value.get("user"):
        native.receipt(value["user"]).unlink(missing_ok=True)
    if revision is not None:
        consume_scopes(bot, revision)


def scope_revision(request):
    # scope_request atomically replaces the file, even for identical arguments.
    info = request.stat()
    return f"{request.name}:{info.st_dev}:{info.st_ino}:{info.st_mtime_ns}".encode(
        "ascii"
    )


def scope_marker(context):
    return Path(context["source_configuration"][native.SOURCE]) / "pending-scopes"


def managed_login(context):
    with native.locked():
        _, arguments, revision = login_options(native.context())
    # The browser may wait for several minutes. Keep only the attempt lock.
    browser_flow(["auth", "login", *arguments, "--json"])
    if revision is not None:
        # Login and proof run in separate processes in the same attempt directory.
        with scope_marker(context).open("xb") as stream:
            stream.write(revision)
    return {"status": "ok"}


def consume_scopes(bot, revision):
    with native.locked_scopes(bot) as request:
        if request.exists() and revision == scope_revision(request):
            request.unlink()


def recovery_proof(context):
    result = native.invoke(["recovery-account"], capture=True, timeout=30)
    if result.returncode or len(result.stdout) > 16384:
        raise AuthError("plugin_auth_account_unverified", stage="account_verify")
    account = json.loads(result.stdout)["account_id"]
    if not account or account != context.get("account_id", account):
        raise AuthError("plugin_auth_account_mismatch", stage="account_verify")
    # Keep the request if the attempt marker cannot be read. The host cleans it up.
    marker = scope_marker(context)
    if marker.is_file() and not marker.is_symlink():
        try:
            with marker.open("rb") as stream:
                revision = stream.read(256)
        except OSError:
            revision = None
        if revision:
            consume_scopes(account.rsplit(":", 1)[0], revision)
    return {
        "status": "ok",
        "attempt_id": context["attempt_id"],
        "account_id": account,
        "oauth_ready": True,
        "actionScope": "managed",
        "probeOutcome": "confirmed",
    }


def managed_health(account):
    try:
        value = json.loads(
            run_account_command(ROOT, "lark", ["account-status"], account_id=account)
        )
        if value.get("status") != "ok" or value.get("accountId") != account:
            raise AuthError("plugin_auth_account_unverified")
        ready = True
    except AuthError as error:
        if str(error) != "plugin_auth_reconnect_required":
            raise
        ready = False
    return {
        "status": "ok" if ready else "need_login",
        "localAvailable": None,
        "managedState": "ready" if ready else "needs_auth",
        "probeOutcome": "confirmed" if ready else "reauth_required",
        "actionScope": "managed",
    }


def logout():
    context = authorization_context()
    scope = context.get("action_scope")
    if scope == "managed":
        # Revocation can remove the binding before this callback. Only the
        # host's explicit target may stand in for it, never the local profile.
        managed = native.managed_user("", logout_target=context.get("account_id"))
    else:
        value = native.context()
        managed = native.managed_user(value.get("user", "")) if scope is None else None
        if not managed and value:
            if native.invoke(["local-clear"], capture=True).returncode:
                raise AuthError("plugin_auth_logout_failed")
    if managed:
        if managed != context.get("account_id", managed):
            raise AuthError("plugin_auth_account_mismatch")
        native.receipt(managed).unlink(missing_ok=True)
    return {"status": "ok"}


def action(command):
    context = native.recovery_context()
    if context:
        with native.locked(context):
            if command == "health":
                return recovery_proof(context)
            if command != "login":
                raise AuthError("plugin_auth_invalid_command")
            return managed_login(context)
    with native.locked():
        if command == "logout":
            return logout()
        value = native.context()
        if command == "login":
            login_locked(value)
            return {"status": "ok"}
        if command != "health":
            raise AuthError("plugin_auth_invalid_command")
        managed = native.managed_user(value.get("user", ""))
        if not managed:
            ready = native.invoke(["local-health"], capture=True).returncode == 0
            return {
                "status": "ok" if ready else "need_login",
                "localAvailable": ready,
                "probeOutcome": "confirmed" if ready else "reauth_required",
                "actionScope": "local",
            }
    return managed_health(managed)


if __name__ == "__main__":
    try:
        if len(sys.argv) != 2:
            raise AuthError("plugin_auth_invalid_command")
        print(json.dumps(action(sys.argv[1])))
    except Exception as error:
        stage = "source_probe" if sys.argv[1:] == ["health"] else "authorize"
        result = error_result(error, stage=stage)
        if stage == "source_probe":
            permission = result["code"] in {
                "plugin_auth_device_not_granted", "plugin_auth_permission_denied"
            }
            result.update(
                localAvailable=None,
                managedState="unavailable" if permission else "unknown",
                probeOutcome="confirmed" if permission else "retryable_failure",
            )
        print(json.dumps(result))
        raise SystemExit(1)
