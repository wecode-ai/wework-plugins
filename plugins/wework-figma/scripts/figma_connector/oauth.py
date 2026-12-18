"""Figma dynamic registration, PKCE, loopback callback and local refresh owner."""

import base64
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import math
import secrets
import time
from urllib.parse import parse_qs, urlencode, urlsplit
import webbrowser

from . import FigmaError, login_required
from .storage import Store
from .transport import FigmaMcp, Http, ISSUER, MCP_URL, METADATA

AUTHORIZATION = "https://www.figma.com/oauth/mcp"
TOKEN = ISSUER + "/v1/oauth/token"
REGISTER = ISSUER + "/v1/oauth/mcp/register"


def metadata(http):
    value = http.json(METADATA)
    if (
        value.get("issuer") != ISSUER
        or value.get("authorization_endpoint") != AUTHORIZATION
        or value.get("token_endpoint") != TOKEN
        or value.get("registration_endpoint") != REGISTER
        or "S256" not in value.get("code_challenge_methods_supported", [])
        or "client_secret_basic"
        not in value.get("token_endpoint_auth_methods_supported", [])
    ):
        raise FigmaError(
            "figma_oauth_metadata_invalid",
            "Figma OAuth metadata does not match the supported official endpoints.",
        )
    return value


def exchange_token(http, client, fields):
    if not all(
        isinstance(client.get(k), str) and client[k]
        for k in ("client_id", "client_secret")
    ):
        raise FigmaError(
            "figma_oauth_client_invalid",
            "Figma did not provide a confidential OAuth client.",
        )
    # OAuth Basic uses form encoding before concatenating the credentials.
    from urllib.parse import quote_plus

    pair = quote_plus(client["client_id"]) + ":" + quote_plus(client["client_secret"])
    auth = base64.b64encode(pair.encode()).decode()
    value = http.json(
        TOKEN,
        data=urlencode(fields).encode(),
        headers={
            "Authorization": "Basic " + auth,
            "Content-Type": "application/x-www-form-urlencoded",
        },
    )
    seconds = value.get("expires_in")
    if (
        not isinstance(value.get("access_token"), str)
        or not value["access_token"]
        or len(value["access_token"]) > 8192
        or any(ord(c) < 33 or ord(c) > 126 for c in value["access_token"])
        or str(value.get("token_type", "")).lower() != "bearer"
        or type(seconds) not in (int, float)
        or not math.isfinite(seconds)
        or seconds <= 0
        or (
            "refresh_token" in value
            and (
                not isinstance(value["refresh_token"], str)
                or not value["refresh_token"]
            )
        )
    ):
        raise FigmaError(
            "figma_oauth_token_invalid",
            "Figma returned an invalid OAuth token response.",
        )
    return {**value, "expires_at": time.time() + seconds}


def identity(result, token):
    if result.get("isError"):
        raise FigmaError(
            "figma_identity_failed", "Figma could not verify the authorized account."
        )
    value = result.get("structuredContent")
    if not isinstance(value, dict):
        for block in result.get("content", []):
            if block.get("type") == "text":
                try:
                    value = json.loads(block.get("text", ""))
                except (ValueError, TypeError):
                    continue
                if isinstance(value, dict):
                    break
    if not isinstance(value, dict):
        value = {}
    if isinstance(value.get("user"), dict):
        value = value["user"]
    account = (
        token.get("user_id_string")
        or value.get("id")
        or value.get("userId")
        or value.get("email")
    )
    if (
        not isinstance(account, (str, int))
        or not str(account)
        or len(str(account)) > 512
    ):
        raise FigmaError(
            "figma_identity_failed",
            "Figma did not return a stable public account identity.",
        )
    label = value.get("email") or value.get("name") or str(account)
    if not isinstance(label, str) or len(label) > 512:
        label = str(account)
    return {"account_id": str(account), "account_label": label}


