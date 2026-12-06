"""
Кэш проекта: .agent-cache (snapshots, логи, полный вывод инструментов).

Модуль держит только общие функции для очистки и подсчёта размера — по ним
строятся команды :cache и флаг --clear-cache.
"""

from __future__ import annotations

import shutil
from pathlib import Path

# Эти подпапки кэша не удаляем при очистке: история ввода удобна.
KEEP_ON_CLEAR = {"history"}


def human_size(num_bytes: int | float) -> str:
    """1536 → '1.5 KB'."""
    try:
        size = float(num_bytes)
    except (TypeError, ValueError):
        return "0 B"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(size) < 1024 or unit == "TB":
            if unit == "B":
                return f"{int(size)} B"
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def _parts(cache: Path) -> list[tuple[str, int, int]]:
    """(имя папки, файлов, байт) для каждой подпапки кэша."""
    result = []
    if not cache.is_dir():
        return result
    for child in sorted(cache.iterdir()):
        if child.is_dir():
            files = 0
            size = 0
            for item in child.rglob("*"):
                if item.is_file():
                    files += 1
                    try:
                        size += item.stat().st_size
                    except OSError:
                        pass
            result.append((child.name, files, size))
    return result


def format_overview(cache: Path) -> str:
    """Строка-сводка: «backups: 12 файлов, 1.2 MB · logs: 3 файла, 4.0 KB»."""
    parts = _parts(cache)
    if not parts:
        return f"кэш пуст ({cache})"
    chunks = []
    for name, files, size in parts:
        if files:
            chunks.append(f"{name}: {files} файл(ов), {human_size(size)}")
    return " · ".join(chunks) if chunks else f"кэш пуст ({cache})"


def cache_overview(cache: Path) -> str:
    """Подробный обзор кэша для команды :cache."""
    cache = Path(cache)
    if not cache.exists():
        return f"Кэш ещё не создан: {cache}"
    lines = [f"Кэш: {cache}", format_overview(cache)]
    total = 0
    for item in cache.rglob("*"):
        if item.is_file():
            try:
                total += item.stat().st_size
            except OSError:
                pass
    lines.append(f"Всего: {human_size(total)}")
    return "\n".join(lines)


def clear_cache(cache: Path, keep: set[str] | None = None) -> str:
    """Удаляет содержимое кэша (снапшоты, логи, вывод). Возвращает отчёт."""
    cache = Path(cache)
    keep = KEEP_ON_CLEAR if keep is None else keep
    if not cache.is_dir():
        return f"Кэш ещё не создан: {cache}"
    removed = 0
    freed = 0
    for child in list(cache.iterdir()):
        if child.name in keep:
            continue
        size = 0
        for item in child.rglob("*"):
            if item.is_file():
                try:
                    size += item.stat().st_size
                except OSError:
                    pass
        try:
            if child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink()
            removed += 1
            freed += size
        except OSError:
            continue
    return f"Кэш очищен: удалено {removed} объектов, освобождено {human_size(freed)}"
