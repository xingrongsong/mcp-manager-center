from __future__ import annotations

import copy
import json
import os
import re
import shutil
import sqlite3
import stat
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import tomlkit
import yaml

from .discovery import _strip_jsonc
from .models import BASE_CLIENTS, CLIENT_LABELS, MCPServer
from .platform_support import config_dir, process_name_key


AGENT_FLAGS: dict[str, str] = {
    "claude": "enabled_claude",
    "codex": "enabled_codex",
    "gemini": "enabled_gemini",
    "opencode": "enabled_opencode",
    "hermes": "enabled_hermes",
    "grokbuild": "enabled_grokbuild",
    "mcode": "enabled_mcode",
    "pi": "enabled_pi",
}

AGENT_KINDS: dict[str, str] = {
    "claude": "claude",
    "codex": "codex_toml",
    "gemini": "gemini",
    "opencode": "opencode",
    "hermes": "hermes",
    "grokbuild": "grok_toml",
    "mcode": "mcode",
    "pi": "pi",
}

_MANAGE_LOCK = threading.RLock()
_VALID_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_TRANSPORT_FIELDS = {
    "type", "transport", "url", "httpUrl", "command", "args", "env", "environment",
    "headers", "http_headers", "cwd", "enabled",
}
_PI_EXTRA_FIELDS = ("timeout", "description", "exposure", "toolExposure", "oauth", "auth")
_HERMES_EXTRA_FIELDS = ("enabled", "timeout", "connect_timeout", "tools", "sampling", "roots", "auth")


class ManagementError(RuntimeError):
    pass


@dataclass
class AgentAssignment:
    key: str
    label: str
    available: bool
    enabled: bool
    stored: bool
    path: str


@dataclass
class OperationResult:
    backup_dir: str
    enabled_agents: list[str]
    warnings: list[str]


def _read_text(path: Path) -> tuple[str, bool]:
    data = path.read_bytes()
    has_bom = data.startswith(b"\xef\xbb\xbf")
    return data.decode("utf-8-sig" if has_bom else "utf-8"), has_bom


