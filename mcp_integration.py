"""
MCP-серверы: подключение внешних инструментов через Model Context Protocol.

Конфиг (mcp_config.json в проекте или в папке агента):
    {
      "mcpServers": {
        "filesystem": {
          "command": "npx",
          "args": ["-y", "@modelcontextprotocol/server-filesystem", "${project_root}"],
          "env": {"VAR": "value"}
        }
      }
    }

Инструменты серверов попадают модели как обычные функции `сервер__инструмент`.
"""

from __future__ import annotations

import json
import os
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

try:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    HAS_MCP = True
except ImportError:  # pragma: no cover - mcp необязателен
    HAS_MCP = False


@dataclass
class MCPServerSpec:
    name: str
    command: str
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    cwd: str | None = None


def _expand(value: Any, variables: dict[str, str]) -> Any:
    """Подставляет ${project_root}, ${agent_home}, ${env:VAR} в строки."""
    if isinstance(value, str):
        text = value
        for key, replacement in variables.items():
            text = text.replace(f"${{{key}}}", str(replacement))
        if "${env:" in text:
            import re
            text = re.sub(
                r"\$\{env:([A-Za-z0-9_]+)\}",
                lambda m: os.environ.get(m.group(1), ""),
                text,
            )
        return text
    if isinstance(value, list):
        return [_expand(item, variables) for item in value]
    if isinstance(value, dict):
        return {key: _expand(item, variables) for key, item in value.items()}
    return value


async def load_mcp_servers(path: str | Path, variables: dict | None = None
                           ) -> list[MCPServerSpec]:
    """Читает mcp_config.json и возвращает описания серверов."""
    config_path = Path(path)
    with open(config_path, encoding="utf-8") as handle:
        data = json.load(handle)
    servers = data.get("mcpServers") or data.get("servers") or {}
    if not isinstance(servers, dict):
        return []

    base_dir = config_path.parent
    result: list[MCPServerSpec] = []
    for name, raw in servers.items():
        if not isinstance(raw, dict) or not raw.get("command"):
            continue
        expanded = _expand(raw, variables or {})
        env = {str(k): str(v) for k, v in (expanded.get("env") or {}).items()}
        args = [str(arg) for arg in expanded.get("args") or []]
        cwd = expanded.get("cwd")
        result.append(MCPServerSpec(
            name=name,
            command=str(expanded["command"]),
            args=args,
            env=env,
            cwd=str(Path(cwd) if Path(cwd).is_absolute() else base_dir / cwd) if cwd else None,
        ))
    return result


def _to_openai_tool(tool, server_name: str) -> dict:
    """Описание инструмента MCP → формат функций GigaChat.

    Имя схемы параметров в разных версиях MCP SDK отличается
    (inputSchema / input_schema), поэтому проверяем оба.
    """
    parameters = (
        getattr(tool, "inputSchema", None)
        or getattr(tool, "input_schema", None)
        or {}
    )
    if isinstance(parameters, dict) is False:
        try:
            parameters = parameters.model_dump()
        except AttributeError:
            parameters = {}
    if not isinstance(parameters, dict):
        parameters = {}
    parameters.setdefault("type", "object")
    parameters.setdefault("properties", {})
    return {
        "name": f"{server_name}__{tool.name}",
        "description": (tool.description or "")[:1000],
        "parameters": {
            "type": "object",
            "properties": parameters.get("properties", {}),
            "required": parameters.get("required", []),
        },
    }


class MCPManager:
    """Держит открытые сессии MCP-серверов и проксирует вызовы инструментов."""

    def __init__(self):
        self._stack: AsyncExitStack | None = None
        self._sessions: dict[str, ClientSession] = {}
        self._tools: list[dict] = []
        self._tool_map: dict[str, tuple[str, str]] = {}
        self._errors: list[str] = []

    async def connect(self, servers: list[MCPServerSpec], roots: list[Path] | None = None) -> None:
        if not HAS_MCP:
            self._errors.append("пакет mcp не установлен — MCP-серверы не подключены")
            return
        self._stack = AsyncExitStack()
        await self._stack.__aenter__()
        for spec in servers:
            try:
                await self._connect_one(spec)
            except Exception as exc:
                self._errors.append(f"{spec.name}: {type(exc).__name__}: {exc}")

    async def _connect_one(self, spec: MCPServerSpec) -> None:
        assert self._stack is not None
        env = dict(os.environ)
        env.update(spec.env)
        params = StdioServerParameters(
            command=spec.command,
            args=spec.args,
            env=env,
            cwd=spec.cwd,
        )
        read, write = await self._stack.enter_async_context(stdio_client(params))
        session = await self._stack.enter_async_context(ClientSession(read, write))
        await session.initialize()
        self._sessions[spec.name] = session

        listed = await session.list_tools()
        for tool in getattr(listed, "tools", []) or []:
            description = _to_openai_tool(tool, spec.name)
            full_name = description["name"]
            self._tools.append(description)
            self._tool_map[full_name] = (spec.name, tool.name)

    def get_tools(self) -> list[dict]:
        return list(self._tools)

    def has_tool(self, name: str) -> bool:
        return name in self._tool_map

    def server_names(self) -> list[str]:
        return list(self._sessions)

    def errors(self) -> list[str]:
        return list(self._errors)

    async def call_tool(self, name: str, args: dict) -> str:
        session_name, tool_name = self._tool_map.get(name, (None, None))
        if not session_name:
            return f"ERROR: MCP-инструмент {name} не найден"
        session = self._sessions[session_name]
        try:
            result = await session.call_tool(tool_name, args)
        except Exception as exc:
            return f"ERROR: MCP {name}: {type(exc).__name__}: {exc}"

        parts: list[str] = []
        for block in getattr(result, "content", []) or []:
            text = getattr(block, "text", None)
            if text:
                parts.append(str(text))
            else:
                parts.append(f"[{getattr(block, 'type', 'content')}]")
        output = "\n".join(parts) or "(MCP вернул пустой результат)"
        if getattr(result, "isError", False):
            return f"ERROR: {output}"
        return output

    async def close(self) -> None:
        if self._stack is not None:
            try:
                await self._stack.aclose()
            except Exception:
                # В том числе ExceptionGroup (он наследуется от Exception):
                # ошибка закрытия MCP не должна ронять агент.
                # BaseExceptionGroup намеренно не ловим — внутри него может быть
                # KeyboardInterrupt, и глушить прерывание пользователя нельзя.
                pass
            self._stack = None
        self._sessions.clear()
