import json
import os
import sqlite3
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from mcp_center.management import AGENT_FLAGS, MCPManager
from mcp_center.models import BASE_CLIENTS, MCPServer


def create_database(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.execute(
        """
        create table mcp_servers (
            id text primary key, name text not null, server_config text not null,
            description text, homepage text, docs text, tags text not null default '[]',
            enabled_claude boolean not null default 0, enabled_codex boolean not null default 0,
            enabled_gemini boolean not null default 0, enabled_opencode boolean not null default 0,
            enabled_hermes boolean not null default 0, enabled_grokbuild boolean not null default 0,
            enabled_mcode boolean not null default 0, enabled_pi boolean not null default 0
        )
        """
    )
    connection.commit()
    connection.close()


class ManagementTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.home = Path(self.temporary.name)
        self.appdata = self.home / "AppData" / "Roaming"
        for relative in (".codex", ".gemini", ".config/opencode", ".hermes", ".grok", ".minimax", ".pi/agent"):
            (self.home / relative).mkdir(parents=True, exist_ok=True)
        (self.home / ".claude.json").write_text('{"mcpServers": {}}\n', encoding="utf-8")
        create_database(self.home / ".cc-switch" / "cc-switch.db")
        self.environment = patch.dict(
            os.environ,
            {
                "HERMES_HOME": str(self.home / ".hermes"),
                "MINIMAX_DATA_DIR": str(self.home / ".minimax"),
                "PI_CODING_AGENT_DIR": str(self.home / ".pi" / "agent"),
                "APPDATA": str(self.appdata),
            },
        )
        self.environment.start()
        self.manager = MCPManager(home=self.home, appdata=self.appdata, check_cc_switch=False)

    def tearDown(self) -> None:
        self.environment.stop()
        self.temporary.cleanup()

    def flags(self, name: str = "demo") -> dict[str, bool]:
        connection = sqlite3.connect(self.home / ".cc-switch" / "cc-switch.db")
        connection.row_factory = sqlite3.Row
        row = connection.execute("select * from mcp_servers where name=?", (name,)).fetchone()
        connection.close()
        self.assertIsNotNone(row)
        return {key: bool(row[column]) for key, column in AGENT_FLAGS.items()}

    def test_create_sync_disable_and_delete_across_all_agents(self) -> None:
        spec = {
            "type": "http",
            "url": "https://example.test/mcp",
            "headers": {"Authorization": "Bearer test-value"},
        }
        result = self.manager.create_server("demo", spec, set(BASE_CLIENTS))
        self.assertTrue(Path(result.backup_dir).is_dir())
        self.assertTrue(all(self.flags().values()))

        claude = json.loads((self.home / ".claude.json").read_text(encoding="utf-8"))
        self.assertEqual(claude["mcpServers"]["demo"]["url"], spec["url"])
        codex = tomllib.loads((self.home / ".codex" / "config.toml").read_text(encoding="utf-8"))
        self.assertEqual(codex["mcp_servers"]["demo"]["http_headers"]["Authorization"], "Bearer test-value")
        gemini = json.loads((self.home / ".gemini" / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(gemini["mcpServers"]["demo"]["httpUrl"], spec["url"])
        opencode = json.loads((self.home / ".config" / "opencode" / "opencode.json").read_text(encoding="utf-8"))
        self.assertEqual(opencode["mcp"]["demo"]["type"], "remote")
        hermes = yaml.safe_load((self.home / ".hermes" / "config.yaml").read_text(encoding="utf-8"))
        self.assertTrue(hermes["mcp_servers"]["demo"]["enabled"])
        grok = tomllib.loads((self.home / ".grok" / "config.toml").read_text(encoding="utf-8"))
        self.assertEqual(grok["mcp_servers"]["demo"]["headers"]["Authorization"], "Bearer test-value")
        mcode = json.loads((self.home / ".minimax" / "mcp.json").read_text(encoding="utf-8"))
        self.assertTrue(mcode["mcpServers"]["demo"]["enabled"])
        pi = json.loads((self.home / ".pi" / "agent" / "mcp.json").read_text(encoding="utf-8"))
        self.assertTrue(pi["mcpServers"]["demo"]["enabled"])

        server = MCPServer(name="demo", transport="http", url=spec["url"], presence=set(BASE_CLIENTS))
        self.manager.apply_assignments(server, {"claude", "pi"})
        flags = self.flags()
        self.assertEqual({key for key, enabled in flags.items() if enabled}, {"claude", "pi"})
        codex = tomllib.loads((self.home / ".codex" / "config.toml").read_text(encoding="utf-8"))
        self.assertNotIn("demo", codex.get("mcp_servers", {}))
        pi = json.loads((self.home / ".pi" / "agent" / "mcp.json").read_text(encoding="utf-8"))
        self.assertTrue(pi["mcpServers"]["demo"]["enabled"])

        self.manager.apply_assignments(server, set())
        self.assertFalse(any(self.flags().values()))
        pi = json.loads((self.home / ".pi" / "agent" / "mcp.json").read_text(encoding="utf-8"))
        self.assertFalse(pi["mcpServers"]["demo"]["enabled"])

        self.manager.delete_server(server)
        connection = sqlite3.connect(self.home / ".cc-switch" / "cc-switch.db")
        self.assertEqual(connection.execute("select count(*) from mcp_servers where name='demo'").fetchone()[0], 0)
        connection.close()
        pi = json.loads((self.home / ".pi" / "agent" / "mcp.json").read_text(encoding="utf-8"))
        self.assertNotIn("demo", pi["mcpServers"])

    def test_stdio_configuration_is_converted_per_agent(self) -> None:
        spec = {"type": "stdio", "command": "node", "args": ["server.js"], "env": {"MODE": "test"}}
        self.manager.create_server("local-demo", spec, {"codex", "opencode", "hermes"})
        codex = tomllib.loads((self.home / ".codex" / "config.toml").read_text(encoding="utf-8"))
        self.assertEqual(codex["mcp_servers"]["local-demo"]["command"], "node")
        opencode = json.loads((self.home / ".config" / "opencode" / "opencode.json").read_text(encoding="utf-8"))
        self.assertEqual(opencode["mcp"]["local-demo"]["command"], ["node", "server.js"])
        hermes = yaml.safe_load((self.home / ".hermes" / "config.yaml").read_text(encoding="utf-8"))
        self.assertEqual(hermes["mcp_servers"]["local-demo"]["env"]["MODE"], "test")

    def test_codex_environment_header_mapping_is_preserved(self) -> None:
        config = self.home / ".codex" / "config.toml"
        config.write_text(
            '[mcp_servers.protected]\nurl = "https://example.test/mcp"\n[mcp_servers.protected.env_http_headers]\nAuthorization = "API_TOKEN"\n',
            encoding="utf-8",
        )
        connection = sqlite3.connect(self.home / ".cc-switch" / "cc-switch.db")
        connection.execute(
            "insert into mcp_servers (id,name,server_config,enabled_codex) values (?,?,?,1)",
            ("protected", "protected", json.dumps({"type": "http", "url": "https://example.test/mcp", "headers": {"Authorization": "literal"}})),
        )
        connection.commit()
        connection.close()
        server = MCPServer(name="protected", transport="http", url="https://example.test/mcp", presence={"codex"})
        self.manager.apply_assignments(server, {"codex"})
        parsed = tomllib.loads(config.read_text(encoding="utf-8"))
        entry = parsed["mcp_servers"]["protected"]
        self.assertEqual(entry["env_http_headers"]["Authorization"], "API_TOKEN")
        self.assertNotIn("http_headers", entry)


if __name__ == "__main__":
    unittest.main()
