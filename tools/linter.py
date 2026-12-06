"""
Автолинт: проверка синтаксиса файла сразу после правки.

Правила берутся из секции `lint` конфига:
    {"ext": [".py"], "command": "python -m py_compile {file}", "label": "py_compile"}

Правило без подставленных {file} не запускается — так неожиданная правка
конфига не превращается в выполнение произвольной команды без аргументов.
"""

from __future__ import annotations

import shlex
import shutil
import subprocess
import sys
from pathlib import Path

_settings: dict = {"enabled": True, "timeout": 30, "rules": []}
_warned: set[str] = set()

# Файлы, которые правим и сразу проверяем.
LINT_TOOLS = {
    "write_file", "edit_file",
    "filesystem__write_file", "filesystem__edit_file",
}


def configure(settings: dict) -> None:
    """Загружает правила из конфига (`lint_settings()`)."""
    global _settings
    _settings = {
        "enabled": bool(settings.get("enabled", True)),
        "timeout": int(settings.get("timeout", 30) or 30),
        "rules": [
            rule for rule in settings.get("rules") or []
            if isinstance(rule, dict) and rule.get("ext") and rule.get("command")
        ],
    }


def lint_enabled() -> bool:
    return bool(_settings["enabled"] and _settings["rules"])


def describe_rules() -> list[str]:
    """Строки для системного промпта: «.py → python -m py_compile {file}»."""
    return [
        f"  {', '.join(rule['ext'])} → {rule['command']}"
        for rule in _settings["rules"]
    ]


def manual_command(rule) -> str:
    """Команда правила в виде, пригодном для run_shell."""
    command = rule["command"] if isinstance(rule, dict) else str(rule)
    return command.replace("{file}", "<путь к файлу>")


def _rule_for(path: Path) -> dict | None:
    suffix = path.suffix.lower()
    for rule in _settings["rules"]:
        extensions = [str(ext).lower() for ext in rule["ext"]]
        if suffix in extensions:
            return rule
    return None


def _command_for(rule: dict, path: Path) -> list[str] | None:
    template = str(rule["command"])
    if "{file}" not in template:
        label = str(rule.get("label") or template)
        if label not in _warned:
            _warned.add(label)
            print(f"[!] lint: правило {label!r} без {{file}} — пропущено",
                  file=sys.stderr)
        return None
    text = template.replace("{file}", str(path))
    try:
        parts = shlex.split(text, posix=False)
    except ValueError:
        parts = text.split()
    if not parts:
        return None
    if len(parts) > 1 and parts[1] == "-c" and "{file}" not in template:
        return None
    return [part.strip('"') for part in parts]


def run_lint(path: Path) -> str:
    """Запускает линт для файла. Возвращает '' (ок) или текст ошибки."""
    if not lint_enabled() or not path.is_file():
        return ""
    rule = _rule_for(path)
    if rule is None:
        return ""
    command = _command_for(rule, path)
    if command is None:
        return ""
    executable = command[0]
    if not Path(executable).is_file() and not shutil.which(executable):
        return ""
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=_settings["timeout"],
            shell=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if completed.returncode == 0:
        return ""
    detail = (completed.stdout or "") + (completed.stderr or "")
    detail = detail.strip()
    if len(detail) > 1500:
        detail = detail[:1500] + "\n[... вывод обрезан]"
    return detail or f"код выхода {completed.returncode}"


def lint_result(name: str, args: dict, result: str) -> str:
    """Хук после успешного инструмента: дописывает результат проверки.

    Ошибки линта дописываются к результату инструмента, чтобы модель увидела
    их в следующем шаге и сразу исправила.
    """
    if name not in LINT_TOOLS or not result.startswith("OK"):
        return result
    path_value = args.get("path") or args.get("file") or args.get("filename")
    if not path_value:
        return result
    path = Path(path_value)
    error = run_lint(path)
    if not error:
        return result
    return f"{result}\n\n[автолинт] {path.name}: ошибка проверки\n{error}"
