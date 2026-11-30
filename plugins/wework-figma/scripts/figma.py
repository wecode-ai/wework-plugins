#!/usr/bin/env python3
"""Native connector commands and public business CLI."""

import io
import json
import os
from pathlib import Path
import signal
import sys
from contextlib import redirect_stdout

import auth_provider
from figma_connector import CONNECTOR, FigmaError
from figma_connector import oauth
from figma_connector.storage import Store
from wegent_plugin_auth import delegate_cloud_command

ROOT = Path(__file__).resolve().parents[1]


def business(arguments):
    # This is deliberately before local credential access on every MCP request.
    if (
        os.environ.get("DEVICE_TYPE") == "cloud"
        and os.environ.get("WEGENT_PLUGIN_AUTH_MODE") != "cloud"
    ):
        print(json.dumps({"error": "plugin_auth_backend_unavailable"}))
        return 1
    delegated = delegate_cloud_command(ROOT, CONNECTOR, arguments)
    if delegated is not None:
        return delegated
    try:
        grant = oauth.access()
        snapshot = {
            "token": grant["access_token"],
            "expires_at": grant["expires_at"],
            "account_id": grant["account_id"],
            "account_label": grant["account_label"],
            "scope": "mcp:connect",
        }
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            result = auth_provider.execute(snapshot, arguments)
        payload = json.loads(buffer.getvalue())
        if (
            not payload.get("ok")
            and payload.get("error", {}).get("code") == "connector_auth_required"
        ):
            Store().invalidate(grant["access_token"])
        print(json.dumps(payload, ensure_ascii=False))
        return result
    except FigmaError as exc:
        print(json.dumps({"ok": False, "error": exc.public()}))
        return 1


def invoke(arguments):
    buffer = io.StringIO()
    with redirect_stdout(buffer):
        business(arguments)
    try:
        result = json.loads(buffer.getvalue())
    except (ValueError, TypeError):
        raise FigmaError(
            "figma_internal_error",
            "The Figma connector returned an invalid business result.",
        ) from None
    if not result.get("ok"):
        detail = result.get("error")
        if isinstance(detail, dict):
            if (
                detail["code"] == "connector_auth_required"
                and os.environ.get("WEGENT_PLUGIN_AUTH_MODE") == "cloud"
            ):
                raise FigmaError(
                    "figma_account_reconnect_required",
                    "Reconnect Figma on the source desktop and update the cloud device's account connection.",
                )
            raise FigmaError(detail["code"], detail["message"])
        # The SDK already limits broker errors to fixed public codes.
        code = (
            detail
            if isinstance(detail, str) and detail.startswith("plugin_auth_")
            else "figma_account_unavailable"
        )
        raise FigmaError(
            code,
            "The Figma account connection is unavailable. Check its connection and device permissions in Wework.",
        )
    return result["result"]


def main(arguments):
    if arguments == ["mcp"]:
        from figma_connector.mcp import serve

        return serve(invoke)
    if arguments and arguments[0] in auth_provider.ALLOWED_COMMANDS:
        return business(arguments)
    if len(arguments) != 1 or arguments[0] not in {"health", "connect", "disconnect"}:
        print(json.dumps({"status": "error", "code": "invalid_arguments"}))
        return 2
    try:
        if os.environ.get("WEGENT_PLUGIN_AUTH_MODE") == "cloud":
            raise FigmaError(
                "figma_login_requires_source_device",
                "Manage Figma login on the source desktop, then grant this cloud device access through Wework.",
            )
        action = arguments[0]
        if action == "health":
            result = oauth.health()
        elif action == "connect":
            result = oauth.connect()
        else:
            Store().disconnect()
            result = {"status": "need_login"}
        print(json.dumps({"title": "Figma（Wework）", **result}, ensure_ascii=False))
        return 0 if result["status"] in {"ok", "need_login"} else 1
    except FigmaError as exc:
        print(
            json.dumps(
                {
                    "status": "cancelled"
                    if exc.code == "figma_auth_cancelled"
                    else "error",
                    "errorCode": exc.code,
                    **exc.public(),
                }
            )
        )
        return 1
    except Exception:
        print(
            json.dumps(
                {
                    "status": "error",
                    "code": "figma_internal_error",
                    "message": "Figma authentication could not finish.",
                }
            )
        )
        return 1


if __name__ == "__main__":

    def stop(_signal, _frame):
        raise SystemExit(1)

    signal.signal(signal.SIGTERM, stop)
    raise SystemExit(main(sys.argv[1:]))
