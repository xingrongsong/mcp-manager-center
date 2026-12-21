from __future__ import annotations

import http.client
import ctypes
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

try:
    import psutil
except ImportError:
    psutil = None

from .models import MCPServer, Source, sanitize_command, truncate_middle
from .platform_support import process_name_key


GENERIC_COMMANDS = {
    "node", "nodejs", "python", "python3", "pythonw", "py", "cmd", "powershell", "pwsh",
    "npx", "npm", "uvx", "uv", "docker", "bun", "deno",
}
GENERIC_ARGUMENTS = {"-y", "--yes", "-m", "--stdio", "stdio", "run", "start", "serve", "server", "gateway", "mcp", "--profile", "--transport"}
SKIP_PROCESS_NAMES = {
    "powershell", "pwsh", "cmd", "conhost", "windowsterminal",
    "bash", "zsh", "fish", "sh", "login",
}
RUNTIME_PROCESS_NAMES = {
    "node", "nodejs", "python", "python3", "pythonw", "py", "uv", "uvx",
    "bun", "deno", "java", "javaw", "dotnet", "ruby", "docker",
    "docker-compose", "server", "gateway",
}


def _command_key(value: str) -> str:
    key = process_name_key(value)
    for suffix in (".cmd", ".bat"):
        if key.endswith(suffix):
            return key[: -len(suffix)]
    return key


def _is_generic_command(value: str) -> bool:
    key = _command_key(value)
    return key in GENERIC_COMMANDS or re.fullmatch(r"python\d+(?:\.\d+)?", key) is not None


def _is_runtime_process(value: str) -> bool:
    key = process_name_key(value)
    return key in RUNTIME_PROCESS_NAMES or re.fullmatch(r"python\d+(?:\.\d+)?", key) is not None


def _windows_process_names() -> list[tuple[int, str]] | None:
    if os.name != "nt":
        return None
    try:
        from ctypes import wintypes

        class ProcessEntry32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", wintypes.LONG),
                ("dwFlags", wintypes.DWORD),
                ("szExeFile", wintypes.WCHAR * 260),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry32W)]
        kernel32.Process32FirstW.restype = wintypes.BOOL
        kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry32W)]
        kernel32.Process32NextW.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        snapshot = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
        if snapshot == wintypes.HANDLE(-1).value:
            return None
        entries: list[tuple[int, str]] = []
        try:
            entry = ProcessEntry32W()
            entry.dwSize = ctypes.sizeof(ProcessEntry32W)
            if not kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
                return None
            while True:
                entries.append((int(entry.th32ProcessID), str(entry.szExeFile)))
                if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                    break
        finally:
            kernel32.CloseHandle(snapshot)
        return entries
    except Exception:
        return None


def scan_processes(servers: list[MCPServer] | None = None) -> list[dict[str, Any]]:
    if psutil is None:
        return []
    current_pid = os.getpid()
    parent_pid = os.getppid()
    results: list[dict[str, Any]] = []
    configured_names = {
        process_name_key(server.command)
        for server in (servers or [])
        if server.command and not _is_generic_command(server.command)
    }
    entries = _windows_process_names()
    if entries is None:
        entries = []
        for proc in psutil.process_iter(["pid", "name"]):
            try:
                entries.append((int(proc.info["pid"] or 0), str(proc.info["name"] or "")))
            except (psutil.Error, OSError):
                continue
    for pid, name in entries:
        lowered_name = name.lower()
        name_key = process_name_key(name)
        if not _is_runtime_process(name_key) and "mcp" not in lowered_name and name_key not in configured_names:
            continue
        try:
            if pid == current_pid:
                continue
            process = psutil.Process(pid)
            cmdline = [str(item) for item in (process.cmdline() or []) if item is not None]
            memory = process.memory_info()
            memory_mb = round(float(memory.rss) / 1024 / 1024, 1) if memory else None
            joined = " ".join(cmdline).lower()
            own_markers = (
                "mcpcenter.exe",
                "mcpcenter",
                "mcp_center.py",
                "mcp-center\\src",
                "mcp-center/src",
                "mcp-center\\.venv",
                "mcp-center/.venv",
                "work\\mcp-center",
                "work/mcp-center",
            )
            if any(marker in joined for marker in own_markers):
                continue
            if pid == parent_pid and name_key in SKIP_PROCESS_NAMES and "mcp" in joined:
                continue
            results.append(
                {
                    "pid": pid,
                    "name": name,
                    "exe": "",
                    "cmdline": cmdline,
                    "text": joined,
                    "memory_mb": memory_mb,
                }
            )
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, OSError):
            continue
        except Exception:
            continue
    return results