def connect(store=None, http=None, open_browser=None, timeout=540):
    store, http = store or Store(), http or Http()
    open_browser = open_browser or webbrowser.open
    generation = store.begin()
    config = metadata(http)
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .rstrip(b"=")
        .decode()
    )
    completed = []

    class Callback(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, status, message):
            body = message.encode()
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header(
                "Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'"
            )
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def do_GET(self):
            if (
                completed
                or len(self.path) > 8192
                or self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}"
            ):
                return self.reply(400, "Invalid callback.")
            parts = urlsplit(self.path)
            query = parse_qs(parts.query, keep_blank_values=True)
            supplied_state = query.get("state", [])
            supplied_issuer = query.get("iss", [])
            if (
                parts.path != "/callback"
                or len(supplied_state) != 1
                or not hmac.compare_digest(supplied_state[0], state)
                or (
                    config.get("authorization_response_iss_parameter_supported")
                    and supplied_issuer != [ISSUER]
                )
            ):
                return self.reply(400, "Invalid callback state or issuer.")
            if "error" in query:
                completed.append(
                    FigmaError("figma_auth_denied", "Figma authorization was declined.")
                )
                return self.reply(200, "Authorization was declined. Return to Wework.")
            codes = query.get("code", [])
            if len(codes) != 1 or not codes[0]:
                return self.reply(400, "Missing authorization code.")
            try:
                token = exchange_token(
                    http,
                    client,
                    {
                        "grant_type": "authorization_code",
                        "code": codes[0],
                        "redirect_uri": redirect,
                        "code_verifier": verifier,
                        "resource": MCP_URL,
                    },
                )
                if not token.get("refresh_token"):
                    raise FigmaError(
                        "figma_oauth_token_invalid",
                        "Figma did not provide a refresh token.",
                    )
                remote = FigmaMcp(token["access_token"], http).initialize()
                account = identity(remote.call("whoami", {}), token)
                store.commit(generation, {**token, **account, "client": client})
                completed.append(account)
                self.reply(200, "Figma is connected. Return to Wework.")
            except FigmaError as exc:
                completed.append(exc)
                self.reply(
                    400,
                    "Figma could not be connected. Return to Wework and check the connector status.",
                )
            except Exception:
                completed.append(
                    FigmaError(
                        "figma_internal_error", "Figma authentication could not finish."
                    )
                )
                self.reply(400, "Figma could not be connected. Return to Wework.")

    with HTTPServer(("127.0.0.1", 0), Callback) as server:
        server.timeout = 0.25
        redirect = f"http://127.0.0.1:{server.server_port}/callback"
        try:
            registration = http.json(
                REGISTER,
                data=json.dumps(
                    {
                        "client_name": "Wework Figma",
                        "client_uri": "https://github.com/wecode-ai/wework-plugins",
                        "redirect_uris": [redirect],
                        "grant_types": ["authorization_code", "refresh_token"],
                        "response_types": ["code"],
                        "token_endpoint_auth_method": "client_secret_basic",
                        "scope": "mcp:connect",
                    }
                ).encode(),
                headers={"Content-Type": "application/json"},
            )
        except FigmaError as exc:
            if exc.code in {"figma_network_error", "figma_rate_limited"}:
                raise FigmaError(
                    exc.code, "During Figma OAuth client registration: " + exc.message
                ) from None
            if exc.code == "figma_access_denied":
                raise FigmaError(
                    "figma_oauth_registration_rejected",
                    "Figma rejected OAuth client registration (HTTP 403), before user authorization. Check this client's registration permission with Figma.",
                ) from None
            raise FigmaError(
                "figma_oauth_registration_rejected",
                "Figma rejected OAuth client registration. Confirm the client's MCP approval and registration requirements. "
                + exc.message,
            ) from None
        if (
            not all(
                isinstance(registration.get(k), str) and registration[k]
                for k in ("client_id", "client_secret")
            )
            or registration.get("token_endpoint_auth_method", "client_secret_basic")
            != "client_secret_basic"
        ):
            raise FigmaError(
                "figma_oauth_client_invalid",
                "Figma did not register the required OAuth client.",
            )
        client = {
            "client_id": registration["client_id"],
            "client_secret": registration["client_secret"],
        }
        url = (
            AUTHORIZATION
            + "?"
            + urlencode(
                {
                    "client_id": client["client_id"],
                    "redirect_uri": redirect,
                    "response_type": "code",
                    "scope": "mcp:connect",
                    "state": state,
                    "code_challenge": challenge,
                    "code_challenge_method": "S256",
                    "resource": MCP_URL,
                }
            )
        )
        if not open_browser(url):
            raise FigmaError(
                "figma_browser_open_failed",
                "The system browser could not be opened. Configure a default browser and retry.",
            )
        deadline = time.monotonic() + timeout
        while not completed:
            if time.monotonic() >= deadline:
                raise FigmaError(
                    "figma_auth_timeout",
                    "Figma authorization timed out. You can reconnect from Wework.",
                )
            server.handle_request()
        if isinstance(completed[0], FigmaError):
            raise completed[0]
        return {"status": "ok", **completed[0]}


def access(store=None, http=None, refresh=True):
    store, http = store or Store(), http or Http()
    with store.locked():
        data = store.read()
        grant = data.get("grant") or {}
        if not grant.get("access_token") or grant.get("refresh_pending"):
            raise login_required()
        expiry = grant.get("expires_at")
        if type(expiry) not in (int, float) or not math.isfinite(expiry):
            raise login_required()
        if expiry <= time.time() + 60:
            if not refresh or not grant.get("refresh_token"):
                raise login_required()
            # An uncertain refresh is not retried: persist its intent first.
            grant["refresh_pending"] = True
            store.write(data)
            token = exchange_token(
                http,
                grant.get("client") or {},
                {
                    "grant_type": "refresh_token",
                    "refresh_token": grant["refresh_token"],
                },
            )
            if token.get("user_id_string") and str(token["user_id_string"]) != str(
                grant["account_id"]
            ):
                raise login_required()
            grant.update(token)
            grant.pop("refresh_pending", None)
            store.write(data)
        return dict(grant)


def health(store=None, http=None):
    store, http = store or Store(), http or Http()
    try:
        grant = access(store, http)
        try:
            result = (
                FigmaMcp(grant["access_token"], http).initialize().call("whoami", {})
            )
            account = identity(result, grant)
            if account["account_id"] != grant["account_id"]:
                raise login_required()
        except FigmaError as exc:
            if exc.code == "connector_auth_required":
                store.invalidate(grant["access_token"])
            raise
        return {"status": "ok", **account}
    except FigmaError as exc:
        return exc.native(
            "need_login" if exc.code == "connector_auth_required" else "error"
        )
