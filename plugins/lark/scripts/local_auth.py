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
    request = native.receipt(value.get("bot", "")).with_suffix(".scopes.json")
    if not request.exists():
        return request, ["--recommend"]
    if request.stat().st_size > 40000:
        raise AuthError("plugin_auth_invalid_command")
    arguments = json.loads(request.read_text())
    from lark_cli import validate_scopes

    validate_scopes(arguments)
    return request, arguments


def login_locked(value=None):
    request, arguments = login_options(native.context() if value is None else value)
    if request.exists() or native.invoke(["local-health"], capture=True).returncode:
        browser_flow(["auth", "login", *arguments, "--json"])
    if native.invoke(["local-health"], capture=True).returncode:
        raise AuthError("plugin_auth_login_failed")
    # Clear routing only after the new grant exists; the host owns reconnect intent.
    value = native.context()
    if value.get("user"):
        native.receipt(value["user"]).unlink(missing_ok=True)
    request.unlink(missing_ok=True)


def recovery_proof(context):
    result = native.invoke(["recovery-account"], capture=True, timeout=30)
    if result.returncode or len(result.stdout) > 16384:
        raise AuthError("plugin_auth_account_unverified", stage="account_verify")
    account = json.loads(result.stdout)["account_id"]
    if not account or account != context.get("account_id", account):
        raise AuthError("plugin_auth_account_mismatch", stage="account_verify")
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


def action(command):
    context = native.recovery_context()
    if context:
        with native.locked(context):
            if command == "health":
                return recovery_proof(context)
            if command != "login":
                raise AuthError("plugin_auth_invalid_command")
            with native.locked():
                request, arguments = login_options(native.context())
            # The browser may wait for several minutes. Keep only the attempt lock.
            browser_flow(["auth", "login", *arguments, "--json"])
            if arguments != ["--recommend"]:
                with native.locked():
                    if request.exists() and request.stat().st_size <= 40000:
                        if json.loads(request.read_text()) == arguments:
                            request.unlink()
            return {"status": "ok"}
    with native.locked():
        value = native.context()
        account = value.get("user", "")
        if command == "login":
            login_locked(value)
            return {"status": "ok"}
        if command == "logout":
            scope = authorization_context().get("action_scope")
            managed = scope == "managed" or (
                scope is None and native.managed_user(account) is not None
            )
            if not managed and value:
                if native.invoke(["local-clear"], capture=True).returncode:
                    raise AuthError("plugin_auth_logout_failed")
            if account and scope != "local":
                native.receipt(account).unlink(missing_ok=True)
            return {"status": "ok"}
        if command != "health":
            raise AuthError("plugin_auth_invalid_command")
        managed = native.managed_user(account)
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