def _strip_package_version(value: str) -> str:
    if value.startswith("@") and value.count("@") >= 2:
        return value.rsplit("@", 1)[0]
    if not value.startswith("@") and "@" in value:
        return value.rsplit("@", 1)[0]
    return value


def _server_tokens(server: MCPServer) -> set[str]:
    tokens: set[str] = set()
    command_lower = server.command.lower()
    stem = Path(command_lower).stem
    if stem and not _is_generic_command(stem) and len(stem) >= 4:
        tokens.add(stem)
    if command_lower and os.path.isabs(command_lower) and len(command_lower) > 8:
        tokens.add(command_lower)
    for arg in server.args:
        lowered = arg.lower().strip('"')
        if not lowered or lowered in GENERIC_ARGUMENTS or len(lowered) < 4:
            continue
        candidate = _strip_package_version(lowered)
        if candidate.startswith("@"):
            tokens.add(candidate)
            package_name = candidate.split("/", 1)[-1]
            if len(package_name) >= 4:
                tokens.add(package_name)
        if ("mcp" in candidate or "server" in candidate) and len(candidate) >= 5:
            tokens.add(candidate)
            tokens.add(Path(candidate).name)
        if "\\" in arg or "/" in arg:
            path_name = Path(arg.strip('"')).name.lower()
            parent_name = Path(arg.strip('"')).parent.name.lower()
            if "mcp" in path_name or "server" in path_name or "mcp" in parent_name:
                tokens.add(path_name)
                tokens.add(parent_name)
    return {token for token in tokens if token and not _is_generic_command(token) and token != "mcp"}


def _docker_spec(server: MCPServer) -> str:
    command = (server.command or "").lower()
    args = [arg.lower() for arg in server.args]
    if "docker" in command and "mcp" in args and "gateway" in args:
        if "--profile" in args:
            index = args.index("--profile")
            if index + 1 < len(args):
                return args[index + 1]
        return "gateway"
    return ""


