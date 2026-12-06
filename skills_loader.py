"""
Навыки (skills): папки `skills/<название>/SKILL.md`.

Навык — это текстовые правила для модели под конкретный стек или практику
(code-quality, python-conventions, laravel и т.п.). Загружаются по тегам
проекта (tools.stack.detect_tags) и по профилю (agent.config.json → profiles).

Формат SKILL.md — обычный Markdown; необязательный фронтматтер с `tags:`
помогает выбрать нужные навыки.
"""

from __future__ import annotations

import re
from pathlib import Path

MAX_SKILL_BYTES = 60_000
MAX_TOTAL_CHARS = 40_000


def _parse_tags(text: str) -> tuple[set[str], str]:
    """(теги из фронтматтера, тело навыка)."""
    if not text.startswith("---"):
        return set(), text
    end = text.find("\n---", 3)
    if end == -1:
        return set(), text
    header = text[3:end]
    body = text[end + 4:].lstrip("\n")
    tags: set[str] = set()
    for line in header.splitlines():
        if line.strip().lower().startswith("tags:"):
            raw = line.split(":", 1)[1]
            for tag in re.split(r"[,\s\[\]]+", raw):
                tag = tag.strip().strip("\"'").lower()
                if tag:
                    tags.add(tag)
    return tags, body


def _read_skill(path: Path) -> tuple[set[str], str] | None:
    try:
        if path.stat().st_size > MAX_SKILL_BYTES:
            return None
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    return _parse_tags(text)


def _discover(skills_dir: Path) -> dict[str, Path]:
    """название навыка → путь к SKILL.md."""
    found: dict[str, Path] = {}
    if not skills_dir.is_dir():
        return found
    for entry in sorted(skills_dir.iterdir()):
        if entry.is_dir():
            skill_file = entry / "SKILL.md"
            if skill_file.is_file():
                found[entry.name] = skill_file
        elif entry.suffix.lower() == ".md" and entry.name != "README.md":
            found[entry.stem] = entry
    return found


def load_skills_for_stack(path, tags: set[str] | None = None,
                          only: list[str] | None = None) -> dict[str, str]:
    """Возвращает {название: текст навыка}.

    path      — каталог навыков (или список каталогов);
    tags      — теги проекта: навык без тегов подходит всегда;
    only      — явный список имён (из профиля) — фильтруем только их.
    """
    if isinstance(path, (list, tuple)):
        directories = [Path(item) for item in path]
    else:
        directories = [Path(path)]
    tags = {str(tag).lower() for tag in (tags or set())}

    skills: dict[str, Path] = {}
    for directory in directories:
        for name, skill_path in _discover(directory).items():
            skills.setdefault(name, skill_path)

    wanted = {name.lower() for name in only} if only else None
    result: dict[str, str] = {}
    total = 0
    for name, skill_path in skills.items():
        if wanted is not None and name.lower() not in wanted:
            continue
        parsed = _read_skill(skill_path)
        if parsed is None:
            continue
        skill_tags, body = parsed
        # Навык с тегами берём, только если тег проекта совпал.
        if wanted is None and skill_tags and not (skill_tags & tags):
            continue
        if total + len(body) > MAX_TOTAL_CHARS:
            break
        total += len(body)
        result[name] = body.strip()
    return result


def skills_overview(path) -> dict[str, list[str]]:
    """название → теги (для :skills и :doctor)."""
    directories = path if isinstance(path, (list, tuple)) else [path]
    overview: dict[str, list[str]] = {}
    for directory in directories:
        for name, skill_path in _discover(Path(directory)).items():
            parsed = _read_skill(skill_path)
            overview.setdefault(name, sorted(parsed[0]) if parsed else [])
    return overview
