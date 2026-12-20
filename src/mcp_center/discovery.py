from __future__ import annotations

import json
import os
import re
import sqlite3
import tomllib
from pathlib import Path
from typing import Any

try:
    import yaml
except ImportError:
    yaml = None

from .models import DiscoveryResult, MCPServer, ScanFile, Source
from .platform_support import config_dir


def _strip_jsonc(text: str) -> str:
    output: list[str] = []
    index = 0
    in_string = False
    escaped = False
    line_comment = False
    block_comment = False
    length = len(text)
    while index < length:
        char = text[index]
        nxt = text[index + 1] if index + 1 < length else ""
        if line_comment:
            if char in "\r\n":
                line_comment = False
                output.append(char)
            else:
                output.append(" ")
            index += 1
            continue
        if block_comment:
            if char == "*" and nxt == "/":
                block_comment = False
                output.append("  ")
                index += 2
            else:
                output.append("\n" if char == "\n" else " ")
                index += 1
            continue
        if in_string:
            output.append(char)
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            index += 1
            continue
        if char == '"':
            in_string = True
            output.append(char)
            index += 1
            continue
        if char == "/" and nxt == "/":
            line_comment = True
            output.append("  ")
            index += 2
            continue
        if char == "/" and nxt == "*":
            block_comment = True
            output.append("  ")
            index += 2
            continue
        output.append(char)
        index += 1
    cleaned = "".join(output)
    return re.sub(r",(\s*[}\]])", r"\1", cleaned)


