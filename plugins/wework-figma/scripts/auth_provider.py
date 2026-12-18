"""Access-only cloud snapshots; refresh secrets remain on the source device."""

import json
import math
import re
import time

from figma_connector import FigmaError
from figma_connector.oauth import access
from figma_connector.storage import Store
from figma_connector.transport import FigmaMcp, MAX_OUTPUT
from wegent_plugin_auth import AuthError, local_configuration

ALLOWED_COMMANDS = ("list-tools", "call-tool")


def export_local():
    configuration = local_configuration()
    grant = access(Store(configuration.get("WEWORK_FIGMA_STATE_DIR")), refresh=False)
    credential = {
        "token": grant["access_token"],
        "expires_at": grant["expires_at"],
        "account_id": grant["account_id"],
        "account_label": grant["account_label"],
        "scope": "mcp:connect",
    }
    validate(credential)
    return credential


def account_id(credential):
    return credential["account_id"]


def validate(credential):
    if (
        set(credential)
        != {"token", "expires_at", "account_id", "account_label", "scope"}
        or not all(
            isinstance(credential.get(k), str) and credential[k]
            for k in ("token", "account_id", "account_label")
        )
        or credential["scope"] != "mcp:connect"
        or type(credential.get("expires_at")) not in (int, float)
        or not math.isfinite(credential["expires_at"])
    ):
        raise AuthError("Invalid Figma account snapshot")


def operation(credential, arguments):
    if credential["expires_at"] <= time.time():
        raise FigmaError(
            "figma_account_expired",
            "The Figma access snapshot expired. Reconnect on the source device and update the account connection.",
        )
    if list(arguments) == ["list-tools"]:
        return FigmaMcp(credential["token"]).initialize().list_tools()
    if (
        len(arguments) != 2
        or arguments[0] != "call-tool"
        or len(arguments[1].encode()) > 16_384
    ):
        raise FigmaError(
            "invalid_arguments",
            "Use list-tools or a call-tool request under 16 KiB. Batch larger scripts.",
        )
    try:
        payload = json.loads(arguments[1])
        if (
            not isinstance(payload, dict)
            or set(payload) != {"name", "arguments"}
            or not isinstance(payload["name"], str)
            or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", payload["name"])
            or not isinstance(payload["arguments"], dict)
        ):
            raise ValueError()
    except (ValueError, TypeError):
        raise FigmaError(
            "invalid_arguments", "A Figma tool name and arguments object are required."
        ) from None
    return (
        FigmaMcp(credential["token"])
        .initialize()
        .call(payload["name"], payload["arguments"])
    )


def execute(credential, arguments):
    try:
        validate(credential)
        result = {"ok": True, "result": operation(credential, arguments)}
        output = json.dumps(result, ensure_ascii=False, allow_nan=False)
        if len(output.encode()) > MAX_OUTPUT:
            raise FigmaError(
                "figma_response_too_large",
                "Select a smaller node or batch the operation to stay within the account transport limit.",
            )
    except FigmaError as exc:
        output = json.dumps({"ok": False, "error": exc.public()})
    except Exception:
        output = json.dumps(
            {
                "ok": False,
                "error": {
                    "code": "figma_internal_error",
                    "message": "Figma could not complete the operation.",
                },
            }
        )
    print(output)
    return 0
