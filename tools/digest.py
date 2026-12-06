"""
Бюджет вывода инструментов.

Большой результат (pytest, сборка, git log, веб-страница) не должен съедать
контекст модели. Поэтому:
  * полный текст сохраняется в .agent-cache/output/<время>-<инструмент>.txt;
  * модели уходит выжимка: строки с ошибками + начало и конец вывода;
  * модель читает полный текст точечно через read_range / search_code.
"""

from __future__ import annotations

import re
import time
from pathlib import Path

_settings: dict = {}
_output_dir: Path | None = None
_counter = 0

# Строки, которые почти всегда важнее прочих при разборе ошибок.
ERROR_RE = re.compile(
    r"(error|error:|failed|failure|exception|traceback|fatal|critical|"
    r"cannot|could not|unable to|denied|not found|panic|segfault|"
    r"ошибка|не удалось|не найден)",
    re.IGNORECASE,
)

# Инструменты, которые отдают полный текст без сжатия.
_NEVER_DIGEST = {"read_file", "read_range"}


def configure(settings: dict) -> None:
    global _settings
    _settings = dict(settings or {})


def set_output_dir(path: Path | str) -> None:
    global _output_dir
    _output_dir = Path(path)


def _limits() -> tuple[int, int, int, set[str]]:
    s = _settings
    try:
        max_chars = int(s.get("max_chars", 6000) or 0)
    except (TypeError, ValueError):
        max_chars = 6000
    try:
        head = int(s.get("head_lines", 25) or 0)
    except (TypeError, ValueError):
        head = 25
    try:
        tail = int(s.get("tail_lines", 15) or 0)
    except (TypeError, ValueError):
        tail = 15
    never = set(s.get("no_digest") or []) | _NEVER_DIGEST
    return max_chars, head, tail, never


def _save(name: str, text: str) -> Path | None:
    """Сохраняет полный вывод и возвращает путь (или None при неудаче)."""
    global _counter
    if _output_dir is None:
        return None
    try:
        _output_dir.mkdir(parents=True, exist_ok=True)
        _counter += 1
        safe = re.sub(r"[^A-Za-z0-9_.-]+", "-", name)[:40] or "output"
        path = _output_dir / f"{time.strftime('%H%M%S')}-{_counter:03d}-{safe}.txt"
        path.write_text(text, encoding="utf-8")
        _prune()
        return path
    except OSError:
        return None


def _prune() -> None:
    try:
        keep = int(_settings.get("keep_files", 40) or 0)
    except (TypeError, ValueError):
        keep = 40
    if not _output_dir or keep <= 0:
        return
    files = sorted(_output_dir.glob("*.txt"), key=lambda p: p.name)
    for stale in files[:-keep]:
        try:
            stale.unlink()
        except OSError:
            pass


def _project_relative(path: Path) -> str:
    try:
        return str(path.relative_to(Path.cwd()))
    except ValueError:
        return str(path)


def _excerpt(lines: list[str], head: int, tail: int, max_chars: int) -> list[str]:
    """Начало, строки с ошибками и конец — в пределах бюджета символов."""
    selected: list[int] = []
    selected.extend(range(min(head, len(lines))))
    error_lines = [i for i, line in enumerate(lines) if ERROR_RE.search(line)]
    for index in error_lines[:30]:
        if index not in selected:
            selected.append(index)
    selected.extend(range(max(0, len(lines) - tail), len(lines)))

    ordered = sorted(set(selected))
    out: list[str] = []
    used = 0
    previous = -1
    for index in ordered:
        if index - previous > 1 and out:
            out.append("⋯")
        line = lines[index][:400]
        if used + len(line) > max_chars:
            out.append("⋯ (выжимка обрезана по бюджету символов)")
            break
        used += len(line) + 1
        out.append(line)
        previous = index
    return out


def compress_result(name: str, result: str, args: dict | None = None) -> str:
    """Ужимает результат до бюджета, сохраняя полный текст в кэш."""
    if not _settings.get("enabled", True):
        return result
    if not isinstance(result, str):
        return str(result)

    max_chars, head, tail, never = _limits()
    if name in never or name in (args or {}).get("_raw", ()):
        return result
    if max_chars <= 0 or len(result) <= max_chars:
        return result

    full_path = _save(name, result)
    lines = result.splitlines()
    excerpt = _excerpt(lines, head, tail, max_chars)
    header = (
        f"[выжимка] {name}: {len(lines)} строк, {len(result)} символов — "
        f"показаны начало, строки с ошибками и конец."
    )
    if full_path:
        header += (
            f"\nПолный вывод: {_project_relative(full_path)} "
            f"(читать: read_range(path, start, end) или search_code)"
        )
    return header + "\n" + "\n".join(excerpt)