def _read_json(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8-sig")
    if not text.strip():
        return {}
    data = json.loads(_strip_jsonc(text))
    return data if isinstance(data, dict) else {}


def _read_config(path: Path, mode: str) -> dict[str, Any]:
    suffix = path.suffix.lower()
    if not path.exists() or path.stat().st_size == 0:
        return {}
    if suffix == ".toml":
        with path.open("rb") as handle:
            data = tomllib.load(handle)
        return data if isinstance(data, dict) else {}
    if suffix == ".yaml" or suffix == ".yml":
        if yaml is None:
            return {}
        data = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    return _read_json(path)


def _normalise_args(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if item is not None]


def _headers_from_config(config: dict[str, Any]) -> dict[str, str]:
    headers: dict[str, str] = {}
    for key in ("headers", "http_headers", "httpHeaders"):
        value = config.get(key)
        if isinstance(value, dict):
            headers.update({str(item_key): str(item_value) for item_key, item_value in value.items()})
    header_list = config.get("header")
    if isinstance(header_list, list):
        for item in header_list:
            if isinstance(item, dict) and item.get("key"):
                headers[str(item["key"])] = str(item.get("value", ""))
    env_headers = config.get("env_http_headers") or config.get("envHttpHeaders")
    if isinstance(env_headers, dict):
        for header_name, env_name in env_headers.items():
            value = os.environ.get(str(env_name))
            if value:
                headers[str(header_name)] = value
    return headers


def normalise_server(name: str, config: dict[str, Any], client: str, path: str) -> MCPServer | None:
    if not isinstance(config, dict):
        return None
    enabled = config.get("enabled", True) is not False and config.get("disabled", False) is not True
    command_value = config.get("command")
    args = _normalise_args(config.get("args"))
    if isinstance(command_value, list):
        if command_value:
            command = str(command_value[0])
            args = [str(item) for item in command_value[1:]] + args
        else:
            command = ""
    else:
        command = str(command_value) if command_value else ""
    url = str(
        config.get("url")
        or config.get("serverUrl")
        or config.get("endpoint")
        or config.get("uri")
        or ""
    )
    type_hint = str(config.get("type") or config.get("transport") or "").lower()
    if url or type_hint in ("http", "sse", "streamable-http", "streamable_http", "remote"):
        transport = "sse" if "sse" in type_hint or url.rstrip("/").endswith("/sse") else "http"
        if not url:
            return None
        server = MCPServer(
            name=name,
            transport=transport,
            url=url,
            headers=_headers_from_config(config),
            presence={client} if enabled else set(),
        )
    elif command or type_hint in ("stdio", "local"):
        if not command:
            return None
        env_value = config.get("env") or config.get("environment") or {}
        env = {
            str(key): str(value)
            for key, value in env_value.items()
            if value is not None
        } if isinstance(env_value, dict) else {}
        server = MCPServer(
            name=name,
            transport="stdio",
            command=command,
            args=args,
            env=env,
            presence={client} if enabled else set(),
        )
    else:
        return None
    server.origin = "config"
    server.sources[f"{client}:live:{path}"] = Source(
        client=client,
        path=path,
        origin="live",
        raw=config,
        enabled=enabled,
    )
    return server


def _named_servers(data: dict[str, Any], mode: str) -> list[tuple[str, dict[str, Any], str]]:
    results: list[tuple[str, dict[str, Any], str]] = []
    containers: list[tuple[str, Any]] = []
    if mode == "mcp_servers":
        containers.append(("", data.get("mcp_servers")))
    elif mode == "opencode":
        containers.append(("", data.get("mcp")))
        containers.append(("", data.get("mcpServers")))
    elif mode == "claude_code":
        containers.append(("", data.get("mcpServers")))
        projects = data.get("projects")
        if isinstance(projects, dict):
            for project_path, project in projects.items():
                if isinstance(project, dict):
                    containers.append((f"项目 {project_path}", project.get("mcpServers")))
    else:
        containers.append(("", data.get("mcpServers")))
        containers.append(("", data.get("servers")))
    seen: set[tuple[str, str]] = set()
    for note, container in containers:
        if not isinstance(container, dict):
            continue
        for name, config in container.items():
            key = (str(name), note)
            if key in seen:
                continue
            seen.add(key)
            if isinstance(config, dict):
                results.append((str(name), config, note))
    return results


def candidate_configs(
    home: Path | None = None,
    appdata: Path | None = None,
    cwd: Path | None = None,
) -> list[tuple[str, Path, str]]:
    home_path = (home or Path.home()).expanduser()
    appdata_path = appdata or config_dir(home_path)
    cwd_path = cwd or Path.cwd()
    entries: list[tuple[str, Path, str]] = [
        ("codex", home_path / ".codex" / "config.toml", "mcp_servers"),
        ("claude", home_path / ".claude.json", "claude_code"),
        ("claude", home_path / ".claude" / "mcp.json", "mcp_servers"),
        ("claude_desktop", appdata_path / "Claude" / "claude_desktop_config.json", "mcp_servers"),
        ("cursor", home_path / ".cursor" / "mcp.json", "mcp_servers"),
        ("cursor", appdata_path / "Cursor" / "User" / "mcp.json", "mcp_servers"),
        ("vscode", home_path / ".vscode" / "mcp.json", "mcp_servers"),
        ("vscode", appdata_path / "Code" / "User" / "mcp.json", "mcp_servers"),
        ("windsurf", home_path / ".codeium" / "windsurf" / "mcp_config.json", "mcp_servers"),
        ("windsurf", appdata_path / "Windsurf" / "User" / "mcp_config.json", "mcp_servers"),
        ("gemini", home_path / ".gemini" / "settings.json", "mcp_servers"),
        ("copilot", home_path / ".mcp.json", "mcp_servers"),
        ("opencode", home_path / ".config" / "opencode" / "opencode.jsonc", "opencode"),
        ("opencode", home_path / ".config" / "opencode" / "opencode.json", "opencode"),
        ("opencode", appdata_path / "opencode" / "opencode.jsonc", "opencode"),
        ("opencode", appdata_path / "opencode" / "opencode.json", "opencode"),
        ("hermes", home_path / ".hermes" / "config.yaml", "mcp_servers"),
        ("grokbuild", home_path / ".grok" / "config.toml", "mcp_servers"),
        ("mcode", home_path / ".minimax" / "mcp.json", "mcp_servers"),
        ("pi", home_path / ".pi" / "agent" / "mcp.json", "mcp_servers"),
        ("copilot", cwd_path / ".mcp.json", "mcp_servers"),
        ("cursor", cwd_path / ".cursor" / "mcp.json", "mcp_servers"),
        ("vscode", cwd_path / ".vscode" / "mcp.json", "mcp_servers"),
    ]
    seen: set[tuple[str, str]] = set()
    unique: list[tuple[str, Path, str]] = []
    for client, path, mode in entries:
        key = (client, os.path.normcase(str(path)))
        if key in seen:
            continue
        seen.add(key)
        unique.append((client, path, mode))
    return unique


def _merge_server(target: MCPServer, incoming: MCPServer) -> None:
    target.presence.update(incoming.presence)
    target.sources.update(incoming.sources)
    if not target.url and incoming.url:
        target.url = incoming.url
        target.headers = dict(incoming.headers)
    if not target.command and incoming.command:
        target.command = incoming.command
        target.args = list(incoming.args)
        target.env = dict(incoming.env)
    if (target.transport == "unknown" or not target.transport) and incoming.transport:
        target.transport = incoming.transport
    if incoming.display_target and target.display_target and incoming.display_target != target.display_target:
        note = "不同客户端对该 MCP 的定义不一致"
        if note not in target.detail:
            target.detail = f"{target.detail}；{note}".strip("；")


class ConfigScanner:
    def scan(self) -> DiscoveryResult:
        servers: dict[str, MCPServer] = {}
        files: list[ScanFile] = []
        errors: list[str] = []
        for client, path, mode in candidate_configs():
            exists = path.exists()
            record = ScanFile(client=client, path=str(path), exists=exists)
            if not exists:
                files.append(record)
                continue
            try:
                data = _read_config(path, mode)
                entries = _named_servers(data, mode)
                record.servers = len(entries)
                for name, config, note in entries:
                    server = normalise_server(name, config, client, str(path))
                    if server is None:
                        continue
                    if note:
                        server.detail = f"{server.detail}；{note}".strip("；")
                    key = name.strip().lower()
                    if key in servers:
                        _merge_server(servers[key], server)
                    else:
                        servers[key] = server
            except Exception as exc:
                record.error = f"{type(exc).__name__}: {exc}"
                errors.append(f"{path}: {record.error}")
            files.append(record)
        cc_record = self._scan_cc_switch(servers, errors)
        files.append(cc_record)
        ordered = sorted(servers.values(), key=lambda item: (item.origin == "process", item.name.lower()))
        return DiscoveryResult(servers=ordered, files=files, errors=errors)

    def _scan_cc_switch(self, servers: dict[str, MCPServer], errors: list[str]) -> ScanFile:
        db_path = Path.home() / ".cc-switch" / "cc-switch.db"
        record = ScanFile(client="cc_switch", path=str(db_path), exists=db_path.exists())
        if not db_path.exists():
            return record
        try:
            uri = f"file:{db_path.as_posix()}?mode=ro"
            connection = sqlite3.connect(uri, uri=True, timeout=2.0)
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                "select name, server_config, enabled_claude, enabled_codex, enabled_gemini, "
                "enabled_opencode, enabled_hermes, enabled_grokbuild, enabled_mcode, enabled_pi "
                "from mcp_servers"
            ).fetchall()
            connection.close()
            record.servers = len(rows)
            flags = {
                "claude": "enabled_claude",
                "codex": "enabled_codex",
                "gemini": "enabled_gemini",
                "opencode": "enabled_opencode",
                "hermes": "enabled_hermes",
                "grokbuild": "enabled_grokbuild",
                "mcode": "enabled_mcode",
                "pi": "enabled_pi",
            }
            for row in rows:
                raw_text = row["server_config"]
                config = json.loads(raw_text) if raw_text else {}
                if not isinstance(config, dict):
                    continue
                name = str(row["name"] or "").strip()
                if not name:
                    continue
                server = normalise_server(name, config, "cc-switch", str(db_path))
                if server is None:
                    continue
                server.presence.clear()
                for client, column in flags.items():
                    if row[column]:
                        server.presence.add(client)
                server.sources = {
                    "cc-switch:inventory": Source(
                        client="cc-switch",
                        path=str(db_path),
                        origin="cc-switch",
                        raw={},
                        enabled=True,
                        note="只读清单",
                    )
                }
                if server.origin == "config":
                    server.origin = "cc_switch_inventory"
                key = name.lower()
                if key in servers:
                    existing = servers[key]
                    existing.presence.update(server.presence)
                    existing.sources.update(server.sources)
                else:
                    servers[key] = server
        except Exception as exc:
            record.error = f"{type(exc).__name__}: {exc}"
            errors.append(f"{db_path}: {record.error}")
        return record
