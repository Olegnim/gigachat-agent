"""
Инструменты агента: реестр функций, которые может вызывать модель.

GigaChat принимает описание функций в формате OpenAI (JSON Schema), поэтому
сигнатура ``_tool("имя", "описание", {параметры})`` создаёт и Python-функцию,
и описание для API из одного источника.

Все инструменты принимают пути относительно корня проекта: агент и модель не
имеют права выйти за пределы проекта.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

# --- Реестр ---

REGISTRY: dict[str, object] = {}
TOOLS: list[dict] = []
WEB_TOOLS: set[str] = set()
GIT_TOOLS: set[str] = set()
PATH_TOOLS: set[str] = set()
VSCODE_TOOLS: set[str] = set()
VISION_TOOLS: set[str] = set()
DANGEROUS_TOOLS: set[str] = set()

PROJECT_ROOT = Path.cwd()

# Пределы, чтобы одна операция не съела контекст и память.
MAX_READ_BYTES = 400_000
MAX_READ_LINES = 2000
MAX_SEARCH_RESULTS = 200
SKIP_DIRS = {
    ".git", "__pycache__", "node_modules", ".venv", "venv", "env",
    ".agent-cache", "dist", "build", ".mypy_cache", ".pytest_cache",
    ".ruff_cache", ".tox", ".idea", ".next", "target", "vendor",
}
TEXT_SUFFIXES = {
    ".py", ".pyi", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".json",
    ".md", ".txt", ".yml", ".yaml", ".toml", ".ini", ".cfg", ".conf", ".html",
    ".css", ".scss", ".php", ".go", ".rs", ".java", ".kt", ".kts", ".c",
    ".h", ".cpp", ".hpp", ".cs", ".swift", ".rb", ".sh", ".ps1", ".sql",
    ".env", ".gitignore", ".xml", ".gradle", ".dockerfile", ".lock",
}


def configure(project_root: Path | str) -> None:
    """Фиксирует корень проекта: все пути инструментов считаются от него."""
    global PROJECT_ROOT
    PROJECT_ROOT = Path(project_root).resolve()


def _root() -> Path:
    return PROJECT_ROOT if PROJECT_ROOT else Path.cwd()


def safe_path(path: str | Path) -> Path:
    """Абсолютный путь внутри проекта; ValueError — попытка выйти наружу."""
    root = _root().resolve()
    raw = Path(str(path or ".")).expanduser()
    candidate = raw if raw.is_absolute() else root / raw
    try:
        resolved = candidate.resolve()
    except OSError:
        resolved = candidate.absolute()
    try:
        resolved.relative_to(root)
    except ValueError:
        raise ValueError(f"путь вне проекта запрещён: {path}") from None
    return resolved


def _relative(path: Path) -> str:
    try:
        rel = path.resolve().relative_to(_root().resolve())
    except ValueError:
        return str(path)
    text = str(rel).replace("\\", "/")
    return "." if text in ("", ".") else text


def _is_text(path: Path) -> bool:
    if path.suffix.lower() in TEXT_SUFFIXES:
        return True
    try:
        chunk = path.open("rb").read(2048)
    except OSError:
        return False
    if b"\x00" in chunk:
        return False
    try:
        chunk.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _iter_files(base: Path, include: str | None = None, limit: int = 5000):
    """Обходит файлы проекта, пропуская служебные каталоги."""
    count = 0
    for current, dirs, files in os.walk(base):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for name in sorted(files):
            if include and not fnmatch.fnmatch(name, include):
                continue
            path = Path(current) / name
            yield path
            count += 1
            if count >= limit:
                return


# --- Помощник объявления инструмента ---

def _tool(name: str, description: str, parameters: dict, *, category: str = "",
          dangerous: bool = False):
    """Регистрирует функцию и её описание для API (одним источником)."""
    schema = {
        "name": name,
        "description": description,
        "parameters": {
            "type": "object",
            "properties": parameters.get("properties", {}),
            "required": parameters.get("required", []),
        },
    }

    def decorator(func):
        REGISTRY[name] = func
        TOOLS.append({"name": name, "description": description,
                      "parameters": schema["parameters"]})
        if category == "web":
            WEB_TOOLS.add(name)
        elif category == "git":
            GIT_TOOLS.add(name)
        elif category == "vscode":
            VSCODE_TOOLS.add(name)
        elif category == "vision":
            VISION_TOOLS.add(name)
        if dangerous:
            DANGEROUS_TOOLS.add(name)
        PATH_TOOLS.add(name)
        return func

    return decorator


def _p(desc: str, **extra) -> dict:
    return {"type": "string", "description": desc, **extra}


# ---------------- Файлы ----------------

@_tool("read_file", "Прочитать текстовый файл проекта.",
       {"properties": {"path": _p("Путь к файлу относительно корня проекта")},
        "required": ["path"]})
def read_file(path: str) -> str:
    target = safe_path(path)
    if not target.is_file():
        return f"ERROR: файл не найден: {path}"
    if not _is_text(target):
        return (f"ERROR: {path} — не текстовый файл (бинарный). "
                "Для картинок используй read_image.")
    size = target.stat().st_size
    data = target.read_bytes()
    if size > MAX_READ_BYTES:
        return (f"ERROR: файл большой ({size} байт > {MAX_READ_BYTES}). "
                f"Читай по частям: read_range(path=\"{path}\", start=1, end=200)")
    text = data.decode("utf-8", errors="replace")
    lines = text.splitlines()
    numbered = [f"{i:>6}\t{line}" for i, line in enumerate(lines, 1)]
    if len(numbered) > MAX_READ_LINES:
        numbered = numbered[:MAX_READ_LINES] + [
            f"... (показаны первые {MAX_READ_LINES} из {len(lines)} строк — "
            f"дальше read_range(path=\"{path}\", start=..., end=...))"
        ]
    return "\n".join(numbered) if numbered else f"({path} пуст)"


@_tool("read_range", "Прочитать строки файла (start и end включительно).",
       {"properties": {
           "path": _p("Путь к файлу"),
           "start": {"type": "integer", "description": "Первая строка (с 1)"},
           "end": {"type": "integer", "description": "Последняя строка"},
       }, "required": ["path", "start", "end"]})
def read_range(path: str, start: int, end: int) -> str:
    target = safe_path(path)
    if not target.is_file():
        return f"ERROR: файл не найден: {path}"
    lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    first = max(1, int(start))
    last = min(len(lines), int(end))
    if last < first:
        return f"ERROR: пустой диапазон {start}..{end} (в файле {len(lines)} строк)"
    return "\n".join(f"{i:>6}\t{lines[i - 1]}" for i in range(first, last + 1))


@_tool("write_file", "Создать файл или полностью перезаписать существующий.",
       {"properties": {
           "path": _p("Путь к файлу"),
           "content": _p("Полное содержимое файла"),
       }, "required": ["path", "content"]}, dangerous=True)
def write_file(path: str, content: str) -> str:
    target = safe_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    existed = target.is_file()
    target.write_text(content, encoding="utf-8")
    verb = "перезаписан" if existed else "создан"
    lines = content.count("\n") + (1 if content else 0)
    return f"OK: {_relative(target)} {verb} ({lines} строк, {len(content)} байт)"


@_tool("edit_file",
       "Точечная правка: заменить old_text на new_text. old_text должен "
       "встречаться ровно один раз (или используйте replace_all=true). "
       "Отступы/пробелы в old_text могут не совпадать с файлом — при "
       "единственном похожем месте правка будет применена по строкам.",
       {"properties": {
           "path": _p("Путь к файлу"),
           "old_text": _p("Точный фрагмент, который надо заменить"),
           "new_text": _p("На что заменить (пустая строка — удалить)"),
           "replace_all": {"type": "boolean",
                           "description": "Заменить все вхождения (по умолчанию false)"},
       }, "required": ["path", "old_text", "new_text"]}, dangerous=True)
def edit_file(path: str, old_text: str, new_text: str,
              replace_all: bool = False) -> str:
    target = safe_path(path)
    if not target.is_file():
        return f"ERROR: файл не найден: {path}"
    text = target.read_text(encoding="utf-8", errors="replace")
    if not old_text:
        return "ERROR: old_text пустой"

    occurrences = text.count(old_text)
    if occurrences == 1:
        updated = text.replace(old_text, new_text, 1)
        target.write_text(updated, encoding="utf-8")
        return f"OK: {_relative(target)} — заменено 1 вхождение"

    if occurrences > 1:
        if not replace_all:
            return (f"ERROR: old_text встречается {occurrences} раз(а). "
                    "Уточни фрагмент или передай replace_all=true.")
        target.write_text(text.replace(old_text, new_text), encoding="utf-8")
        return f"OK: {_relative(target)} — заменено {occurrences} вхождений"

    # Точного совпадения нет: модели часто путают отступы и пробельные
    # символы. Пробуем построчно, игнорируя ведущие/хвостовые пробелы.
    replaced, count = _fuzzy_replace(text, old_text, new_text)
    if count == 0:
        return ("ERROR: old_text не найден в файле. Прочитай файл (read_file) "
                "и передай фрагмент дословно.")
    if count > 1 and not replace_all:
        return (f"ERROR: похожий фрагмент встречается {count} раз(а) "
                "(без учёта отступов). Уточни фрагмент или передай replace_all=true.")
    target.write_text(replaced, encoding="utf-8")
    return (f"OK: {_relative(target)} — заменено {count} вхождение "
            "(совпадение без учёта отступов)")


def _fuzzy_replace(text: str, old_text: str, new_text: str) -> tuple[str, int]:
    """Замена без учёта отступов и хвостовых пробелов — по строкам.

    Строки old_text сравниваются по strip(); в найденный блок подставляется
    отступ из файла, если он одинаков у всех строк блока.
    """
    file_lines = text.splitlines(keepends=True)
    old_lines = [line.strip() for line in old_text.splitlines()]
    while old_lines and not old_lines[0]:
        old_lines.pop(0)
    while old_lines and not old_lines[-1]:
        old_lines.pop()
    if not old_lines:
        return text, 0

    def indent_of(line: str) -> str:
        return line[:len(line) - len(line.lstrip())]

    matches: list[int] = []
    window = len(old_lines)
    for start in range(0, len(file_lines) - window + 1):
        block = file_lines[start:start + window]
        if [line.strip() for line in block] == old_lines:
            matches.append(start)
            if len(matches) > 20:
                break
    if not matches:
        return text, 0

    new_lines = new_text.splitlines(keepends=True)
    result: list[str] = []
    cursor = 0
    first_old = old_text.splitlines()[0]
    old_base = len(first_old) - len(first_old.lstrip(" \t"))
    # Если модель прислала блок без единого отступа, относительные сдвиги
    # внутри блока потеряны: тогда только первая строка ставится на место
    # совпадения, а остальные получают исходные отступы файла.
    flattened = [len(line) - len(line.lstrip(" \t"))
                 for line in new_text.splitlines() if line.strip()]
    flat_block = bool(flattened) and max(flattened) == 0
    for start in matches:
        result.extend(file_lines[cursor:start])
        base_indent = indent_of(file_lines[start])
        for index, line in enumerate(new_lines):
            body = line.rstrip("\r\n")
            newline = line[len(body):]
            is_last = index == len(new_lines) - 1
            # Последняя строка замены: берём перевод строки из заменяемого
            # блока, чтобы не склеить её со следующей строкой файла.
            if not newline and (is_last or not new_text.endswith("\n")):
                newline = "\n"
            if not body.strip():
                result.append(newline)
                continue
            source = file_lines[start + index] if start + index < len(file_lines) else ""
            if flat_block:
                if index == 0:
                    indent = base_indent
                else:
                    indent = indent_of(source) or base_indent + "    "
            else:
                stripped = body.lstrip(" \t")
                leading = len(body) - len(stripped)
                relative = max(0, leading - old_base)
                indent = base_indent + " " * min(relative, 8)
            result.append(indent + body.lstrip(" \t") + newline)
        cursor = start + window
    result.extend(file_lines[cursor:])
    return "".join(result), len(matches)


@_tool("list_dir", "Список файлов и папок в каталоге.",
       {"properties": {"path": _p("Каталог (по умолчанию корень проекта)")}})
def list_dir(path: str = ".") -> str:
    target = safe_path(path)
    if not target.is_dir():
        return f"ERROR: каталог не найден: {path}"
    entries = []
    for item in sorted(target.iterdir(), key=lambda p: (p.is_file(), p.name.lower())):
        if item.name in SKIP_DIRS:
            continue
        if item.is_dir():
            entries.append(f"{item.name}/")
        else:
            try:
                size = item.stat().st_size
            except OSError:
                size = 0
            entries.append(f"{item.name}  ({size} B)")
    header = f"{_relative(target)}/"
    return "\n".join([header, *entries]) if entries else f"{header}\n(пусто)"


@_tool("find_files", "Найти файлы по маске (glob), например **/*.py.",
       {"properties": {
           "pattern": _p("Маска glob), например **/*.py или src/*.ts"),
           "path": _p("Где искать (по умолчанию корень проекта)"),
       }, "required": ["pattern"]})
def find_files(pattern: str, path: str = ".") -> str:
    base = safe_path(path)
    if not base.is_dir():
        return f"ERROR: каталог не найден: {path}"
    found = []
    for item in base.rglob(pattern):
        if any(part in SKIP_DIRS for part in item.parts):
            continue
        if item.is_file():
            found.append(_relative(item))
            if len(found) >= MAX_SEARCH_RESULTS:
                found.append(f"... (обрезано на {MAX_SEARCH_RESULTS} файлах)")
                break
    return "\n".join(sorted(found)) if found else "Ничего не найдено."


@_tool("create_directory", "Создать каталог (вместе с родительскими).",
       {"properties": {"path": _p("Путь к каталогу")},
        "required": ["path"]}, dangerous=True)
def create_directory(path: str) -> str:
    target = safe_path(path)
    target.mkdir(parents=True, exist_ok=True)
    return f"OK: каталог {_relative(target)} создан"


@_tool("move_file", "Переместить или переименовать файл.",
       {"properties": {"source": _p("Откуда"), "destination": _p("Куда")},
        "required": ["source", "destination"]}, dangerous=True)
def move_file(source: str, destination: str) -> str:
    src = safe_path(source)
    dst = safe_path(destination)
    if not src.exists():
        return f"ERROR: не найдено: {source}"
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dst))
    return f"OK: {_relative(src)} → {_relative(dst)}"


@_tool("delete_file", "Удалить файл.", {"properties": {"path": _p("Путь к файлу")},
                                        "required": ["path"]}, dangerous=True)
def delete_file(path: str) -> str:
    target = safe_path(path)
    if not target.is_file():
        return f"ERROR: файл не найден: {path}"
    target.unlink()
    return f"OK: файл {_relative(target)} удалён"


# ---------------- Поиск по коду ----------------

@_tool("grep", "Поиск по регулярному выражению в файлах проекта.",
       {"properties": {
           "pattern": _p("Регулярное выражение (Python re)"),
           "path": _p("Где искать (по умолчанию корень проекта)"),
           "include": _p("Маска файлов, например *.py"),
           "max_results": {"type": "integer",
                           "description": "Сколько совпадений вернуть (по умолчанию 60)"},
       }, "required": ["pattern"]})
def grep(pattern: str, path: str = ".", include: str | None = None,
         max_results: int = 60) -> str:
    base = safe_path(path)
    try:
        regex = re.compile(pattern)
    except re.error as exc:
        return f"ERROR: некорректное регулярное выражение: {exc}"
    limit = min(int(max_results or 60), MAX_SEARCH_RESULTS)
    hits: list[str] = []
    files_scanned = 0
    current_base = base if base.is_dir() else base.parent
    candidates = _iter_files(current_base, include) if base.is_dir() else [base]
    for file_path in candidates:
        if not _is_text(file_path):
            continue
        files_scanned += 1
        try:
            lines = file_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for number, line in enumerate(lines, 1):
            if regex.search(line):
                hits.append(f"{_relative(file_path)}:{number}: {line.strip()[:200]}")
                if len(hits) >= limit:
                    hits.append(f"... (обрезано на {limit} совпадениях; "
                                "сузь шаблон или include)")
                    return "\n".join(hits)
    if not hits:
        return f"Совпадений нет (просмотрено файлов: {files_scanned})."
    return "\n".join(hits)


@_tool("search_code",
       "Поиск по коду с контекстом: сгруппированные совпадения по файлам.",
       {"properties": {
           "pattern": _p("Регулярное выражение"),
           "path": _p("Где искать (по умолчанию корень проекта)"),
           "include": _p("Маска файлов, например *.php"),
           "context": {"type": "integer", "description": "Строк контекста вокруг совпадения"},
       }, "required": ["pattern"]})
def search_code(pattern: str, path: str = ".", include: str | None = None,
                context: int = 0) -> str:
    base = safe_path(path)
    try:
        regex = re.compile(pattern)
    except re.error as exc:
        return f"ERROR: некорректное регулярное выражение: {exc}"
    candidates = _iter_files(base if base.is_dir() else base.parent, include)
    groups: dict[str, list[str]] = {}
    total = 0
    for file_path in candidates:
        if not _is_text(file_path):
            continue
        try:
            lines = file_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for number, line in enumerate(lines, 1):
            if not regex.search(line):
                continue
            span = max(0, int(context or 0))
            first = max(1, number - span)
            last = min(len(lines), number + span)
            block = [f"{i:>5}: {lines[i - 1].strip()[:180]}"
                     for i in range(first, last + 1)]
            groups.setdefault(_relative(file_path), []).append("\n".join(block))
            total += 1
            if total >= MAX_SEARCH_RESULTS:
                break
        if total >= MAX_SEARCH_RESULTS:
            break
    if not groups:
        return "Совпадений нет."
    out = [f"Совпадений: {total} в {len(groups)} файлах"]
    for name, blocks in groups.items():
        out.append(f"\n{name}")
        out.extend(blocks[:10])
    return "\n".join(out)


@_tool("file_outline", "Карта символов файла: классы, функции, методы с номерами строк.",
       {"properties": {"path": _p("Путь к файлу")}, "required": ["path"]})
def file_outline(path: str) -> str:
    target = safe_path(path)
    if not target.is_file():
        return f"ERROR: файл не найден: {path}"
    lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    patterns = [
        re.compile(r"^\s*(?:async\s+)?def\s+(\w+)"),
        re.compile(r"^\s*class\s+(\w+)"),
        re.compile(r"^\s*(?:public|private|protected|static|async|\s)*\s*function\s+(\w+)"),
        re.compile(r"^\s*(?:export\s+)?(?:async\s+)?function\s+(\w+)"),
        re.compile(r"^\s*(?:export\s+)?(?:const|let|var)\s+(\w+)\s*=\s*(?:async\s*)?\("),
        re.compile(r"^\s*(?:export\s+)?(?:abstract\s+)?class\s+(\w+)"),
        re.compile(r"^\s*func\s+(?:\([^)]*\)\s*)?(\w+)"),
        re.compile(r"^\s*(?:pub\s+)?(?:async\s+)?fn\s+(\w+)"),
    ]
    found = []
    for number, line in enumerate(lines, 1):
        for pattern in patterns:
            match = pattern.match(line)
            if match:
                found.append(f"{number:>5}\t{line.strip()[:150]}")
                break
    header = f"{_relative(target)} — {len(lines)} строк"
    return header + "\n" + ("\n".join(found) if found else "(символы не найдены)")


@_tool("read_symbol", "Прочитать тело функции/класса по имени.",
       {"properties": {
           "name": _p("Имя символа"),
           "path": _p("Файл для поиска"),
       }, "required": ["name", "path"]})
def read_symbol(name: str, path: str) -> str:
    target = safe_path(path)
    if not target.is_file():
        return f"ERROR: файл не найден: {path}"
    lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    start = None
    indent = 0
    for number, line in enumerate(lines, 1):
        if re.search(rf"\b(?:def|class|function|func|fn|sub)\s+{re.escape(name)}\b", line):
            start = number
            indent = len(line) - len(line.lstrip())
            break
    if start is None:
        return f"ERROR: символ {name} не найден в {path}"
    end = len(lines)
    for number in range(start + 1, len(lines) + 1):
        line = lines[number - 1]
        if not line.strip():
            continue
        current_indent = len(line) - len(line.lstrip())
        if current_indent <= indent and number > start + 1:
            end = number - 1
            break
    return "\n".join(f"{i:>6}\t{lines[i - 1]}" for i in range(start, end + 1))


@_tool("diff_files", "Сравнить два файла (unified diff).",
       {"properties": {"path_a": _p("Первый файл"), "path_b": _p("Второй файл")},
        "required": ["path_a", "path_b"]})
def diff_files(path_a: str, path_b: str) -> str:
    import difflib
    first = safe_path(path_a)
    second = safe_path(path_b)
    if not first.is_file() or not second.is_file():
        return "ERROR: один из файлов не найден"
    left = first.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
    right = second.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
    diff = list(difflib.unified_diff(left, right,
                                     fromfile=_relative(first),
                                     tofile=_relative(second)))
    return "".join(diff) if diff else "Файлы идентичны."


@_tool("project_map", "Дерево проекта до заданной глубины.",
       {"properties": {"depth": {"type": "integer", "description": "Глубина (по умолчанию 2)"}}})
def project_map(depth: int = 2) -> str:
    root = _root()
    limit = max(1, min(int(depth or 2), 6))
    lines = [_relative(root) + "/"]

    def walk(directory: Path, level: int, prefix: str) -> None:
        if level > limit:
            return
        try:
            items = sorted(directory.iterdir(),
                           key=lambda p: (p.is_file(), p.name.lower()))
        except OSError:
            return
        items = [item for item in items if item.name not in SKIP_DIRS]
        for index, item in enumerate(items):
            last = index == len(items) - 1
            branch = "└── " if last else "├── "
            lines.append(f"{prefix}{branch}{item.name}{'/' if item.is_dir() else ''}")
            if item.is_dir():
                walk(item, level + 1, prefix + ("    " if last else "│   "))

    walk(root, 1, "")
    return "\n".join(lines)


# ---------------- Shell и git ----------------

@_tool("run_shell", "Выполнить shell-команду в корне проекта.",
       {"properties": {
           "command": _p("Команда (для PowerShell: 'cmd /c ...' при необходимости)"),
           "timeout": {"type": "integer", "description": "Таймаут в секундах"},
       }, "required": ["command"]}, dangerous=True)
def run_shell(command: str, timeout: int = 60) -> str:
    if not str(command).strip():
        return "ERROR: пустая команда"
    try:
        completed = subprocess.run(
            command,
            shell=True,
            cwd=str(_root()),
            capture_output=True,
            text=True,
            errors="replace",
            timeout=int(timeout or 60),
        )
    except subprocess.TimeoutExpired:
        return f"ERROR: команда не завершилась за {timeout} с: {command}"
    except OSError as exc:
        return f"ERROR: {type(exc).__name__}: {exc}"
    output = (completed.stdout or "") + (completed.stderr or "")
    status = "OK" if completed.returncode == 0 else f"EXIT {completed.returncode}"
    return f"{status}\n{output.strip()}" if output.strip() else status


def _git(*args: str) -> str:
    target = _root()
    if not (target / ".git").exists():
        return "ERROR: это не git-репозиторий"
    try:
        completed = subprocess.run(
            ["git", *args], cwd=str(target), capture_output=True,
            text=True, errors="replace", timeout=60,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return f"ERROR: git: {exc}"
    output = (completed.stdout or "").strip()
    if completed.returncode != 0:
        return f"ERROR: git {' '.join(args)}: {(completed.stderr or '').strip()}"
    return output or "(пусто)"


@_tool("git_status", "Состояние git-репозитория (кратко).",
       {"properties": {}}, category="git")
def git_status() -> str:
    return _git("status", "--short", "--branch")


@_tool("git_diff", "Различия рабочей копии с индексом (git diff).",
       {"properties": {"path": _p("Ограничить одним файлом (необязательно)")}},
       category="git")
def git_diff(path: str = "") -> str:
    args = ["diff", "--stat", "--patch"] + ([path] if path else [])
    return _git(*args)


@_tool("git_log", "Последние коммиты.",
       {"properties": {"limit": {"type": "integer", "description": "Сколько коммитов"}}},
       category="git")
def git_log(limit: int = 10) -> str:
    return _git("log", f"-{max(1, min(int(limit or 10), 100))}",
                "--oneline", "--decorate")


# ---------------- Сеть ----------------

@_tool("fetch_url", "Скачать страницу и вернуть текст (в формате Markdown, если есть).",
       {"properties": {
           "url": _p("Адрес http(s)"),
           "query": _p("Ключевые слова — вернуть только абзацы по теме"),
       }, "required": ["url"]}, category="web")
def fetch_url(url: str, query: str = "") -> str:
    if not re.match(r"^https?://", url or "", re.I):
        return "ERROR: нужен http(s)-адрес"
    request = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (compatible; gigachat-cli-agent/1.0)",
        "Accept": "text/html,application/xhtml+xml,text/plain,*/*",
    })
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            charset = response.headers.get_content_charset() or "utf-8"
            raw = response.read(3_000_000)
        text = raw.decode(charset, errors="replace")
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return f"ERROR: не удалось скачать {url}: {type(exc).__name__}: {exc}"

    # HTML → текст (простое, но предсказуемое преобразование).
    text = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", text)
    text = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>|</h[1-6]>", "\n", text)
    text = re.sub(r"(?is)<[^>]+>", " ", text)
    text = re.sub(r"&nbsp;", " ", text)
    text = re.sub(r"&amp;", "&", text)
    text = re.sub(r"&lt;", "<", text)
    text = re.sub(r"&gt;", ">", text)
    text = re.sub(r"&quot;", '"', text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()

    if query:
        words = [w for w in re.split(r"\W+", query.lower()) if len(w) > 2]
        paragraphs = [p.strip() for p in text.split("\n") if len(p.strip()) > 40]
        scored = []
        for paragraph in paragraphs:
            lowered = paragraph.lower()
            score = sum(lowered.count(word) for word in words)
            if score:
                scored.append((score, paragraph))
        if scored:
            scored.sort(key=lambda pair: -pair[0])
            picked = [pair[1] for pair in scored[:8]]
            return (f"[{url}] абзацы по теме «{query}»:\n\n"
                    + "\n\n".join(picked))
    return f"[{url}]\n{text[:20000]}"


# ---------------- Только имена (реализация в agent.py/MCP) ----------------

# read_image реализуется в agent.py: картинка уходит в GigaChat через
# attachments (загрузка файла в хранилище), а не текстом.
VIRTUAL_TOOLS = [
    {
        "name": "read_image",
        "description": ("Посмотреть изображение (PNG/JPEG/WebP/GIF). Картинка "
                        "загружается в GigaChat и передаётся модели."),
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string",
                                    "description": "Путь к изображению"}},
            "required": ["path"],
        },
    },
]
TOOLS.extend(VIRTUAL_TOOLS)
VISION_TOOLS.add("read_image")
PATH_TOOLS.add("read_image")


def tool_names() -> list[str]:
    return [tool["name"] for tool in TOOLS]


def describe_tools() -> str:
    """Список инструментов для :tools и отладки."""
    return "\n".join(f"- {tool['name']}: {tool['description']}"
                     for tool in TOOLS)