def _match_server_processes(server: MCPServer, processes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    tokens = _server_tokens(server)
    docker_profile = _docker_spec(server)
    matches: list[dict[str, Any]] = []
    for process in processes:
        text = process["text"]
        name = process["name"].lower()
        if docker_profile:
            if "docker" in name and "mcp" in text and "gateway" in text:
                if docker_profile == "gateway" or docker_profile in text:
                    matches.append(process)
            continue
        if any(token in text for token in tokens):
            matches.append(process)
    return matches


def _process_label(process: dict[str, Any]) -> str | None:
    text = process["text"]
    noisy_markers = (
        "--type=renderer",
        "--type=gpu-process",
        "--type=utility",
        "--enable-features=",
        "--enable-blink-features=",
        "--standard-schemes=",
        "--mcp-oauth-redirect-uri",
        "--strict-mcp-config",
    )
    if any(marker in text for marker in noisy_markers):
        return None
    for part in process["cmdline"]:
        lowered = part.lower().strip('"')
        if lowered.startswith("@"):
            package = _strip_package_version(lowered)
            if "/" in package:
                scope, name = package.split("/", 1)
                if "mcp" in name:
                    if name == "mcp":
                        return f"{scope.lstrip('@')}-mcp"
                    return name
    for part in process["cmdline"]:
        lowered = part.lower().strip('"')
        if not lowered or lowered.startswith(("-", "http://", "https://")):
            continue
        has_separator = "/" in lowered or "\\" in lowered
        if not has_separator and not lowered.endswith((".js", ".mjs", ".cjs", ".py", ".ts", ".exe", ".sh")):
            continue
        path = Path(lowered)
        stem = path.stem.lower()
        parent = path.parent.name.lower()
        parts = {item.lower() for item in path.parts}
        if "mcp" in stem and stem not in GENERIC_ARGUMENTS:
            return stem
        if "mcp" in parent and parent not in GENERIC_ARGUMENTS:
            return parent
        if parts.intersection({"mcp-servers", "mcp_servers"}) and parent and len(parent) >= 3:
            return parent
    executable = process_name_key(process["name"])
    if "mcp" in executable and executable not in GENERIC_ARGUMENTS:
        return executable
    return None


def _process_only_servers(processes: list[dict[str, Any]], matched_pids: set[int]) -> list[MCPServer]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for process in processes:
        if process["pid"] in matched_pids:
            continue
        name = process_name_key(process["name"])
        text = process["text"]
        if name in SKIP_PROCESS_NAMES:
            continue
        if "mcp" not in text:
            continue
        if any(marker in text for marker in ("mcp-inspector", "mcpinspector", "mcpcenter", "mcp_center.py", "mcp-center")):
            continue
        label = _process_label(process)
        if not label:
            continue
        normalized = label.lower().lstrip("@")
        if normalized in GENERIC_ARGUMENTS or len(normalized) < 3:
            continue
        groups.setdefault(normalized, []).append(process)
    servers: list[MCPServer] = []
    for normalized, group in groups.items():
        first = group[0]
        label = _process_label(first) or normalized
        cmdline = first["cmdline"]
        safe_command = sanitize_command(cmdline[0], cmdline[1:]) if cmdline else first["name"]
        server = MCPServer(
            name=label,
            transport="stdio",
            origin="process",
            presence={"process"},
            command="",
            args=[],
            status="running",
            status_text="运行中",
            pids=[item["pid"] for item in group],
            memory_mb=round(sum(item.get("memory_mb") or 0 for item in group), 1),
            process_command=truncate_middle(safe_command, 180),
            detail="由运行进程自动发现，未在已知客户端配置中找到",
        )
        server.sources["process:runtime"] = Source(
            client="process",
            path="",
            origin="process",
            raw={"command": safe_command},
            enabled=True,
            note="运行进程",
        )
        servers.append(server)
    return servers


def _http_request(
    url: str,
    method: str,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = 2.5,
    read_body: bool = True,
) -> dict[str, Any]:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("只支持 http/https URL")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    path = parts.path or "/"
    if parts.query:
        path = f"{path}?{parts.query}"
    if parts.scheme == "https":
        connection: http.client.HTTPConnection = http.client.HTTPSConnection(
            parts.hostname,
            port,
            timeout=timeout,
            context=ssl.create_default_context(),
        )
    else:
        connection = http.client.HTTPConnection(parts.hostname, port, timeout=timeout)
    try:
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        data = response.read(2 * 1024 * 1024) if read_body else b""
        response_headers = {key.lower(): value for key, value in response.getheaders()}
        return {
            "status": response.status,
            "reason": response.reason,
            "headers": response_headers,
            "content_type": response_headers.get("content-type", ""),
            "body": data,
        }
    finally:
        connection.close()


def _decode_rpc(data: bytes, content_type: str) -> dict[str, Any] | None:
    text = data.decode("utf-8", "replace").strip()
    if not text:
        return None
    if "text/event-stream" in content_type.lower() or text.startswith("data:"):
        for line in text.splitlines():
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if not payload or payload == "[DONE]":
                continue
            try:
                parsed = json.loads(payload)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                continue
        return None
    parsed = json.loads(text)
    if isinstance(parsed, list) and parsed:
        parsed = parsed[0]
    return parsed if isinstance(parsed, dict) else None


def _rpc_headers(server: MCPServer, extra: dict[str, str] | None = None) -> dict[str, str]:
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "User-Agent": "MCPCenter/1.0",
    }
    headers.update(server.headers)
    if extra:
        headers.update(extra)
    return headers


def _friendly_network_error(exc: Exception) -> str:
    text = str(exc)
    if isinstance(exc, ConnectionRefusedError) or "refused" in text.lower() or "10061" in text:
        return "连接被拒绝，服务未启动"
    if isinstance(exc, TimeoutError) or "timed out" in text.lower():
        return "连接超时"
    if isinstance(exc, ssl.SSLError):
        return f"TLS 错误：{exc}"
    return f"{type(exc).__name__}: {text}"