def _write_atomic(path: Path, text: str, bom: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    encoding = "utf-8-sig" if bom else "utf-8"
    existing_mode = stat.S_IMODE(path.stat().st_mode) if path.exists() and os.name != "nt" else None
    try:
        with temporary.open("w", encoding=encoding, newline="") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if existing_mode is not None:
            os.chmod(temporary, existing_mode)
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            try:
                temporary.unlink()
            except OSError:
                pass


def _read_json_object(path: Path, jsonc: bool = False) -> dict[str, Any]:
    if not path.exists():
        return {}
    text, _ = _read_text(path)
    try:
        value = json.loads(_strip_jsonc(text) if jsonc else text)
    except (json.JSONDecodeError, ValueError) as exc:
        raise ManagementError(f"无法解析 {path}：{exc}") from exc
    if not isinstance(value, dict):
        raise ManagementError(f"{path} 的根节点必须是 JSON 对象")
    return value


def _write_json(path: Path, document: dict[str, Any], bom: bool = False) -> None:
    _write_atomic(path, json.dumps(document, ensure_ascii=False, indent=2) + "\n", bom=bom)


def _spec_transport(spec: dict[str, Any]) -> str:
    explicit = str(spec.get("type") or spec.get("transport") or "").lower()
    if explicit in ("http", "streamable-http", "streamable_http", "remote"):
        return "http"
    if explicit in ("sse",):
        return "sse"
    if explicit in ("stdio", "local"):
        return "stdio"
    return "http" if spec.get("url") or spec.get("httpUrl") else "stdio"


def _validate_spec(spec: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(spec, dict):
        raise ManagementError("MCP 配置必须是对象")
    normalized = copy.deepcopy(spec)
    transport = _spec_transport(normalized)
    normalized["type"] = transport
    if transport == "stdio":
        command = normalized.get("command")
        if not isinstance(command, str) or not command.strip():
            raise ManagementError("stdio MCP 必须填写启动命令")
        if "args" in normalized and not isinstance(normalized["args"], list):
            raise ManagementError("args 必须是数组")
        if "env" in normalized and not isinstance(normalized["env"], dict):
            raise ManagementError("env 必须是对象")
        normalized.pop("url", None)
        normalized.pop("headers", None)
    else:
        url = normalized.get("url") or normalized.get("httpUrl")
        if not isinstance(url, str) or not url.lower().startswith(("http://", "https://")):
            raise ManagementError("HTTP/SSE MCP 必须填写 http:// 或 https:// 地址")
        normalized["url"] = url
        normalized.pop("httpUrl", None)
        if "headers" in normalized and not isinstance(normalized["headers"], dict):
            raise ManagementError("headers 必须是对象")
        normalized.pop("command", None)
        normalized.pop("args", None)
        normalized.pop("env", None)
    return normalized


def _connection_spec(spec: dict[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(_validate_spec(spec))
    result.pop("enabled", None)
    result.pop("source", None)
    result.pop("transport", None)
    return result


class MCPManager:
    def __init__(self, home: Path | None = None, appdata: Path | None = None, check_cc_switch: bool = True) -> None:
        self.home = (home or Path.home()).resolve()
        self.appdata = (appdata or config_dir(self.home)).resolve()
        self.check_cc_switch = check_cc_switch
        self.cc_switch_db = self.home / ".cc-switch" / "cc-switch.db"
        self.backup_root = self.home / ".mcp-center" / "backups"

    def _agent_path(self, agent: str) -> Path:
        if agent == "claude":
            return self.home / ".claude.json"
        if agent == "codex":
            return self.home / ".codex" / "config.toml"
        if agent == "gemini":
            return self.home / ".gemini" / "settings.json"
        if agent == "opencode":
            candidates = [
                self.home / ".config" / "opencode" / "opencode.jsonc",
                self.home / ".config" / "opencode" / "opencode.json",
                self.appdata / "opencode" / "opencode.jsonc",
                self.appdata / "opencode" / "opencode.json",
            ]
            for candidate in candidates:
                if candidate.exists():
                    return candidate
            return candidates[1]
        if agent == "hermes":
            base = Path(os.environ.get("HERMES_HOME") or (self.home / ".hermes"))
            return base / "config.yaml"
        if agent == "grokbuild":
            return self.home / ".grok" / "config.toml"
        if agent == "mcode":
            base = Path(os.environ.get("MINIMAX_DATA_DIR") or os.environ.get("MAVIS_DATA_DIR") or (self.home / ".minimax"))
            return base / "mcp.json"
        if agent == "pi":
            base = Path(os.environ.get("PI_CODING_AGENT_DIR") or (self.home / ".pi" / "agent"))
            return base / "mcp.json"
        raise ManagementError(f"不支持的 Agent：{agent}")

    def _available(self, agent: str) -> bool:
        path = self._agent_path(agent)
        if path.exists():
            return True
        if agent == "opencode":
            return path.parent.exists() or (self.appdata / "opencode").exists()
        return path.parent.exists()

    def _check_conflicts(self) -> None:
        if not self.check_cc_switch:
            return
        try:
            import psutil

            for process in psutil.process_iter(["name"]):
                if process_name_key(str(process.info.get("name") or "")) in {"cc-switch", "cc switch"}:
                    raise ManagementError("CC Switch 正在运行。请先退出 CC Switch，再修改 MCP，避免数据库和配置文件互相覆盖。")
        except ManagementError:
            raise
        except Exception:
            pass

    def _connect(self, readonly: bool = False) -> sqlite3.Connection:
        if not self.cc_switch_db.exists():
            raise ManagementError("未找到 CC Switch 数据库，无法保存统一 MCP 清单")
        if readonly:
            connection = sqlite3.connect(f"file:{self.cc_switch_db.as_posix()}?mode=ro", uri=True, timeout=3.0)
        else:
            connection = sqlite3.connect(self.cc_switch_db, timeout=5.0, isolation_level=None)
        connection.row_factory = sqlite3.Row
        return connection

    def _row(self, connection: sqlite3.Connection, name: str) -> sqlite3.Row | None:
        return connection.execute(
            "select * from mcp_servers where lower(name)=lower(?) order by case when id=name then 0 else 1 end, id limit 1",
            (name,),
        ).fetchone()

    def assignments(self, server: MCPServer) -> list[AgentAssignment]:
        connection = self._connect(readonly=True)
        try:
            row = self._row(connection, server.name)
        finally:
            connection.close()
        result: list[AgentAssignment] = []
        for key in BASE_CLIENTS:
            available = self._available(key)
            stored = bool(row[AGENT_FLAGS[key]]) if row else False
            live = key in server.presence
            result.append(
                AgentAssignment(
                    key=key,
                    label=CLIENT_LABELS[key],
                    available=available,
                    enabled=(stored or live) if available else stored,
                    stored=stored,
                    path=str(self._agent_path(key)),
                )
            )
        return result

    def _snapshot(self, paths: list[Path]) -> dict[Path, bytes | None]:
        snapshots: dict[Path, bytes | None] = {}
        for path in paths:
            snapshots[path] = path.read_bytes() if path.exists() else None
        return snapshots

    def _restore_snapshots(self, snapshots: dict[Path, bytes | None]) -> None:
        for path, content in snapshots.items():
            try:
                if content is None:
                    if path.exists():
                        path.unlink()
                else:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.restore")
                    temporary.write_bytes(content)
                    os.replace(temporary, path)
            except OSError:
                pass

    def _persistent_backup(self, paths: list[Path]) -> Path:
        backup_dir = self.backup_root / f"{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"
        backup_dir.mkdir(parents=True, exist_ok=False)
        try:
            if self.cc_switch_db.exists():
                source = sqlite3.connect(f"file:{self.cc_switch_db.as_posix()}?mode=ro", uri=True)
                target = sqlite3.connect(backup_dir / "cc-switch.db")
                try:
                    source.backup(target)
                finally:
                    target.close()
                    source.close()
            for index, path in enumerate(paths):
                if path.exists() and path != self.cc_switch_db:
                    shutil.copy2(path, backup_dir / f"config-{index:02d}-{path.name}")
        except Exception as exc:
            raise ManagementError(f"创建备份失败，已取消修改：{exc}") from exc
        try:
            directories = sorted((item for item in self.backup_root.iterdir() if item.is_dir()), key=lambda item: item.stat().st_mtime, reverse=True)
            for old in directories[20:]:
                shutil.rmtree(old, ignore_errors=True)
        except OSError:
            pass
        return backup_dir

    def _read_toml(self, path: Path) -> tuple[Any, bool]:
        if path.exists():
            text, bom = _read_text(path)
            try:
                return tomlkit.parse(text) if text.strip() else tomlkit.document(), bom
            except Exception as exc:
                raise ManagementError(f"无法解析 {path}：{exc}") from exc
        return tomlkit.document(), False

    def _toml_native(self, spec: dict[str, Any], grok: bool = False) -> dict[str, Any]:
        clean = _connection_spec(spec)
        transport = _spec_transport(clean)
        result: dict[str, Any] = {}
        if transport == "stdio":
            result["command"] = clean["command"]
            if clean.get("args"):
                result["args"] = list(clean["args"])
            if clean.get("env"):
                result["env"] = {str(key): str(value) for key, value in clean["env"].items() if value is not None}
            if clean.get("cwd"):
                result["cwd"] = clean["cwd"]
        else:
            result["url"] = clean["url"]
            headers = clean.get("headers")
            if isinstance(headers, dict) and headers:
                result["headers" if grok else "http_headers"] = {str(key): str(value) for key, value in headers.items() if value is not None}
        for key, value in clean.items():
            if key in _TRANSPORT_FIELDS or key in ("timeout", "autoApprove"):
                continue
            if value is not None:
                result[key] = copy.deepcopy(value)
        return result

    def _set_toml_agent(self, path: Path, name: str, spec: dict[str, Any] | None, grok: bool = False) -> None:
        document, bom = self._read_toml(path)
        servers = document.get("mcp_servers")
        if servers is None:
            document["mcp_servers"] = tomlkit.table()
            servers = document["mcp_servers"]
        if not hasattr(servers, "items"):
            raise ManagementError(f"{path} 中的 mcp_servers 不是 TOML 表")
        if spec is None:
            if name in servers:
                del servers[name]
        else:
            native = self._toml_native(spec, grok=grok)
            existing = servers.get(name)
            if not grok and existing is not None and hasattr(existing, "get"):
                env_headers = existing.get("env_http_headers")
                if native.get("url") and env_headers is not None:
                    env_map = dict(env_headers)
                    literal = native.get("http_headers")
                    if isinstance(literal, dict):
                        for key in list(literal):
                            if key in env_map:
                                literal.pop(key, None)
                        if not literal:
                            native.pop("http_headers", None)
                    native["env_http_headers"] = env_map
                env_vars = existing.get("env_vars")
                if not native.get("url") and env_vars is not None and "env_vars" not in native:
                    native["env_vars"] = list(env_vars)
            servers[name] = native
        _write_atomic(path, document.as_string(), bom=bom)

    def _claude_native(self, spec: dict[str, Any]) -> dict[str, Any]:
        clean = _connection_spec(spec)
        allowed = {"type", "url", "command", "args", "env", "headers", "cwd", "startup_timeout_sec", "tool_timeout_sec", "startup_timeout_ms", "tool_timeout_ms"}
        return {key: copy.deepcopy(value) for key, value in clean.items() if key in allowed and value is not None}

    def _gemini_native(self, spec: dict[str, Any]) -> dict[str, Any]:
        clean = _connection_spec(spec)
        transport = _spec_transport(clean)
        result: dict[str, Any] = {}
        if transport == "stdio":
            result["command"] = clean["command"]
            if clean.get("args"):
                result["args"] = list(clean["args"])
            if clean.get("env"):
                result["env"] = copy.deepcopy(clean["env"])
        else:
            key = "httpUrl" if transport == "http" else "url"
            result[key] = clean["url"]
            if clean.get("headers"):
                result["headers"] = copy.deepcopy(clean["headers"])
        startup = int(float(clean.get("startup_timeout_sec") or 10) * 1000)
        tool = int(float(clean.get("tool_timeout_sec") or 60) * 1000)
        result["timeout"] = max(startup, tool)
        if "cwd" in clean:
            result["cwd"] = clean["cwd"]
        return result

    def _opencode_native(self, spec: dict[str, Any]) -> dict[str, Any]:
        clean = _connection_spec(spec)
        transport = _spec_transport(clean)
        if transport == "stdio":
            command = [clean["command"], *[str(item) for item in clean.get("args", [])]]
            result: dict[str, Any] = {"type": "local", "command": command, "enabled": True}
            if clean.get("env"):
                result["environment"] = copy.deepcopy(clean["env"])
            return result
        result = {"type": "remote", "url": clean["url"], "enabled": True}
        if clean.get("headers"):
            result["headers"] = copy.deepcopy(clean["headers"])
        return result

    def _mcode_native(self, spec: dict[str, Any]) -> dict[str, Any]:
        clean = _connection_spec(spec)
        allowed = {"type", "url", "command", "args", "env", "headers", "cwd"}
        result = {key: copy.deepcopy(value) for key, value in clean.items() if key in allowed and value is not None}
        result["type"] = _spec_transport(clean)
        result["enabled"] = True
        return result

    def _pi_native(self, spec: dict[str, Any]) -> dict[str, Any]:
        clean = _connection_spec(spec)
        transport = _spec_transport(clean)
        if transport == "sse":
            raise ManagementError("Pi 不支持 SSE，请改用 HTTP MCP")
        allowed = {"type", "url", "command", "args", "env", "headers", "cwd"}
        result = {key: copy.deepcopy(value) for key, value in clean.items() if key in allowed and value is not None}
        result["type"] = "http" if transport == "http" else "stdio"
        return result

    def _hermes_native(self, spec: dict[str, Any]) -> dict[str, Any]:
        clean = _connection_spec(spec)
        transport = _spec_transport(clean)
        if transport == "stdio":
            result: dict[str, Any] = {"command": clean["command"]}
            if clean.get("args"):
                result["args"] = list(clean["args"])
            if clean.get("env"):
                result["env"] = copy.deepcopy(clean["env"])
        else:
            result = {"url": clean["url"]}
            if clean.get("headers"):
                result["headers"] = copy.deepcopy(clean["headers"])
            if transport == "sse":
                result["transport"] = "sse"
        result["enabled"] = True
        return result

    def _set_json_agent(self, agent: str, path: Path, name: str, spec: dict[str, Any] | None, purge: bool) -> None:
        jsonc = path.suffix.lower() == ".jsonc"
        raw_text = ""
        bom = False
        if path.exists():
            raw_text, bom = _read_text(path)
        document = _read_json_object(path, jsonc=jsonc)
        if agent == "claude":
            container_key = "mcpServers"
            servers = document.setdefault(container_key, {})
            if not isinstance(servers, dict):
                raise ManagementError(f"{path} 中的 mcpServers 不是对象")
            if spec is None:
                servers.pop(name, None)
            else:
                servers[name] = self._claude_native(spec)
        elif agent == "gemini":
            servers = document.setdefault("mcpServers", {})
            if not isinstance(servers, dict):
                raise ManagementError(f"{path} 中的 mcpServers 不是对象")
            if spec is None:
                servers.pop(name, None)
            else:
                servers[name] = self._gemini_native(spec)
        elif agent == "opencode":
            servers = document.setdefault("mcp", {})
            if not isinstance(servers, dict):
                raise ManagementError(f"{path} 中的 mcp 不是对象")
            if spec is None:
                servers.pop(name, None)
            else:
                servers[name] = self._opencode_native(spec)
        elif agent == "mcode":
            servers = document.setdefault("mcpServers", {})
            if not isinstance(servers, dict):
                raise ManagementError(f"{path} 中的 mcpServers 不是对象")
            if spec is None:
                servers.pop(name, None)
            else:
                existing = servers.get(name)
                merged = dict(existing) if isinstance(existing, dict) else {}
                for key in list(merged):
                    if key in _TRANSPORT_FIELDS:
                        merged.pop(key, None)
                merged.update(self._mcode_native(spec))
                servers[name] = merged
        elif agent == "pi":
            servers = document.setdefault("mcpServers", {})
            if not isinstance(servers, dict):
                raise ManagementError(f"{path} 中的 mcpServers 不是对象")
            existing = servers.get(name)
            if spec is None and not purge:
                if isinstance(existing, dict):
                    existing["enabled"] = False
                else:
                    return
            elif spec is None:
                servers.pop(name, None)
            else:
                merged = dict(existing) if isinstance(existing, dict) else {}
                for key in _TRANSPORT_FIELDS:
                    merged.pop(key, None)
                for key in _PI_EXTRA_FIELDS:
                    if key in spec and key not in merged:
                        merged[key] = copy.deepcopy(spec[key])
                merged.update(self._pi_native(spec))
                merged["enabled"] = True
                servers[name] = merged
        else:
            raise ManagementError(f"不支持的 JSON Agent：{agent}")
        _write_json(path, document, bom=bom)

    def _set_hermes_agent(self, path: Path, name: str, spec: dict[str, Any] | None) -> None:
        bom = False
        if path.exists():
            text, bom = _read_text(path)
            try:
                document = yaml.safe_load(text) or {}
            except yaml.YAMLError as exc:
                raise ManagementError(f"无法解析 {path}：{exc}") from exc
        else:
            document = {}
        if not isinstance(document, dict):
            raise ManagementError(f"{path} 的根节点必须是 YAML 映射")
        servers = document.setdefault("mcp_servers", {})
        if not isinstance(servers, dict):
            raise ManagementError(f"{path} 中的 mcp_servers 不是映射")
        if spec is None:
            servers.pop(name, None)
        else:
            existing = servers.get(name)
            merged = dict(existing) if isinstance(existing, dict) else {}
            native = self._hermes_native(spec)
            for key in list(merged):
                if key in _TRANSPORT_FIELDS and key not in _HERMES_EXTRA_FIELDS:
                    merged.pop(key, None)
            if isinstance(existing, dict):
                for key in _HERMES_EXTRA_FIELDS:
                    if key in existing:
                        merged[key] = existing[key]
            merged.update(native)
            servers[name] = merged
        text = yaml.safe_dump(document, allow_unicode=True, sort_keys=False, default_flow_style=False)
        _write_atomic(path, text, bom=bom)

    def _set_agent(self, agent: str, name: str, spec: dict[str, Any] | None, purge: bool = False) -> None:
        if not self._available(agent):
            return
        path = self._agent_path(agent)
        if spec is None and not path.exists():
            return
        kind = AGENT_KINDS[agent]
        if kind == "codex_toml":
            self._set_toml_agent(path, name, spec, grok=False)
        elif kind == "grok_toml":
            self._set_toml_agent(path, name, spec, grok=True)
        elif kind == "hermes":
            self._set_hermes_agent(path, name, spec)
        else:
            self._set_json_agent(agent, path, name, spec, purge=purge)

    def _spec_from_server(self, server: MCPServer) -> dict[str, Any]:
        spec: dict[str, Any] = {"type": server.transport}
        if server.transport == "stdio":
            spec["command"] = server.command
            if server.args:
                spec["args"] = list(server.args)
            if server.env:
                spec["env"] = dict(server.env)
        else:
            spec["url"] = server.url
            if server.headers:
                spec["headers"] = dict(server.headers)
        return _validate_spec(spec)

    def _available_paths(self) -> list[Path]:
        return [self._agent_path(agent) for agent in BASE_CLIENTS if self._available(agent)]

    def _apply(self, name: str, spec: dict[str, Any], selected: set[str], server: MCPServer | None, require_new: bool) -> OperationResult:
        with _MANAGE_LOCK:
            self._check_conflicts()
            spec = _validate_spec(spec)
            connection = self._connect()
            snapshots: dict[Path, bytes | None] = {}
            try:
                connection.execute("begin immediate")
                row = self._row(connection, name)
                if require_new and row is not None:
                    raise ManagementError(f"CC Switch 清单中已经存在 MCP：{name}")
                if require_new and not selected:
                    raise ManagementError("请至少选择一个 Agent")
                unknown = selected.difference(BASE_CLIENTS)
                if unknown:
                    raise ManagementError(f"未知 Agent：{', '.join(sorted(unknown))}")
                unavailable = [key for key in selected if not self._available(key)]
                if unavailable:
                    labels = "、".join(CLIENT_LABELS[key] for key in unavailable)
                    raise ManagementError(f"以下 Agent 尚未安装或未初始化，无法写入：{labels}")
                if "pi" in selected and not re.fullmatch(r"[A-Za-z0-9_-]+", name):
                    raise ManagementError("Pi 的 MCP 名称只能包含字母、数字、下划线和连字符")
                if row is not None:
                    config_name = str(row["id"])
                    old_spec = json.loads(row["server_config"])
                    if not isinstance(old_spec, dict):
                        raise ManagementError("CC Switch 中的 server_config 不是对象")
                    if server is None:
                        spec = _validate_spec(old_spec)
                else:
                    if not _VALID_NAME.fullmatch(name):
                        raise ManagementError("MCP 名称只能包含字母、数字、点、下划线和连字符，且不能包含空格")
                    config_name = name
                paths = self._available_paths()
                snapshots = self._snapshot(paths)
                backup_dir = self._persistent_backup(paths)
                for agent in BASE_CLIENTS:
                    if not self._available(agent):
                        continue
                    self._set_agent(agent, config_name, spec if agent in selected else None, purge=False)
                flags: dict[str, int] = {}
                for agent, column in AGENT_FLAGS.items():
                    if self._available(agent):
                        flags[column] = int(agent in selected)
                    else:
                        flags[column] = int(bool(row[column])) if row is not None else 0
                serialized = json.dumps(spec, ensure_ascii=False, separators=(",", ":"))
                if row is None:
                    columns = ["id", "name", "server_config", *AGENT_FLAGS.values()]
                    placeholders = ", ".join("?" for _ in columns)
                    values = [config_name, name, serialized, *[flags[column] for column in AGENT_FLAGS.values()]]
                    connection.execute(f"insert into mcp_servers ({', '.join(columns)}) values ({placeholders})", values)
                else:
                    assignments = ["server_config=?", *[f"{column}=?" for column in AGENT_FLAGS.values()]]
                    values = [serialized, *[flags[column] for column in AGENT_FLAGS.values()], row["id"]]
                    connection.execute(f"update mcp_servers set {', '.join(assignments)} where id=?", values)
                connection.commit()
                return OperationResult(
                    backup_dir=str(backup_dir),
                    enabled_agents=[CLIENT_LABELS[key] for key in BASE_CLIENTS if key in selected],
                    warnings=[],
                )
            except Exception:
                try:
                    connection.rollback()
                except sqlite3.Error:
                    pass
                self._restore_snapshots(snapshots)
                raise
            finally:
                connection.close()

    def apply_assignments(self, server: MCPServer, selected: set[str]) -> OperationResult:
        connection = self._connect(readonly=True)
        try:
            row = self._row(connection, server.name)
        finally:
            connection.close()
        spec = json.loads(row["server_config"]) if row is not None else self._spec_from_server(server)
        if not isinstance(spec, dict):
            raise ManagementError("MCP 配置不是对象")
        return self._apply(server.name, spec, set(selected), server=server, require_new=False)

    def create_server(self, name: str, spec: dict[str, Any], selected: set[str]) -> OperationResult:
        return self._apply(name.strip(), spec, set(selected), server=None, require_new=True)

    def delete_server(self, server: MCPServer) -> OperationResult:
        with _MANAGE_LOCK:
            self._check_conflicts()
            connection = self._connect()
            snapshots: dict[Path, bytes | None] = {}
            try:
                connection.execute("begin immediate")
                row = self._row(connection, server.name)
                names = {server.name}
                if row is not None:
                    names.add(str(row["id"]))
                    names.add(str(row["name"]))
                paths = self._available_paths()
                snapshots = self._snapshot(paths)
                backup_dir = self._persistent_backup(paths)
                for agent in BASE_CLIENTS:
                    if not self._available(agent):
                        continue
                    for config_name in names:
                        self._set_agent(agent, config_name, None, purge=True)
                if row is not None:
                    connection.execute("delete from mcp_servers where id=?", (row["id"],))
                connection.commit()
                return OperationResult(backup_dir=str(backup_dir), enabled_agents=[], warnings=[])
            except Exception:
                try:
                    connection.rollback()
                except sqlite3.Error:
                    pass
                self._restore_snapshots(snapshots)
                raise
            finally:
                connection.close()
