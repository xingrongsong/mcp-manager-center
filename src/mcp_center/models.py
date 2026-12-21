from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


CLIENT_LABELS: dict[str, str] = {
    "claude": "Claude",
    "claude_desktop": "Claude Desktop",
    "codex": "Codex",
    "cursor": "Cursor",
    "vscode": "VS Code",
    "windsurf": "Windsurf",
    "gemini": "Gemini",
    "copilot": "GitHub Copilot",
    "opencode": "OpenCode",
    "hermes": "Hermes",
    "grokbuild": "Grok",
    "mcode": "Minimax",
    "pi": "Pi",
    "process": "运行进程",
}

CLIENT_SHORT_LABELS: dict[str, str] = {
    "claude": "CC",
    "claude_desktop": "CD",
    "codex": "CX",
    "cursor": "CU",
    "vscode": "VS",
    "windsurf": "WS",
    "gemini": "GM",
    "copilot": "GH",
    "opencode": "OC",
    "hermes": "HM",
    "grokbuild": "GK",
    "mcode": "MC",
    "pi": "PI",
    "process": "PR",
}

BASE_CLIENTS: list[str] = [
    "claude", "codex", "gemini", "opencode",
    "hermes", "grokbuild", "mcode", "pi",
]

EXTRA_CLIENTS: list[str] = [
    "claude_desktop", "cursor", "vscode", "windsurf", "copilot",
]

SENSITIVE_KEY_PARTS: tuple[str, ...] = (
    "token", "secret", "password", "passwd", "api_key",
    "apikey", "authorization", "cookie", "credential",
)


def is_sensitive_key(key: str) -> bool:
    lowered = key.lower().replace("-", "_")
    return any(part in lowered for part in SENSITIVE_KEY_PARTS)


def redact_value(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(key): ("<redacted>" if is_sensitive_key(str(key)) else redact_value(item))
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact_value(item) for item in value]
    if isinstance(value, str) and len(value) > 120:
        return "<redacted-long-value>"
    return value


def sanitize_url(url: str) -> str:
    if not url:
        return ""
    try:
        parts = urlsplit(url)
        query = [
            (key, "<redacted>" if is_sensitive_key(key) else value)
            for key, value in parse_qsl(parts.query, keep_blank_values=True)
        ]
        userinfo = "<redacted>@" if (parts.username or parts.password) else ""
        hostname = parts.hostname or ""
        if ":" in hostname and not hostname.startswith("["):
            hostname = f"[{hostname}]"
        netloc = f"{userinfo}{hostname}"
        if parts.port:
            netloc = f"{netloc}:{parts.port}"
        return urlunsplit((parts.scheme, netloc, parts.path, urlencode(query), ""))
    except Exception:
        return url


def sanitize_arguments(command: str, args: list[str] | None = None) -> list[str]:
    parts = [command] if command else []
    parts.extend(args or [])
    safe_parts: list[str] = []
    hide_next = False
    for part in parts:
        if hide_next:
            safe_parts.append("<redacted>")
            hide_next = False
            continue
        lowered = part.lower().lstrip("-")
        if any(name in lowered for name in ("token", "secret", "password", "api-key", "apikey")):
            if "=" in part:
                key, _ = part.split("=", 1)
                safe_parts.append(f"{key}=<redacted>")
            else:
                safe_parts.append(part)
                hide_next = True
            continue
        if "=" in part:
            key, value = part.split("=", 1)
            if is_sensitive_key(key):
                safe_parts.append(f"{key}=<redacted>")
                continue
            if len(value) > 80 and not value.startswith(("@", "http://", "https://")):
                safe_parts.append(f"{key}=<redacted-long-value>")
                continue
        if len(part) > 140 and not part.startswith(("@", "http://", "https://")):
            safe_parts.append("<redacted-long-value>")
            continue
        safe_parts.append(part)
    return safe_parts


def sanitize_command(command: str, args: list[str] | None = None) -> str:
    return " ".join(sanitize_arguments(command, args))


def truncate_middle(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    if limit <= 8:
        return text[:limit]
    left = (limit - 1) // 2
    right = limit - left - 1
    return f"{text[:left]}…{text[-right:]}"


@dataclass
class Source:
    client: str
    path: str
    origin: str
    raw: dict[str, Any] = field(default_factory=dict)
    enabled: bool = True
    note: str = ""


@dataclass
class MCPServer:
    name: str
    transport: str = "stdio"
    command: str = ""
    args: list[str] = field(default_factory=list)
    url: str = ""
    env: dict[str, str] = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)
    sources: dict[str, Source] = field(default_factory=dict)
    presence: set[str] = field(default_factory=set)
    origin: str = "config"
    status: str = "checking"
    status_text: str = "检测中"
    protocol: str = ""
    server_name: str = ""
    tools_count: int | None = None
    latency_ms: int | None = None
    error: str = ""
    pids: list[int] = field(default_factory=list)
    memory_mb: float | None = None
    detail: str = ""
    last_checked: datetime | None = None
    docker_servers: list[dict[str, Any]] = field(default_factory=list)
    process_command: str = ""
    wrapper_children: list[str] = field(default_factory=list)
    wrapped_by: list[str] = field(default_factory=list)

    @property
    def display_transport(self) -> str:
        return (self.transport or "unknown").lower()

    @property
    def display_target(self) -> str:
        if self.transport in ("http", "sse"):
            return sanitize_url(self.url)
        if self.process_command:
            return self.process_command
        return sanitize_command(self.command, self.args)

    @property
    def raw_target(self) -> str:
        if self.transport in ("http", "sse"):
            return self.url
        if self.process_command:
            return self.process_command
        return sanitize_command(self.command, self.args)

    @property
    def source_paths(self) -> list[str]:
        paths: list[str] = []
        for source in self.sources.values():
            if source.path and source.path not in paths:
                paths.append(source.path)
        return paths

    @property
    def primary_path(self) -> str:
        paths = self.source_paths
        return paths[0] if paths else ""

    def sanitized_config(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "name": self.name,
            "transport": self.transport,
        }
        if self.url:
            payload["url"] = sanitize_url(self.url)
        if self.command:
            payload["command"] = self.command
            safe_parts = sanitize_arguments(self.command, self.args)
            payload["args"] = safe_parts[1:] if self.command else safe_parts
        if self.env:
            payload["env"] = {key: "<redacted>" for key in self.env}
        if self.headers:
            payload["headers"] = {key: "<redacted>" for key in self.headers}
        return payload

    def source_summary(self) -> list[str]:
        lines: list[str] = []
        for source in self.sources.values():
            if source.origin == "cc-switch":
                lines.append(f"{CLIENT_LABELS.get(source.client, source.client)} · CC Switch 清单（只读）")
            elif source.origin == "process":
                lines.append("运行进程发现")
            else:
                lines.append(f"{CLIENT_LABELS.get(source.client, source.client)} · {source.path}")
        return lines


@dataclass
class ScanFile:
    client: str
    path: str
    exists: bool
    servers: int = 0
    error: str = ""


@dataclass
class DiscoveryResult:
    servers: list[MCPServer] = field(default_factory=list)
    files: list[ScanFile] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    scanned_at: datetime = field(default_factory=datetime.now)

    @property
    def source_count(self) -> int:
        return len({source.path for server in self.servers for source in server.sources.values() if source.path})

    @property
    def config_file_count(self) -> int:
        return sum(1 for item in self.files if item.exists and item.servers > 0)


def path_exists(path: str) -> bool:
    try:
        return Path(path).exists()
    except OSError:
        return False
