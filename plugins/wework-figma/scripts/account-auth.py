#!/usr/bin/env python3
"""Private SDK adapter, invoked only by Wework's credential broker."""

import sys
import auth_provider
from wegent_plugin_auth import AccountAuthAdapter

adapter = AccountAuthAdapter(
    connector_slug="wework-figma-account",
    credential_type="bearer",
    export=auth_provider.export_local,
    account_id=auth_provider.account_id,
    execute=auth_provider.execute,
    validate=auth_provider.validate,
    allowed_commands=auth_provider.ALLOWED_COMMANDS,
)

if __name__ == "__main__":
    raise SystemExit(adapter.main(sys.argv[1:]))
