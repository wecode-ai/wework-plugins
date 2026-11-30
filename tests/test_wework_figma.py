"""Guard the migrated package's auth boundary and vendored dependency closure."""

import hashlib
import json
from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins/wework-figma"


class FigmaMigrationTests(unittest.TestCase):
    def test_vendored_account_sdk_matches_its_inventory(self):
        root = PLUGIN / "scripts/wegent_plugin_auth"
        inventory = json.loads((root / "vendor.json").read_text(encoding="utf-8"))
        for name, digest in inventory["files"].items():
            with self.subTest(file=name):
                self.assertEqual(
                    hashlib.sha256((root / name).read_bytes()).hexdigest(), digest
                )

    def test_oauth_cannot_fall_back_to_an_app_or_embedded_credentials(self):
        manifest = json.loads((PLUGIN / ".codex-plugin/plugin.json").read_text(encoding="utf-8"))
        self.assertNotIn("apps", manifest)
        (connector,) = manifest["connectors"]
        self.assertEqual(connector["slug"], "wework-figma-account")
        self.assertEqual(connector["localAuth"]["kind"], "browser_oauth")
        self.assertEqual(connector["accountAuth"]["credentialType"], "bearer")
        for action in ("health", "start", "logout"):
            self.assertTrue((PLUGIN / connector["localAuth"][action][0]).is_file())
        self.assertFalse((PLUGIN / ".app.json").exists())
        self.assertFalse((PLUGIN / "plugin.lock.json").exists())
        config = json.loads((PLUGIN / ".mcp.json").read_text(encoding="utf-8"))
        self.assertEqual(set(config), {"mcpServers"})
        self.assertEqual(set(config["mcpServers"]), {"wework_figma"})
        server = config["mcpServers"]["wework_figma"]
        # In particular forbid chatgpt auth, header helpers, proxy endpoints,
        # bearer env vars, and static client secrets in this distributable.
        self.assertEqual(
            set(server),
            {"type", "command", "args", "cwd", "env_vars", "tool_timeout_sec"},
        )
        self.assertEqual(server["type"], "stdio")
        self.assertEqual(server["command"], "node")
        self.assertEqual(server["args"], ["./scripts/mcp-launcher.mjs"])
        self.assertIn("WEGENT_PLUGIN_AUTH_MODE", server["env_vars"])

    def test_every_workflow_keeps_auth_and_tool_selection_plugin_scoped(self):
        skills = sorted((PLUGIN / "skills").glob("*/SKILL.md"))
        self.assertEqual(len(skills), 12)
        for path in skills:
            with self.subTest(skill=path.parent.name):
                text = path.read_text(encoding="utf-8")
                name = re.search(r"^name: (.+)$", text, re.MULTILINE)[1]
                self.assertEqual(name, path.parent.name)
                self.assertTrue(name.startswith("wework-figma-"))
                self.assertIn("this plugin's `wework_figma` local MCP", text)
                self.assertIn("list_figma_tools", text)
                self.assertIn("call_figma_tool", text)
                self.assertIn("../../docs/connection.md", text)
                self.assertIn("do not substitute the upstream", text.lower())
                self.assertNotIn("ToolSearch", text)

    def test_vendored_dependency_closure_and_license_survive_adaptation(self):
        source = json.loads((PLUGIN / "upstream-source.json").read_text(encoding="utf-8"))
        listed = set()
        for entry in source["files"]:
            with self.subTest(path=entry["path"]):
                path = PLUGIN / entry["path"]
                self.assertTrue(path.resolve().is_relative_to(PLUGIN.resolve()))
                self.assertFalse(path.is_symlink())
                self.assertTrue(path.is_file())
                self.assertNotIn(entry["path"], listed)
                listed.add(entry["path"])
                self.assertEqual(
                    hashlib.sha256(path.read_bytes()).hexdigest(), entry["sha256"]
                )
                self.assertRegex(entry["upstreamSha256"], r"^[0-9a-f]{64}$")
                if entry["path"] == "LICENSE.txt":
                    self.assertEqual(entry["sha256"], entry["upstreamSha256"])
        self.assertEqual(
            {
                p.relative_to(PLUGIN).as_posix()
                for p in (PLUGIN / "skills").rglob("*")
                if p.is_file()
            },
            {p for p in listed if p.startswith("skills/")},
        )
        self.assertIn("LICENSE.txt", listed)
        self.assertIn("Figma Developer Terms", (PLUGIN / "LICENSE.txt").read_text(encoding="utf-8"))

    def test_migrated_workflows_have_no_missing_or_external_local_dependencies(self):
        for path in PLUGIN.rglob("*.md"):
            for raw in re.findall(r"\]\(([^\s)]+)", path.read_text(encoding="utf-8")):
                target = raw.split("#")[0]
                if not target or re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", target):
                    continue
                with self.subTest(file=str(path.relative_to(PLUGIN)), target=target):
                    resolved = (path.parent / target).resolve()
                    self.assertTrue(resolved.is_relative_to(PLUGIN.resolve()))
                    self.assertTrue(resolved.exists())


if __name__ == "__main__":
    unittest.main()
