"""Plugin-owned Figma MCP authentication and transport."""

VERSION = "0.2.0"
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


def login_required():
    return FigmaError(
        "connector_auth_required",
        "Connect Figma through this plugin's Wework connector.",
    )
