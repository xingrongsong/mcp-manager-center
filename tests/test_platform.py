import tempfile
import unittest
from pathlib import Path

from mcp_center.discovery import candidate_configs
from mcp_center.platform_support import build_open_command, config_dir, process_name_key
from mcp_center.runtime import _command_available, _is_generic_command, _is_runtime_process, _process_label


class PlatformSupportTests(unittest.TestCase):
    def test_config_directory_for_each_platform(self) -> None:
        home = Path("/home/demo")
        self.assertEqual(
            config_dir(home=home, env={"APPDATA": str(home / "Roaming")}, platform="win32"),
            home / "Roaming",
        )
        self.assertEqual(
            config_dir(home=home, env={}, platform="win32"),
            home / "AppData" / "Roaming",
        )
        self.assertEqual(
            config_dir(home=home, env={}, platform="darwin"),
            home / "Library" / "Application Support",
        )
        self.assertEqual(
            config_dir(home=home, env={"XDG_CONFIG_HOME": str(home / "custom-config")}, platform="linux"),
            home / "custom-config",
        )
        self.assertEqual(
            config_dir(home=home, env={}, platform="linux"),
            home / ".config",
        )

    def test_process_names_are_normalised_across_systems(self) -> None:
        self.assertEqual(process_name_key("C:\\Tools\\Node.EXE"), "node")
        self.assertEqual(process_name_key("/usr/bin/python3.12"), "python3.12")
        self.assertEqual(process_name_key("cc-switch.exe"), "cc-switch")

    def test_open_commands_for_each_platform(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            file_path = root / "config.json"
            file_path.write_text("{}", encoding="utf-8")
            self.assertEqual(
                build_open_command(file_path, platform="win32"),
                ["explorer", "/select,", str(file_path)],
            )
            self.assertIsNone(build_open_command(root, platform="win32"))
            self.assertEqual(
                build_open_command(file_path, platform="darwin"),
                ["open", "-R", str(file_path)],
            )
            self.assertEqual(
                build_open_command(root, platform="darwin"),
                ["open", str(root)],
            )
            self.assertEqual(
                build_open_command(file_path, platform="linux", opener="/usr/bin/xdg-open"),
                ["/usr/bin/xdg-open", str(root)],
            )
            self.assertEqual(
                build_open_command(root, platform="linux", opener="/usr/bin/gio"),
                ["/usr/bin/gio", "open", str(root)],
            )

    def test_candidate_configs_include_macos_and_linux_app_directories(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary) / "home"
            project = Path(temporary) / "project"
            mac_appdata = home / "Library" / "Application Support"
            mac_entries = candidate_configs(home=home, appdata=mac_appdata, cwd=project)
            mac_pairs = {(client, path) for client, path, _mode in mac_entries}
            self.assertIn(("codex", home / ".codex" / "config.toml"), mac_pairs)
            self.assertIn(("claude_desktop", mac_appdata / "Claude" / "claude_desktop_config.json"), mac_pairs)
            self.assertIn(("cursor", mac_appdata / "Cursor" / "User" / "mcp.json"), mac_pairs)
            self.assertIn(("vscode", mac_appdata / "Code" / "User" / "mcp.json"), mac_pairs)
            self.assertIn(("windsurf", mac_appdata / "Windsurf" / "User" / "mcp_config.json"), mac_pairs)
            self.assertIn(("opencode", mac_appdata / "opencode" / "opencode.json"), mac_pairs)
            self.assertIn(("copilot", project / ".mcp.json"), mac_pairs)

            linux_appdata = home / ".config"
            linux_entries = candidate_configs(home=home, appdata=linux_appdata, cwd=project)
            linux_paths = [path for _client, path, _mode in linux_entries]
            self.assertEqual(len(linux_paths), len(set(linux_paths)))
            linux_pairs = {(client, path) for client, path, _mode in linux_entries}
            self.assertIn(("claude_desktop", linux_appdata / "Claude" / "claude_desktop_config.json"), linux_pairs)
            self.assertIn(("vscode", linux_appdata / "Code" / "User" / "mcp.json"), linux_pairs)
            self.assertIn(("opencode", linux_appdata / "opencode" / "opencode.jsonc"), linux_pairs)

    def test_unix_process_and_command_detection(self) -> None:
        self.assertTrue(_is_generic_command("python3.12"))
        self.assertTrue(_is_generic_command("node.exe"))
        self.assertFalse(_is_generic_command("custom-mcp-server"))
        self.assertTrue(_is_runtime_process("python3.12"))
        self.assertTrue(_is_runtime_process("node.exe"))
        process = {
            "name": "mcp-server",
            "cmdline": ["/usr/local/bin/mcp-server", "--stdio"],
            "text": "/usr/local/bin/mcp-server --stdio",
        }
        self.assertEqual(_process_label(process), "mcp-server")
        grouped = {
            "name": "runner",
            "cmdline": ["/opt/mcp-servers/demo/runner"],
            "text": "/opt/mcp-servers/demo/runner",
        }
        self.assertEqual(_process_label(grouped), "demo")
        with tempfile.TemporaryDirectory() as temporary:
            command = Path(temporary) / "local-server"
            command.write_text("", encoding="utf-8")
            self.assertTrue(_command_available(str(command)))


if __name__ == "__main__":
    unittest.main()
