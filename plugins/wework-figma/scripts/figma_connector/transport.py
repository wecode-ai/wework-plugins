"""Bounded, redirect-free HTTP requests to the official Figma service."""

import json
import socket
import time
from urllib import error, request

from . import FigmaError, VERSION, login_required

MCP_URL = "https://mcp.figma.com/mcp"
ISSUER = "https://api.figma.com"
METADATA = ISSUER + "/.well-known/oauth-authorization-server"
MAX_RESPONSE = 8 * 1024 * 1024
MAX_OUTPUT = 900_000


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Never forward a bearer or confidential-client header to a redirect.
        return None


class Http:
    def __init__(self):
        self.opener = request.build_opener(NoRedirect())

    def send(self, url, *, data=None, headers=None, timeout=30, rpc_id=None):
        try:
            with self.opener.open(
                request.Request(url, data=data, headers=headers or {}), timeout=timeout
            ) as response:
                if rpc_id is not None and "text/event-stream" in response.headers.get(
                    "Content-Type", ""
                ):
                    total, fields = 0, []
                    deadline = time.monotonic() + timeout
                    while time.monotonic() < deadline:
                        line = response.readline(MAX_RESPONSE + 1)
                        total += len(line)
                        if total > MAX_RESPONSE:
                            raise FigmaError(
                                "figma_response_too_large",
                                "Select a smaller node or batch the operation.",
                            )
                        if not line:
                            break
                        if line.strip() == b"":
                            if fields:
                                try:
                                    message = json.loads(b"\n".join(fields))
                                    if (
                                        isinstance(message, dict)
                                        and message.get("id") == rpc_id
                                    ):
                                        # Close immediately after this response; SSE may stay open.
                                        body = (
                                            b"data: "
                                            + json.dumps(message).encode()
                                            + b"\n\n"
                                        )
                                        return body, response.headers
                                except (ValueError, UnicodeError):
                                    raise FigmaError(
                                        "figma_invalid_response",
                                        "Figma returned an invalid MCP event.",
                                    ) from None
                                fields = []
                        elif line.startswith(b"data:"):
                            fields.append(line[5:].lstrip(b" ").rstrip(b"\r\n"))
                    raise FigmaError(
                        "figma_invalid_response",
                        "Figma did not complete the MCP event response.",
                    )
                body = response.read(MAX_RESPONSE + 1)
                if len(body) > MAX_RESPONSE:
                    raise FigmaError(
                        "figma_response_too_large",
                        "Select a smaller node or batch the operation.",
                    )
                return body, response.headers
        except error.HTTPError as exc:
            status = exc.code
            exc.close()
            # Provider error bodies can contain authentication request details.
            if status == 401:
                raise login_required() from None
            if status == 403:
                raise FigmaError(
                    "figma_access_denied",
                    "Figma denied access (HTTP 403). Check client approval and file permissions.",
                ) from None
            if status == 404:
                raise FigmaError(
                    "figma_not_found",
                    "The Figma resource is not available to this account.",
                ) from None
            if status == 429:
                raise FigmaError(
                    "figma_rate_limited", "Figma rate limit reached. Retry later."
                ) from None
            raise FigmaError(
                "figma_http_error", f"Figma returned HTTP {status}."
            ) from None
        except (error.URLError, TimeoutError, socket.timeout, OSError, ValueError):
            raise FigmaError(
                "figma_network_error",
                "Figma could not be reached. The operation was not automatically retried.",
            ) from None

    def json(self, url, **kwargs):
        body, _ = self.send(url, **kwargs)
        try:
            result = json.loads(body)
            if not isinstance(result, dict):
                raise ValueError()
            return result
        except (ValueError, UnicodeError):
            raise FigmaError(
                "figma_invalid_response", "Figma returned an invalid response."
            ) from None


class FigmaMcp:
    def __init__(self, token, http=None):
        self.token = token
        self.http = http or Http()
        self.session = None
        self.sequence = 0
        self.protocol = "2025-03-26"

    def exchange(self, method, params=None, notification=False):
        self.sequence += 1
        payload = {"jsonrpc": "2.0", "method": method}
        if not notification:
            payload["id"] = self.sequence
        if params is not None:
            payload["params"] = params
        headers = {
            "Authorization": "Bearer " + self.token,
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": self.protocol,
        }
        if self.session:
            headers["Mcp-Session-Id"] = self.session
        body, response_headers = self.http.send(
            MCP_URL,
            data=json.dumps(payload).encode(),
            headers=headers,
            timeout=180 if method == "tools/call" else 30,
            rpc_id=payload.get("id"),
        )
        session = response_headers.get("Mcp-Session-Id")
        if session:
            self.session = session
        if notification:
            return {}
        try:
            if "text/event-stream" in response_headers.get("Content-Type", ""):
                messages = []
                data = []
                for line in body.decode().splitlines() + [""]:
                    if not line:
                        if data:
                            messages.append(json.loads("\n".join(data)))
                            data = []
                    elif line.startswith("data:"):
                        data.append(line[5:].lstrip(" "))
            else:
                messages = [json.loads(body)]
            reply = next(
                m
                for m in messages
                if isinstance(m, dict) and m.get("id") == payload["id"]
            )
            if "error" in reply:
                raise FigmaError(
                    "figma_mcp_error",
                    "Figma rejected the MCP request. No automatic replay was performed.",
                )
            result = reply["result"]
            if not isinstance(result, dict):
                raise ValueError()
            return result
        except (ValueError, UnicodeError, KeyError, StopIteration):
            raise FigmaError(
                "figma_invalid_response", "Figma returned an invalid MCP response."
            ) from None

    def initialize(self):
        result = self.exchange(
            "initialize",
            {
                "protocolVersion": self.protocol,
                "capabilities": {},
                "clientInfo": {"name": "wework-figma", "version": VERSION},
            },
        )
        version = result.get("protocolVersion")
        if version not in {"2024-11-05", "2025-03-26", "2025-06-18"}:
            raise FigmaError(
                "figma_protocol_unsupported",
                "Figma selected an unsupported MCP protocol version.",
            )
        self.protocol = version
        self.exchange("notifications/initialized", notification=True)
        return self

    def list_tools(self):
        tools, cursor, seen = [], None, set()
        for _ in range(30):
            page = self.exchange("tools/list", {"cursor": cursor} if cursor else {})
            if not isinstance(page.get("tools"), list):
                raise FigmaError(
                    "figma_invalid_response", "Figma returned an invalid tool catalog."
                )
            tools.extend(page["tools"])
            cursor = page.get("nextCursor")
            if cursor is None:
                return {"tools": tools}
            if not isinstance(cursor, str) or cursor in seen:
                break
            seen.add(cursor)
        raise FigmaError(
            "figma_invalid_response", "Figma tool catalog pagination did not finish."
        )

    def call(self, name, arguments):
        return self.exchange("tools/call", {"name": name, "arguments": arguments})
