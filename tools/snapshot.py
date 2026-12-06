"""
Снапшоты файлов перед правкой: .agent-cache/backups/<время>/<путь>.

Позволяет откатить любую правку агента (команда :restore / :snapshots),
даже если в проекте нет git.
"""

from __future__ import annotations

import shutil
from datetime import datetime
from pathlib import Path

_project_root: Path | None = None
_backup_root: Path | None = None


def set_project_root(project_root: Path | str, backup_dir: Path | str | None = None) -> None:
    global _project_root, _backup_root
    _project_root = Path(project_root).resolve()
    _backup_root = Path(backup_dir).resolve() if backup_dir else (
        _project_root / ".agent-cache" / "backups"
    )


def _ensure() -> tuple[Path, Path]:
    if _project_root is None:
        set_project_root(Path.cwd())
    assert _project_root is not None and _backup_root is not None
    return _project_root, _backup_root


def _stamp_dir() -> Path:
    _, backup_root = _ensure()
    # Один каталог на запуск: имя по дате с точностью до секунды.
    return backup_root / datetime.now().strftime("%Y%m%d-%H%M%S")


def snapshot_file(path: Path | str, max_backups: int = 50) -> Path | None:
    """Копирует файл в кэш. None — если файла нет или копия не удалась."""
    root, backup_root = _ensure()
    target = Path(path)
    if not target.is_absolute():
        target = root / target
    if not target.is_file():
        return None
    try:
        relative = target.resolve().relative_to(root)
    except ValueError:
        relative = Path(target.name)
    destination = _stamp_dir() / relative
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(target, destination)
        _prune(max_backups)
        return destination
    except OSError:
        return None


def _prune(max_backups: int) -> None:
    """Оставляет не больше max_backups каталогов снапшотов (старые — удаляем)."""
    if max_backups <= 0:
        return
    _, backup_root = _ensure()
    if not backup_root.is_dir():
        return
    stamps = sorted((p for p in backup_root.iterdir() if p.is_dir()),
                    key=lambda p: p.name)
    for stale in stamps[:-max_backups]:
        try:
            shutil.rmtree(stale)
        except OSError:
            pass


def list_snapshots(limit: int = 20) -> list[dict]:
    """Снапшоты, от новых к старым: [{stamp, files, path, size}]."""
    _, backup_root = _ensure()
    if not backup_root.is_dir():
        return []
    result = []
    for stamp in sorted((p for p in backup_root.iterdir() if p.is_dir()),
                        key=lambda p: p.name, reverse=True):
        files = [item for item in stamp.rglob("*") if item.is_file()]
        size = 0
        for item in files:
            try:
                size += item.stat().st_size
            except OSError:
                pass
        result.append({
            "stamp": stamp.name,
            "files": [str(f.relative_to(stamp)) for f in files],
            "path": stamp,
            "size": size,
        })
        if len(result) >= limit:
            break
    return result


def latest_snapshots() -> dict[str, Path]:
    """Последняя версия каждого файла: относительный путь → снапшот."""
    _, backup_root = _ensure()
    latest: dict[str, Path] = {}
    if not backup_root.is_dir():
        return latest
    for stamp in sorted((p for p in backup_root.iterdir() if p.is_dir()),
                        key=lambda p: p.name):
        for item in stamp.rglob("*"):
            if item.is_file():
                latest[str(item.relative_to(stamp))] = item
    return latest


def restore(relative_path: str | None = None, stamp: str | None = None) -> str:
    """Возвращает файл(ы) из снапшота. Пусто — восстановить все последние."""
    root, backup_root = _ensure()
    if stamp:
        source_dir = backup_root / stamp
        if not source_dir.is_dir():
            return f"Снапшот {stamp} не найден в {backup_root}"
        restore_map = {
            str(item.relative_to(source_dir)): item
            for item in source_dir.rglob("*") if item.is_file()
        }
    else:
        restore_map = latest_snapshots()

    if relative_path:
        key = str(relative_path).replace("\\", "/")
        matches = {k: v for k, v in restore_map.items()
                   if k.replace("\\", "/") == key or k.replace("\\", "/").endswith(key)}
        if not matches:
            return f"Снапшотов для {relative_path} нет"
        restore_map = matches

    restored = []
    for relative, source in sorted(restore_map.items()):
        destination = root / relative
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)
            restored.append(relative)
        except OSError as exc:
            restored.append(f"{relative} (ошибка: {exc})")
    return "Восстановлено: " + ", ".join(restored) if restored else "Нечего восстанавливать"
