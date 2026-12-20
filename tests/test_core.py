import unittest

from mcp_center.discovery import candidate_configs
from mcp_center.models import MCPServer, sanitize_command, sanitize_url


class SanitizationTests(unittest.TestCase):
    def test_sensitive_url_parts_are_hidden(self) -> None:
        value = sanitize_url("https://user:pass@example.test/mcp?token=secret&mode=read#fragment")
        self.assertNotIn("secret", value)
        self.assertNotIn("pass", value)
        self.assertNotIn("fragment", value)
        self.assertIn("mode=read", value)

    def test_command_and_argument_secrets_are_hidden(self) -> None:
        value = sanitize_command("server.exe", ["--token", "short-secret", "--api-key=another"])
        self.assertNotIn("short-secret", value)
        self.assertNotIn("another", value)
        self.assertIn("--token", value)

    def test_server_config_hides_environment_and_headers(self) -> None:
        server = MCPServer(
            name="demo",
            command="demo.exe",
            args=["--token", "abc123"],
            env={"API_TOKEN": "env-secret"},
            headers={"Authorization": "Bearer header-secret"},
        )
        payload = server.sanitized_config()
        rendered = repr(payload)
        self.assertNotIn("abc123", rendered)
        self.assertNotIn("env-secret", rendered)
        self.assertNotIn("header-secret", rendered)
        self.assertEqual(payload["env"]["API_TOKEN"], "<redacted>")


class DiscoveryTests(unittest.TestCase):
    def test_claude_locations_use_the_shared_client_key(self) -> None:
        claude_entries = [entry for entry in candidate_configs() if entry[1].name in (".claude.json", "mcp.json") and ".claude" in str(entry[1])]
        self.assertEqual(len(claude_entries), 2)
        self.assertTrue(all(entry[0] == "claude" for entry in claude_entries))


if __name__ == "__main__":
    unittest.main()
