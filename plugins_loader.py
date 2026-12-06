"""
Плагины: .py-файлы с функцией register(api), добавляющие агенту инструменты.

Папки берутся из config.plugins_candidates() (проект → папка агента).
Плагин исполняется в процессе агента, поэтому подключайте только доверенные
каталоги.

Пример плагина:
    def register(api):
        def hello(name: str) -> str:
            '''Поздороваться.'''
            return f"Привет, {name}!"

        api.tool("hello", hello, {"name": {"type": "string"}},
                 required=["name"], dangerous=False)
"""

from __future__ import annotations

import importlib.util
import sys
import traceback
from pathlib import Path


class PluginLoadResult:
    """Итог загрузки плагинов: инструменты, обработчики, ошибки."""

    def __init__(self, tools=None, handlers=None, dangerous=None,
                 errors=None, loaded=None):
        self.tools: list[dict] = list(tools or [])
        self.handlers: dict = dict(handlers or {})
        self.dangerous: set[str] = set(dangerous or ())
        self.errors: list[str] = list(errors or [])
        self.loaded: list[str] = list(loaded or [])

    def summary(self) -> str:
        parts = []
        if self.loaded:
            parts.append(", ".join(self.loaded))
        if self.errors:
            parts.append(f"ошибок: {len(self.errors)}")
        return "; ".join(parts) or "нет"


class _PluginAPI:
    """То, что видит плагин в register(api)."""

    def __init__(self, reserved: set[str]):
        self.reserved = reserved
        self.result = PluginLoadResult()

    def tool(self, name, func, parameters=None, *, required=None,
             description=None, dangerous=False):
        """Регистрирует инструмент плагина."""
        if not name or not callable(func):
            raise ValueError("tool(name, func, ...): нужны имя и функция")
        if name in self.reserved:
            raise ValueError(f"инструмент {name!r} уже существует")
        schema = {
            "name": name,
            "description": description or (func.__doc__ or "").strip() or name,
            "parameters": {
                "type": "object",
                "properties": parameters or {},
                "required": list(required or []),
            },
        }
        self.reserved.add(name)
        self.result.tools.append(schema)
        self.result.handlers[name] = func
        if dangerous:
            self.result.dangerous.add(name)
        return func


def _load_module(path: Path, plugin_name: str):
    module_name = f"agent_plugin_{plugin_name}"
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"не удалось загрузить {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(module_name, None)
        raise
    return module


def load_plugins(candidates) -> PluginLoadResult:
    """Загружает все плагины из candidates (путь или список путей)."""
    directories = candidates if isinstance(candidates, (list, tuple)) else [candidates]
    result = PluginLoadResult()
    seen: set[str] = set()

    for directory in directories:
        directory = Path(directory)
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.py")):
            if path.name.startswith("_"):
                continue
            plugin_name = path.stem
            if plugin_name in seen:
                continue
            seen.add(plugin_name)
            try:
                module = _load_module(path, plugin_name)
                register = getattr(module, "register", None)
                if not callable(register):
                    result.errors.append(f"{path.name}: нет функции register(api)")
                    continue
                api = _PluginAPI(set())
                register(api)
                result.tools.extend(api.result.tools)
                result.handlers.update(api.result.handlers)
                result.dangerous |= api.result.dangerous
                result.loaded.append(plugin_name)
            except Exception as exc:
                detail = "".join(traceback.format_exception_only(type(exc), exc)).strip()
                result.errors.append(f"{path.name}: {detail}")
    return result
