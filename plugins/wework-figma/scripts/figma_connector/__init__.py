"""Plugin-owned Figma MCP authentication and transport."""

VERSION = "0.2.1"
CONNECTOR = "wework-figma-account"
PLUGIN = "wework-figma"


class FigmaError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message

    def public(self):
        result = {"code": self.code, "message": self.message}
        if self.code == "connector_auth_required":
            result.update(error=self.code, pluginKey=PLUGIN, connectorSlug=CONNECTOR)
        return result

    def native(self, status="error"):
        # The standard localAuth host keeps hint, not message/code fields.
        return {
            "status": status,
            "errorCode": self.code,
            "hint": f"[{self.code}] {self.message}",
            **self.public(),
        }


def login_required():
    return FigmaError(
        "connector_auth_required",
        "Connect Figma through this plugin's Wework connector.",
    )