def probe_http(server: MCPServer, timeout: float = 2.5) -> dict[str, Any]:
    started = time.perf_counter()
    if server.transport == "sse" or server.url.rstrip("/").endswith("/sse"):
        try:
            response = _http_request(
                server.url,
                "GET",
                _rpc_headers(server, {"Accept": "text/event-stream"}),
                timeout=timeout,
                read_body=False,
            )
            latency = int((time.perf_counter() - started) * 1000)
            if 200 <= response["status"] < 400:
                return {
                    "status": "online",
                    "status_text": "SSE 在线",
                    "latency_ms": latency,
                    "detail": "SSE 端点可达；此模式不读取 tools/list",
                }
            return {
                "status": "degraded",
                "status_text": f"HTTP {response['status']}",
                "latency_ms": latency,
                "error": response["reason"],
            }
        except Exception as exc:
            return {
                "status": "offline",
                "status_text": "离线",
                "latency_ms": int((time.perf_counter() - started) * 1000),
                "error": _friendly_network_error(exc),
            }

    last_error = ""
    last_latency = 0
    for protocol in ("2025-06-18", "2024-11-05"):
        initialize = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": protocol,
                    "capabilities": {},
                    "clientInfo": {"name": "mcp-center", "version": "1.0.0"},
                },
            }
        ).encode("utf-8")
        try:
            response = _http_request(server.url, "POST", _rpc_headers(server), initialize, timeout)
        except Exception as exc:
            return {
                "status": "offline",
                "status_text": "离线",
                "latency_ms": int((time.perf_counter() - started) * 1000),
                "error": _friendly_network_error(exc),
            }
        last_latency = int((time.perf_counter() - started) * 1000)
        if response["status"] in (401, 403):
            return {
                "status": "degraded",
                "status_text": "需要鉴权",
                "latency_ms": last_latency,
                "error": f"HTTP {response['status']} {response['reason']}".strip(),
            }
        if not (200 <= response["status"] < 300):
            last_error = f"HTTP {response['status']} {response['reason']}".strip()
            continue
        try:
            message = _decode_rpc(response["body"], response["content_type"])
        except Exception as exc:
            last_error = f"响应解析失败：{exc}"
            continue
        if not message:
            last_error = "HTTP 可达，但未返回 JSON-RPC 握手结果"
            continue
        if message.get("error"):
            error_value = message["error"]
            last_error = str(error_value.get("message") if isinstance(error_value, dict) else error_value)
            continue
        result = message.get("result") or {}
        session_id = response["headers"].get("mcp-session-id", "")
        extra_headers: dict[str, str] = {"MCP-Protocol-Version": str(result.get("protocolVersion") or protocol)}
        if session_id:
            extra_headers["Mcp-Session-Id"] = session_id
        tools_count: int | None = None
        try:
            notification = json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}).encode("utf-8")
            _http_request(
                server.url,
                "POST",
                _rpc_headers(server, extra_headers),
                notification,
                timeout=1.5,
                read_body=False,
            )
        except Exception:
            pass
        try:
            tools_payload = json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}).encode("utf-8")
            tools_response = _http_request(
                server.url,
                "POST",
                _rpc_headers(server, extra_headers),
                tools_payload,
                timeout,
            )
            tools_message = _decode_rpc(tools_response["body"], tools_response["content_type"])
            if tools_message and isinstance(tools_message.get("result"), dict):
                tools = tools_message["result"].get("tools")
                if isinstance(tools, list):
                    tools_count = len(tools)
        except Exception:
            pass
        server_info = result.get("serverInfo") if isinstance(result.get("serverInfo"), dict) else {}
        return {
            "status": "online",
            "status_text": "在线",
            "latency_ms": int((time.perf_counter() - started) * 1000),
            "protocol": str(result.get("protocolVersion") or protocol),
            "server_name": str(server_info.get("name") or ""),
            "tools_count": tools_count,
            "detail": "MCP initialize 握手成功",
        }
    return {
        "status": "degraded",
        "status_text": "MCP 握手失败",
        "latency_ms": last_latency,
        "error": last_error or "未知握手错误",
    }


_DOCKER_CACHE: dict[str, Any] = {"time": 0.0, "servers": []}


def docker_profile_servers() -> list[dict[str, Any]]:
    now = time.time()
    if now - _DOCKER_CACHE["time"] < 15:
        return list(_DOCKER_CACHE["servers"])
    results: list[dict[str, Any]] = []
    try:
        completed = subprocess.run(
            ["docker", "mcp", "profile", "server", "ls", "--format", "json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=4,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if completed.returncode == 0 and completed.stdout.strip():
            payload = json.loads(completed.stdout)
            profiles = payload if isinstance(payload, list) else [payload]
            for profile in profiles:
                if not isinstance(profile, dict):
                    continue
                profile_id = str(profile.get("id") or "")
                profile_name = str(profile.get("name") or profile_id)
                for item in profile.get("servers") or []:
                    if not isinstance(item, dict):
                        continue
                    snapshot = item.get("snapshot") if isinstance(item.get("snapshot"), dict) else {}
                    server_data = snapshot.get("server") if isinstance(snapshot.get("server"), dict) else {}
                    name = str(server_data.get("name") or item.get("image") or "unknown")
                    tools = server_data.get("tools") if isinstance(server_data.get("tools"), list) else []
                    results.append(
                        {
                            "profile_id": profile_id,
                            "profile": profile_name,
                            "name": name.split("/")[-1],
                            "tools": len(tools),
                            "description": str(server_data.get("description") or ""),
                        }
                    )
    except Exception:
        results = []
    _DOCKER_CACHE["time"] = now
    _DOCKER_CACHE["servers"] = results
    return list(results)


def _command_available(command: str) -> bool:
    value = command.strip().strip('"')
    if not value:
        return False
    path = Path(value)
    if path.is_absolute() or "\\" in value or "/" in value:
        return path.exists()
    return bool(shutil.which(value) or shutil.which(value + ".cmd") or shutil.which(value + ".exe"))


def _apply_probe(server: MCPServer, result: dict[str, Any], old_detail: str = "") -> None:
    server.status = str(result.get("status") or "degraded")
    server.status_text = str(result.get("status_text") or server.status)
    server.latency_ms = result.get("latency_ms")
    server.protocol = str(result.get("protocol") or server.protocol)
    server.server_name = str(result.get("server_name") or server.server_name)
    server.tools_count = result.get("tools_count")
    server.error = str(result.get("error") or "")
    result_detail = str(result.get("detail") or "")
    server.detail = "；".join(part for part in (old_detail, result_detail) if part)
    server.last_checked = datetime.now()


def _local_http_port(url: str) -> int | None:
    try:
        parts = urlsplit(url)
        scheme = parts.scheme.lower()
        if scheme not in ("http", "https"):
            return None
        host = (parts.hostname or "").lower()
        if host not in {"127.0.0.1", "localhost", "::1", "0.0.0.0", "::"}:
            return None
        return parts.port or (443 if scheme == "https" else 80)
    except ValueError:
        return None


def _listening_pids_by_port(ports: set[int]) -> dict[int, set[int]]:
    result: dict[int, set[int]] = {port: set() for port in ports}
    if not result or psutil is None:
        return result
    try:
        connections = psutil.net_connections(kind="inet")
    except (psutil.Error, OSError):
        return result
    for connection in connections:
        try:
            if connection.status != psutil.CONN_LISTEN or not connection.pid or not connection.laddr:
                continue
            port = int(connection.laddr.port)
        except (AttributeError, TypeError, ValueError):
            continue
        if port in result:
            result[port].add(int(connection.pid))
    return result


def _descendant_pids(pid: int) -> set[int]:
    if psutil is None:
        return set()
    try:
        return {int(child.pid) for child in psutil.Process(pid).children(recursive=True)}
    except (psutil.Error, OSError):
        return set()


def _memory_mb_by_pid(pids: set[int]) -> dict[int, float]:
    result: dict[int, float] = {}
    if psutil is None:
        return result
    for pid in pids:
        try:
            memory = psutil.Process(pid).memory_info()
            result[pid] = round(float(memory.rss) / 1024 / 1024, 1)
        except (psutil.Error, OSError):
            continue
    return result


def _apply_wrapper_relations(
    servers: list[MCPServer],
    listening_by_port: dict[int, set[int]],
    descendants_by_pid: dict[int, set[int]],
    memory_by_pid: dict[int, float] | None = None,
) -> None:
    for server in servers:
        server.wrapper_children = []
        server.wrapped_by = []

    for wrapper in servers:
        if wrapper.transport not in ("http", "sse"):
            continue
        port = _local_http_port(wrapper.url)
        if port is None:
            continue
        wrapper_pids = sorted(listening_by_port.get(port, set()))
        if not wrapper_pids:
            continue
        wrapper.pids = wrapper_pids
        if memory_by_pid:
            total_memory = sum(memory_by_pid.get(pid, 0.0) for pid in wrapper_pids)
            if total_memory:
                wrapper.memory_mb = round(total_memory, 1)
        descendants: set[int] = set()
        for pid in wrapper_pids:
            descendants.update(descendants_by_pid.get(pid, set()))
        if not descendants:
            continue
        for child in servers:
            if child is wrapper or child.transport != "stdio":
                continue
            if not descendants.intersection(child.pids):
                continue
            if child.name not in wrapper.wrapper_children:
                wrapper.wrapper_children.append(child.name)
            if wrapper.name not in child.wrapped_by:
                child.wrapped_by.append(wrapper.name)


def _link_http_wrappers(servers: list[MCPServer]) -> None:
    ports = {
        port
        for server in servers
        if server.transport in ("http", "sse")
        for port in [_local_http_port(server.url)]
        if port is not None
    }
    listening_by_port = _listening_pids_by_port(ports)
    listener_pids = {
        pid
        for pids in listening_by_port.values()
        for pid in pids
    }
    descendants_by_pid = {pid: _descendant_pids(pid) for pid in listener_pids}
    memory_by_pid = _memory_mb_by_pid(listener_pids)
    _apply_wrapper_relations(servers, listening_by_port, descendants_by_pid, memory_by_pid)


def detect_servers(servers: list[MCPServer], include_processes: bool = True) -> list[MCPServer]:
    processes = scan_processes(servers)
    matched_pids: set[int] = set()
    http_servers: list[MCPServer] = []
    docker_entries: list[dict[str, Any]] | None = None

    for server in servers:
        server.last_checked = datetime.now()
        server.error = ""
        server.pids = []
        server.memory_mb = None
        if server.transport in ("http", "sse"):
            http_servers.append(server)
            continue
        matches = _match_server_processes(server, processes)
        if matches:
            server.pids = sorted({int(item["pid"]) for item in matches})
            matched_pids.update(server.pids)
            server.memory_mb = round(sum(item.get("memory_mb") or 0 for item in matches), 1)
            server.status = "running"
            server.status_text = "运行中"
            server.detail = f"检测到 {len(server.pids)} 个匹配进程"
        elif _command_available(server.command):
            server.status = "on_demand"
            server.status_text = "按需启动"
            server.detail = "stdio MCP 当前未运行；客户端启动时会按需拉起"
        else:
            server.status = "missing"
            server.status_text = "缺少命令"
            server.error = f"找不到命令：{server.command}"
        docker_profile = _docker_spec(server)
        if docker_profile:
            if docker_entries is None:
                docker_entries = docker_profile_servers()
            selected = [
                entry
                for entry in docker_entries
                if not entry.get("profile_id") or entry.get("profile_id") == docker_profile
            ]
            server.docker_servers = selected
            if selected:
                profile_names = sorted({str(entry.get("profile") or docker_profile) for entry in selected})
                extra = f"Docker MCP Profile：{', '.join(profile_names)} · {len(selected)} 个服务"
                server.detail = "；".join(part for part in (server.detail, extra) if part)

    if http_servers:
        with ThreadPoolExecutor(max_workers=min(8, len(http_servers))) as pool:
            futures = {pool.submit(probe_http, server): server for server in http_servers}
            for future in as_completed(futures):
                server = futures[future]
                old_detail = server.detail
                try:
                    result = future.result()
                except Exception as exc:
                    result = {
                        "status": "degraded",
                        "status_text": "检测异常",
                        "latency_ms": None,
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                _apply_probe(server, result, old_detail)

    if include_processes:
        extra_servers = _process_only_servers(processes, matched_pids)
        existing_by_name = {server.name.lower(): server for server in servers}
        for extra in extra_servers:
            key = extra.name.lower()
            target = existing_by_name.get(key)
            if target is None:
                prefix_matches = [
                    existing
                    for name, existing in existing_by_name.items()
                    if len(name) >= 4 and key.startswith(name)
                ]
                if len(prefix_matches) == 1:
                    target = prefix_matches[0]
            if target is not None:
                target.pids = sorted(set(target.pids + extra.pids))
                if extra.memory_mb:
                    target.memory_mb = round((target.memory_mb or 0.0) + extra.memory_mb, 1)
                if target.transport == "stdio" and target.status in ("on_demand", "missing"):
                    target.status = "running"
                    target.status_text = "运行中"
                if not target.detail:
                    target.detail = extra.detail
            else:
                extra.detail = f"{extra.detail}；PID {', '.join(str(pid) for pid in extra.pids[:6])}"
                servers.append(extra)

    _link_http_wrappers(servers)
    servers.sort(key=lambda item: (item.origin == "process", item.name.lower()))
    return servers
